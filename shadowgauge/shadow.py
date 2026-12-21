"""Independent evaluation of ordinary Copilot tasks. No model or log work in the hook."""

import datetime as dt
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, suppress
from pathlib import Path

from .integrations import load, sha


def launch(folder, cfg, session, args, *, unit_id=None):
    """Start a separate, pipe-independent observer. Arguments carry only digests."""
    prompt = args.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return
    if "shadowgauge" in str(args.get("agent_type", "")).lower() or re.search(
        r"Ticket [a-f0-9]{32}\.", prompt
    ):
        return
    if unit_id:
        return spawn(folder, cfg, "shadow-run", session, unit_id, str(time.time()), "--enrolled")
    return spawn(folder, cfg, "shadow-run", session, sha(prompt.encode()), str(time.time()))


def spawn(folder, cfg, *args):
    entry = Path(sys.argv[0]).resolve()
    if entry != Path(cfg["entry"]) or not entry.is_file():
        return False
    flags = (
        {"creationflags": subprocess.CREATE_NO_WINDOW}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    subprocess.Popen(
        [
            sys.executable,
            "-I" if entry.suffix == ".pyz" else "-E",
            str(entry),
            args[0],
            str(folder),
            *args[1:],
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        **flags,
    )
    return True


def dispatched(folder, session, ticket=None, child=None):
    """Count logical delegations, including launches that never produced a record."""
    path = folder / "metrics.sqlite"
    if not path.is_file():
        return
    with closing(sqlite3.connect(path, timeout=0.25)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS shadow_counts(
            turn TEXT PRIMARY KEY, ts REAL, count INTEGER)""")
        db.execute("BEGIN IMMEDIATE")
        current = db.execute(
            "SELECT turn FROM pair_sessions WHERE session=?", (session,)
        ).fetchone()
        turn = current[0] if current else None
        if (
            ticket
            and db.execute("SELECT 1 FROM sqlite_master WHERE name='ticket_dispatches'").fetchone()
        ):
            from .core import TTL, digest

            key = digest(ticket)
            receipt = db.execute(
                """SELECT original,seen,session,turn FROM ticket_dispatches
                WHERE original=? OR replacement=?""",
                (key, key),
            ).fetchone()
            if receipt:
                original, seen, owner, turn = receipt
                if owner != session:
                    return
                if isinstance(child, str) and child:
                    # A wait or notification may arrive after the ticket has rotated.
                    db.execute("""CREATE TABLE IF NOT EXISTS cli_agents(
                        id TEXT PRIMARY KEY, dispatch TEXT, replacement INTEGER, ts REAL)""")
                    db.execute("DELETE FROM cli_agents WHERE ts<?", (time.time() - TTL,))
                    db.execute(
                        "INSERT OR IGNORE INTO cli_agents VALUES(?,?,?,?)",
                        (
                            digest(session + "\0" + child),
                            digest(original),
                            original != key,
                            time.time(),
                        ),
                    )
                if seen:
                    return
                db.execute("UPDATE ticket_dispatches SET seen=1 WHERE original=?", (original,))
        if not turn:
            return
        db.execute(
            """INSERT INTO shadow_counts VALUES(?, ?, 1)
            ON CONFLICT(turn) DO UPDATE SET count=count+1""",
            (turn, time.time()),
        )
        return True


def counts(store, since):
    with store.db() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='shadow_counts'").fetchone():
            return {}
        return dict(db.execute("SELECT turn,count FROM shadow_counts WHERE ts>=?", (since,)))


def records(store, since, runs=()):
    from .cli_pairs import observation

    rows = [observation(r) for r in runs if r.get("cli_pair") and r["ts"] >= since]
    with store.db() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='shadows'").fetchone():
            return rows
        rows.extend(
            json.loads(r[0])
            for r in db.execute("SELECT data FROM shadows WHERE ts>=? ORDER BY ts DESC", (since,))
        )
    return sorted(rows, key=lambda r: r["ts"], reverse=True)


def _eligible(store, session):
    with closing(sqlite3.connect(store.path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(
            """SELECT n.id, n.ts FROM pair_sessions s JOIN nudges n ON n.id=s.turn
            WHERE s.session=? AND n.reason='eligible'""",
            (session,),
        ).fetchone()


def _claim(store, row, limit):
    """The session and host call ID identify a delegation, even for identical prompts."""
    with store.db() as db:
        db.execute("CREATE TABLE IF NOT EXISTS shadows (id TEXT PRIMARY KEY, ts REAL, data TEXT)")
        if db.execute("SELECT 1 FROM shadows WHERE id=?", (row["id"],)).fetchone():
            return False
        if limit and row["stage"] == "captured" and store.used_today(db) >= limit:
            row.update(stage="skipped", reason="budget")
        row["reserved"] = row["stage"] == "captured"
        db.execute("INSERT INTO shadows VALUES (?,?,?)", (row["id"], row["ts"], json.dumps(row)))
    return row["reserved"]


def _save(store, row):
    with store.db() as db:
        # An agentStop checkpoint may have arrived while B was running.
        db.execute(
            "UPDATE shadows SET data=json_patch(data,?) WHERE id=?", (json.dumps(row), row["id"])
        )


def _session(root, session, sid=None):
    from .observe import _first

    base = Path.home() / ".copilot" / "session-state"
    if sid and not re.fullmatch(r"[A-Za-z0-9_-]+", sid):
        return None
    paths = [base / sid / "events.jsonl"] if sid else base.glob("*/events.jsonl")
    for path in paths:
        if sha(path.parent.name.encode()) != session or path.resolve() != path:
            continue
        first = _first(path)
        if (
            isinstance(first, dict)
            and first.get("sessionId") == path.parent.name
            and Path((first.get("context") or {}).get("cwd", "")) == root
        ):
            return path
    return None


def _events(path, active, since=None):
    """Tail complete records, keeping a partial last line for the next poll."""
    from .context_report import agent_scope
    from .observe import _seek_recent

    with path.open("rb") as stream:
        if since is not None:
            _seek_recent(stream, since)
        while True:
            offset = stream.tell()
            line = stream.readline()
            if not line.endswith(b"\n"):
                if not active() or path.stat().st_size < offset:
                    break
                stream.seek(offset)
                time.sleep(0.4)
                continue
            try:
                event = json.loads(line)
                data = event.get("data") or {}
                if isinstance(data, dict):
                    yield (
                        event["type"],
                        dt.datetime.fromisoformat(event["timestamp"]).timestamp(),
                        data,
                        agent_scope(event),
                    )
            except (AttributeError, ValueError, TypeError, KeyError):
                continue


def _find(events, fingerprint, launch_ts, since, bound_session=None):
    from .tool_info import arguments

    calls = {}
    for kind, ts, data, agent in events:
        if ts < max(since, launch_ts - 10):
            continue
        key = data.get("toolCallId")
        if kind in ("abort", "session.shutdown") and not agent:
            return
        if bound_session:
            # Copilot can batch tool calls long before preToolUse runs. The hook
            # already bound this snapshot to a unique call in this session.
            if (
                not isinstance(key, str)
                or sha((bound_session + "\0" + key).encode()) != fingerprint
            ):
                continue
            if kind == "subagent.started" and agent:
                yield key, agent, ts, None
                return
            if kind in ("subagent.failed", "subagent.aborted", "subagent.cancelled") or (
                kind == "tool.execution_complete" and data.get("success") is False
            ):
                return
            continue
        if kind == "tool.execution_start" and not agent and data.get("toolName") == "task":
            args = arguments(data.get("arguments"))
            prompt = args.get("prompt")
            if (
                isinstance(key, str)
                and isinstance(prompt, str)
                and ts <= launch_ts + 1
                and sha(prompt.encode()) == fingerprint
                and args.get("agent_type") != "shadowgauge"
            ):
                calls[key] = (ts, prompt)
        if (
            kind == "subagent.started"
            and key in calls
            and agent
            and data.get("agentName") != "shadowgauge"
        ):
            yield key, agent, *calls.pop(key)


def _observe(events, key, agent, trace, progress, cfg=None):
    silent = turns = 0
    visible = None
    for kind, ts, data, child in events:
        if kind in ("abort", "session.shutdown") and (not child or child == agent):
            return "cancelled"
        if not child and kind == "user.message" and data.get("delivery") == "steering":
            from .continuous import _reason

            if _reason(data.get("content") or "", cfg) != "eligible":
                return "cancelled"
        if child != agent:
            continue
        # Count only complete turns of the matched child. A turn without
        # visible output is not evidence of a failed API call or a retry.
        if kind == "assistant.turn_start":
            visible = False
        elif visible is not None:
            if kind == "tool.execution_start" or (
                kind == "assistant.message" and str(data.get("content") or "").strip()
            ):
                visible = True
            elif kind == "assistant.turn_end":
                turns += 1
                silent += int(not visible)
                progress(turns, silent, ts)
                visible = None
        trace.feed(kind, data)
        if kind.startswith("subagent.") and data.get("toolCallId") == key:
            if kind == "subagent.completed":
                return "ok"
            if kind == "subagent.failed":
                return "failed"
            if kind in ("subagent.cancelled", "subagent.aborted"):
                return "cancelled"
    return "interrupted"


def _evaluate(store, cfg, row, prompt, events, key, child, active):
    from .core import digest
    from .handoff import get, publish, put
    from .shadow_agent import CONTRACT, agent, freeze, paired_checks, safe
    from .shadow_review import judge_pair
    from .shadow_trace import NativeTrace

    unit = get(store, row["id"]) if cfg.get("unified") else None
    try:
        if unit:
            # The native worker already has the shared brief. Keep its delivery hook
            # available even if the candidate's checkout check fails.
            put(store, row["id"], child=child)
            if unit.get("tree") or unit.get("mounts"):
                from .checkouts import Checkouts

                Checkouts(cfg).verify(unit)
                row["linked_worktree"] = True
            base = unit["base"]
            prompt = unit["task"]
            row.update(source="delegate", runtime="frozen")
            if unit.get("seed"):
                # Compare frozen inputs only within this request, never across sessions.
                row["brief_sha256"] = digest(
                    {k: unit.get(k) for k in ("opportunity", "task", "seed", "tree", "mounts")}
                )
            row.update(
                {
                    k: unit.get(k)
                    for k in (
                        "parent_model",
                        "worker_strategy",
                        "worker_choice",
                        "worker_suggested",
                    )
                }
            )
        else:
            if cfg.get("unified"):
                if prompt is None or "SG_FILES" in prompt or prompt.startswith(CONTRACT):
                    row.update(stage="skipped", reason="no_shared_snapshot", reserved=False)
                    return
                # Ordinary workers retain their tools. Only explicit, approved, unchanged
                # sources are visible to B and these comparisons never count as adoption.
                row.update(source="passive", runtime="observed", parity=False)
            base = freeze(cfg, prompt, row["ts"])
    except (OSError, ValueError):
        row.update(stage="skipped", reason="source_scope_or_drift", reserved=False)
        return
    trace = NativeTrace(cfg["root"], base)
    if not active():
        row.update(stage="cancelled", reserved=False)
        return
    row.update(stage="running", source_count=len(base), started=time.time())
    _save(store, row)
    with ThreadPoolExecutor(max_workers=1) as pool:
        cancelled = False

        def execute():
            result = agent(cfg, prompt, base, row["ts"], lambda: not cancelled and active())
            if unit and not cancelled:
                publish(store, row["id"], result)
            proposal = result.pop("content", None)
            if not cancelled:
                with suppress(sqlite3.Error):
                    _save(store, {"id": row["id"], "b": result})
            return result, proposal

        def progress(turns, silent, ts):
            # Only the background observer writes this checkpoint.
            with suppress(sqlite3.Error):
                _save(
                    store,
                    {
                        "id": row["id"],
                        "native_turns": turns,
                        "native_silent_turns": silent,
                        "last_native_turn": ts,
                    },
                )

        job = pool.submit(execute)
        with closing(events):
            native_status = _observe(events, key, child, trace, progress, cfg)
            cancelled = native_status != "ok"
        row["a"] = {**trace.metrics, "status": native_status}
        row["native_finished"] = time.time()
        row["stage"] = "collecting"
        _save(store, row)
        candidate, proposal = job.result()
    row["b"] = candidate
    row["native_files"] = len(trace.files)
    row["native_used_shell"] = trace.shell
    row["attribution_uncertain"] = trace.uncertain
    row["native_extra_sources"] = trace.extra_sources
    if native_status == "failed":
        row.update(stage="failed", reason="native_failed")
        return
    if native_status != "ok" or not active():
        row["stage"] = "cancelled"
        return
    if unit:
        from .handoff import finish

        return finish(store, cfg, row, trace, active)
    if not proposal:
        row.update(stage="failed", reason=candidate["status"])
        return
    native = {"files": trace.files, "answer": "" if trace.files else trace.answer}
    if proposal["files"]:
        proposal["answer"] = ""
    # Extra views do not invalidate a replayed edit. Never forward an answer based on
    # unknown sources, or any raw view/terminal results, to the reviewer.
    uncertain = trace.uncertain or ((trace.extra_sources or trace.shell) and not trace.files)
    if trace.shell and not uncertain:
        from .core import snapshot

        # Never attribute a shell write to this child. Only compare editor changes when
        # the entire scoped workspace still agrees with their replay.
        try:
            row["scope_verified"] = snapshot(cfg, list(base)) == trace.state
        except (OSError, ValueError):
            row["scope_verified"] = False
        uncertain = not row["scope_verified"]
    if uncertain or not (trace.files or trace.answer) or not safe(native):
        row.update(
            stage="unscored",
            reason="unverified_context" if uncertain else "missing_or_sensitive_output",
        )
        return
    row["comparable"] = row.get("source") != "passive" and not (
        trace.shell or trace.extra_sources or candidate.get("extra_sources")
    )
    row["stage"] = "reviewing"
    _save(store, row)
    tests = (
        paired_checks(base, trace.files, proposal["files"])
        if trace.files or proposal["files"]
        else {}
    )
    row["tests"] = tests
    judge_pair(cfg, row, prompt, base, native, proposal, active)


def run(folder, session, fingerprint, launch_ts, *, enrolled=False):
    from .continuous import delegation_reason
    from .core import Store

    cfg = load(folder)
    if not cfg.get("shadow") or not cfg.get("paired") or cfg["client"] != "vscode":
        return
    if enrolled and not cfg.get("unified"):
        return
    store = Store(folder)

    def active():
        return (
            not (folder / "paused").exists()
            and load(folder)["backup"] == cfg["backup"]
            and bool(_eligible(store, session))
        )

    eligible = _eligible(store, session)
    if not eligible or not active():
        return
    tag, since = eligible
    path = _session(Path(cfg["root"]), session)
    if not path:
        return
    # A dispatch that never starts must not launch a paid request. There is no agent time cap.
    searching = True

    def following():
        # A dead client cannot emit completion. Use the existing private-data inactivity TTL.
        from .core import TTL

        if time.time() - path.stat().st_mtime > TTL:
            return False
        # A queued parallel task can wait behind other agents. A bound call ID
        # stays unambiguous even when the original turn has already moved on.
        return active() and (enrolled or not searching or time.time() - launch_ts < 60)

    with closing(_events(path, following, launch_ts - 10)) as events:
        for key, child, ts, prompt in _find(
            events,
            fingerprint,
            launch_ts,
            since if since <= launch_ts else launch_ts - 10,
            bound_session=session if enrolled else None,
        ):
            row = {
                "id": sha((session + "\0" + key).encode()),
                "ts": ts,
                "opportunity": tag,
                "stage": "captured",
            }
            task = prompt
            unit = None
            if cfg.get("unified"):
                from .handoff import get

                unit = get(store, row["id"])
                if unit:
                    task = unit["task"]
                    row["opportunity"] = unit.get("opportunity", tag)
                elif enrolled or since > launch_ts:
                    continue  # No proof the earlier dispatch was eligible.
            reason = delegation_reason(
                task, cfg=cfg, frozen=bool(unit and unit.get("source") == "delegate")
            )
            if reason != "eligible" or (
                cfg.get("max_task_bytes") and len(task.encode()) > cfg["max_task_bytes"]
            ):
                row.update(
                    stage="skipped", reason=reason if reason != "eligible" else "task_budget"
                )
            if _claim(store, row, cfg["limit"]):
                break
            if row["stage"] == "skipped":
                return
        else:
            return
        searching = False
        try:
            _evaluate(store, cfg, row, prompt, events, key, child, active)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, sqlite3.Error):
            row.update(stage="failed", reason="observer_error")
        finally:
            row["finished"] = time.time()
            _save(store, row)
