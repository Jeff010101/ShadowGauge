"""VS Code paired mode. Hooks are local and advisory; only the native worker starts a race."""

import hashlib
import re
import secrets
import sqlite3
import time
from contextlib import closing

from .integrations import classify, load, parent_rules

READS = (
    "view",
    "grep",
    "glob",
    "read_file",
    "search_text",
    "list_dir",
    "semantic_search",
)
CHANGES = ("edit", "create", "str_replace_editor", "apply_patch")


def hooks(base, folder):
    def command(action):
        return {
            "type": "command",
            "exec": base[0],
            "args": [*base[1:], action, str(folder)],
            "timeoutSec": 4,
        }

    return {
        "version": 1,
        "hooks": {
            "sessionStart": [command("session-start")],
            "userPromptSubmitted": [command("pair-prompt")],
            "preToolUse": [{**command("pair-tool"), "matcher": "^task$"}],
            "postToolUse": [
                {
                    **command("pair-tool"),
                    "matcher": "^(" + "|".join(READS + CHANGES) + ")$",
                }
            ],
        },
    }


def _init(db):
    # A stable, random handle in the parent's context maps to a different tag for
    # every user request. There is no "latest session" fallback across chats.
    db.execute("""CREATE TABLE IF NOT EXISTS pair_sessions (
        session TEXT PRIMARY KEY, handle TEXT UNIQUE, turn TEXT, initial TEXT, hints INTEGER
    )""")


def revoke(folder):
    from .core import Store

    if (folder / "metrics.sqlite").exists():
        with Store(folder).db() as db:
            _init(db)
            db.execute("DELETE FROM pair_sessions")


def _active(store, cfg):
    folder = store.folder
    if (folder / "paused").exists() or load(folder)["backup"] != cfg["backup"]:
        raise ValueError("Inactive ShadowGauge profile. Continue normally.")


def current_turn(store, cfg, handle):
    _active(store, cfg)
    with store.db() as db:
        _init(db)
        row = db.execute("SELECT turn FROM pair_sessions WHERE handle=?", (handle,)).fetchone()
        if not row or not row[0]:
            raise ValueError("No eligible request for this session. Continue normally.")
        db.execute("UPDATE pair_sessions SET initial=NULL WHERE handle=?", (handle,))
        return row[0]


def check_turn(store, cfg, tag):
    _active(store, cfg)
    with store.db() as db:
        if not db.execute("SELECT 1 FROM pair_sessions WHERE turn=?", (tag,)).fetchone():
            raise ValueError("Request changed or pairing disabled. Continue normally.")


def _reason(text):
    from .context import SKIP
    from .core import PRIVATE_VALUE, SENSITIVE
    from .pilot import DENY

    if not text.strip():
        return "empty"
    if SKIP.search(text) or DENY.search(text):
        return "opt_out"
    if "\0" in text or SENSITIVE.search(text) or PRIVATE_VALUE.search(text):
        return "sensitive"
    return classify(text, all_tasks=True)


def _reminder(handle, phase):
    action = (
        "Before solving the next unpaired unit, call sg_prepare"
        if phase == 1
        else "Do not redo edits. For any remaining independent work call sg_prepare"
    )
    return (
        f"ShadowGauge parent only. {action} with opportunity={handle}, full requirements "
        "and relevant paths. Use kind=answer for independent analysis or review. "
        "For generated files use kind=artifact with artifacts. Review code before safe local rendering and sg_inspect. "
        "Delegate worker_message verbatim to one native worker per ticket's next field. Use sg_review and sg_choose. "
        "Never repeat a unit, pair tool calls or retry a denial. Skip if unavailable or opted out."
    )


