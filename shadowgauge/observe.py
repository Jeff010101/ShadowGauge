"""Stream privacy-safe per-session summaries from local Copilot event logs."""

import datetime as dt
import json
import os
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path

from .context_report import READS, WRITES, agent_scope, track_subagent
from .core import digest
from .metrics import judge_match
from .offload import Evidence
from .tool_info import arguments, exit_code, validation

PILOT = "ShadowGauge Pilot"
SHELL = {
    "powershell",
    "bash",
    "read_powershell",
    "read_bash",
    "write_powershell",
    "write_bash",
}
HISTORY = {"session_store_sql"}
_SAFE = re.compile(r"[^A-Za-z0-9._:/+@ -]")


def _label(value):
    return _SAFE.sub("", value)[:100] or None if isinstance(value, str) else None


def _seek_recent(stream, since):
    """Start at a whole record before the time window in a chronological Copilot log."""
    end = stream.seek(0, 2)
    window = 131072
    while end:
        offset = max(0, end - window)
        window *= 2
        stream.seek(offset)
        if not offset:
            return
        stream.readline()  # possibly partial line
        pos = stream.tell()
        try:
            stamp = dt.datetime.fromisoformat(json.loads(stream.readline())["timestamp"])
        except (ValueError, KeyError, TypeError):
            continue
        if stamp.timestamp() < since:
            stream.seek(pos)
            return


def _events(path, *, lifecycle_only=False, contains=(), since=None):
    seen = set()
    with path.open("rb") as stream:
        if since is not None:
            _seek_recent(stream, since)
        for raw in stream:
            line = raw.decode("utf-8-sig", errors="replace")
            if contains and not any(token in line for token in contains):
                continue
            if lifecycle_only and not any(
                token in line for token in ('"subagent.', '"abort"', '"session.shutdown"')
            ):
                continue
            try:
                event = json.loads(line)
                typ, ts = event["type"], dt.datetime.fromisoformat(event["timestamp"])
                data = event.get("data") or {}
            except (ValueError, KeyError, TypeError, AttributeError):
                continue  # blank, broken or truncated final record
            if not isinstance(data, dict) or not isinstance(typ, str):
                continue
            eid = event.get("id")
            if isinstance(eid, str):
                if eid in seen:
                    continue
                seen.add(eid)
            yield typ, ts, data, agent_scope(event)


def _first(path):
    try:
        with path.open(encoding="utf-8-sig") as stream:
            event = json.loads(stream.readline())
        return event["data"] if event.get("type") == "session.start" else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _linked_worktrees(root):
    """Read only Git's worktree registry for the configured root, never a path from an event."""
    git = shutil.which("git")
    if not git or not (root / ".git").exists() or Path(git).resolve().is_relative_to(root):
        return ()
    try:
        raw = subprocess.check_output(
            [git, "worktree", "list", "--porcelain", "-z"],
            cwd=root,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            timeout=2,
            stderr=subprocess.DEVNULL,
        )
        paths = [
            Path(field.removeprefix("worktree "))
            for field in raw.decode("utf-8").split("\0")
            if field.startswith("worktree ")
        ]
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ()
    if root not in paths:
        return ()
    return tuple(p for p in paths if p != root and p.is_absolute())


def _write_scope(raw, start, linked):
    # Lexical only. Never follow log-supplied paths or open an external file.
    cwd = (start.get("context") or {}).get("cwd")
    if not isinstance(cwd, str) or not cwd or not raw:
        return None
    root, path = Path(cwd), Path(raw)
    if not root.is_absolute() or ".." in path.parts:
        return None
    full = root / path
    # A separate worktree can be nested under the session's root, or vice versa.
    match = max(
        (p for p in (root, *linked) if full.is_relative_to(p)),
        key=lambda p: len(p.parts),
        default=None,
    )
    if not match or match == full:
        return None
    return "workspace" if match == root else "linked"


