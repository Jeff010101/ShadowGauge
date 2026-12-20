"""Read completed CLI worker usage locally. Never persist messages, paths or session IDs."""

import json
import os
import re
import sqlite3
import time
from contextlib import suppress
from pathlib import Path

from .core import Store, digest
from .metrics import model_key
from .tool_info import arguments


def _counts(usage, *keys):
    return isinstance(usage, dict) and all(
        type(usage.get(k)) is int and usage[k] >= 0 for k in keys
    )


def _model(name):
    return name if model_key(name) and len(name) <= 100 else None


def _receipt(text):
    """A worker can include a summary. Ambiguous completions cannot identify a pair."""
    if isinstance(text, str):
        ids = set(re.findall(r"\b[a-f0-9]{24}\b", text))
        if len(ids) == 1:
            return ids.pop()
    return None


def _claude(path, sid, agent, pair):
    """Count the final usage of each message once across streamed content blocks."""
    messages = {}
    submitted = finished = extra = at_submission = invalid_usage = False
    tools = set()
    fields = (
        "input_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
        "output_tokens",
    )
    with path.open("rb") as source:
        for line in source:
            item = json.loads(line)
            if item.get("type") == "user":
                content = item.get("message", {}).get("content", [])
                results = (
                    [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"]
                    if isinstance(content, list)
                    else []
                )
                if content and not results:
                    messages.clear()
                    tools.clear()
                    submitted = finished = extra = at_submission = invalid_usage = False
                for block in results:
                    ref = block.get("tool_use_id")
                    if isinstance(ref, str) and ref in tools and not block.get("is_error"):
                        extra = True
            if item.get("type") != "assistant":
                continue
            if item.get("sessionId") != sid or item.get("agentId") != agent:
                return
            msg = item["message"]
            key, usage = msg.get("id"), msg.get("usage")
            # A missing counter does not invalidate an observed tool result.
            if not isinstance(key, str) or not key or not _counts(usage, *fields):
                invalid_usage = True
            else:
                data = (_model(msg.get("model")), *(usage[k] for k in fields))
                prior = messages.get(key)
                if prior is not None and (prior[:-1] != data[:-1] or prior[-1] > data[-1]):
                    invalid_usage = True
                messages[key] = data
            for block in msg["content"]:
                if (
                    block.get("type") == "tool_use"
                    and block.get("name") == "mcp__shadowgauge__sg_worker"
                ):
                    args = block["input"]
                    ref = args.get("ref")
                    if ref == pair:
                        if "part" not in args:
                            submitted, at_submission = True, extra
                    elif not re.fullmatch("[0-9a-f]{32}", ref or ""):
                        return
                elif (
                    block.get("type") == "tool_use"
                    and block.get("name") not in (None, "ToolSearch")
                    and isinstance(block.get("id"), str)
                    and block["id"]
                ):
                    tools.add(block["id"])
                finished = block.get("type") == "text" and _receipt(block.get("text")) == pair
    if not submitted or not finished:
        return
    if invalid_usage:
        return {"extra_sources": True} if at_submission else None
    models, inputs, read, written, outputs = zip(*messages.values())
    result = {
        "input": sum(inputs) + sum(read) + sum(written),
        "output": sum(outputs),
        "cache_read": sum(read),
        "cache_write": sum(written),
        "usage_source": "claude_messages",
        "usage_calls": len(messages),
    }
    if at_submission:
        result["extra_sources"] = True
    if None in models:
        result["model_incomplete"] = True
    else:
        result.update(model=models[-1], models=list(dict.fromkeys(models)), model_source="response")
    return result


def _codex(path, sid, agent, pair):
    """Read one receipt, or just the observed usage of a linked failed attempt."""
    with path.open("rb") as source:
        header = json.loads(next(source))
        meta = header["payload"]
        if (
            header["type"] != "session_meta"
            or meta["id"] != agent
            or meta["session_id"] != sid
            or meta["parent_thread_id"] != sid
        ):
            return
        turn = usage = None
        submitted = extra = at_submission = False
        for line in source:
            row = json.loads(line)
            kind, data = row["type"], row["payload"]
            if kind == "event_msg" and data.get("type") == "task_started":
                if pair is None and turn:
                    return  # A failed receipt cannot disambiguate a reused worker.
                turn, usage, submitted = data.get("turn_id"), None, False
                inputs = outputs = calls = 0
                extra = at_submission = invalid_usage = False
            elif (
                kind == "event_msg"
                and turn
                and data.get("turn_id") == turn
                and data.get("call_id")
                and (
                    (data.get("type") == "exec_command_end" and data.get("exit_code") == 0)
                    or (data.get("type") == "patch_apply_end" and data.get("success") is True)
                )
            ):
                extra = True
            elif (
                kind == "response_item"
                and data.get("type") == "function_call"
                and data.get("namespace") == "mcp__shadowgauge"
                and data.get("name") == "sg_worker"
            ):
                args = json.loads(data["arguments"])
                ref = args.get("ref")
                if pair is None and "part" in args and re.fullmatch("[a-f0-9]{24}", ref or ""):
                    continue
                if ref and ref == pair:
                    if "part" not in args:
                        submitted, at_submission = True, extra
                elif not re.fullmatch("[a-f0-9]{32}", ref or ""):
                    return
            elif kind == "token_usage_record" and turn and data.get("turn_id") == turn:
                if data.get("thread_id") != agent or data.get("session_id") != sid:
                    return
                delta = data.get("usage")
                if not _counts(delta, "input_tokens", "output_tokens"):
                    invalid_usage = True
                    continue
                inputs += delta["input_tokens"]
                outputs += delta["output_tokens"]
                calls += 1
                usage = data.get("turn_token_usage")
                if (
                    not _counts(usage, "input_tokens", "output_tokens")
                    or (inputs, outputs) != (usage["input_tokens"], usage["output_tokens"])
                    or (
                        "total_tokens" in usage
                        and (
                            not _counts(usage, "total_tokens")
                            or usage["total_tokens"] != inputs + outputs
                        )
                    )
                ):
                    invalid_usage = True
            elif (
                kind == "event_msg"
                and data.get("type") == "task_complete"
                and submitted
                and turn
                and data.get("turn_id") == turn
                and _receipt(data.get("last_agent_message")) == pair
            ):
                if (
                    invalid_usage
                    or not _counts(usage, "input_tokens", "output_tokens", "total_tokens")
                    or usage["input_tokens"] + usage["output_tokens"] != usage["total_tokens"]
                ):
                    return {"extra_sources": True} if at_submission else None
                result = {
                    "input": usage["input_tokens"],
                    "output": usage["output_tokens"],
                    "usage_source": "codex_turn",
                    "usage_calls": calls,
                }
                if at_submission:
                    result["extra_sources"] = True
                for key, field in (
                    ("cache_read", "cached_input_tokens"),
                    ("cache_write", "cache_write_input_tokens"),
                ):
                    if _counts(usage, field) and usage[field] <= inputs:
                        result[key] = usage[field]
                return result
    if (
        pair is None
        and turn
        and usage
        and not invalid_usage
        and _counts(usage, "total_tokens")
        and usage["total_tokens"] == inputs + outputs
    ):
        return {"observed_tokens": usage["total_tokens"], "token_source": "codex_turn"}


def _local(path, base):
    return (
        path.is_absolute()
        and path.resolve() == path
        and path.is_relative_to(base.resolve())
        and path.is_file()
    )


def _claude_parent(event):
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    path = Path(event["transcript_path"])
    if _local(path, home / "projects") and path.name == event["session_id"] + ".jsonl":
        return path


def _reviewers(store, event):
    """Read the parent once at Stop, after the host has flushed tool calls."""
    from .observe import _seek_recent

    path = _claude_parent(event)
    if not path:
        return
    sid = event["session_id"]
    with store.db() as db:
        pending = {
            rid: (call, ts)
            for rid, ts, call in db.execute(
                """SELECT r.id,r.ts,json_extract(r.data,'$.judge_call_hash')
               FROM runs r JOIN pair_sessions s ON s.turn=json_extract(r.data,'$.opportunity')
               WHERE s.session=? AND json_extract(r.data,'$.judge_call_hash') IS NOT NULL
               AND json_extract(r.data,'$.client')='claude'""",
                (digest(sid),),
            )
        }
    if not pending:
        return
    with path.open("rb") as stream:
        _seek_recent(stream, min(ts for _, ts in pending.values()))
        for line in stream:
            if b"mcp__shadowgauge__sg_choose" not in line:
                continue
            row = json.loads(line)
            if row.get("type") != "assistant" or row.get("sessionId") != sid or row.get("agentId"):
                continue
            msg = row["message"]
            model = _model(msg.get("model"))
            if not model:
                continue
            for block in msg["content"]:
                if (
                    block.get("type") != "tool_use"
                    or block.get("name") != "mcp__shadowgauge__sg_choose"
                ):
                    continue
                pair = block["input"].get("pair")
                if pair not in pending or pending[pair][0] != digest(block["id"]):
                    continue
                with store.edit(pair) as run:
                    if run.pop("judge_call_hash", None) == pending[pair][0] and not run.get(
                        "judge_model_conflict"
                    ):
                        run.update(
                            host_judge_model=run.get("judge_model"),
                            judge_model=model,
                            judge_model_source="response",
                        )
                del pending[pair]
                if not pending:
                    return


def _completed(client, event, status):
    if client == "claude":
        parent = _claude_parent(event)
        agent = event["agent_id"]
        path = Path(event["agent_transcript_path"])
        if (
            parent
            and re.fullmatch("[a-zA-Z0-9_-]+", agent)
            and path == parent.with_suffix("") / "subagents" / f"agent-{agent}.jsonl"
            and _local(path, parent.parent)
        ):
            yield path, agent, event.get("last_assistant_message")
        return
    parent = Path(event["transcript_path"])
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    if not _local(parent, home / "sessions") or not parent.name.endswith(
        f"-{event['session_id']}.jsonl"
    ):
        return
    status = status or arguments(event.get("tool_response")).get("status") or {}
    for agent, reply in status.items():
        if (
            not re.fullmatch("[a-f0-9-]{36}", agent)
            or not isinstance(reply, dict)
            or not (reply.get("completed") or reply.get("errored"))
        ):
            continue
        # A resumed session can spawn workers on a later date.
        today = home / "sessions" / time.strftime("%Y/%m/%d")
        paths = [p for d in {parent.parent, today} for p in d.glob(f"rollout-*-{agent}.jsonl")]
        if len(paths) == 1 and _local(paths[0], home / "sessions"):
            yield paths[0], agent, reply.get("completed")


def collect(folder, client, event, completed=None):
    """Only look up a submitted pair in the active parent session. No polling."""
    with suppress(
        OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, sqlite3.Error
    ):
        _collect(folder, client, event, completed)


def _failed_codex(store, path, sid, agent):
    """A failure is measured only for a registered dispatch, outside the write lock."""
    identity = digest(digest(sid) + "\0" + agent)
    with store.db() as db:
        linked = db.execute(
            """SELECT 1 FROM host_failures WHERE id=?
            AND json_extract(data,'$.dispatch_key') IS NOT NULL""",
            (identity,),
        ).fetchone()
    if linked and (counts := _codex(path, sid, agent, None)):
        with store.db() as db:
            db.execute(
                """UPDATE host_failures SET data=json_patch(data,?)
                WHERE id=? AND COALESCE(json_extract(data,'$.observed_tokens'),-1) < ?""",
                # A later notification can include counters flushed after the first wait.
                (json.dumps(counts), identity, counts["observed_tokens"]),
            )


def _collect(folder, client, event, completed):
    sid = event["session_id"]
    store = Store(folder)
    if client == "claude" and event.get("hook_event_name") == "Stop":
        return _reviewers(store, event)
    for path, agent, message in _completed(client, event, completed):
        if client == "codex" and message in (None, "denied", "unavailable"):
            with suppress(
                OSError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                StopIteration,
                RecursionError,
                sqlite3.Error,
            ):
                _failed_codex(store, path, sid, agent)
            continue
        pair = _receipt(message)
        if not pair:
            continue
        with store.db() as db:
            # The next prompt can arrive before the previous worker's usage.
            # Its scoped unit retains the original turn and session until expiry.
            owner = db.execute(
                """SELECT 1 FROM runs r JOIN units u
                  ON u.id=r.id AND u.turn=json_extract(r.data,'$.opportunity')
                  JOIN pair_sessions s ON s.session=u.session
                  WHERE r.id=? AND s.session=? AND json_extract(r.data,'$.client')=?
                  AND json_extract(r.data,'$.cli_pair') AND json_extract(r.data,'$.a.status')='ok'
                  AND json_extract(r.data,'$.a.usage_source') IS NULL""",
                (pair, digest(sid), client),
            ).fetchone()
        if not owner:
            continue
        read = _claude if client == "claude" else _codex
        with suppress(
            OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration, RecursionError
        ):
            usage = read(path, sid, agent, pair)
            if usage:
                with store.edit(pair) as row:
                    a = row["a"]
                    if a.get("usage_source"):
                        continue
                    if usage.get("extra_sources"):
                        a["extra_sources"] = True
                        if a.get("context") == "shared_only":
                            a.update(reported_context="shared_only", context="extra")
                            if row.get("score_eligible"):
                                row.update(
                                    score_eligible=False, exclude_reason="extra_or_unknown_context"
                                )
                    if not usage.get("usage_source"):
                        continue
                    if a.get("model_conflict"):
                        for key in ("model", "models", "model_source"):
                            usage.pop(key, None)
                        usage["model_incomplete"] = True
                    elif usage.get("model") and a.get("model"):
                        a["host_model"] = a["model"]
                    if client == "claude" and "host_total_tokens" in a:
                        a.setdefault("host_reported_tokens", a["host_total_tokens"])
                    a.update(usage, host_total_tokens=usage["input"] + usage["output"])
