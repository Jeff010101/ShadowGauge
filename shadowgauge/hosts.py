"""M1 adapters. Host hooks contribute local context only, never permissions."""

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

from .integrations import dump

TOOLS = {
    "Read": "read_file",
    "Grep": "grep",
    "Glob": "glob",
    "LS": "list_dir",
    "Edit": "edit",
    "MultiEdit": "edit",
    "Write": "create",
    "NotebookEdit": "edit",
    "StrReplace": "edit",
    "ReadFile": "read_file",
    "Bash": "view",
    "PowerShell": "view",
    "Shell": "view",
    "Search": "search_text",
    "exec_command": "view",
}
DELEGATE = {"codex": "spawn_agent", "cursor": "Task", "claude": "Agent", "vscode": "task"}


def command(base, folder, action, client):
    args = [*base, action, str(folder)]
    if os.name != "nt":
        return shlex.join(args)
    if client == "claude":
        # Claude command hooks run under bash, including Git Bash on Windows.
        return shlex.join([a.replace("\\", "/") for a in args])
    if client == "cursor":
        # Executable paths without shell metacharacters work in both CLI and desktop.
        return "& " + " ".join("'" + a.replace("'", "''") + "'" for a in args)
    cmd = subprocess.list2cmdline(args)
    if any(c in cmd for c in "&%|<>^!$" + chr(96) + "\r\n"):
        raise ValueError("Unsafe character in hook command path.")
    return cmd


def install_hooks(files, old, client, base, folder, *, unified=False):
    cursor = client == "cursor"
    path = {
        "codex": ".codex/hooks.json",
        "claude": ".claude/settings.json",
        "cursor": ".cursor/hooks.json",
    }[client]
    config = json.loads(old(path) or "{}")
    if type(config) is not dict or type(config.setdefault("hooks", {})) is not dict:
        raise ValueError(f"Expected JSON object with hooks in {path}.")
    if cursor:
        config.setdefault("version", 1)
    hooks = config["hooks"]

    def append(name, action):
        entry = {"command": command(base, folder, action, client), "timeout": 5}
        if not cursor:
            entry = {"hooks": [{"type": "command", **entry}]}
            if name == "PreToolUse":
                entry["matcher"] = "^(Write|Edit|MultiEdit|apply_patch|Bash)$"
            elif name == "PostToolUseFailure":
                entry["matcher"] = "^(Agent|Bash)$"
            elif name == "PostToolUse":
                tools = "Read|Grep|Glob|LS|Write|Edit|MultiEdit|NotebookEdit|Bash|PowerShell|exec_command|apply_patch|mcp__shadowgauge__sg_(submit|worker|choose)"
                if unified:
                    tools += "|Agent|spawn_agent|multi_agent_v1spawn_agent|wait_agent|multi_agent_v1wait_agent"
                entry["matcher"] = "^(" + tools + ")$"
        if type(hooks.setdefault(name, [])) is not list:
            raise ValueError(f"Expected a list for {name} in {path}.")
        hooks[name].append(entry)

    if cursor:
        append("sessionStart", "session-start")
    append("beforeSubmitPrompt" if cursor else "UserPromptSubmit", "pair-prompt")
    append("postToolUse" if cursor else "PostToolUse", "pair-tool")
    if unified:
        append("PreToolUse", "pair-tool")
        append("Stop", "pair-tool")
        if client == "claude":
            append("PostToolUseFailure", "pair-tool")
            append("SubagentStop", "pair-tool")
    files[path] = dump(config)


