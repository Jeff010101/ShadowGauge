"""Local Copilot decision readers. Propose next actions, never execute them."""

import hashlib
import json
import sqlite3
import time
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import UUID

from .continuous import _reason
from .core import digest
from .integrations import load
from .metrics import model_key
from .provider import timed_request
from .shadow_agent import safe
from .shadow_review import blind


def _lines(path, prefix=None, since=None):
    # A writer can be midway through its last line. Retry it on the next change.
    with path.open("rb") as source:
        building = hashlib.sha256() if prefix is not None and since is not None else None
        size = 0
        for index, line in enumerate(source):
            if not line.endswith(b"\n"):
                break
            try:
                item = json.loads(line)
            except (ValueError, RecursionError):
                raise ValueError("Invalid JSONL record in local trace or event stream.") from None
            if isinstance(item, dict):
                yield item
            if building is None:
                continue
            if index == 0 and prefix.get("since") == since:
                # Reuse only validated pre-window events. Check the bytes on every
                # pass so a rotation, rewrite or changed workspace cannot hide.
                offset = source.tell()
                remaining = prefix["size"]
                check = hashlib.sha256()
                while remaining and (part := source.read(min(remaining, 1024 * 1024))):
                    check.update(part)
                    remaining -= len(part)
                if remaining or check.digest() != prefix["digest"]:
                    source.seek(offset)
                    prefix.clear()
                else:
                    # A late pre-window row must be covered by the same digest
                    # as any counter baseline we derive from it.
                    building, size = check, prefix["size"]
            elif index:
                if not isinstance(item, dict) or _timestamp(item) >= since:
                    building = None
                else:
                    # The caller consumed this row and checked its workspace.
                    building.update(line)
                    size += len(line)
                    prefix.update(since=since, size=size, digest=building.digest())


