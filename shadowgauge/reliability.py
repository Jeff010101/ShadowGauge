"""Content-free delivery evidence. This module never assigns a quality verdict."""

import json
import re
from bisect import bisect_right
from collections import Counter, defaultdict
from pathlib import Path


def diagnose(message, http=None, *, host=False):
    """Discard free text, including unrecognized parameter names and echoed input."""
    text = message[:8192].lower() if isinstance(message, str) else ""
    out = {}
    if host:
        if m := re.search(r"\bretried (\d{1,8}) times?\b", text):
            out["retries"] = int(m[1])
        if m := re.search(
            r"total retry wait time:\s*(\d{1,9}(?:\.\d{1,6})?) (ms|seconds?)\b", text
        ):
            out["retry_wait_ms"] = round(float(m[1]) * (1 if m[2] == "ms" else 1000))
    if type(http) is not int or not 100 <= http <= 599:
        m = re.search(r"(?:last error:|execution failed:|http(?:/\d\.\d)?)\s*([45]\d\d)\b", text)
        http = int(m[1]) if m else None
    if m := re.search(r"request failed:\s*([45]\d\d)\b", text):
        inner = int(m[1])
        if http and http != inner:
            out["outer_http"] = http
        http = inner
    if http:
        out["http"] = http
    param = re.search(
        r"\b(top_p|temperature|cot_id|cot_summary|max_tokens|max_completion_tokens|reasoning_effort|reasoning\.context|response_format|tool_choice|tools)\b",
        text,
    )
    if "unsupported_input_item" in text:
        return dict(out, reason="unsupported_parameter", parameter="input")
    if "unsupported_reasoning_context" in text:
        return dict(out, reason="unsupported_parameter", parameter="reasoning.context")
    if re.search(
        r"\bmessages(?:\.\d+|\[\d+\])\.output_config:\s*extra inputs are not permitted", text
    ):
        return dict(out, reason="unsupported_parameter", parameter="messages[].output_config")
    if "deprecated" in text and (param or "parameter" in text):
        reason = "deprecated_parameter"
    elif "unknown_parameter" in text or "unrecognized request argument" in text:
        reason = "unknown_parameter"
    elif "unsupported_parameter" in text:
        reason = "unsupported_parameter"
    elif http in (None, 400, 404, 422) and re.search(
        r"\b(?:unsupported_model|model_not_supported|requested model is not supported)\b", text
    ):
        return dict(out, reason="unsupported_model")
    elif param and ("not supported" in text or "unsupported" in text):
        reason = "unsupported_parameter"
    else:
        if http == 429:
            reason = "rate_limit"
        elif http in (401, 403):
            reason = "authentication"
        elif http in (408, 504) or "timed out" in text or "timeout" in text:
            reason = "timeout"
        elif http == 413 or "context_length_exceeded" in text:
            reason = "request_too_large"
        elif http and http >= 500:
            reason = "upstream"
        elif http and http >= 400:
            reason = "invalid_request"
        elif "os error 10054" in text or "econnreset" in text:
            reason = "connection_reset"
        elif "connection" in text:
            reason = "connection_error"
        elif "session" in text and "locked" in text:
            reason = "session_locked"
        else:
            reason = "unknown"
        return dict(out, reason=reason)
    if param:
        out["parameter"] = param[1]
    return dict(out, reason=reason)


def model_label(value):
    if (
        isinstance(value, str)
        and len(value) <= 100
        and re.fullmatch(r"[A-Za-z0-9_:/.-]+(?: [A-Za-z0-9_:/.-]+)*", value)
    ):
        return value
    return None


def _number(value):
    return value if type(value) is int and value >= 0 else None


