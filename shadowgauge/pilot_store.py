"""Per-worktree trial ledger. Never persist a prompt, draft, capability or path here."""

import contextlib
import json
import secrets
import sqlite3
import time
from pathlib import Path

from .core import digest, snapshot


def policy(cfg):
    b = cfg["b"]
    return (
        cfg["strategy"]
        + "-"
        + digest(
            {
                k: cfg.get(k)
                for k in (
                    "allow",
                    "max_task_bytes",
                    "max_source_bytes",
                    "limit",
                    "budget",
                    "wait",
                    "strategy",
                )
            }
            | {
                "service": b["url"],
                "model": b["model"],
                "tokens": b.get("max_tokens"),
                "timeout": b["timeout"],
                "revision": 2,
            }
        )[:10]
    )


@contextlib.contextmanager
def ledger(folder):
    with (
        contextlib.closing(sqlite3.connect(Path(folder) / "pilot.sqlite", timeout=0.4)) as db,
        db,
    ):
        db.row_factory = sqlite3.Row
        db.executescript("""
        CREATE TABLE IF NOT EXISTS sessions (
            session TEXT PRIMARY KEY, started REAL NOT NULL, mode TEXT, arm TEXT, policy TEXT,
            category TEXT, status TEXT, capability TEXT UNIQUE, quality TEXT DEFAULT 'unknown',
            hook_ms INTEGER, requested TEXT);
        CREATE TABLE IF NOT EXISTS calls (
            id TEXT PRIMARY KEY, session TEXT, started REAL, stamp TEXT, kind TEXT,
            data TEXT, expected TEXT, UNIQUE(session,stamp));
        CREATE TABLE IF NOT EXISTS checks (session TEXT, source TEXT, result TEXT, PRIMARY KEY(session,source));
        CREATE TABLE IF NOT EXISTS proposals (id TEXT PRIMARY KEY, hashes TEXT);
        CREATE INDEX IF NOT EXISTS call_time ON calls(started);
        CREATE TABLE IF NOT EXISTS traces (session TEXT PRIMARY KEY, started REAL, data TEXT);
        """)
        db.execute("BEGIN IMMEDIATE")
        yield db