def _usage(metrics):
    """Sum each counter only when every model in this scope reports it."""
    models = metrics.get("modelMetrics") if isinstance(metrics, dict) else None
    if not isinstance(models, dict) or not models:
        return None
    usage = [m.get("usage") if isinstance(m, dict) else None for m in models.values()]
    totals = {}
    for field in (
        "inputTokens",
        "outputTokens",
        "cacheReadTokens",
        "cacheWriteTokens",
        "reasoningTokens",
    ):
        values = [u.get(field) if isinstance(u, dict) else None for u in usage]
        if all(type(v) is int and v >= 0 for v in values):
            totals[field] = sum(values)
    return totals or None


def _summary(path, written=None, linked=()):
    pending_paths, changed = {}, set()
    start, calls, counts, known = {}, {}, Counter(), {}
    models, end, checkpoint = set(), {}, {}
    checks, commands = [], set()
    first = last = first_edit = first_turn = submitted = None
    messages = turns = completed = errors = 0
    turn_start = None
    active_seconds = 0.0
    packet = interrupted = pending = False
    subevents, submodels = Counter(), set()
    active_agents = set()
    subagent_usage = []
    evidence = Evidence()
    checkpoint_pending = False
    workspace_writes, linked_writes, first_workspace_edit = 0, 0, None
    parent_failed_checks = parent_repairs = 0
    after_failure = False
    for typ, ts, data, agent in _events(path):
        if agent or typ.startswith("subagent."):
            subevents[typ] += 1
            track_subagent(active_agents, typ, agent, data)
            if typ == "subagent.completed":
                # Host-reported figures can include cached context. Do not sum
                # them with parent usage or add parallel times to wall time.
                usage = {"model": _label(data.get("model"))}
                for field in ("totalTokens", "durationMs", "totalToolCalls"):
                    value = data.get(field)
                    if type(value) is int and value >= 0:
                        usage[field] = value
                subagent_usage.append(usage)
            if typ in (
                "assistant.message",
                "subagent.started",
                "subagent.configured",
                "subagent.completed",
            ):
                label = _label(data.get("model"))
                if label:
                    submodels.add(label)
            # Keep actual tool work, but never let a child prompt, model change,
            # checkpoint, shutdown or abort change the parent conversation state.
            if typ not in {"tool.execution_start", "tool.execution_complete"}:
                continue
        call_id = (agent, data.get("toolCallId"))

        if typ == "session.start":
            start = start or data
        elif typ == "hook.start" and not first and data.get("hookType") == "userPromptSubmitted":
            # A host may run hooks before recording the first user message.
            # Ignore nested, unrelated or synthetic notification submissions.
            info = data.get("input")
            if (
                isinstance(info, dict)
                and info.get("sessionId") == start.get("sessionId")
                and isinstance(info.get("prompt"), str)
                and not info["prompt"].lstrip().startswith("<system_notification>")
            ):
                submitted = ts, digest(info["prompt"])
        elif typ == "user.message":
            if not first and submitted:
                when, fingerprint = submitted
                submitted = (
                    when
                    if when <= ts
                    and isinstance(data.get("content"), str)
                    and fingerprint == digest(data["content"])
                    else None
                )
            messages += 1
            interrupted = False
            end, checkpoint = {}, {}
            first = first or ts
            pending = True
        elif typ == "assistant.turn_start":
            if first and ts >= first:
                first_turn = first_turn or ts
            if turn_start:
                active_seconds = None
            turn_start = ts
            turns += 1
            end, checkpoint = {}, {}
            interrupted = False
            pending = False
        elif typ == "assistant.turn_end":
            if active_seconds is not None and turn_start and turn_start <= ts:
                active_seconds += (ts - turn_start).total_seconds()
            else:
                active_seconds = None
            turn_start = None
            completed += 1
            last = ts
        elif typ == "assistant.message" and isinstance(data.get("model"), str) and data["model"]:
            models.add(data["model"])
        elif typ == "session.error":
            errors += 1
        elif typ == "abort" or "interrupt" in typ:
            interrupted = True
            active_seconds = None
            completed = turns
        elif typ == "hook.end":
            extra = (data.get("output") or {}).get("additionalContext")
            if data.get("success") is True and isinstance(extra, str) and extra.startswith(PILOT):
                packet = True
                evidence.receive(extra)
        elif typ == "tool.execution_start" and data.get("toolCallId"):
            name = data.get("toolName")
            calls[call_id] = name
            counts[name] += 1
            if name in SHELL:
                cmd = arguments(data.get("arguments")).get("command")
                if validation(cmd):
                    commands.add(call_id)
            if name in WRITES:
                first_edit = first_edit or ts
                name_arg = arguments(data.get("arguments")).get("path")
                if isinstance(name_arg, str):
                    pending_paths[call_id] = name_arg
                    evidence.begin(
                        call_id,
                        name,
                        arguments(data.get("arguments")),
                        (start.get("context") or {}).get("cwd"),
                    )
        elif typ == "tool.execution_complete" and call_id in calls:
            raw = pending_paths.pop(call_id, None)
            scope = (
                _write_scope(raw, start, linked) if raw and data.get("success") is True else None
            )
            evidence.complete(call_id, scope == "workspace")
            if scope:
                if not agent and after_failure:
                    parent_repairs += 1
                if scope == "workspace":
                    workspace_writes += 1
                    first_workspace_edit = first_workspace_edit or ts
                    changed.add(raw)
                elif scope == "linked":
                    linked_writes += 1
            metrics = (data.get("toolTelemetry") or {}).get("metrics") or {}
            n = metrics.get("result_token_count")
            if type(n) is int and n >= 0:
                known[call_id] = n
            code = exit_code(metrics.get("exit_code"))
            if call_id in commands and type(code) is int and code not in (126, 127):
                checks.append("pass" if code == 0 else "fail")
                if not agent:
                    after_failure = code != 0
                    parent_failed_checks += int(after_failure)
        elif typ == "session.usage_checkpoint":
            checkpoint = data
            checkpoint_pending = bool(active_agents)
        elif typ == "session.shutdown":
            end = data
    sid, model = start.get("sessionId"), start.get("selectedModel")
    if not isinstance(sid, str) or not first:
        return None
    done = bool(
        last
        and turns
        and completed == turns
        and not pending
        and not interrupted
        and not active_agents
        and (end or (checkpoint and not checkpoint_pending))
    )
    state = "open"
    if done:
        state = "complete"
    elif interrupted or end:
        state = "interrupted"
    elif active_agents:
        state = "background"

    def gap(when):
        return round((when - first).total_seconds(), 3) if when else None

    tool_results = {}

    def tool_totals(group, names):
        count = sum(counts[t] for t in names)
        values = [n for key, n in known.items() if calls[key] in names]
        tool_results[group] = {
            "calls": count,
            "measured": len(values),
            "observed_tokens": sum(values) if values or not count else None,
        }
        return count, sum(values) if len(values) == count else None

    reads, read_tokens = tool_totals("read", READS)
    history, history_tokens = tool_totals("history", HISTORY)
    shells, shell_tokens = tool_totals("shell", SHELL)
    agents = end.get("agentMetrics")
    parent = agents.get("main") if isinstance(agents, dict) else None
    nano = (end or checkpoint).get("totalNanoAiu")
    actual = sorted({_label(m.removeprefix("customendpoint/")) for m in models} - {None})
    selected = _label(str(model).removeprefix("customendpoint/")) if model else None
    if written is not None and changed and packet:
        written[digest(sid)] = changed
    return sid, {
        "session": digest(sid),
        "started": first.timestamp(),
        "model": _label(model),
        "actual_models": actual,
        "effort": _label(start.get("reasoningEffort")),
        "messages": messages,
        "checks": checks,
        "parent_failed_checks": parent_failed_checks,
        "parent_repairs": parent_repairs,
        "turns": turns,
        "subagents": subevents["subagent.started"],
        "subagents_pending": len(active_agents),
        "subagent_completions": subevents["subagent.completed"],
        "subagent_failures": subevents["subagent.failed"],
        "subagent_turns": subevents["assistant.turn_start"],
        "subagent_models": sorted(submodels),
        "subagent_usage": subagent_usage,
        "tool_results": tool_results,
        "subagent_tool_calls": subevents["tool.execution_start"],
        "reads": reads,
        "read_tokens": read_tokens,
        "history_queries": history,
        "history_result_tokens": history_tokens,
        "shell_calls": shells,
        "shell_result_tokens": shell_tokens,
        "writes": sum(counts[t] for t in WRITES),
        "workspace_writes": workspace_writes,
        "linked_worktree_writes": linked_writes,
        "first_workspace_edit_s": gap(first_workspace_edit),
        "questions": counts["ask_user"],
        "errors": errors,
        "complete": done,
        "wall_s": gap(last) if done else None,
        "parent_turn_s": round(active_seconds, 3) if done and active_seconds is not None else None,
        "submit_to_done_s": round((last - submitted).total_seconds(), 3)
        if done and submitted
        else None,
        "submit_to_first_turn_ms": round((first_turn - submitted).total_seconds() * 1000)
        if submitted and first_turn
        else None,
        "first_turn_wait_ms": round((first_turn - first).total_seconds() * 1000)
        if first_turn
        else None,
        "first_edit_s": gap(first_edit),
        "copilot_nano_aiu": nano if type(nano) in (int, float) and nano >= 0 else None,
        # The session meter already includes subagents. Main is a subset, never an addend.
        "copilot_usage": _usage(end),
        "parent_usage": _usage(parent),
        "usage_source": "shutdown" if end else "checkpoint" if checkpoint else "none",
        "state": state,
        "packet": bool(packet),
        **evidence.summary(),
        "interrupted": interrupted or (not done and bool(end)),
        "model_changed": len(actual) > 1
        or bool(actual and selected not in (None, "auto", actual[0])),
    }