def _timestamp(event):
    try:
        return datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00")).timestamp()
    except (KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError("Missing or invalid session timestamp.") from exc


def _matches(first, session, workspace):
    """Only sessions explicitly rooted in this workspace."""

    data = first.get("data", {})
    cwd = (data.get("context") or {}).get("cwd")
    return bool(
        first.get("type") == "session.start"
        and data.get("sessionId") == session
        and cwd
        and Path(cwd).resolve() == workspace.resolve()
    )


def session_events(events, session, workspace, since=None, prefix=None, *, prior_meter=None):
    """Validate origin even for records preceding the observation window."""
    if prefix is not None and prefix.get("since") != since:
        prefix.clear()
    stream = _lines(events, prefix, since)
    if not _matches(next(stream, {}), session, workspace):
        raise ValueError("Copilot session does not match this workspace.")
    in_window = False
    for event in stream:
        data = event.get("data") or {}
        kind = event.get("type")
        if kind in ("session.start", "session.resume"):
            cwd = (data.get("context") or {}).get("cwd")
            if (
                not cwd
                or Path(cwd).resolve() != workspace.resolve()
                or data.get("sessionId", session) != session
            ):
                raise ValueError("Copilot session changed workspace or identity.")
        if since is not None and _timestamp(event) < since:
            if not in_window and prior_meter and prefix is not None:
                prior_meter(prefix, event)
            continue
        in_window = True
        yield event


def native_calls(
    events, session, workspace, *, parents=None, context=None, since=None, prefix=None
):
    """Use independent response IDs, including calls with no matching trace."""
    seen = {}
    changed = set()
    for event in session_events(events, session, workspace, since, prefix):
        data = event.get("data") or {}
        actor = event.get("agentId") or ""
        kind = event.get("type")
        if context is not None and kind in (
            "user.message",
            "assistant.message",
            "tool.execution_complete",
        ):
            context.append(event)
        if kind == "session.truncation" or (
            kind == "session.compaction_complete" and data.get("success") is not False
        ):
            # The exported summary omits the runtime's selection of earlier user messages.
            changed.add(actor)
        if event.get("type") == "assistant.message" and data.get("apiCallId"):
            if not actor and parents is not None:
                parents.add(data["apiCallId"])
            seen.setdefault(data["apiCallId"], None if actor in changed else actor)
    return list(seen.items())


def chat_spans(trace, session):
    """VS Code Agent Host file exporter. Do not join based on timestamps or model names."""
    spans = {}
    for record in _lines(trace):
        attrs = record.get("attributes") or {}
        if not isinstance(attrs, dict) or attrs.get("gen_ai.operation.name") != "chat":
            continue
        if attrs.get("gen_ai.conversation.id") != session:
            continue
        key = attrs.get("gen_ai.response.id")
        if key:
            if key in spans and spans[key] != attrs:
                spans[key] = None
            else:
                spans[key] = attrs
    return spans


def _array(attrs, key):
    data = attrs.get("gen_ai." + key)
    if data is None:
        raise ValueError("missing_" + key)
    data = json.loads(data) if isinstance(data, str) else data
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise ValueError("invalid_array")
    return data


def _message(item):
    role = item["role"]
    parts = item["parts"]
    if role == "tool" and len(parts) == 1 and parts[0]["type"] == "tool_call_response":
        part = parts[0]
        if not isinstance(part["response"], str):
            raise ValueError("unsupported_result")
        return {"role": "tool", "content": part["response"], "tool_call_id": part["id"]}
    if role not in ("user", "assistant"):
        raise ValueError("unsupported_role")
    texts, calls = [], []
    for part in parts:
        kind = part["type"]
        if kind == "text":
            texts.append(part["content"])
        elif kind == "tool_call" and role == "assistant":
            args = part["arguments"]
            calls.append(
                {
                    "type": "function",
                    "id": part["id"],
                    "function": {
                        "name": part["name"],
                        "arguments": args
                        if isinstance(args, str)
                        else json.dumps(args, ensure_ascii=False, separators=(",", ":")),
                    },
                }
            )
        elif kind != "reasoning":
            raise ValueError("unsupported_part")
    if not texts and not calls:
        raise ValueError("empty_message")
    result = {"role": role, "content": "".join(texts) if texts else None}
    if calls:
        result["tool_calls"] = calls
    return result


def _prefix(history, incoming):
    if not incoming:
        raise ValueError("missing_input")
    if history and incoming[: len(history)] == history:
        incoming = incoming[len(history) :]
    pending = {c["id"] for c in history[-1].get("tool_calls", [])} if history else set()
    for item in incoming:
        if item["role"] == "tool":
            if item["tool_call_id"] not in pending:
                raise ValueError("unlinked_tool")
            pending.remove(item["tool_call_id"])
        elif pending or item["role"] != "user":
            raise ValueError("unlinked_context")
    if pending or not incoming:
        raise ValueError("incomplete_context")
    return history + incoming


def reconstruct(events, spans, cfg=None):
    """Copilot emits deltas, even for a new prompt. Never mix sibling histories."""
    histories = {}
    for key, actor in events:
        if actor is None:
            yield key, "context_changed", None, None
            continue
        attrs = spans.get(key)
        if not attrs or histories.get(actor, []) is None:
            histories[actor] = None
            yield key, "missing_span" if not attrs else "history_gap", None, None
            continue
        try:
            finish = attrs.get("gen_ai.response.finish_reasons")
            if isinstance(finish, str):
                finish = json.loads(finish) if finish.startswith("[") else [finish]
            if finish is not None and finish not in (["stop"], ["tool_calls"]):
                raise ValueError("incomplete_native")
            inputs = [_message(m) for m in _array(attrs, "input.messages")]
            history = histories.get(actor, [])
            prefix = _prefix(history, inputs)
            added = prefix[len(history) :]
            for m in added:
                if m["role"] == "user":
                    reason = _reason(m["content"], cfg)
                    if reason != "eligible":
                        raise ValueError(reason)
            outputs = _array(attrs, "output.messages")
            if len(outputs) != 1 or outputs[0]["role"] != "assistant":
                raise ValueError("missing_output")
            native = _message(outputs[0])
            histories[actor] = prefix + [native]
            instructions = _array(attrs, "system_instructions")
            if not instructions or any(p["type"] != "text" for p in instructions):
                raise ValueError("missing_system")
            system = {"role": "system", "content": "".join(p["content"] for p in instructions)}
            definitions = _array(attrs, "tool.definitions")
            if any(d.get("type") != "function" for d in definitions):
                raise ValueError("unsupported_schema")
            tools = [
                {"type": "function", "function": {k: v for k, v in d.items() if k != "type"}}
                for d in definitions
            ]
            names = [d.get("name") for d in definitions]
            if (
                not all(names)
                or len(set(names)) != len(names)
                or any(not isinstance(d.get("parameters"), dict) for d in definitions)
            ):
                raise ValueError("missing_tool")
            if any(call["function"]["name"] not in names for call in native.get("tool_calls", [])):
                raise ValueError("unavailable_tool")
            brief = {"mode": "decision", "messages": [system, *prefix], "tools": tools}
            # Earlier messages were screened on entry. Never reuse a rejected prefix.
            if not safe([system, tools, added, native]):
                raise ValueError("sensitive")
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError) as exc:
            histories[actor] = None
            reason = str(exc) if type(exc) is ValueError else "malformed"
            yield key, reason, None, None
            continue
        yield key, "ready", brief, native