def assign(folder, cfg, sid, category, skip):
    key, mode = digest(sid), cfg["pilot"]
    version = policy(cfg)
    with ledger(folder) as db:
        if db.execute("SELECT 1 FROM sessions WHERE session=?", (key,)).fetchone():
            return None
        arm = mode if mode != "compare" else "unassigned"
        if skip:
            arm = "unassigned"
        elif mode == "compare":
            # Randomize in blocks of two. Never use observed outcomes to assign.
            delta = db.execute(
                """SELECT coalesce(sum((arm='native')-(arm='hybrid')),0)
                FROM sessions WHERE mode='compare' AND policy=?""",
                (version,),
            ).fetchone()[0]
            arm = (
                ("hybrid" if delta > 0 else "native")
                if delta
                else secrets.choice(("native", "hybrid"))
            )
        cap = secrets.token_hex(16) if arm == "hybrid" else None
        db.execute(
            """INSERT INTO sessions
            (session,started,mode,arm,policy,category,status,capability,requested)
            VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                key,
                time.time(),
                mode,
                arm,
                version,
                category,
                skip or ("starting" if cap else arm),
                digest(cap) if cap else None,
                cfg["b"]["model"],
            ),
        )
        return cap


def revoke(folder, sid):
    with ledger(folder) as db:
        db.execute("UPDATE sessions SET capability=NULL WHERE session=?", (digest(sid),))


def finish(folder, sid, status, ms):
    with ledger(folder) as db:
        db.execute(
            "UPDATE sessions SET status=?,hook_ms=? WHERE session=?",
            (status, ms, digest(sid)),
        )


def utc_day():
    return int(time.time() // 86400) * 86400


def enabled(db, folder, cfg, cap):
    if (folder / "paused").exists() or not (folder / "settings.json").is_file():
        raise ValueError("paused")
    if not isinstance(cap, str) or len(cap) != 32:
        raise ValueError("no_session")
    row = db.execute(
        """SELECT session FROM sessions WHERE capability=? AND arm='hybrid'
        AND policy=? AND mode=? AND started>=?""",
        (digest(cap), policy(cfg), cfg["pilot"], time.time() - 86400),
    ).fetchone()
    if not row:
        raise ValueError("no_session")
    return row[0]


def reserve(folder, cfg, cap, kind, stamp):
    with ledger(folder) as db:
        key = enabled(db, folder, cfg, cap)
        if db.execute("SELECT 1 FROM calls WHERE session=? AND stamp=?", (key, stamp)).fetchone():
            raise ValueError("duplicate")
        if (
            cfg["limit"]
            and db.execute("SELECT count(*) FROM calls WHERE started>=?", (utc_day(),)).fetchone()[
                0
            ]
            >= cfg["limit"]
        ):
            raise ValueError("limit")
        if (
            db.execute("SELECT count(*) FROM calls WHERE session=?", (key,)).fetchone()[0]
            >= cfg["budget"]
        ):
            raise ValueError("session_limit")
        ref = secrets.token_hex(10)
        db.execute(
            "INSERT INTO calls VALUES (?,?,?,?,?,?,NULL)",
            (ref, key, time.time(), stamp, kind, '{"status":"started"}'),
        )
        return ref


def record(folder, ref, stats, changes):
    with ledger(folder) as db:
        if changes:
            db.execute(
                "INSERT OR REPLACE INTO proposals VALUES (?,?)",
                (ref, json.dumps([digest(p) for p in changes])),
            )
        db.execute(
            "UPDATE calls SET data=?,expected=? WHERE id=?",
            (json.dumps(stats), digest(changes) if changes else None, ref),
        )


def rows(folder, since=0):
    with ledger(folder) as db:
        sessions = {
            r["session"]: dict(r)
            for r in db.execute(
                """SELECT session,started,mode,arm,
            policy,category,status,quality,hook_ms,requested FROM sessions WHERE started>=?""",
                (since,),
            )
        }
        for trace in db.execute("SELECT data FROM traces WHERE started>=?", (since,)):
            item = json.loads(trace[0])
            row = sessions.setdefault(
                item["session"],
                {
                    "mode": "unknown",
                    "arm": "unassigned",
                    "status": "no_hook",
                    "category": "unknown",
                    "policy": "unknown",
                    "quality": "unknown",
                },
            )
            row.update(item)
        for check in db.execute("SELECT * FROM checks"):
            if check["session"] in sessions:
                sessions[check["session"]][check["source"]] = check["result"]
        for row in sessions.values():
            row["calls"] = []
        for call in db.execute(
            "SELECT session,kind,data FROM calls WHERE started>=? ORDER BY started",
            (since,),
        ):
            if call["session"] in sessions:
                sessions[call["session"]]["calls"].append(
                    dict(kind=call["kind"], **json.loads(call["data"]))
                )
        return sorted(sessions.values(), key=lambda r: r["started"], reverse=True)


def sync(folder, cfg, state_dir=None):
    from .observe import summaries

    written = {}
    traces = list(summaries(cfg["root"], cfg["since"], state_dir, written))
    if written:
        check_delivered(folder, cfg, written)
    with ledger(folder) as db:
        db.executemany(
            "INSERT OR REPLACE INTO traces VALUES (?,?,?)",
            ((t["session"], t["started"], json.dumps(t)) for t in traces),
        )
    return len(traces)


def feedback(folder, prefix, result, source="user"):
    if (
        len(prefix) < 8
        or any(c not in "abcdef0123456789" for c in prefix)
        or result not in ("pass", "fail", "unknown")
    ):
        raise ValueError("Use a unique local session prefix and pass, fail or unknown.")
    with ledger(folder) as db:
        if source in ("generated", "independent"):
            hits = list(
                db.execute("SELECT session FROM sessions WHERE session LIKE ?", (prefix + "%",))
            )
            if len(hits) != 1:
                raise ValueError("Need one matching assigned session.")
            db.execute("INSERT OR REPLACE INTO checks VALUES (?,?,?)", (hits[0][0], source, result))
            return
        if (
            db.execute(
                "UPDATE sessions SET quality=? WHERE session LIKE ?",
                (result, prefix + "%"),
            ).rowcount
            != 1
        ):
            raise ValueError("Need one matching assigned session.")


def check_delivered(folder, cfg, written):
    """A disk match is evidence, not a claim of causation. Ignore unobserved writes."""
    root = Path(cfg["root"])
    with ledger(folder) as db:
        candidates = list(
            db.execute("""SELECT id,session,expected,hashes,data FROM calls
            JOIN proposals USING(id) WHERE expected IS NOT NULL""")
        )
    for row in candidates:
        info = json.loads(row["data"])
        if row["session"] not in written or info.get("matched_disk"):
            continue
        paths = {}
        for raw in written[row["session"]]:
            path = Path(raw)
            if path.is_absolute() and not path.is_relative_to(root):
                continue
            rel = (path.relative_to(root) if path.is_absolute() else path).as_posix()
            paths[digest(rel)] = rel
        hashes = json.loads(row["hashes"])
        if not set(hashes) <= paths.keys():
            continue
        try:
            current = snapshot(
                dict(
                    cfg,
                    all_tasks=True,
                    max_source_bytes=(cfg.get("max_source_bytes") or 64000) + 48000,
                ),
                [paths[h] for h in hashes],
            )
        except (OSError, ValueError):
            continue
        matches = digest(current) == row["expected"]
        with ledger(folder) as db:
            db.execute(
                "UPDATE calls SET data=json_set(data,'$.matched_disk',json(?)) WHERE id=?",
                (json.dumps(matches), row["id"]),
            )