def _same_project(cwd, target):
    """Match a logged working directory to the resolved workspace, never a subtree."""
    if not isinstance(cwd, str):
        return False
    path = Path(cwd)
    return path.is_absolute() and (path == target or path.resolve() == target)


def summaries(root, since, state_dir=None, written=None):
    base = Path(state_dir) if state_dir else Path.home() / ".copilot" / "session-state"
    target, seen = Path(root).resolve(), set()
    linked = _linked_worktrees(target)
    for path in sorted(base.glob("*/events.jsonl")):
        start = _first(path)
        ctx = start.get("context") if isinstance(start, dict) else None
        cwd = ctx.get("cwd") if isinstance(ctx, dict) else None
        if not isinstance(cwd, str) or start.get("parentSessionId") or start.get("isSubagent"):
            continue
        try:
            if not _same_project(cwd, target):
                continue
            found = _summary(path, written, linked)
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError):
            continue
        if found and found[0] not in seen and found[1]["started"] >= since:
            seen.add(found[0])
            yield found[1]


def paired_models(events):
    """Join actual MCP calls by pair and worker ID, even when subagents overlap."""
    workers, judges, agents, dispatches = {}, {}, {}, {}
    for typ, _, data, agent in events:
        # Bind the parent's task call to its child. Never infer intent from the
        # eventual model: an explicit request can be ignored or fall back.
        if typ == "tool.execution_start" and not agent and data.get("toolName") == "task":
            call_id = data.get("toolCallId")
            raw = data.get("arguments")
            if isinstance(call_id, str) and isinstance(raw, (dict, str)):
                args = arguments(raw)
                if args:
                    dispatches[call_id] = {
                        "dispatch_model": _label(data.get("model")),
                        "task_model": _label(args.get("model")),
                        "task_agent": _label(args.get("agent_type")),
                    }
            continue
        if typ in ("subagent.started", "subagent.completed") and agent:
            meta = agents.setdefault(agent, {})
            call_id = data.get("toolCallId")
            if typ == "subagent.started" and isinstance(call_id, str):
                meta.update(dispatches.get(call_id, {}))
            source = _label(data.get("modelSelectionSource"))
            if source:
                meta["selection_source"] = source
            total = data.get("totalTokens")
            if typ == "subagent.completed" and type(total) is int and total >= 0:
                meta["host_total_tokens"] = total
            continue
        if typ != "tool.execution_start" or data.get("mcpServerName") != "shadowgauge":
            continue
        name = data.get("mcpToolName")
        if name not in ("sg_worker", "sg_submit", "sg_choose"):
            continue
        args = arguments(data.get("arguments"))
        pair = args.get("ref" if name == "sg_worker" else "pair")
        if not isinstance(pair, str) or not re.fullmatch("[a-f0-9]{24}", pair):
            continue
        model = _label(data.get("model"))
        if name == "sg_choose" and not agent:
            judges.setdefault(pair, set()).add(model)
        elif name != "sg_choose" and agent:
            workers.setdefault(pair, set()).add((agent, model))
    for pair in workers.keys() | judges.keys():
        votes = judges.get(pair, ())
        calls = workers.get(pair, ())
        judge = next(iter(votes)) if len(votes) == 1 else None
        worker, model = next(iter(calls)) if len(calls) == 1 else (None, None)
        yield pair, judge, {"model": model, **agents.get(worker, {})}


