"""Local observations after delivery. Never infer correctness or causality from later edits."""

import json
import os
import re
from collections import Counter
from pathlib import Path

from .checkouts import Checkouts, OutsideCheckout, location
from .core import IgnoredFile, SensitiveSource, digest, snapshot
from .tool_info import arguments, exit_code, validation


def skip_reason(error):
    if isinstance(error, ChildProcessError):
        return "launch_failed"
    if isinstance(error, OutsideCheckout):
        return "outside_checkout"
    if isinstance(error, SensitiveSource):
        return "sensitive_source"
    if isinstance(error, IgnoredFile):
        return "git_ignored"
    if isinstance(error, FileNotFoundError):
        return "missing_file"
    return "unavailable_or_out_of_scope"


def skipped(folder, session, source, reason, *, turn=None):
    """Count skipped hook or preparation events without creating a comparison or keeping a path."""
    import sqlite3
    from contextlib import closing

    path = folder / "metrics.sqlite"
    if not path.is_file():
        return
    try:
        with closing(sqlite3.connect(path, timeout=0.1)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS hook_skips(
                turn TEXT, source TEXT, reason TEXT, count INTEGER, PRIMARY KEY(turn,source,reason))""")
            db.execute(
                """INSERT INTO hook_skips SELECT turn,?,?,1 FROM pair_sessions
                WHERE (session=? OR turn=?) AND turn IS NOT NULL
                ON CONFLICT(turn,source,reason) DO UPDATE SET count=count+1""",
                (source, reason, session, turn),
            )
    except sqlite3.Error:
        pass


def skip_counts(store, since, *, by_turn=None):
    """Count events and optionally index distinct observations per request."""
    counts = Counter()
    with store.db() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='hook_skips'").fetchone():
            return {}
        for turn, key, n in db.execute(
            """SELECT s.turn,s.source||'_'||s.reason,s.count FROM hook_skips s
               JOIN nudges n ON s.turn=n.id WHERE n.ts>=?""",
            (since,),
        ):
            counts[key] += n
            if by_turn is not None:
                by_turn.setdefault(turn, set()).add(key)
    return dict(counts)


def coverage(store, since, background, dispatches, nudges):
    from .shadow_review import funnel

    by_turn = {}
    events = skip_counts(store, since, by_turn=by_turn)
    requests = funnel(background, dispatches, nudges, activities(store, since), by_turn)
    return {"hook_skips": events, "requests": requests}


def _name(path, tree=""):
    return digest((tree + "\0" if tree else "") + os.path.normcase(path))


def _text(value):
    return digest(value.replace("\r\n", "\n") if value is not None else None)


def register(db, rid, base, chosen, unit=None):
    original = {k: _text(base.get(k)) for k in chosen}
    register_hashes(db, rid, original, {k: _text(v) for k, v in chosen.items()}, unit)


def register_hashes(db, rid, base, chosen, unit=None, *, cli=False):
    """A new readback supersedes the prior owner even if both proposals were identical."""
    owner = db.execute(
        "SELECT u.session,u.turn,coalesce(n.ts,u.ts) FROM units u LEFT JOIN nudges n ON n.id=u.turn WHERE u.id=?",
        (rid,),
    ).fetchone()
    if not owner:
        return
    db.execute("""CREATE TABLE IF NOT EXISTS adopted_files(
        path TEXT PRIMARY KEY, original TEXT, accepted TEXT, unit TEXT, session TEXT, turn TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS adopted_by_session ON adopted_files(session,turn)")
    session, turn, since = owner
    for name, accepted in chosen.items():
        if base[name] == accepted:
            continue
        key, path = location(unit or {}, name)
        target = _name(path, key)
        # A subsequent verified write is evidence even if no editor event was visible.
        if prior := _owner(db, target, session, turn):
            _revision(db, cli, prior, accepted, since)
        db.execute(
            "INSERT OR REPLACE INTO adopted_files VALUES(?,?,?,?,?,?)",
            (target, base[name], accepted, rid, session, turn),
        )


def sibling_write(db, rid, path, original, current):
    """Only a verified write in the same turn may advance a pending CLI edit."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='adopted_files'").fetchone():
        return False
    return (
        db.execute(
            """SELECT 1 FROM adopted_files f JOIN units u USING(session,turn)
           WHERE u.id=? AND f.unit<>u.id AND f.path=? AND f.original=? AND f.accepted=?""",
            (rid, _name(path), digest(original), digest(current)),
        ).fetchone()
        is not None
    )


def _owner(db, target, session, turn):
    return db.execute(
        "SELECT unit,original,accepted FROM adopted_files WHERE path=? AND session=? AND turn<>?",
        (target, session, turn),
    ).fetchone()


def _revision(db, cli, prior, now, since):
    rid, original, accepted = prior
    table = "runs" if cli else "shadows"
    db.execute(
        f"""UPDATE {table} SET data=json_set(data,'$.followup_seen',1,
        '$.later_changed',max(coalesce(json_extract(data,'$.later_changed'),0),?),
        '$.later_restored',max(coalesce(json_extract(data,'$.later_restored'),0),?))
        WHERE id=? AND json_extract(data,'$.readback_ts')<?""",
        (int(now != accepted), int(now == original), rid, since),
    )


def _activity(events, since, trees):
    from .handoff import EDIT_TOOLS, edit_paths

    paths, commands, checks = set(), set(), []
    kind = "no_observed_tools"
    for event, ts, data, child in events:
        if child or ts.timestamp() < since:
            continue
        call = data.get("toolCallId")
        if event == "tool.execution_start":
            name = data.get("toolName")
            if name in EDIT_TOOLS:
                kind = "editor_change"
                try:
                    for tree, names in trees.group(edit_paths(data)).items():
                        paths.update((tree, name) for name in names)
                except ValueError:
                    continue
            elif name in ("powershell", "bash"):
                if kind != "editor_change":
                    kind = "terminal_activity"
                if call and validation(arguments(data.get("arguments")).get("command")):
                    commands.add(call)
            elif kind == "no_observed_tools":
                kind = "other_tools"
        elif event == "tool.execution_complete" and call in commands:
            commands.remove(call)
            metrics = (data.get("toolTelemetry") or {}).get("metrics") or {}
            code = exit_code(metrics.get("exit_code"))
            if code is not None:
                checks.append(code == 0)
    return kind, paths, checks


def observe(store, cfg, session, turn, since, path):
    """Use the closing hook's existing log. Never re-run a command or scan the tree."""
    from .observe import _events

    if not path:
        return
    events = _events(
        path, since=since, contains=('"tool.execution_start"', '"tool.execution_complete"')
    )
    trees = Checkouts(cfg)
    kind, paths, checks = _activity(events, since, trees)
    _record(store, trees, session, turn, since, paths, checks, kind=kind)


def _codex_checks(event, since, completed):
    """Codex Bash hooks expose stdout only. Join this turn's commands to host exit headers."""
    from .observe import _seek_recent

    sid, turn, raw = (event.get(k) for k in ("session_id", "turn_id", "transcript_path"))
    if not all(isinstance(v, str) and v for v in (sid, turn, raw)):
        return []
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    path = Path(raw)
    if (
        not path.is_absolute()
        or path.resolve() != path
        or not path.is_relative_to((home / "sessions").resolve())
        or not path.name.startswith("rollout-")
        or not path.name.endswith(f"-{sid}.jsonl")
        or not path.is_file()
    ):
        return []
    checks, calls, active = [], set(), False
    with path.open("rb") as stream:
        _seek_recent(stream, since)
        for line in stream:
            if (
                b'"turn_context"' not in line
                and b'"function_call' not in line
                and b"<subagent_notification>" not in line
            ):
                continue
            try:
                record = json.loads(line)
                kind, data = record["type"], record["payload"]
            except (ValueError, KeyError, TypeError, RecursionError):
                continue
            if not isinstance(data, dict):
                continue
            if kind == "turn_context":
                active = data.get("turn_id") == turn
                calls.clear()
            if (
                active
                and kind == "response_item"
                and data.get("type") == "message"
                and data.get("role") == "user"
            ):
                for block in data.get("content") or []:
                    text = block.get("text") if isinstance(block, dict) else None
                    match = (
                        re.fullmatch(
                            r"\s*<subagent_notification>(.*)</subagent_notification>\s*",
                            text,
                            re.DOTALL,
                        )
                        if isinstance(text, str)
                        else None
                    )
                    if match:
                        note = arguments(match[1])
                        if (
                            isinstance(note.get("agent_path"), str)
                            and re.fullmatch("[a-f0-9-]{36}", note["agent_path"])
                            and isinstance(note.get("status"), dict)
                        ):
                            completed.setdefault(note["agent_path"], {}).update(note["status"])
            call = data.get("call_id")
            if not active or kind != "response_item" or not isinstance(call, str) or not call:
                continue
            if data.get("type") == "function_call" and data.get("name") == "exec_command":
                if validation(arguments(data.get("arguments")).get("cmd")):
                    calls.add(call)
            elif data.get("type") == "function_call_output" and call in calls:
                calls.remove(call)
                output = data.get("output")
                if not isinstance(output, str):
                    continue
                header = re.match(
                    r"Chunk ID: [a-zA-Z0-9]+\nWall time: [0-9.]+ seconds\n"
                    r"Process exited with code (\d+)\nOriginal token count: \d+\nOutput:",
                    output,
                )
                if header and header[1] not in ("126", "127"):
                    checks.append(header[1] == "0")
    return checks


def _claude_check(event):
    args = arguments(event.get("tool_input"))
    if args.get("run_in_background") or not validation(args.get("command")):
        return []
    if event.get("hook_event_name") == "PostToolUseFailure":
        if event.get("is_interrupt") is True:
            return []
        failure = re.match(r"^Exit code ([1-9]\d*)\b", str(event.get("error")))
        return [False] if failure and failure[1] not in ("126", "127") else []
    result = arguments(event.get("tool_response"))
    if result.get("interrupted") is not False or result.get("backgroundTaskId"):
        return []
    if result.get("hiddenRunFailure"):
        return [False]
    code = exit_code(result.get("exit_code"))
    if code is not None:
        return [] if code in (126, 127) else [code == 0]
    # Foreground Claude Bash completion, including the hidden test failure case above.
    return [True] if "stdout" in result and "stderr" in result else []


def cli_event(folder, cfg, session, event, edit=None):
    """Collect only observed later work. Never execute validation commands here."""
    from .core import Store
    from .handoff import edit_paths
    from .shadow import _eligible

    checks = []
    if not edit:
        if cfg["client"] == "claude" and event.get("tool_name") == "Bash":
            checks = _claude_check(event)
            if not checks:
                return
        elif cfg["client"] != "codex" or event.get("hook_event_name") != "Stop":
            return
    trees = Checkouts(cfg)
    paths = []
    if edit:
        reply = event.get("tool_response")
        if edit["toolName"] == "apply_patch":
            if isinstance(reply, str):
                if not reply.startswith("Success. Updated the following files:"):
                    return
            elif exit_code(arguments(reply).get("exit_code")) != 0:
                return
        elif not isinstance(reply, dict) or reply.get("filePath") != edit["toolArgs"]["path"]:
            return
        groups, _ = trees.partition(edit_paths(edit))
        paths = [(k, n) for k, names in groups.items() for n in names]
        if not paths:
            return
    store = Store(folder)
    eligible = _eligible(store, session)
    if not eligible:
        return
    if not edit and not checks:
        completed = {}
        checks = _codex_checks(event, eligible[1], completed)
        if completed:
            from .native_usage import collect
            from .reliability import cli_failure

            cli_failure(folder, session, {"tool_response": {"status": completed}})
            collect(folder, "codex", event, completed)
    if paths or checks:
        _record(store, trees, session, *eligible, paths, checks, cli=True)


def _record(store, trees, session, turn, since, paths, checks, *, kind=None, cli=False):
    table = "runs" if cli else "shadows"
    with store.db() as db:
        if kind:
            db.execute("CREATE TABLE IF NOT EXISTS turn_activity(turn TEXT PRIMARY KEY, kind TEXT)")
            db.execute("INSERT OR REPLACE INTO turn_activity VALUES (?,?)", (turn, kind))
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='adopted_files'").fetchone():
            return
        # Only subsequent checks in the same chat, applied to the last adopted turn.
        if checks:
            db.execute(
                f"""UPDATE {table} SET data=json_set(data,'$.later_validation',?,
                '$.later_failure',max(coalesce(json_extract(data,'$.later_failure'),0),?))
                WHERE id IN (SELECT unit FROM adopted_files WHERE session=? AND turn<>?
                    AND turn=(SELECT turn FROM adopted_files WHERE session=? ORDER BY rowid DESC LIMIT 1))
                AND json_extract(data,'$.readback_ts')<?""",
                (
                    "pass" if checks[-1] else "fail",
                    int(not all(checks)),
                    session,
                    turn,
                    session,
                    since,
                ),
            )
        tracked = {
            (tree, name): info
            for tree, name in paths
            if (info := _owner(db, _name(name, tree), session, turn))
        }
    if not tracked:
        return
    # All paths were previously adopted. Recheck current scope before reading again.
    after = {}
    for tree in {key for key, _ in tracked}:
        names = [name for key, name in tracked if key == tree]
        try:
            current = snapshot(trees.scope(tree), names, verification=True)
        except (OSError, ValueError):
            continue
        after.update({(tree, name): value for name, value in current.items()})
    with store.db() as db:
        for (tree, name), value in after.items():
            prior = tracked[tree, name]
            if prior == _owner(db, _name(name, tree), session, turn):
                _revision(db, cli, prior, _text(value), since)


def activities(store, since):
    with store.db() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='turn_activity'").fetchone():
            return {}
        return dict(
            db.execute(
                "SELECT turn,kind FROM turn_activity JOIN nudges ON id=turn WHERE ts>=?", (since,)
            )
        )


def outcomes(rows):
    adopted = [r for r in rows if r.get("verified") and r.get("selected") in ("a", "b")]
    return {
        arm: dict(
            Counter(
                key
                for r in adopted
                if r["selected"] == arm
                for key in (
                    "verified",
                    "followup_seen",
                    "later_changed",
                    "later_restored",
                    "later_validation",
                    "later_failure",
                )
                if r.get(key)
            )
        )
        for arm in "ab"
    }