def proposal(message, tools):
    """Check callable names, object arguments and required keys. Ignore tool call IDs."""
    schemas = {t["function"]["name"]: t["function"].get("parameters", {}) for t in tools}
    actions = []
    for tool in message.get("tool_calls") or []:
        if tool.get("type") != "function":
            raise ValueError("unsupported_tool")
        fn = tool["function"]
        schema = schemas[fn["name"]]
        args = json.loads(fn["arguments"])
        if not isinstance(args, dict) or set(schema.get("required", [])) - args.keys():
            raise ValueError("invalid_arguments")
        actions.append({"name": fn["name"], "arguments": args})
    text = message.get("content") or ""
    if not isinstance(text, str) or not (text.strip() or actions):
        raise ValueError("empty_response")
    return {"text": text, "actions": actions}


def compare(brief, native, service, judge=None, *, ask=timed_request, active=lambda: True):
    """A candidate is a proposal, never a tool invocation or a parent vote."""
    reply = ask(service, brief)
    result = {
        k: reply[k]
        for k in ("status", "dispatched", "ms", "input", "output", "model", "failure")
        if k in reply
    }
    if result["status"] != "ok":
        return result
    try:
        a, b = (proposal(m, brief["tools"]) for m in (native, reply["content"]))
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return dict(result, status="invalid_proposal")
    if not safe(b):
        return dict(result, status="sensitive")
    result["same"] = a == b
    if judge and active():
        task = "Assess the best next step given the preceding messages and tools. Different actions may both be valid. Judge only this decision, not the completed task."
        review = blind(
            task,
            brief,
            {"answer": a},
            {"answer": b},
            lambda p: ask(judge, {"mode": "blind", "prompt": p["prompt"]}),
            active=active,
        )
        result.update(review)
    return result


def _profile(folder, workspace, client="vscode"):
    cfg = load(folder)
    if (
        cfg.get("client") != client
        or Path(cfg["root"]).resolve() != workspace.resolve()
        or not cfg.get("all_tasks")
    ):
        raise ValueError("Use an installed, authorized full-project profile for this client.")
    return cfg


