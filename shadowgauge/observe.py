"""Stream privacy-safe per-session summaries from local Copilot event logs."""

import datetime as dt
import json
import re
from collections import Counter
from pathlib import Path

from .context_report import READS, WRITES
from .core import digest

PILOT = "ShadowGauge Pilot"
_SAFE = re.compile(r"[^A-Za-z0-9._:/+@ -]")


def _label(value):
    return _SAFE.sub("", value)[:100] or None if isinstance(value, str) else None


def _events(path):
    seen = set()
    with path.open(encoding="utf-8-sig", errors="replace") as stream:
        for line in stream:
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
            yield typ, ts, data


def _first(path):
    try:
        with path.open(encoding="utf-8-sig") as stream:
            event = json.loads(stream.readline())
        return event["data"] if event.get("type") == "session.start" else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _summary(path, written=None):
    pending_paths, changed = {}, set()
    start, calls, counts, known = {}, {}, Counter(), []
    models, end, checkpoint = set(), {}, {}
    checks, commands = [], set()
    first = last = first_edit = None
    messages = turns = completed = errors = 0
    packet = interrupted = pending = False
    for typ, ts, data in _events(path):
        if typ == "session.start":
            start = start or data
        elif typ == "user.message":
            messages += 1
            interrupted = False
            end, checkpoint = {}, {}
            first = first or ts
            pending = True
        elif typ == "assistant.turn_start":
            turns += 1
            end, checkpoint = {}, {}
            interrupted = False
            pending = False
        elif typ == "assistant.turn_end":
            completed += 1
            last = ts
        elif typ == "assistant.message" and data.get("model"):
            models.add(data["model"])
        elif typ == "session.error":
            errors += 1
        elif typ == "abort" or "interrupt" in typ:
            interrupted = True
            completed = turns
        elif typ == "hook.end":
            extra = (data.get("output") or {}).get("additionalContext")
            packet = packet or (
                data.get("success") is True and isinstance(extra, str) and extra.startswith(PILOT)
            )
        elif typ == "tool.execution_start" and data.get("toolCallId"):
            name = data.get("toolName")
            calls[data["toolCallId"]] = name
            counts[name] += 1
            if name in {"powershell", "bash"}:
                cmd = (data.get("arguments") or {}).get("command")
                # Only simple, unchained test/lint commands with a measured exit code.
                if (
                    isinstance(cmd, str)
                    and not re.search(r"[\r\n;&|><\x60$]", cmd)
                    and re.match(
                        r"(?i)^\s*(?:(?:python3?|py)\s+-m\s+)?(?:pytest|unittest|ruff\s+check|cargo\s+test|go\s+test|npm\s+test)\b",
                        cmd,
                    )
                ):
                    commands.add(data["toolCallId"])
            if name in WRITES:
                first_edit = first_edit or ts
                name_arg = (data.get("arguments") or {}).get("path")
                if isinstance(name_arg, str):
                    pending_paths[data["toolCallId"]] = name_arg
        elif typ == "tool.execution_complete" and data.get("toolCallId") in pending_paths:
            if data.get("success") is True:
                changed.add(pending_paths[data["toolCallId"]])
        elif typ == "tool.execution_complete" and calls.get(data.get("toolCallId")) in READS:
            n = ((data.get("toolTelemetry") or {}).get("metrics") or {}).get("result_token_count")
            if type(n) is int and n >= 0:
                known.append(n)
        elif typ == "tool.execution_complete" and data.get("toolCallId") in commands:
            code = ((data.get("toolTelemetry") or {}).get("metrics") or {}).get("exit_code")
            if type(code) is int:
                checks.append("pass" if code == 0 else "fail")
        elif typ == "session.usage_checkpoint":
            checkpoint = data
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
        and (end or checkpoint)
    )

    def gap(when):
        return round((when - first).total_seconds(), 3) if when else None

    reads = sum(counts[t] for t in READS)
    usage = ((end.get("modelMetrics") or {}).get(model) or {}).get("usage") or {}
    keys = (
        "inputTokens",
        "outputTokens",
        "cacheReadTokens",
        "cacheWriteTokens",
        "reasoningTokens",
    )
    usage = {k: usage[k] for k in keys if type(usage.get(k)) is int and usage[k] >= 0} or None
    nano = (end or checkpoint).get("totalNanoAiu")
    if written is not None and changed and packet:
        written[digest(sid)] = changed
    return sid, {
        "session": digest(sid),
        "started": first.timestamp(),
        "model": _label(model),
        "effort": _label(start.get("reasoningEffort")),
        "messages": messages,
        "checks": checks,
        "turns": turns,
        "reads": reads,
        "read_tokens": sum(known) if len(known) == reads else None,
        "writes": sum(counts[t] for t in WRITES),
        "questions": counts["ask_user"],
        "errors": errors,
        "complete": done,
        "wall_s": gap(last) if done else None,
        "first_edit_s": gap(first_edit),
        "copilot_nano_aiu": nano if isinstance(nano, (int, float)) else None,
        "copilot_usage": usage,
        "usage_source": "shutdown" if end else "checkpoint" if checkpoint else "none",
        "state": "complete" if done else "interrupted" if (interrupted or end) else "open",
        "packet": bool(packet),
        "interrupted": interrupted or (not done and bool(end)),
        "model_changed": bool(models - {model}),
    }


def summaries(root, since, state_dir=None, written=None):
    base = Path(state_dir) if state_dir else Path.home() / ".copilot" / "session-state"
    target, seen = Path(root).resolve(), set()
    for path in sorted(base.glob("*/events.jsonl")):
        start = _first(path)
        ctx = start.get("context") if isinstance(start, dict) else None
        cwd = ctx.get("cwd") if isinstance(ctx, dict) else None
        if not isinstance(cwd, str) or start.get("parentSessionId") or start.get("isSubagent"):
            continue
        try:
            if not Path(cwd).is_absolute() or Path(cwd).resolve() != target:
                continue
            found = _summary(path, written)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        if found and found[0] not in seen and found[1]["started"] >= since:
            seen.add(found[0])
            yield found[1]