def _host_events(path, session, windows):
    from .core import digest
    from .observe import _events

    model = None
    starts, ends = zip(*sorted(windows))
    kinds = ('"session.model_change"', '"session.error"', '"subagent.failed"', '"errorOccurred"')
    for kind, stamp, data, child in _events(path, contains=kinds):
        ts = stamp.timestamp()
        if kind == "session.model_change" and not child:
            model = model_label(data.get("newModel"))
            continue
        index = bisect_right(starts, ts) - 1
        if index < 0 or ts >= ends[index]:
            continue
        if kind == "hook.start" and data.get("hookType") == "errorOccurred":
            # A recoverable model event can precede either success or a terminal error.
            args = data.get("input")
            key = data.get("hookInvocationId")
            if (
                not isinstance(args, dict)
                or args.get("errorContext") != "model_call"
                or args.get("recoverable") is not True
                or not isinstance(key, str)
                or not key
                or not isinstance(args.get("error"), dict)
            ):
                continue
            rid = digest(session + "\0hook\0" + key)
            yield (
                rid,
                ts,
                json.dumps(
                    {
                        "actor": "host_worker" if child else "host_parent",
                        "status": "recoverable",
                        "route": None if child else model,
                        "failure": diagnose(args["error"].get("message")),
                    }
                ),
            )
            continue
        if kind == "subagent.failed":
            # Child session.error mirrors this terminal event. The dispatch ID
            # is the same one used in shadows, even when enrollment was delayed.
            key = data.get("toolCallId")
            if not isinstance(key, str) or not key:
                continue
            rid = digest(session + "\0" + key)
            actor = "host_worker"
            error = data.get("error")
            route = model_label(data.get("model"))
        elif kind == "session.error" and not child:
            rid = digest(session + "\0parent\0" + stamp.isoformat())
            actor = "host_parent"
            error = data.get("message")
            route = model_label(data.get("model")) or model
        else:
            continue
        info = {
            "status": "failed",
            "route": route,
            "ms": _number(data.get("durationMs")),
            "failure": diagnose(error, data.get("statusCode"), host=True),
        }
        yield rid, ts, json.dumps(dict(actor=actor, **info))


def cli_failure(folder, session, event):
    """Keep classified agent failures only. Repeated waits are not new failures."""
    import time

    from .core import Store, digest
    from .shadow import _eligible, dispatched
    from .tool_info import arguments

    failures = {}
    interrupted = False
    if event.get("hook_event_name") == "PostToolUseFailure":
        if event.get("tool_name") == "Agent":
            from .hosts import _dispatch_ticket

            if ticket := _dispatch_ticket(arguments(event.get("tool_input"))):
                dispatched(folder, session, ticket, event.get("tool_use_id"))
            interrupted = event.get("is_interrupt") is True
            failures[event.get("tool_use_id")] = ("" if interrupted else event.get("error"), None)
    else:
        states = arguments(event.get("tool_response")).get("status")
        if isinstance(states, dict):
            for child, state in states.items():
                if not isinstance(state, dict):
                    continue
                if state.get("errored"):
                    failures[child] = (state["errored"], None)
                elif state.get("completed") in ("denied", "unavailable"):
                    failures[child] = (None, state["completed"])
    if not failures:
        return
    store = Store(folder)
    active = _eligible(store, session)
    with store.db() as db:
        linked = db.execute("SELECT 1 FROM sqlite_master WHERE name='cli_agents'").fetchone()
        for key, (message, outcome) in failures.items():
            if not isinstance(key, str) or not key:
                continue
            identity = digest(session + "\0" + key)
            link = (
                linked
                and db.execute(
                    "SELECT dispatch,replacement FROM cli_agents WHERE id=?", (identity,)
                ).fetchone()
            )
            if outcome:
                if link:
                    _record_outcome(db, identity, *link, outcome)
                continue
            # A previous turn's worker can finish during an unrelated prompt.
            if not isinstance(message, str) or (not active and not link):
                continue
            data = {"actor": "host_worker", "status": "interrupted" if interrupted else "failed"}
            if not interrupted:
                data["failure"] = diagnose(message, host=True)
            if link:
                data.update(dispatch_key=link[0], replacement=bool(link[1]))
            _store_failure(db, identity, data, time.time())


