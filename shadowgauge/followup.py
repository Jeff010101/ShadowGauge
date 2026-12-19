"""Local observations after delivery. Never infer correctness or causality from later edits."""

import os
from collections import Counter
from pathlib import Path

from .core import digest, snapshot
from .tool_info import arguments, exit_code, validation


def _name(path):
    return digest(os.path.normcase(path))


def _text(value):
    return digest(value.replace("\r\n", "\n") if value is not None else None)


def register(db, rid, base, chosen):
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
            (_name(name), _text(base.get(name)), _text(text), rid, *owner)
            for name, text in chosen.items()
            if _text(base.get(name)) != _text(text)
        ],
    )


def _activity(events, since, root):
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
                    paths.update(edit_paths(data, root))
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
    kind, paths, checks = _activity(events, since, Path(cfg["root"]))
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
            name: info
            for name in paths
            if (
                info := db.execute(
                    "SELECT unit, original, accepted FROM adopted_files WHERE path=? AND turn<>?",
                    (_name(name), turn),
                ).fetchone()
            )
        }
    if not tracked:
        return
    # All paths were previously adopted. Recheck current scope before reading again.
    after = snapshot(cfg, list(tracked), verification=True)
    with store.db() as db:
        for name, (rid, original, accepted) in tracked.items():
            now = _text(after[name])
            if not db.execute(
                "SELECT 1 FROM adopted_files WHERE path=? AND unit=?", (_name(name), rid)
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