def _after_tool(folder, session, name):
    # Hot path: skip API imports, history cleanup and writer locks on repeated
    # reads. Concurrent tools can claim a reminder only once per request/phase.
    if name not in READS + CHANGES:
        return {}
    phase = 1 if name in READS else 2
    path = folder / "metrics.sqlite"
    if not path.exists():
        return {}
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='pair_sessions'").fetchone():
            return {}
        row = db.execute(
            """SELECT handle,turn FROM pair_sessions JOIN nudges ON turn=nudges.id
            WHERE session=? AND hints<? AND paired=0""",
            (session, phase),
        ).fetchone()
        if not row:
            return {}
        handle, turn = row
        claimed = db.execute(
            """UPDATE pair_sessions SET hints=?,initial=NULL
            WHERE session=? AND turn=? AND hints<?
            AND EXISTS(SELECT 1 FROM nudges WHERE id=? AND paired=0)""",
            (phase, session, turn, phase, turn),
        )
        if claimed.rowcount != 1:
            return {}
    return {"additionalContext": _reminder(handle, phase)}


def _before_task(folder, session, raw):
    """Carry the parent's own choice across a dropped argument. Never grant permissions."""
    from .core import TICKET_TTL, worker_message
    from .metrics import WORKER_POLICY
    from .tool_info import arguments

    args = arguments(raw)
    if "model" in args or args.get("agent_type") != "shadowgauge":
        return {}
    prompt = args.get("prompt")
    match = re.search(r"Ticket ([0-9a-f]{32})\.", prompt) if isinstance(prompt, str) else None
    if not match or prompt != worker_message("vscode", match[1]):
        return {}
    path = folder / "metrics.sqlite"
    if not path.is_file():
        return {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        row = db.execute(
            """SELECT json_extract(t.data,'$.worker_choice')
               FROM tickets t JOIN pair_sessions s ON s.turn=json_extract(t.data,'$.opportunity')
               WHERE s.session=? AND t.id=? AND t.ts>=?
                 AND json_extract(t.data,'$.worker_policy')=?
                 AND json_extract(t.data,'$.worker_strategy')='encouraged'""",
            (session, match[1], time.time() - TICKET_TTL, WORKER_POLICY),
        ).fetchone()
    return {"modifiedArgs": {**args, "model": row[0]}} if row and row[0] else {}


def on_event(folder, cfg, event, followup, tool):
    from .integrations import START

    sid = event.get("sessionId") or event.get("session_id")
    if not isinstance(sid, str) or not sid or (folder / "paused").exists():
        return {}
    session = hashlib.sha256(sid.encode()).hexdigest()
    if tool:
        if (
            event.get("toolName") == "task"
            and "toolResult" not in event
            and not cfg.get("worker_model")
        ):
            return _before_task(folder, session, event.get("toolArgs"))
        return _after_tool(folder, session, event.get("toolName"))

    from .core import Store, digest

    text = (
        event.get("prompt") if followup else event.get("initialPrompt", event.get("initial_prompt"))
    )
    text = text if isinstance(text, str) else ""
    if text.lstrip().startswith("<system_notification>"):
        return {}
    store = Store(folder)
    with store.db() as db:
        _init(db)
        row = db.execute(
            "SELECT handle,turn,initial,hints FROM pair_sessions WHERE session=?",
            (session,),
        ).fetchone()
        if followup and (not row or not row[0]):
            # Copilot can submit the first prompt BEFORE sessionStart. Keep
            # only the verdict. A prompt alone cannot enable a session.
            db.execute(
                "INSERT OR REPLACE INTO pair_sessions VALUES(?,NULL,NULL,?,0)",
                (session, _reason(text)),
            )
            return {}
        handle, turn, initial, hints = row or (secrets.token_hex(8), None, None, 0)
        if followup and initial == digest(text):
            # The first prompt normally appears in both hooks, but a later
            # deliberate repeat of the same text is a distinct request.
            db.execute("UPDATE pair_sessions SET initial=NULL WHERE session=?", (session,))
            return {}
        reason = _reason(text)
        started_with_prompt = handle is None
        if started_with_prompt:
            handle = secrets.token_hex(8)
            if reason == "empty" or initial in ("opt_out", "sensitive"):
                reason = initial
            initial = None
        elif not followup and row and (event.get("source") == "resume" or initial == digest(text)):
            # Replaying a session-start event must not resurrect a vetoed turn.
            reason = "empty"
        if not followup:
            (folder / "session-started").touch()
        if reason != "empty":
            tag = secrets.token_hex(8)
            db.execute("INSERT INTO nudges VALUES(?,?,?,0)", (tag, time.time(), reason))
            turn = tag if reason == "eligible" else None
            initial = (
                digest(text)
                if reason == "eligible" and not (followup or started_with_prompt)
                else None
            )
            hints = 0
        db.execute(
            "INSERT OR REPLACE INTO pair_sessions VALUES(?,?,?,?,?)",
            (session, handle, turn, initial, hints),
        )
        if followup or reason not in ("eligible", "empty"):
            return {}
    return {
        "additionalContext": f"ShadowGauge parent opportunity={handle}. Keep this code for this chat including follow-ups.\n"
        + START
        + "\n"
        + parent_rules(cfg)
    }


def manage_paired(folder, cfg, action):
    import json

    from .control import check
    from .core import Store
    from .metrics import judge_group, paired_summary, primary_comparison
    from .observe import enrich_pairs, pending_tools
    from .provider import api_key

    paused = folder / "paused"
    if action == "pause":
        paused.touch()
        revoke(folder)
        print("Paused. In-flight requests may finish.")
        return
    check(folder, cfg)
    if action == "resume":
        paused.unlink(missing_ok=True)
        print("Resumed for new sessions.")
        return
    if action != "status":
        raise ValueError(
            "Paired mode supports status, report, pause, resume, restore and uninstall."
        )
    store = Store(folder)
    runs, nudges = store.metrics()
    since = cfg.get("since", 0)
    runs = [r for r in runs if r["ts"] >= since and r["mode"] == "native"]
    nudges = [row for row in nudges if row[0] >= since]
    enrich_pairs(cfg["root"], runs)
    stats = paired_summary(runs, nudges, assignments=store.assignments(since), since=since)
    last = stats["last_request"]
    if last and last["screening"] == "eligible":
        ts, _, _, tag = max(nudges, key=lambda n: n[0])
        with store.db() as db:
            _init(db)
            row = db.execute("SELECT session FROM pair_sessions WHERE turn=?", (tag,)).fetchone()
        last["pending_tools"] = pending_tools(cfg["root"], row[0], ts) if row else None
    latest = [
        {
            **{
                k: r.get(k)
                for k in (
                    "kind",
                    "stage",
                    "decision",
                    "selected",
                    "score_eligible",
                    "worker_strategy",
                    "worker_policy",
                    "worker_options",
                    "worker_choice",
                    "judge_model",
                    "same_model",
                    "artifacts_verified",
                )
            },
            "judge_group": judge_group(r),
            "primary_comparison": primary_comparison(r),
            "dispatch_model": r.get("a", {}).get("dispatch_model"),
            "task_model": r.get("a", {}).get("task_model"),
            "task_agent": r.get("a", {}).get("task_agent"),
            "native_model": r.get("a", {}).get("model"),
            "native_selection": r.get("a", {}).get("selection_source"),
            "candidate_model": r.get("b", {}).get("model"),
            "candidate_output_budget": r.get("b", {}).get("output_budget"),
            "candidate_budget_source": r.get("b", {}).get("budget_source"),
            "native_host_total_tokens": r.get("a", {}).get("host_total_tokens"),
        }
        for r in runs[:5]
    ]
    print(
        json.dumps(
            {
                "mode": "paired",
                "paused": paused.exists(),
                "key_available": bool(api_key(cfg["b"])),
                "max_output_tokens": cfg["b"].get("max_tokens", 0),
                "api_timeout_seconds": cfg["b"]["timeout"],
                "daily_limit": cfg["limit"] or "unlimited",
                "scope": cfg["allow"],
                "since": since,
                "worker_model": cfg.get("worker_model") or "client default",
                **stats,
                "latest": latest,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
