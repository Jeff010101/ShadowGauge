"""Summarize existing local Copilot traces without exporting prompts, paths or tool text."""

import contextlib
import datetime as dt
import json
import sqlite3
from collections import Counter
from pathlib import Path

from .context import MARKER
from .core import digest
from .integrations import profile

READS = {"view", "grep", "glob"}
WRITES = {"edit", "create", "apply_patch", "str_replace_editor"}


def agent_scope(event):
    """An embedded Copilot subagent shares the parent's file, including user.message."""
    data = event.get("data") or {}
    value = event.get("agentId") or data.get("parentToolCallId")
    return value if isinstance(value, str) and value else None


def track_subagent(active, typ, agent, data):
    # An asynchronous task tool can return before its agent has finished.
    key = agent or data.get("toolCallId")
    if not isinstance(key, str) or not key:
        return
    if typ == "subagent.started":
        active.add(key)
    elif typ in {"subagent.completed", "subagent.failed", "subagent.cancelled", "subagent.aborted"}:
        active.discard(key)


def _usage(end, model):
    raw = end.get("modelMetrics", {}).get(model, {}).get("usage", {})
    return {
        k: raw[k]
        for k in (
            "inputTokens",
            "outputTokens",
            "cacheReadTokens",
            "cacheWriteTokens",
            "reasoningTokens",
        )
        if type(raw.get(k)) is int and raw[k] >= 0
    } or None


def _attempt(base, start):
    root = start.get("context", {}).get("cwd")
    sid = start.get("sessionId")
    if not root or not sid:
        return None
    path = profile(base, root, "vscode") / "context.sqlite"
    if not path.is_file():
        return None
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT data FROM attempts WHERE session=?", (digest(sid),)).fetchone()
    return json.loads(row[0]) if row else None


def summarize(path, base):
    start = {}
    calls = {}
    counts = Counter()
    prompts = []
    known = []
    before_edit = []
    pre_edit_ids = set()
    end = {}
    checkpoint = {}
    first = last = first_edit = None
    turns = completed = errors = 0
    packet = 0
    active_models = set()
    active_agents = set()
    with Path(path).open(encoding="utf-8-sig") as stream:
        for line in stream:
            if not line.strip():
                continue
            event = json.loads(line)
            typ = event["type"]
            data = event.get("data") or {}
            ts = dt.datetime.fromisoformat(event["timestamp"])
            agent = agent_scope(event)
            track_subagent(active_agents, typ, agent, data)
            if agent and typ not in {"tool.execution_start", "tool.execution_complete"}:
                continue
            call_id = (agent, data.get("toolCallId"))
            if typ == "session.start":
                start = data
            elif typ == "user.message":
                first = first or ts
                prompts.append(digest(data["content"]))
            elif typ == "assistant.turn_start":
                turns += 1
                checkpoint = {}
            elif typ == "assistant.turn_end":
                completed += 1
                last = ts
            elif typ == "assistant.message" and data.get("model"):
                active_models.add(data["model"])
            elif typ == "session.error":
                errors += 1
            elif (
                typ == "hook.end" and data.get("hookType") == "sessionStart" and data.get("success")
            ):
                extra = (data.get("output") or {}).get("additionalContext") or ""
                if extra.startswith(MARKER):
                    packet = len(extra.encode())
            elif typ == "tool.execution_start":
                name = data["toolName"]
                calls[call_id] = name
                counts[name] += 1
                if name in READS and not first_edit:
                    pre_edit_ids.add(call_id)
                if name in WRITES and not first_edit:
                    first_edit = ts
            elif typ == "tool.execution_complete" and calls.get(call_id) in READS:
                n = (data.get("toolTelemetry") or {}).get("metrics", {}).get("result_token_count")
                if type(n) is int and n >= 0:
                    known.append(n)
                    if call_id in pre_edit_ids:
                        before_edit.append(n)
            elif typ == "session.usage_checkpoint":
                checkpoint = {} if active_agents else data
            elif typ == "session.shutdown":
                end = data
    if not start or not first or not start.get("selectedModel"):
        raise ValueError("Expected a local Copilot session with a model and user prompt.")

    def elapsed(when):
        return round((when - first).total_seconds(), 3) if when else None

    done = bool(not active_agents and last and completed == turns and (checkpoint or end))
    model = start["selectedModel"]
    return {
        "model": model,
        "effort": start.get("reasoningEffort"),
        "model_changed": bool(active_models - {model}),
        "complete": done,
        "session_errors": errors,
        "turns": turns,
        "wall_s": elapsed(last) if done else None,
        "first_edit_s": elapsed(first_edit),
        "reads_before_edit": len(pre_edit_ids),
        "read_tokens_before_edit": sum(before_edit)
        if len(pre_edit_ids) == len(before_edit)
        else None,
        "reads": sum(counts[t] for t in READS),
        "reads_with_usage": len(known),
        "read_result_tokens": sum(known) if known else None,
        "writes": sum(counts[t] for t in WRITES),
        "questions": counts["ask_user"],
        "hook_packet_bytes": packet,
        "provider": _attempt(base, start),
        "copilot_usage": _usage(end, model),
        "copilot_nano_aiu": (end or checkpoint).get("totalNanoAiu"),
    }, prompts


def compare(native, hybrid, base):
    left, a = summarize(native, base)
    right, b = summarize(hybrid, base)
    if (
        len(a) != 1
        or a != b
        or left["model"] != right["model"]
        or left["effort"] != right["effort"]
    ):
        raise ValueError("Use one identical prompt and the same model and effort per session.")
    provider = right["provider"] or {}
    observed = bool(
        right["hook_packet_bytes"]
        and provider.get("status") == "delivered"
        and provider.get("packet_bytes") == right["hook_packet_bytes"]
    )
    clean = all(
        r["complete"] and not (r["session_errors"] or r["questions"] or r["model_changed"])
        for r in (left, right)
    )
    same_coverage = all(r["reads"] == r["reads_with_usage"] for r in (left, right))
    return {
        "matched_prompt_model": True,
        "hybrid_delivery_verified": observed,
        "read_telemetry_complete": same_coverage,
        "clean_pair": clean and observed and not left["hook_packet_bytes"] and not left["provider"],
        "native": left,
        "hybrid": right,
    }
