"""Compare next-action choices from an explicitly shared task and progress markers.

This is a different experiment from full input replay. Never forward tool payloads,
shell arguments, raw chat history, hidden instructions or response text.
"""

import json
import re
from pathlib import Path

from .continuous import _reason
from .core import digest, workspace_file
from .shadow_agent import CONTRACT, safe

KINDS = ("inspect", "change", "test", "run", "delegate", "wait", "ask", "answer")
SYSTEM = (
    "Choose the next useful development action from a task and completed or pending "
    "steps. These are observations only. Never perform an action. You have limited "
    "context. Do not assume a command succeeded or that an unseen file contains "
    "anything specific. Return just a JSON object with next (one of inspect, change, "
    "test, run, delegate, wait, ask, answer), detail (one concrete step or check), "
    "and optionally target (a project-relative file). Use inspect for reading or "
    "search, change for edits, test for verification, run for other execution, "
    "wait for retrieving running work, ask for clarification, answer for delivery."
)
VERIFY = re.compile(
    r"\b(?:pytest|unittest|ruff|mypy|ctest|cargo test|npm test|go test)\b", re.IGNORECASE
)


def _action(tool, roots):
    name = tool.get("name")
    args = tool.get("arguments") or {}
    if not isinstance(args, dict):
        args = {}
    if name in {"view", "read_file", "grep", "glob", "skill", "web_fetch", "get_session_context"}:
        kind = "inspect"
    elif name in {"edit", "create", "apply_patch", "write_file", "add_artifact_or_reference"}:
        kind = "change"
    elif name in {"task", "runSubagent"}:
        kind = "delegate"
    elif name in {"read_agent", "read_powershell", "read_bash", "wait"}:
        kind = "wait"
    elif name == "ask_user":
        kind = "ask"
    elif name in {"bash", "powershell", "run_in_terminal"}:
        kind = "test" if VERIFY.search(str(args.get("command", ""))) else "run"
    else:
        kind = "run"
    action = {"kind": kind}
    raw = args.get("path") or args.get("filePath")
    if isinstance(raw, str) and raw and "\0" not in raw:
        path = roots[0] / raw
        for root in sorted(roots, key=lambda p: len(p.parts), reverse=True):
            if ".." in path.parts or not path.is_relative_to(root):
                continue
            target = path.relative_to(root).as_posix()
            try:
                workspace_file(
                    {"root": root, "paired": True, "all_tasks": True, "allow": ["*"]}, target
                )
            except (OSError, ValueError):
                break
            if safe(target):
                action["target"] = target
            break
    return action


def _task(data):
    text = data.get("content")
    if not isinstance(text, str):
        return None
    if text.startswith(CONTRACT):
        # A delegate can receive the complete original workspace as an envelope.
        # Only the task itself belongs in this lower-context comparison.
        try:
            unit = json.loads(text[len(CONTRACT) :])
            if isinstance(unit, dict) and unit.get("mode") == "unit":
                return unit.get("task")
        except (ValueError, RecursionError):
            pass
        return None
    return text


def briefs(events, workspace, linked=(), *, require_parent=False, cfg=None):
    """Project only the user's current task and the actor's prior action metadata."""
    roots = (Path(workspace), *linked)
    tasks, steps, pending, seen = {}, {}, {}, set()
    for event in events:
        kind = event.get("type")
        data = event.get("data") or {}
        actor = event.get("agentId") or ""
        if kind == "user.message":
            text = _task(data)
            reason = _reason(text, cfg) if isinstance(text, str) else "missing_task"
            if actor and require_parent and "" not in tasks:
                reason = "missing_parent_task"
            if reason == "eligible" and not safe(text):
                reason = "sensitive"
            if not actor and reason != "eligible":
                # An opt-out also revokes in-flight children. A normal follow-up
                # can arrive while independent earlier tasks are still running.
                tasks.clear()
                pending.clear()
                steps.clear()
            tasks[actor] = (reason, text)
            steps[actor] = []
        elif kind == "tool.execution_complete":
            step = pending.pop((actor, data.get("toolCallId")), None)
            if step is not None and type(data.get("success")) is bool:
                step["tool_completed"] = data["success"]
        elif kind == "assistant.message" and (key := data.get("apiCallId")) and key not in seen:
            seen.add(key)
            reason, task = tasks.get(actor, ("missing_task", None))
            if actor and tasks.get("", ("eligible",))[0] != "eligible":
                reason = "parent_opt_out"
            if reason != "eligible":
                yield key, reason, None, None
                continue
            # Freeze before examining this response. Its actions only affect later decisions.
            history = steps[actor]
            state = json.dumps({"task": task, "steps": history}, ensure_ascii=False)
            brief = {
                "mode": "decision",
                "tools": [],
                "messages": [
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": state},
                ],
            }
            tools = data.get("toolRequests") or []
            actions = [_action(t, roots) for t in tools]
            if not actions:
                if not (data.get("content") or "").strip():
                    yield key, "empty_response", None, None
                    continue
                actions.append({"kind": "answer"})
            yield (
                key,
                "ready",
                brief,
                {"first": dict(actions[0]), "previous": history[-1]["kind"] if history else None},
            )
            for tool, action in zip(tools, actions, strict=False):
                if cid := tool.get("toolCallId"):
                    pending[actor, cid] = action
            history.extend(actions)


def compare_action(brief, native, service, ask):
    """Project both sides to the first action class. Agreement is not a quality vote."""
    reply = ask(service, brief)
    row = {
        k: reply[k]
        for k in ("status", "dispatched", "ms", "input", "output", "model", "failure")
        if k in reply
    }
    first = native["first"]
    row["native_kind"] = first["kind"]
    row["state"] = digest(brief["messages"][1]["content"])
    if native["previous"]:
        row["repeat_match"] = native["previous"] == first["kind"]
    if row["status"] != "ok":
        return row
    try:
        text = reply["content"]["content"].strip()
        if text.startswith(("~~~", "```")):
            text = text.split("\n", 1)[-1].removesuffix(text[:3]).strip()
        choice = json.loads(text)
        detail = choice["detail"]
        if (
            choice["next"] not in KINDS
            or not isinstance(detail, str)
            or not detail.strip()
            or not safe(choice)
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return dict(row, status="invalid_proposal")
    row["candidate_kind"] = choice["next"]
    row["kind_match"] = choice["next"] == first["kind"]
    if first.get("target"):
        row["target_match"] = row["kind_match"] and choice.get("target") == first["target"]
    return row
