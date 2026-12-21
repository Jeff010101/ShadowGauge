"""Read a single local CLI parent transcript. Only user text and final text enter Work."""

import os
from pathlib import Path

from .decisions import _lines, _timestamp
from .native_usage import _counts, _local, _model
from .outcomes import Work
from .tool_info import arguments


def transcript(client, session):
    if client == "codex":
        base = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex") / "sessions"
        pattern = f"**/rollout-*-{session}.jsonl"
    else:
        base = Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
        pattern = f"*/{session}.jsonl"
    hits = [p for p in base.glob(pattern) if _local(p, base)]
    if len(hits) != 1:
        raise ValueError("Expected one local parent transcript for this session.")
    return hits[0]


def _tool(work, name, args):
    if name in ("Agent", "Task", "spawn_agent", "multi_agent_v1spawn_agent"):
        work.actor = "mixed"
    if name in ("sg_choose", "mcp__shadowgauge__sg_choose"):
        work.actor = "mixed"
        pair = args.get("pair")
        if isinstance(pair, str):
            work.receipts.add(pair)
        work.adopted = True
    if name in ("Read", "Write", "Edit", "MultiEdit"):
        args = {"path": args.get("file_path")}
    name = {
        "Read": "view",
        "Write": "create",
        "Edit": "edit",
        "MultiEdit": "edit",
        "Grep": "grep",
        "Glob": "glob",
        "Bash": "bash",
        "exec_command": "bash",
        "PowerShell": "powershell",
    }.get(name, name)
    work.observe({"toolName": name, "arguments": args})


def _new(key, text, row, since):
    if not key or not isinstance(key, str):
        raise ValueError("Missing CLI request identity.")
    stamp = _timestamp(row)
    if since is not None and stamp < since:
        return None
    if isinstance(text, str):
        return Work(key, text, stamp)
    blocks = text if isinstance(text, list) else []
    parts = [
        b["text"] for b in blocks if b.get("type") == "text" and isinstance(b.get("text"), str)
    ]
    work = Work(key, "\n".join(parts), stamp)
    if not parts or len(parts) != len(blocks):
        work.gap = "attachment"
    return work


def _usage(work, key, model, usage, *, claude=False):
    if not isinstance(key, str) or not key:
        work.counters_incomplete = True
        return
    work.calls.add(key)
    work.model = _model(model) or ""
    fields = ["input_tokens", "output_tokens"]
    if claude:
        fields += ["cache_read_input_tokens", "cache_creation_input_tokens"]
    if not _counts(usage, *fields):
        work.counters_incomplete = True
        return
    inputs, outputs = (usage[k] for k in fields[:2])
    if claude:
        inputs += sum(usage[k] for k in fields[2:])
    previous = work.counters.get(key)
    if previous and (previous[0] != inputs or previous[1] > outputs):
        work.counters_incomplete = True
    work.counters[key] = (inputs, outputs)


def _root(cwd, workspace):
    if not cwd or not Path(cwd).is_absolute() or Path(cwd).resolve() != workspace.resolve():
        raise ValueError("CLI session does not match this workspace.")


