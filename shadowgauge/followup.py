"""Local observations after delivery. Never infer correctness or causality from later edits."""

import os
from collections import Counter

from .checkouts import Checkouts, OutsideCheckout, location
from .core import IgnoredFile, digest, snapshot
from .tool_info import arguments, exit_code, validation


def skip_reason(error):
    if isinstance(error, OutsideCheckout):
        return "outside_checkout"
    if isinstance(error, IgnoredFile):
        return "git_ignored"
    if isinstance(error, FileNotFoundError):
        return "missing_file"
    return "unavailable_or_out_of_scope"


def skipped(folder, session, source, reason):
    """Count skipped hook events without creating a comparison or keeping a path."""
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
                WHERE session=? AND turn IS NOT NULL
                ON CONFLICT(turn,source,reason) DO UPDATE SET count=count+1""",
                (source, reason, session),
            )
    except sqlite3.Error:
        pass


def skip_counts(store, since):
    with store.db() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='hook_skips'").fetchone():
            return {}
        return dict(
            db.execute(
                """SELECT s.source||'_'||s.reason,sum(s.count) FROM hook_skips s
                   JOIN nudges n ON s.turn=n.id WHERE n.ts>=? GROUP BY s.source,s.reason""",
                (since,),
            )
        )


def _name(path, tree=""):
    return digest((tree + "\0" if tree else "") + os.path.normcase(path))


def _text(value):
    return digest(value.replace("\r\n", "\n") if value is not None else None)


def register(db, rid, base, chosen, unit=None):
    """Keep only the most recent verified adoption per path, outside the replay cache."""
    owner = db.execute("SELECT session,turn FROM units WHERE id=?", (rid,)).fetchone()
    if not owner:
        return
    db.execute("""CREATE TABLE IF NOT EXISTS adopted_files(
        path TEXT PRIMARY KEY, original TEXT, accepted TEXT, unit TEXT, session TEXT, turn TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS adopted_by_session ON adopted_files(session,turn)")
    db.executemany(
        "INSERT OR REPLACE INTO adopted_files VALUES(?,?,?,?,?,?)",
        [
            (_name(path, key), _text(base.get(name)), _text(text), rid, *owner)
            for name, text in chosen.items()
            for key, path in [location(unit or {}, name)]
            if _text(base.get(name)) != _text(text)
        ],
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
    with store.db() as db:
        db.execute("CREATE TABLE IF NOT EXISTS turn_activity(turn TEXT PRIMARY KEY, kind TEXT)")
        db.execute("INSERT OR REPLACE INTO turn_activity VALUES (?,?)", (turn, kind))
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='adopted_files'").fetchone():
            return
        # Only subsequent checks in the same chat, applied to the last adopted turn.
        if checks:
            db.execute(
                """UPDATE shadows SET data=json_set(data,'$.later_validation',?,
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
            if (
                info := db.execute(
                    "SELECT unit, original, accepted FROM adopted_files WHERE path=? AND turn<>?",
                    (_name(name, tree), turn),
                ).fetchone()
            )
        }
    if not tracked:
        return
    # All paths were previously adopted. Recheck current scope before reading again.
    after = {}
    for tree in {key for key, _ in tracked}:
        names = [name for key, name in tracked if key == tree]
        current = snapshot(trees.scope(tree), names, verification=True)
        after.update({(tree, name): value for name, value in current.items()})
    with store.db() as db:
        for (tree, name), (rid, original, accepted) in tracked.items():
            now = _text(after[tree, name])
            if not db.execute(
                "SELECT 1 FROM adopted_files WHERE path=? AND unit=?", (_name(name, tree), rid)
            ).fetchone():
                continue
            db.execute(
                """UPDATE shadows SET data=json_set(data,'$.followup_seen',1,
                '$.later_changed',max(coalesce(json_extract(data,'$.later_changed'),0),?),
                '$.later_restored',max(coalesce(json_extract(data,'$.later_restored'),0),?))
                WHERE id=? AND json_extract(data,'$.readback_ts')<?""",
                (int(now != accepted), int(now == original), rid, since),
            )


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