def worker_outcome(folder, session, ticket, call, outcome, tokens=None):
    """Resolve the Claude worker through its registered ticket."""
    from .core import Store, digest

    if not isinstance(call, str) or not call or outcome not in ("denied", "unavailable"):
        return
    key = digest(ticket)
    with Store(folder).db() as db:
        receipt = db.execute(
            """SELECT original FROM ticket_dispatches WHERE session=? AND (original=? OR replacement=?)""",
            (session, key, key),
        ).fetchone()
        if not receipt:
            return
        _record_outcome(
            db,
            digest(session + "\0" + call),
            digest(receipt[0]),
            receipt[0] != key,
            outcome,
            tokens,
        )


def _record_outcome(db, identity, dispatch, replacement, outcome, tokens=None):
    """An exact failure receipt is evidence for one registered attempt only."""
    import time

    if db.execute(
        """SELECT 1 FROM runs WHERE json_extract(data,'$.dispatch_key')=?
           AND COALESCE(json_extract(data,'$.retried'),0)=?
           AND json_extract(data,'$.a.status')='ok'""",
        (dispatch, replacement),
    ).fetchone():
        return
    now = time.time()
    data = {
        "actor": "host_worker",
        "dispatch_key": dispatch,
        "replacement": bool(replacement),
        "status": "interrupted" if outcome == "denied" else "unavailable",
    }
    if _number(tokens) is not None:
        data.update(observed_tokens=tokens, token_source="claude_host")
    _store_failure(db, identity, data, now)
    # Rotation precedes the new worker's claim. The original may reply during that gap.
    db.execute(
        """UPDATE runs SET data=json_set(data,'$.native_finished',?)
        WHERE json_extract(data,'$.stage')='running'
          AND json_extract(data,'$.dispatch_key')=?
          AND (json_extract(data,'$.recovery_ts') IS NOT NULL)=?
          AND json_extract(data,'$.native_finished') IS NULL""",
        (now, dispatch, replacement),
    )


def _store_failure(db, identity, data, now):
    db.execute("CREATE TABLE IF NOT EXISTS host_failures(id TEXT PRIMARY KEY,ts REAL,data TEXT)")
    db.execute(
        """INSERT INTO host_failures VALUES(?,?,?) ON CONFLICT(id) DO UPDATE
        SET data=json_patch(host_failures.data,excluded.data)
        WHERE json_extract(host_failures.data,'$.dispatch_key') IS NULL
        AND json_extract(excluded.data,'$.dispatch_key') IS NOT NULL""",
        (identity, now, json.dumps(data)),
    )


def collect_host(store, root, cutoff):
    """Import only enrolled turns, off the prompt and tool paths. No raw event storage."""
    from .shadow import _session

    with store.db() as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        windows = []
        if root and "pair_sessions" in tables and not (store.folder / "paused").exists():
            windows = db.execute(
                """SELECT session, n.ts, NULL FROM pair_sessions
                JOIN nudges n ON n.id=turn WHERE n.reason='eligible' AND n.ts>=?""",
                (cutoff,),
            ).fetchall()
            if "host_windows" in tables:
                windows += db.execute(
                    "SELECT session,start,end FROM host_windows WHERE end>=?", (cutoff,)
                ).fetchall()
    # One log pass per session even if many prompts arrived between reports.
    grouped = defaultdict(list)
    for session, start, end in windows:
        grouped[session].append((start, end or float("inf")))
    for session, spans in grouped.items():
        try:
            path = _session(Path(root), session)
            if not path:
                continue
            items = list(_host_events(path, session, spans))
        except (OSError, ValueError, TypeError, OverflowError, AttributeError):
            continue
        with store.db() as db:
            if items:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS host_failures(id TEXT PRIMARY KEY,ts REAL,data TEXT)"
                )
                db.executemany("INSERT OR IGNORE INTO host_failures VALUES(?,?,?)", items)
            if "host_windows" in tables:
                db.executemany(
                    "DELETE FROM host_windows WHERE session=? AND start=?",
                    [(session, start) for start, end in spans if end != float("inf")],
                )
    with store.db() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='host_failures'").fetchone():
            return {}
        return {
            rid: dict(ts=ts, **json.loads(data))
            for rid, ts, data in db.execute(
                "SELECT id,ts,data FROM host_failures WHERE ts>=?", (cutoff,)
            )
        }


