"""Per-worktree trial ledger. Never persist a prompt, draft, capability or path here."""

import contextlib
import json
import secrets
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from .core import digest, snapshot


def policy(cfg):
    b = cfg["b"]
    return (
        cfg["strategy"]
        + ("-h75" if cfg.get("hybrid_percent") == 75 else "")
        + ("-deferred" if cfg.get("defer_validation") else "")
        + ("-continuous" if cfg.get("budget") == 0 else "")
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
                "revision": 4,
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
        CREATE TABLE IF NOT EXISTS objectives (session TEXT PRIMARY KEY, goal TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS proposals (id TEXT PRIMARY KEY, hashes TEXT);
        CREATE INDEX IF NOT EXISTS call_time ON calls(started);
        CREATE TABLE IF NOT EXISTS traces (session TEXT PRIMARY KEY, started REAL, data TEXT);
        """)
        db.execute("BEGIN IMMEDIATE")
        yield db


def assign(folder, cfg, sid, category, skip, goal=None):
    key, mode = digest(sid), cfg["pilot"]
    version = policy(cfg)
    with ledger(folder) as db:
        if db.execute("SELECT 1 FROM sessions WHERE session=?", (key,)).fetchone():
            return None
        arm = mode if mode != "compare" else "unassigned"
        if skip:
            arm = "unassigned"
        elif mode == "compare":
            # Draw uniformly without replacement. Skips and outcomes never change a block.
            block = 4 if cfg.get("hybrid_percent") == 75 else 2
            total, hybrid = db.execute(
                """SELECT count(*), coalesce(sum(arm='hybrid'),0)
                FROM sessions WHERE mode='compare' AND policy=? AND arm IN ('native','hybrid')""",
                (version,),
            ).fetchone()
            remaining = block - total % block
            wanted = (total // block + 1) * (block - 1) - hybrid
            arm = "hybrid" if secrets.randbelow(remaining) < wanted else "native"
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
        if cap and goal:
            db.execute("INSERT INTO objectives VALUES (?,?)", (key, goal))
        return cap


@dataclass(frozen=True)
class FollowUp:
    session: str
    goal: str
    phase: str
    progress: str = ""

    def stamp(self):
        fields = {"goal": self.goal, "phase": self.phase}
        if self.progress:
            fields["progress"] = self.progress
        return digest(fields)


def _assignment_policy(cfg, key):
    # Only the budget can change during a live upgrade. Recompute the policy
    # so a later change of provider or scope cannot inherit an old grant.
    previous = cfg.get("continued_sessions", {}).get(key)
    return policy(dict(cfg, budget=previous)) if previous and not cfg["budget"] else policy(cfg)


def change_goal(folder, cfg, sid, prompt):
    key = digest(sid)
    with ledger(folder) as db:
        # Only an active Hybrid assignment under this policy may accept a new goal.
        if not db.execute(
            """SELECT 1 FROM sessions WHERE session=? AND arm='hybrid'
            AND capability IS NOT NULL AND mode=? AND policy=?""",
            (key, cfg["pilot"], _assignment_policy(cfg, key)),
        ).fetchone():
            return
        db.execute(
            "UPDATE objectives SET goal=? WHERE session=?", (digest(prompt) if prompt else "", key)
        )


def objective(db, folder, cfg, sid_hash):
    if cfg.get("strategy") != "adaptive" or (folder / "paused").exists():
        return None
    row = db.execute(
        """SELECT goal FROM objectives JOIN sessions USING(session)
        WHERE session=? AND capability IS NOT NULL AND arm='hybrid'
        AND mode=? AND policy=? AND started>=?""",
        (
            sid_hash,
            cfg["pilot"],
            _assignment_policy(cfg, sid_hash),
            time.time() - 86400 if cfg["budget"] else 0,
        ),
    ).fetchone()
    return row[0] if row else None


def _at_limit(db, cfg, key):
    if not cfg["budget"]:
        return False
    count = db.execute("SELECT count(*) FROM calls WHERE session=?", (key,)).fetchone()[0]
    return count >= cfg["budget"]


def upcoming(folder, cfg, sid, phase):
    key = digest(sid)
    with ledger(folder) as db:
        goal = objective(db, folder, cfg, key)
        if not goal:
            return None
        if _at_limit(db, cfg, key):
            return None
        cap = FollowUp(key, goal, phase)
        # Continuous sessions also need the user turn and the work item,
        # which are validated by the event reader before reservation.
        if (
            cfg["budget"]
            and db.execute(
                "SELECT 1 FROM calls WHERE session=? AND stamp=?", (key, cap.stamp())
            ).fetchone()
        ):
            return None
        return cap


def already_requested(folder, cap):
    # Fast path before indexing. reserve() checks again under a write lock.
    with ledger(folder) as db:
        return (
            db.execute(
                "SELECT 1 FROM calls WHERE session=? AND stamp=?", (cap.session, cap.stamp())
            ).fetchone()
            is not None
        )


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
    if isinstance(cap, FollowUp):
        if objective(db, folder, cfg, cap.session) != cap.goal:
            raise ValueError("no_session")
        return cap.session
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


def reserve(folder, cfg, cap, kind, stamp, phase=None, *, claim=None):
    with ledger(folder) as db:
        key = enabled(db, folder, cfg, cap)
        if isinstance(cap, FollowUp):
            if not cfg["budget"] and not cap.progress:
                raise ValueError("missing_progress")
            stamp = cap.stamp()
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
        now = time.time()
        if _at_limit(db, cfg, key):
            raise ValueError("session_limit")
        ref = secrets.token_hex(10)
        metadata = {"status": "started"}
        if phase:
            metadata["phase"] = phase
        if claim:
            metadata.update(claim=claim, dispatched=False)
        # A client can exit before record() supplies an outcome.
        if isinstance(cap, FollowUp) and key in cfg.get("continued_sessions", {}):
            metadata["continued"] = True
        db.execute(
            "INSERT INTO calls VALUES (?,?,?,?,?,?,NULL)",
            (ref, key, now, stamp, kind, json.dumps(metadata)),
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
            "UPDATE calls SET data=json_patch(json_remove(data,'$.claim'),?),expected=? WHERE id=?",
            (json.dumps(stats), digest(changes) if changes else None, ref),
        )


def rows(folder, since=0):
    with ledger(folder) as db:
        # Replay assign() in insertion order across the append-only ledger.
        # Filtering first would regroup unrelated sessions at a window boundary.
        sessions, counts = {}, {}
        for record in db.execute(
            """SELECT session,started,mode,arm,policy,category,status,quality,hook_ms,requested
            FROM sessions ORDER BY rowid"""
        ):
            row = dict(record)
            version = row["policy"]
            if row["mode"] == "compare" and row["arm"] in ("native", "hybrid") and version:
                size = 4 if "h75" in version.split("-")[1:-1] else 2
                seen = counts.get(version, 0)
                counts[version] = seen + 1
                row.update(block=seen // size + 1, block_size=size)
            if row["started"] >= since:
                sessions[row["session"]] = row
        for trace in db.execute(
            """SELECT t.data FROM traces t LEFT JOIN sessions s USING(session)
            WHERE coalesce(s.started,t.started)>=?""",
            (since,),
        ):
            item = json.loads(trace[0])
            row = sessions.get(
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
            sessions[item["session"]] = item | row
        for check in db.execute("SELECT * FROM checks"):
            if check["session"] in sessions:
                sessions[check["session"]][check["source"]] = check["result"]
        for row in sessions.values():
            row["calls"] = []
        for call in db.execute(
            "SELECT id,session,kind,started,data FROM calls WHERE started>=? ORDER BY started",
            (since,),
        ):
            if call["session"] in sessions:
                session = sessions[call["session"]]
                info = dict(kind=call["kind"], started=call["started"], **json.loads(call["data"]))
                info.pop("claim", None)
                if info.get("phase") and "receipts" in session:
                    info["received"] = digest(call["id"]) in session["receipts"]
                if info.get("continued") and not session["policy"].startswith("mixed-"):
                    session["assigned_policy"] = session["policy"]
                    session["policy"] = "mixed-" + session["policy"]
                session["calls"].append(info)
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
    if source not in ("generated", "independent", "user"):
        raise ValueError("Unknown feedback source.")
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