def _evidence(folder, cfg, event, sid, nested):
    """Join a host model to the exact reviewed or submitted pair. Never use requested IDs."""
    from .core import Store, digest
    from .metrics import model_key

    name = event.get("tool_name", "")
    if not isinstance(name, str):
        return
    cursor = cfg["client"] == "cursor"
    if cursor and name.startswith("MCP:sg_"):
        # Cursor CLI supplies the short name and server in separate fields.
        if event.get("mcp_server_name") != "shadowgauge":
            return
        name = "MCP:shadowgauge:" + name[4:]
    match = re.fullmatch(
        r"(?:mcp__shadowgauge__|MCP:shadowgauge[:_-]|shadowgauge-)sg_(submit|worker|choose)", name
    )
    args = event.get("tool_input")
    model = event.get("model")
    if not match or not isinstance(args, dict) or not isinstance(model, str):
        return
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}", model) or not model_key(model):
        return
    worker = match[1] == "worker"
    pair = args.get("ref" if worker else "pair")
    if not isinstance(pair, str):
        return
    session = digest(sid)
    if cursor and worker and not nested and re.fullmatch("[0-9a-f]{32}", pair):
        # Cursor CLI has no parent_id in a worker hook. Link the detached
        # session to this live ticket, then require its matching submission.
        with Store(folder).db() as db:
            db.execute(
                """UPDATE runs SET data=json_set(data, '$.payload.worker_session', ?)
                   WHERE json_extract(data,'$.client')='cursor'
                     AND json_extract(data,'$.stage')='running'
                     AND json_extract(data,'$.payload.ticket_hash')=?
                     AND json_extract(data,'$.payload.worker_session') IS NULL
                     AND json_extract(data,'$.opportunity') IN (SELECT turn FROM pair_sessions)
                     AND NOT EXISTS(SELECT 1 FROM pair_sessions WHERE session=?)""",
                (session, digest(pair), session),
            )
        return
    judge = match[1] == "choose"
    detached = cursor and worker and not nested
    if (judge == nested and not detached) or not re.fullmatch("[0-9a-f]{24}", pair):
        return
    store = Store(folder)
    with store.db() as db:
        row = db.execute(
            """SELECT r.data,s.session FROM runs r JOIN pair_sessions s
            ON s.turn=json_extract(r.data,'$.opportunity') WHERE r.id=?""",
            (pair,),
        ).fetchone()
        if not row:
            return
        run = json.loads(row[0])
        if detached:
            if session == row[1] or run.get("payload", {}).get("worker_session") != session:
                return
        elif row[1] != session:
            return
        if run.get("client") != cfg["client"] or run["mode"] != "native":
            return
        if judge and not run.get("decision") or not judge and run["stage"] != "ready":
            return
        target, key = (run, "judge_model") if judge else (run["a"], "model")
        if target.get(key + "_conflict"):
            return
        if target.get(key + "_source") == "response":
            return
        if target.get(key) and model_key(target[key]) != model_key(model):
            target.pop(key, None)
            target[key + "_conflict"] = True
        else:
            target[key] = model
            target[key + "_source"] = "post_tool_use"
            if judge and cfg["client"] == "claude" and cfg.get("unified"):
                call = event.get("tool_use_id")
                if isinstance(call, str) and call:
                    target["judge_call_hash"] = digest(call)
        db.execute("UPDATE runs SET data=? WHERE id=?", (json.dumps(run), pair))


def _dispatch_ticket(args):
    if not isinstance(args, dict):
        return None
    prompt = args.get("prompt") or args.get("message")
    if isinstance(prompt, str):
        tickets = re.findall(r"\bTicket ([0-9a-f]{32})\.", prompt)
        if len(tickets) == 1:
            return tickets[0]
    return None