def _observed_tokens(arm):
    """Counters on non-successful attempts are evidence, never a bill or a matched total."""
    from .shadow_review import _tokens

    observed = _number(arm.get("observed_tokens"))
    source = arm.get("token_source")
    if observed is not None and source in ("claude_host", "codex_turn"):
        return observed, source
    if "known_tokens" in arm:
        known = _number(arm["known_tokens"])
        if known is not None and _number(arm.get("usage_calls")):
            return known, "review_calls"
        return None, None
    total = _tokens(arm)
    if total is None:
        return None, None
    return total, "host_total" if _number(
        arm.get("host_total_tokens")
    ) is not None else "input_output"


def _execution(ts, actor, arm, route=None, *, direct=False):
    status = arm["status"]
    detail = arm.get("failure") or {}
    if not detail and re.fullmatch(r"http_[45]\d\d", status):
        detail = diagnose("", int(status[-3:]))
    reason = (
        detail.get("reason") or arm.get("format_reason") or arm.get("connection_reason") or status
    )
    if status == "ok":
        group = "success"
        reason = None
    elif status == "recoverable":
        group = "recoverable"
    elif status in ("cancelled", "skipped", "expired", "stale", "interrupted"):
        group = "interrupted"
    elif reason in (
        "deprecated_parameter",
        "unknown_parameter",
        "unsupported_parameter",
        "unsupported_model",
    ):
        group = "compatibility"
    elif status in (
        "invalid",
        "unparsed",
        "unavailable",
        "invalid_schema",
        "output_limit",
        "invalid_action",
        "incomplete",
        "oversized",
    ):
        group = "delivery"
    elif status in ("missing_key", "internal_error", "missing_brief"):
        group = "local"
    else:
        group = "execution"
    tokens, source = _observed_tokens(arm) if group != "success" else (None, None)
    return {
        "ts": ts,
        "actor": actor,
        "observed_tokens": tokens,
        "token_source": source,
        "anchor_error": arm.get("anchor_error"),
        "repeated_action": arm.get("repeated_action"),
        "route": route or arm.get("route"),
        "model": arm.get("model"),
        "status": status,
        "group": group,
        "reason": reason,
        "parameter": detail.get("parameter"),
        "http": detail.get("http"),
        "outer_http": detail.get("outer_http"),
        "ms": _number(arm.get("ms")),
        "calls": arm.get("calls"),
        "retries": detail.get("retries", int(bool(arm.get("retry_reason"))) if direct else None),
        "retry_wait_ms": detail.get("retry_wait_ms", 0 if direct else None),
        "retry_ms": arm.get("retry_ms"),
        "retry_reason": arm.get("retry_reason"),
        "redispatches": None if actor.startswith("host_") else 0,
        "pair_id": None,
        "before_recovery_ms": None,
        "resume_ms": None,
        "invalid_submissions": None,
        "replacements": arm.get("replacements"),
        "json_error": arm.get("json_error"),
        "finish_reason": arm.get("finish_reason"),
        "request_id": arm.get("request_id"),
        "request_time": arm.get("request_time"),
        "retry_of_id": arm.get("retry_of_id"),
        "retry_of_time": arm.get("retry_of_time"),
    }