def measure(
    folder,
    workspace,
    session,
    trace,
    *,
    send=False,
    judge=False,
    events=None,
    ask=timed_request,
    since=None,
    prefix=None,
    live=False,
):
    """Inspect a single session, or claim new observations before sending them once."""
    if str(UUID(session)) != session:
        raise ValueError("Expected a Copilot session UUID.")
    events = events or Path.home() / ".copilot/session-state" / session / "events.jsonl"
    parents = set()
    limited = trace is None
    if limited and judge:
        raise ValueError(
            "Use --judge only with full trace replay. Task context measures action agreement."
        )
    if since is not None and not limited:
        raise ValueError(
            "--since applies only to --task-context. Full replay requires the entire prefix."
        )
    context = [] if limited else None
    calls = native_calls(
        events, session, workspace, parents=parents, context=context, since=since, prefix=prefix
    )
    spans = chat_spans(trace, session) if trace and trace.exists() else {}
    cache = folder / "decisions.sqlite"
    read_cache = cache.is_file() and (folder / "settings.json").is_file()
    cfg = _profile(folder, workspace) if send else load(folder) if read_cache else {}
    if limited:
        from .action_context import briefs, compare_action
        from .observe import _linked_worktrees

        linked = _linked_worktrees(workspace) if cfg.get("include_worktrees") else ()
        stream = briefs(context, workspace, linked, require_parent=since is not None, cfg=cfg)
    else:
        stream = reconstruct(calls, spans, cfg)
    results = []
    ready = 0
    gaps = Counter()
    if judge and not send:
        raise ValueError("Use --send with --judge.")

    def active():
        return (
            not (folder / "paused").exists()
            and (folder / "settings.json").is_file()
            and load(folder) == cfg
        )

    db_path = cache if send else cache.resolve().as_uri() + "?mode=ro" if read_cache else ":memory:"

    def decision_id(key):
        identity = [session, key, cfg["b"]["model"], cfg["b"]["url"]]
        if limited:
            identity.append("task-context")
        return digest(json.dumps(identity))

    with closing(sqlite3.connect(db_path, uri=not send)) as db:
        if send:
            db.execute("CREATE TABLE IF NOT EXISTS decisions(id TEXT PRIMARY KEY, result TEXT)")
        if limited and live and send and active():
            from .contribution import action_series

            series = action_series(cfg)
            # Register the entire denominator before any requests, including
            # missed calls. Results use the same anonymous key on restart.
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS action_observations "
                    "(series TEXT, id TEXT, parent INTEGER, PRIMARY KEY(series, id))"
                )
                db.executemany(
                    "INSERT OR IGNORE INTO action_observations VALUES (?,?,?)",
                    ((series, decision_id(k), int(k in parents)) for k, _ in calls),
                )
        for key, reason, brief, native in stream:
            if reason == "ready":
                ready += 1
            else:
                gaps[reason] += 1
            # A rotated trace cannot erase the outcome of an earlier replay.
            if not send and not read_cache:
                continue
            uid = decision_id(key)
            found = db.execute("SELECT result FROM decisions WHERE id=?", (uid,)).fetchone()
            if found:
                if found[0]:
                    results.append(json.loads(found[0]))
                else:
                    gaps["unfinished"] += 1
                continue
            if not send or reason != "ready":
                continue
            if not active():
                gaps["paused"] += 1
                continue
            with db:
                claimed = db.execute(
                    "INSERT OR IGNORE INTO decisions VALUES (?,NULL)", (uid,)
                ).rowcount
            if not claimed:
                gaps["unfinished"] += 1
                continue
            review = (cfg.get("judge") or cfg["b"]) if judge else None
            if limited:
                result = compare_action(brief, native, cfg["b"], ask)
            else:
                result = compare(brief, native, cfg["b"], review, ask=ask, active=active)
                result["native_model"] = model_key(spans[key].get("gen_ai.response.model"))
            with db:
                db.execute("UPDATE decisions SET result=? WHERE id=?", (json.dumps(result), uid))
            results.append(result)
    usage = []
    for key, _ in calls:
        attrs = spans.get(key) or {}
        counts = [attrs.get("gen_ai.usage." + k) for k in ("input_tokens", "output_tokens")]
        if all(type(n) is int and n >= 0 for n in counts):
            usage.append(sum(counts))
    observed = len(calls)
    measured = observed and (send or results)
    sent = sum(bool(r.get("dispatched")) for r in results)
    usable = [r for r in results if r["status"] == "ok" and r.get("dispatched")]
    worker_tokens = [
        r["input"] + r["output"]
        for r in results
        if type(r.get("input")) is int and type(r.get("output")) is int
    ]
    output = {
        "context": "task" if limited else "trace",
        "observed": observed,
        "parent": len(parents),
        "ready": ready,
        "sent": sent,
        "coverage": sent / observed if measured else None,
        "usable": len(usable),
        "usable_rate": len(usable) / observed if measured else None,
        "reasons": dict(gaps),
        "status": dict(Counter(r["status"] for r in results)),
        "worker_ms": sum(r.get("ms", 0) for r in results),
        "metered_workers": len(worker_tokens),
        "known_worker_tokens": sum(worker_tokens),
    }

    if limited:
        repeated = [r for r in usable if "repeat_match" in r]
        output.update(
            distinct_inputs=len({r["state"] for r in usable}),
            action_matches=sum(r["kind_match"] for r in usable),
            targeted=sum("target_match" in r for r in usable),
            target_matches=sum(bool(r.get("target_match")) for r in usable),
            baseline_observed=len(repeated),
            baseline_matches=sum(r["repeat_match"] for r in repeated),
            candidate_matches_with_baseline=sum(r["kind_match"] for r in repeated),
            native_actions=dict(Counter(r["native_kind"] for r in usable)),
            candidate_actions=dict(Counter(r["candidate_kind"] for r in usable)),
        )
        return output
    votes = [r for r in usable if r.get("verdict")]
    distinct = [
        r
        for r in votes
        if all(model_key(r.get(k)) for k in ("judge_model", "native_model", "model"))
        and model_key(r["judge_model"]) not in (model_key(r["native_model"]), model_key(r["model"]))
    ]
    return {
        **output,
        "metered_native": len(usage),
        "known_native_tokens": sum(usage),
        "matched": sum(bool(spans.get(k)) for k, _ in calls),
        "trace_available": trace.is_file(),
        "review_status": dict(Counter(r["judge_status"] for r in usable if r.get("judge_status"))),
        "exact_proposals": sum(r["same"] for r in usable),
        "offline_verdicts": dict(Counter(r["verdict"] for r in votes)),
        "distinct_reviewer": dict(Counter(r["verdict"] for r in distinct)),
        "review_ms": sum((r.get("judge_ms") or 0) for r in results),
        "review_calls": sum(r.get("judge_calls", 0) for r in results),
        "metered_reviews": sum(r.get("judge_usage_calls", 0) for r in results),
        "known_review_tokens": sum((r.get("judge_known_tokens") or 0) for r in results),
    }