def enrich_pairs(root, runs, state_dir=None):
    """Add model evidence to the current report only. Missing or ambiguous stays unknown."""
    by_id = {
        r["id"]: r
        for r in runs
        if r["mode"] == "native" and r.get("client") == "vscode" and r.get("a")
    }
    if not by_id:
        return
    since = min(r["ts"] for r in by_id.values())
    base = Path(state_dir) if state_dir else Path.home() / ".copilot" / "session-state"
    target = Path(root).resolve()
    found = {}
    for path in base.glob("*/events.jsonl"):
        try:
            if path.resolve() != path or path.stat().st_mtime < since:
                continue
            start = _first(path)
            context = start.get("context") if isinstance(start, dict) else None
            cwd = context.get("cwd") if isinstance(context, dict) else None
            if (
                not _same_project(cwd, target)
                or start.get("parentSessionId")
                or start.get("isSubagent")
            ):
                continue
            for pair, judge, worker in paired_models(_events(path)):
                if pair in by_id:
                    found[pair] = (judge, worker) if pair not in found else None
        except (OSError, ValueError, TypeError, RecursionError, RuntimeError):
            continue
    for pair, evidence in found.items():
        if evidence is None:
            continue
        row = by_id[pair]
        judge, worker = evidence
        row["a"].update(worker)
        row["judge_model"] = judge
        row["same_model"] = judge_match(row, "a")