def executions(runs, background, host=None):
    """One terminal execution per actor. Tool steps are not retries."""
    host = dict(host or {})
    rows = []
    # Failed first attempts remain visible beside a successful replacement.
    attempts = defaultdict(list)
    for key, failure in host.items():
        if tag := failure.get("dispatch_key"):
            attempts[tag].append(key)
    projected = {r["id"] for r in background if r.get("cli_pair")}
    for r in [*(r for r in runs if not r.get("cli_pair") or r["id"] not in projected), *background]:
        if r.get("fixture") or r.get("source") == "replay":
            continue
        first = len(rows)
        a, b = r.get("a") or {}, r.get("b") or {}
        if r.get("cli_pair") and r.get("stage") == "expired" and not a.get("status"):
            a = {"status": "expired"}
        linked = attempts.get(r.get("dispatch_key"), ())
        for key in linked:
            if key not in host:
                continue
            failure = host.pop(key)
            if a.get("status") in ("expired", "interrupted") and failure.get("replacement") == bool(
                r.get("retried")
            ):
                # Time to recovery is not worker execution time.
                a = failure
            else:
                rows.append(_execution(failure["ts"], failure["actor"], failure))
        if a.get("status") and r.get("source") != "parent":
            api = r.get("mode") == "api"
            extra = host.pop(r.get("id"), {})
            entry = _execution(
                r["ts"],
                "baseline" if api else "native",
                {**extra, **a},
                None if r.get("choice_withdrawn") else r.get("worker_choice") or r.get("baseline"),
                direct=api,
            )
            entry["redispatches"] = int(bool(r.get("retried")))
            entry["invalid_submissions"] = r.get("invalid_submissions")
            if issued := r.get("recovery_ts"):
                start = r.get("assignment_ts") or r["ts"]
                entry["before_recovery_ms"] = round(1000 * max(0, issued - start))
                if resumed := r.get("resumed_ts"):
                    entry["resume_ms"] = round(1000 * max(0, resumed - issued))
            rows.append(entry)
        if b.get("status"):
            rows.append(_execution(r["ts"], "candidate", b, r.get("service"), direct=True))
        for role in ("judge", "audit"):
            if r.get(role + "_status"):
                arm = {
                    key[len(role) + 1 :]: v for key, v in r.items() if key.startswith(role + "_")
                }
                entry = _execution(r["ts"], role, arm, direct=True)
                if arm.get("calls"):
                    entry["retries"] = arm["calls"] - 1
                rows.append(entry)
        if re.fullmatch("[0-9a-f]{12,64}", str(r.get("id"))):
            for entry in rows[first:]:
                entry["pair_id"] = str(r["id"])[:12]
    for item in host.values():
        rows.append(_execution(item["ts"], item["actor"], item))
    return sorted(rows, key=lambda r: r["ts"], reverse=True)


def summarize(rows):
    result = {}
    for actor in sorted({r["actor"] for r in rows}):
        group = [r for r in rows if r["actor"] == actor]
        failed = [r for r in group if r["group"] not in ("success", "interrupted", "recoverable")]

        def total(key, source=group):
            values = [r[key] for r in source if r[key] is not None]
            return sum(values) if values else None

        usage = {}
        for row in group:
            if row["observed_tokens"] is not None:
                meter = usage.setdefault(row["token_source"], {"attempts": 0, "tokens": 0})
                meter["attempts"] += 1
                meter["tokens"] += row["observed_tokens"]
        result[actor] = {
            "non_success_tokens": usage,
            "successes": None
            if actor.startswith("host_")
            else sum(r["group"] == "success" for r in group),
            "failures": len(failed),
            "recoverable": sum(r["group"] == "recoverable" for r in group),
            "recoverable_reasons": dict(
                Counter(r["reason"] for r in group if r["group"] == "recoverable")
            ),
            "interrupted": sum(r["group"] == "interrupted" for r in group),
            "compatibility": sum(r["group"] == "compatibility" for r in group),
            "reasons": dict(Counter(r["reason"] for r in failed)),
            "parameters": dict(Counter(r["parameter"] for r in failed if r["parameter"])),
            "retries": total("retries"),
            "retry_counts_known": sum(r["retries"] is not None for r in group),
            "retry_wait_ms": total("retry_wait_ms"),
            "retry_ms": total("retry_ms"),
            "retry_reasons": dict(Counter(r["retry_reason"] for r in group if r["retry_reason"])),
            "failed_ms": total("ms", failed),
            "failed_ms_known": sum(r["ms"] is not None for r in failed),
            "redispatches": total("redispatches"),
        }
    return result