def _agent_result(folder, session, event):
    """An Agent call can succeed without a proposal. A receipt is distinct from usage."""
    from .core import Store, digest

    args, reply = event.get("tool_input"), event.get("tool_response")
    if not isinstance(args, dict) or not isinstance(reply, dict):
        return
    ticket = _dispatch_ticket(args)
    parts = reply.get("content")
    if not ticket or not isinstance(parts, list) or len(parts) != 1:
        return
    if not isinstance(parts[0], dict) or parts[0].get("type") != "text":
        return
    text = parts[0].get("text")
    if not isinstance(text, str):
        return
    if text in ("unavailable", "denied"):
        from .reliability import worker_outcome

        worker_outcome(folder, session, ticket, event.get("tool_use_id"), text)
        return
    pair = text.strip()
    tokens = reply.get("totalTokens")
    if not re.fullmatch("[a-f0-9]{24}", pair) or type(tokens) is not int or tokens < 0:
        return
    with Store(folder).db() as db:
        db.execute(
            """UPDATE runs SET data=json_set(data,'$.a.host_reported_tokens', ?)
               WHERE id=? AND json_extract(data,'$.client')='claude'
               AND json_extract(data,'$.a.status')='ok'
               AND json_extract(data,'$.a.host_reported_tokens') IS NULL
               AND json_extract(data,'$.payload.ticket_hash')=?
               AND json_extract(data,'$.opportunity') IN
                   (SELECT turn FROM pair_sessions WHERE session=?)""",
            (tokens, pair, digest(ticket), session),
        )


def _edit_event(event):
    """Map only structured edit targets. Never interpret general shell commands."""
    name, args = event.get("tool_name"), event.get("tool_input")
    if name == "Bash" and isinstance(args, dict):
        command = args.get("command")
        if not isinstance(command, str) or not re.match(r"^\s*apply_patch\s*<<", command):
            return
        name = "apply_patch"
    if name == "apply_patch":
        if isinstance(args, str):
            args = {"input": args}
        elif isinstance(args, dict) and "command" in args:
            args = {"input": args["command"]}
    elif name in ("Write", "Edit", "MultiEdit") and isinstance(args, dict):
        args = {"path": args.get("file_path")}
    else:
        return
    if isinstance(args, dict):
        return {
            "sessionId": event["session_id"],
            "toolName": TOOLS.get(name, name),
            "toolArgs": args,
        }