def _codex(rows, session, workspace, since):
    first = next(rows, {})
    meta = first.get("payload") or {}
    source = meta.get("source")
    if (
        first.get("type") != "session_meta"
        or meta.get("id") != session
        or meta.get("parent_thread_id")
        or (isinstance(source, dict) and ("subagent" in source or "subAgent" in source))
    ):
        raise ValueError("Expected a Codex parent session.")
    _root(meta.get("cwd"), workspace)
    work = turn = None
    attempts = {}
    for row in rows:
        kind = row.get("type")
        data = row.get("payload") or {}
        event = data.get("type")
        if kind == "session_meta" or data.get("thread_id", session) != session:
            raise ValueError("Codex session changed identity.")
        if kind == "turn_context":
            _root(data.get("cwd"), workspace)
        if kind == "event_msg" and event == "task_started":
            attempts.clear()
            turn, work = data.get("turn_id"), None
        if not turn or data.get("turn_id", turn) != turn:
            continue
        if kind == "event_msg":
            item = data.get("item") or {}
            if event == "item_completed" and item.get("type") == "UserMessage":
                # Response items with role=user also contain host-injected context.
                new = _new(turn, item.get("content"), row, since)
                if not work:
                    if not new:
                        # Do not pair later steering without the initial request.
                        turn = None
                        continue
                    work = new
                    yield work
                elif new:
                    work.task += "\n" + new.task
                    work.revisions += 1
                    work.gap = work.gap or new.gap
            elif event in ("turn_aborted", "task_complete"):
                if work:
                    work.ended = _timestamp(row)
                    if event == "turn_aborted":
                        work.gap = "interrupted"
                    else:
                        work.answer = data.get("last_agent_message") or ""
                turn = work = None
        elif work and kind == "token_usage_record":
            _usage(work, data.get("response_id"), data.get("model"), data.get("usage"))
        elif work and kind == "response_item" and event in ("function_call", "custom_tool_call"):
            args = data.get("arguments", data.get("input"))
            if (
                data.get("name") == "apply_patch"
                and isinstance(args, str)
                and args.startswith("***")
            ):
                args = {"input": args}
            name = data.get("name")
            if name in ("sg_prepare", "mcp__shadowgauge__sg_prepare"):
                attempts[data.get("call_id") or object()] = name
            _tool(work, name, arguments(args))
        elif work and kind == "response_item" and event == "function_call_output":
            # No dispatch occurred when exec could not display the approval dialog.
            call = data.get("call_id")
            output = data.get("output")
            if isinstance(output, list) and output and isinstance(output[-1], dict):
                output = output[-1].get("text")
            if call in attempts and output == (
                "MCP tool call cancelled: interactive approval is unavailable in exec mode"
            ):
                name = attempts.pop(call)
                if name not in attempts.values():
                    work.tools.discard(name)


def _claude(rows, session, workspace, since):
    work = final_id = None
    prepare = "mcp__shadowgauge__sg_prepare"
    attempts = set()
    for row in rows:
        kind = row.get("type")
        # Automatic context compaction also writes a user-shaped summary.
        if kind not in ("user", "assistant") or row.get("isMeta") or row.get("isCompactSummary"):
            continue
        if row.get("sessionId") != session or row.get("agentId") or row.get("isSidechain"):
            raise ValueError("Expected a Claude Code parent session.")
        _root(row.get("cwd"), workspace)
        message = row.get("message") or {}
        blocks = message.get("content", [])
        if kind == "user":
            if isinstance(blocks, list) and any(b.get("type") == "tool_result" for b in blocks):
                # A permission refusal before dispatch supplies no evidence or proposal.
                for b in blocks:
                    if (
                        work
                        and b.get("type") == "tool_result"
                        and b.get("is_error")
                        and b.get("tool_use_id") in attempts
                        and str(b.get("content")).startswith(
                            f"Claude requested permissions to use {prepare},"
                        )
                    ):
                        attempts.remove(b["tool_use_id"])
                        if not attempts:
                            work.tools.discard(prepare)
                continue
            attempts.clear()
            final_id = None
            work = _new(row.get("uuid"), blocks, row, since)
            if work:
                yield work
        elif work:
            if row.get("isApiErrorMessage") or row.get("error"):
                work.gap = "service_error"
                work.ended = _timestamp(row)
                continue
            key = message.get("id")
            if work.ended and key != final_id:
                work.answer, work.ended = "", 0
            _usage(work, key, message.get("model"), message.get("usage"), claude=True)
            for block in blocks:
                if block.get("type") == "tool_use":
                    name = block.get("name")
                    if name == "ToolSearch":
                        continue  # Tool metadata only.
                    if name == prepare:
                        attempts.add(block.get("id") or object())
                    _tool(work, name, block.get("input") or {})
                if block.get("type") == "text" and message.get("stop_reason") in (
                    "end_turn",
                    "stop_sequence",
                ):
                    final_id = key
                    work.answer += block.get("text") or ""
                    work.ended = _timestamp(row)


def census(client, path, session, workspace, since):
    read = _codex if client == "codex" else _claude
    units = list(read(_lines(path), session, workspace, since))
    if len({w.key for w in units}) != len(units):
        raise ValueError("Repeated CLI request identity.")
    return units