def _new_sessions(root, workspace, start, *, existing=False):
    for path in root.glob("*/events.jsonl"):
        key = path.parent.name
        try:
            if path.stat().st_mtime < start or str(UUID(key)) != key:
                continue
            event = next(_lines(path), {})
            if _matches(event, key, workspace) and (
                existing
                or datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00")).timestamp()
                >= start
            ):
                yield key
        except (OSError, KeyError, ValueError, TypeError):
            continue


def run(args, folder, workspace):
    """Watch new tasks in this workspace. Full replay starts only in new sessions."""
    if not args.session and not args.watch:
        raise ValueError("Specify --session or start --watch before a new Copilot chat.")
    if args.judge and not args.send:
        raise ValueError("Use --send with --judge.")
    root = Path.home() / ".copilot/session-state"
    start = time.time()
    since = None
    if args.since:
        if not args.session:
            raise ValueError("Select one --session when specifying --since.")
        when = datetime.fromisoformat(args.since.replace("Z", "+00:00"))
        if when.tzinfo is None or not args.task_context:
            raise ValueError("Use --since with a UTC offset and --task-context.")
        since = when.timestamp()
    elif args.task_context and args.watch:
        since = start
    if args.task_context and args.judge:
        raise ValueError("--task-context measures action agreement, not quality votes.")
    original = _profile(folder, workspace) if args.send and args.watch else None
    last = {}
    prefixes = {}
    sessions = {str(UUID(args.session))} if args.session else set()
    while True:
        if original is not None and load(folder) != original:
            raise ValueError("Profile changed. Restart the watcher to confirm the new settings.")
        if not args.session:
            sessions.update(_new_sessions(root, workspace, start, existing=args.task_context))
        for session in sorted(sessions):
            events = root / session / "events.jsonl"
            try:
                signature = tuple(
                    p.stat().st_mtime_ns if p and p.exists() else None
                    for p in (events, args.trace, folder / "paused")
                )
                if signature == last.get(session) or (args.watch and not events.exists()):
                    continue
                score = measure(
                    folder,
                    workspace,
                    session,
                    args.trace,
                    send=args.send,
                    judge=args.judge,
                    events=events,
                    since=since,
                    prefix=prefixes.setdefault(session, {}) if since is not None else None,
                    live=args.watch and not args.since,
                )
            except (OSError, ValueError, sqlite3.Error) as exc:
                if not args.watch:
                    raise
                # A rotating or damaged file must not halt other sessions or leak its contents.
                error = type(exc).__name__
                if last.get(session) != error:
                    print(json.dumps({"session": digest(session)[:12], "error": error}), flush=True)
                last[session] = error
                continue
            print(json.dumps({"session": digest(session)[:12], **score}), flush=True)
            last[session] = signature
        if not args.watch:
            return
        time.sleep(2)