def host_event(folder, cfg, event, followup, tool):
    from .continuous import invalidate, on_event

    if (folder / "paused").exists():
        return {}
    cursor = cfg["client"] == "cursor"
    expected = (
        ("postToolUse" if cursor else "PostToolUse")
        if tool
        else ("beforeSubmitPrompt" if cursor else "UserPromptSubmit")
        if followup
        else "sessionStart"
    )
    if (
        cfg.get("unified")
        and tool
        and event.get("hook_event_name")
        in ("PreToolUse", "Stop", "PostToolUseFailure", "SubagentStop")
    ):
        expected = event["hook_event_name"]
    if event.get("hook_event_name") != expected or not (cursor or followup or tool):
        return {}
    sid = (event.get("conversation_id") if cursor else None) or event.get("session_id")
    if not isinstance(sid, str) or not sid:
        return {}
    nested = any(
        event.get(k)
        for k in (
            "agent_id",
            "agentId",
            "parent_agent_id",
            "parentAgentId",
            "parent_session_id",
            "parent_conversation_id",
            "subagent_id",
            "subagent_type",
        )
    )
    # Claude also sets agent_type for a top-level --agent session. Only a
    # subagent or teammate has an agent_id.
    if cfg["client"] != "claude":
        nested = nested or bool(event.get("agent_type") or event.get("agentType"))
    # A stale session handle must not authorize work in a different checkout.
    root = Path(cfg["root"]).resolve()
    roots = event.get("workspace_roots", [event.get("cwd")]) if cursor else [event.get("cwd")]
    raw = roots[0] if isinstance(roots, list) and len(roots) == 1 else None
    # Cursor Desktop uses a URI path (/C:/...) on Windows. The CLI uses a native path.
    if cursor and os.name == "nt" and isinstance(raw, str) and re.match(r"^/[A-Za-z]:/", raw):
        raw = raw[1:]
    valid = isinstance(raw, str) and Path(raw).is_absolute() and Path(raw).resolve() == root
    if cfg["client"] == "claude" and os.environ.get("CLAUDE_PROJECT_DIR"):
        # Claude can change cwd during an active chat. The launch root must
        # still match, and the resolved cwd must remain within this checkout.
        project = Path(os.environ["CLAUDE_PROJECT_DIR"])
        valid = (
            project.is_absolute()
            and project.resolve() == root
            and isinstance(raw, str)
            and Path(raw).is_absolute()
            and Path(raw).resolve().is_relative_to(root)
        )
    if not valid:
        if followup and not nested:
            invalidate(folder, sid)
        return {}
    if tool:
        parent = event.get("parent_session_id") or event.get("parent_conversation_id")
        _evidence(folder, cfg, event, parent if isinstance(parent, str) and parent else sid, nested)
        if cfg.get("unified") and (
            (
                cfg["client"] == "claude"
                and ((expected == "SubagentStop" and nested) or (expected == "Stop" and not nested))
            )
            or (
                cfg["client"] == "codex"
                and not nested
                and event.get("tool_name") in ("wait_agent", "multi_agent_v1wait_agent")
            )
        ):
            from .native_usage import collect

            collect(folder, cfg["client"], event)
    if nested:
        return {}
    if cfg.get("unified") and tool:
        from .continuous import _capture_event
        from .core import digest
        from .followup import cli_event
        from .handoff import capture, checkpoint
        from .shadow import dispatched

        session = digest(sid)
        if expected == "Stop":
            checkpoint(folder, cfg, session)
            cli_event(folder, cfg, session, event)
            return {}
        name = event.get("tool_name")
        if expected == "PostToolUseFailure" and name == "Bash":
            cli_event(folder, cfg, session, event)
            return {}
        if expected == "PostToolUseFailure" or name in ("wait_agent", "multi_agent_v1wait_agent"):
            from .reliability import cli_failure

            cli_failure(folder, session, event)
            return {}
        if expected == "PreToolUse":
            mapped = _edit_event(event)
            if mapped:
                return _capture_event(folder, cfg, session, "edit", capture, mapped)
            return {}
        if name in ("Bash", "Write", "Edit", "MultiEdit", "apply_patch"):
            cli_event(folder, cfg, session, event, _edit_event(event))
        if name == DELEGATE[cfg["client"]] or (
            cfg["client"] == "codex" and name == "multi_agent_v1spawn_agent"
        ):
            from .tool_info import arguments

            response = arguments(event.get("tool_response"))
            child = response.get("agent_id") if cfg["client"] == "codex" else None
            dispatched(folder, session, _dispatch_ticket(arguments(event.get("tool_input"))), child)
            if name == "Agent":
                _agent_result(folder, session, event)
            return {}
    data = {"sessionId": sid, "source": event.get("source")}
    if followup:
        text = event.get("prompt")
        if not isinstance(text, str) or not text.strip():
            invalidate(folder, sid)
            return {}
        # Claude re-submits a background agent's completion as a prompt.
        # Preserve the original turn and any opt-out, even when its result
        # contains strings resembling a new user request.
        if (
            cfg["client"] == "claude"
            and text.lstrip().startswith("<task-notification>")
            and "<task-id>" in text
            and text.rstrip().endswith("</task-notification>")
        ):
            return {}
        data["prompt"] = text
    if tool:
        name = event.get("tool_name", "")
        if not isinstance(name, str):
            return {}
        data.update(toolName=TOOLS.get(name, name), toolResult=True)
    answer = on_event(folder, cfg, data, followup, tool)
    if cfg.get("unified") and followup and answer.get("additionalContext"):
        from .core import Store, digest
        from .handoff import save
        from .shadow import _eligible

        store = Store(folder)
        session = digest(sid)
        pair = _eligible(store, session)
        if pair:
            save(
                store,
                digest(pair[0] + "-prompt"),
                session,
                pair[0],
                {"source": "prompt", "base": {}, "settled": True, "task": text},
            )
    context = answer.get("additionalContext")
    if not context:
        return {}
    if cursor:
        return {"additional_context": context}
    return {"hookSpecificOutput": {"hookEventName": expected, "additionalContext": context}}