def ordinary_background_active(root, sid):
    """Only defer a new evaluation on positive evidence from this local session."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", sid):
        return False
    path = Path.home() / ".copilot" / "session-state" / sid / "events.jsonl"
    try:
        if not path.is_file() or path.resolve() != path:
            return False
        start = _first(path)
        if not isinstance(start, dict) or start.get("sessionId") != sid:
            return False
        context = start.get("context")
        if not isinstance(context, dict) or not _same_project(
            context.get("cwd"), Path(root).resolve()
        ):
            return False
        active = set()
        for kind, _, data, agent in _events(path, lifecycle_only=True):
            if kind == "subagent.started" and (
                data.get("executionMode") != "background" or data.get("agentName") == "shadowgauge"
            ):
                continue
            if kind in ("abort", "session.shutdown"):
                if agent:
                    active.discard(agent)
                else:
                    active.clear()
            else:
                track_subagent(active, kind, agent, data)
        return bool(active)
    except (OSError, TypeError, ValueError, RuntimeError):
        return False


def pending_tools(root, session_hash, since, state_dir=None):
    """Report outstanding ShadowGauge prompts. None means no evidence."""
    evidence = session_activity(root, session_hash, since, state_dir)
    return evidence["pending_tools"] if evidence is not None else None


def session_activity(root, session_hash, since, state_dir=None):
    """Read host activity on status requests only. Never log errors, prompts or child IDs."""
    base = Path(state_dir) if state_dir else Path.home() / ".copilot" / "session-state"
    try:
        for path in base.glob("*/events.jsonl"):
            if digest(path.parent.name) != session_hash or path.resolve() != path:
                continue
            start = _first(path)
            if not isinstance(start, dict) or start.get("sessionId") != path.parent.name:
                continue
            context = start.get("context")
            if not isinstance(context, dict) or not _same_project(
                context.get("cwd"), Path(root).resolve()
            ):
                continue
            waiting, other = {}, {}
            active, paired = set(), set()
            lock_errors = nested_tasks = max_permission_ms = 0
            hook_timeouts = Counter()
            last_parent = last_child = None
            for kind, ts, data, agent in _events(path):
                if ts.timestamp() < since:
                    continue
                if kind.startswith("subagent."):
                    key = agent or data.get("toolCallId")
                    track_subagent(active, kind, agent, data)
                    if (
                        kind == "subagent.started"
                        and data.get("agentName") in ("shadowgauge", "sg-developer")
                        and isinstance(key, str)
                    ):
                        paired.add(key)
                    if kind == "subagent.completed":
                        last_child = ts.timestamp()
                elif kind == "hook.end" and data.get("success") is False:
                    error = str(data.get("error") or "").casefold()
                    hook = data.get("hookType")
                    if (
                        hook
                        in (
                            "agentStop",
                            "subagentStop",
                            "preToolUse",
                            "postToolUse",
                            "sessionStart",
                            "userPromptSubmitted",
                        )
                        and "shadowgauge" in error
                        and ("timed out" in error or "timeout" in error)
                    ):
                        hook_timeouts[hook] += 1
                elif kind == "tool.execution_start" and agent and data.get("toolName") == "task":
                    nested_tasks += 1
                elif not agent and kind == "session.error":
                    message = data.get("message")
                    if (
                        isinstance(message, str)
                        and "session lock unavailable" in message
                        and "acquisition timed out" in message
                    ):
                        lock_errors += 1
                elif not agent and kind == "assistant.message":
                    last_parent = ts.timestamp()
                if kind == "permission.requested":
                    request = data.get("permissionRequest")
                    rid = data.get("requestId")
                    if not isinstance(request, dict) or not isinstance(rid, str):
                        continue
                    tool = request.get("toolName")
                    if (
                        request.get("serverName") == "shadowgauge"
                        and isinstance(tool, str)
                        and re.fullmatch("shadowgauge-sg_[a-z]+", tool)
                    ):
                        waiting[rid] = (agent, tool.removeprefix("shadowgauge-"), ts)
                    else:
                        # Never expose command text, resource names or arbitrary tool identifiers.
                        category = request.get("kind")
                        if category not in ("shell", "read", "write", "mcp", "url"):
                            category = "other"
                        other[rid] = (agent, category)
                elif kind == "permission.completed":
                    other.pop(data.get("requestId"), None)
                    pending = waiting.pop(data.get("requestId"), None)
                    if pending:
                        elapsed = (ts - pending[2]).total_seconds()
                        max_permission_ms = max(max_permission_ms, round(1000 * elapsed))
                elif kind in ("session.shutdown", "abort"):
                    waiting = {k: v for k, v in waiting.items() if agent and v[0] != agent}
                    other = {k: v for k, v in other.items() if agent and v[0] != agent}
                    if agent:
                        active.discard(agent)
                    else:
                        active.clear()
            return {
                "pending_tools": sorted({tool for _, tool, _ in waiting.values()}),
                "pending_other_permissions": sorted({category for _, category in other.values()}),
                "pending_tool_since_ts": min(
                    (v[2].timestamp() for v in waiting.values()), default=None
                ),
                "max_sg_permission_wait_ms": max_permission_ms,
                "active_subagents": len(active),
                "active_named_sg_workers": len(active & paired),
                "nested_task_calls": nested_tasks,
                "session_lock_timeouts": lock_errors,
                "sg_hook_timeouts": dict(hook_timeouts),
                "last_parent_message_ts": last_parent,
                "last_subagent_completed_ts": last_child,
            }
    except (OSError, TypeError, ValueError, KeyError, RecursionError, RuntimeError):
        return None
