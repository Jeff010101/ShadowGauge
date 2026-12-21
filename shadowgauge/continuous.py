"""Local paired-mode hooks. Ordinary Copilot workers can trigger separate observers."""

import re
import secrets
import sqlite3
import time
from contextlib import closing

from .integrations import (
    ARTIFACT,
    CHOICE,
    COPILOT_BACKGROUND,
    EDIT_GUIDE,
    OPT_OUT,
    PARALLEL,
    WORKTREE_HINT,
    load,
    parent_rules,
    service_opt_out,
    sha,
)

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


def hooks(base, folder, *, unified=False):
    def command(action):
        return {
            "type": "command",
            "exec": base[0],
            "args": [*base[1:], action, str(folder)],
            "timeoutSec": 4,
        }

    if unified:
        from .handoff import EDIT_TOOLS

        return {
            "version": 1,
            "hooks": {
                "sessionStart": [command("session-start")],
                "userPromptSubmitted": [command("pair-prompt")],
                "preToolUse": [
                    {
                        **command("pair-tool"),
                        "matcher": "^(task|" + "|".join(EDIT_TOOLS) + "|shadowgauge-sg_prepare)$",
                    }
                ],
                "postToolUse": [{**command("pair-tool"), "matcher": "^task$"}],
                "subagentStop": [{**command("pair-tool"), "timeoutSec": 25}],
                "agentStop": [command("pair-tool")],
            },
        }
    return {
        "version": 1,
        "hooks": {
            "sessionStart": [command("session-start")],
            "userPromptSubmitted": [command("pair-prompt")],
            "preToolUse": [{**command("pair-tool"), "matcher": "^(task|shadowgauge-sg_prepare)$"}],
            "postToolUse": [
                {
                    **command("pair-tool"),
                    "matcher": "^(" + "|".join(READS + CHANGES + ("task",)) + ")$",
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
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='units'").fetchone():
                db.execute("DELETE FROM units")


def invalidate(folder, sid):
    """Revoke one stale turn without touching concurrent conversations."""
    from .core import Store, digest

    if (folder / "metrics.sqlite").is_file():
        with Store(folder).db() as db:
            _init(db)
            db.execute(
                "UPDATE pair_sessions SET turn=NULL,initial=NULL,hints=0 WHERE session=?",
                (digest(sid),),
            )


def _active(store, cfg):
    folder = store.folder
    if (folder / "paused").exists() or load(folder)["backup"] != cfg["backup"]:
        raise ValueError("Inactive ShadowGauge profile. Continue normally.")


def current_turn(store, cfg, handle, task=""):
    _active(store, cfg)
    with store.db() as db:
        _init(db)
        row = db.execute("SELECT turn FROM pair_sessions WHERE handle=?", (handle,)).fetchone()
        if not row or not row[0]:
            raise ValueError("No eligible request for this session. Continue normally.")
        if cfg.get("cursor_cli") and _reason(task, cfg) != "eligible":
            raise ValueError("Skipped or sensitive task. Continue normally.")
        db.execute("UPDATE pair_sessions SET initial=NULL WHERE handle=?", (handle,))
        return row[0]


def check_turn(store, cfg, tag):
    _active(store, cfg)
    with store.db() as db:
        if not db.execute("SELECT 1 FROM pair_sessions WHERE turn=?", (tag,)).fetchone():
            raise ValueError("Request changed or pairing disabled. Continue normally.")
        return bool(
            db.execute("SELECT 1 FROM nudges WHERE id=? AND reason='eligible'", (tag,)).fetchone()
        )


# Keep the pairing decision independent of the pilot's task and offload policies.
# A topic (e.g. password validation or a network driver) is not an opt-out.
_NO_TRANSFER = re.compile(
    r"\blocal[- ]only\b|\b(?:do not|don't|never) use [^.!?\n]*,\s*(?:the )?network\b|"
    r"\b(?:do not|don't|never|skip|disable|avoid|without|no)\s+"
    r"(?:(?:use|using|send to|call)\s+)?(?:shadowgauge|candidate service|offload(?:ing)?|uploads?|"
    r"sending|send|sharing|share(?! (?:mutable |instance |class-level )?state\b(?! with ))|"
    r"external (?:access|services?|APIs?|actions?|assets?|tools?|calls?|requests?|sharing|providers?)|"
    r"network(?:ing)?(?! (?:driver|adapter|dependency|dependencies|interfaces?)\b))\b"
    r"|(?:不要|禁止|别|不用|跳过|不允许|不能|无需).{0,12}(?:发送|上传|联网|外发|外传|分享|传给|candidate service|shadowgauge)"
    r"|仅限?本地",
    re.IGNORECASE,
)


def _reason(text, cfg=None):
    from .core import PRIVATE_VALUE, SENSITIVE

    text = text.replace("’", "'")
    if not text.strip():
        return "empty"
    if OPT_OUT.search(text) or _NO_TRANSFER.search(text) or service_opt_out(text, cfg):
        return "opt_out"
    if (
        "\0" in text
        or SENSITIVE.search(text)
        or PRIVATE_VALUE.search(text)
        or re.search(r"(?i)\bmy (?:password|credentials?|secrets?)\b|我的(?:密码|凭据|密钥)", text)
    ):
        return "sensitive"
    return "eligible"


_OFFLINE_TOOLS = re.compile(
    r"\b(?:no|do not use|don't use|without) (?:external (?:actions|assets|tools)|(?:the )?network(?: (?:access|calls|requests))?)"
    r"(?=[ \t]*(?:[.,;!)]|\r?$|and no\b))",
    re.IGNORECASE | re.MULTILINE,
)


def delegation_reason(prompt, *, frozen=False, cfg=None):
    # A frozen worker has no host network or external tools. Only mask these
    # execution constraints for screening. Both workers still receive them.
    # The user's own prompt and ordinary delegations never use this exception.
    if frozen:
        prompt = _OFFLINE_TOOLS.sub("", prompt)
    # A parent's "do not recurse" instruction is local to the child. Never apply
    # this exception to user messages, transfer restrictions or general opt-outs.
    return _reason(
        re.sub(
            r"(?i)\b(?:do not|don't|never) delegate (?:further|to (?:other |any )?(?:sub-?)?agents)\b(?=\s*[.,;!]|$)",
            "",
            prompt,
        ),
        cfg,
    )


def _cli_prompt(client, handle, phase=0):
    prepare, launch = (
        ("mcp__shadowgauge__sg_prepare", "Agent with subagent_type=shadowgauge")
        if client == "claude"
        else ("sg_prepare", "spawn_agent in a fresh context")
    )
    if phase:
        when = "Before editing" if phase == 1 else "For remaining untouched units only"
        return (
            f"{when}, call {prepare} with opportunity={handle}, kind=edit for code or tests, "
            f"task and paths. Delegate each worker_message via {launch}. Never redo work or retry a denial."
        )
    return (
        f"Parent workflow for this request (opportunity={handle}). Before editing, use {prepare} "
        "for each independent deliverable. Read enough to supply task with all requirements "
        "and paths with relevant files. Keep related files together. Use kind=edit for code or "
        "tests, kind=answer for analysis "
        "and kind=artifact for generated outputs. Follow each ticket's next field. "
        f"Launch one {launch} per ticket with worker_message verbatim. Run independent units in parallel. "
        "Use sg_review and sg_choose before applying changes, then sg_confirm. "
        "If tasks edit the same file, apply and confirm the first ready pair before reviewing the next. "
        "Do not repeat completed work. Respect opt-outs and continue normally if unavailable or denied."
    )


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


def _after_tool(folder, session, name, *, background=False, shadow=False, client=None):
    # Hot path: skip API imports, history cleanup and writer locks on repeated
    # reads. Concurrent tools can claim a reminder only once per request/phase.
    if not background and name not in READS + CHANGES:
        return {}
    # A general background launch supersedes both optional nudges for this
    # turn. The session handle and every ticket remain usable; no quota or veto.
    track_background = bool(shadow and background)
    phase = 3 if background else (1 if name in READS else 2)
    path = folder / "metrics.sqlite"
    if not path.exists():
        return {}
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='pair_sessions'").fetchone():
            return {}
        row = db.execute(
            """SELECT handle,turn FROM pair_sessions JOIN nudges ON turn=nudges.id
            WHERE session=? AND hints<? AND (paired=0 OR ?)""",
            (session, phase, track_background),
        ).fetchone()
        if not row:
            return {}
        handle, turn = row
        claimed = db.execute(
            """UPDATE pair_sessions SET hints=?,initial=NULL
            WHERE session=? AND turn=? AND hints<?
            AND EXISTS(SELECT 1 FROM nudges WHERE id=? AND (paired=0 OR ?))""",
            (phase, session, turn, phase, turn, track_background),
        )
        if claimed.rowcount != 1:
            return {}
    if shadow and (background or phase == 1):
        return {
            "additionalContext": PARALLEL + ("" if background else f" Online opportunity={handle}.")
        }
    if client in ("codex", "claude"):
        return {"additionalContext": _cli_prompt(client, handle, phase)}
    return {"additionalContext": COPILOT_BACKGROUND if background else _reminder(handle, phase)}


def _background_turn(folder, session):
    path = folder / "metrics.sqlite"
    if not path.is_file():
        return False
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        return bool(
            db.execute(
                "SELECT 1 FROM pair_sessions WHERE session=? AND hints=3 AND turn IS NOT NULL",
                (session,),
            ).fetchone()
        )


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


def _capture_event(folder, cfg, session, source, handler, *args):
    """Keep the native tool running even if a comparison is out of scope."""
    from .followup import skip_reason, skipped

    try:
        result = handler(folder, cfg, session, *args)
    except (OSError, ValueError) as error:
        skipped(folder, session, source, skip_reason(error))
    else:
        if source == "delegate" and not result:
            skipped(folder, session, source, "not_enrolled")
        return result or {}
    return {}


def on_event(folder, cfg, event, followup, tool):
    from .integrations import START

    sid = event.get("sessionId") or event.get("session_id")
    if not isinstance(sid, str) or not sid or (folder / "paused").exists():
        return {}
    # Repeated read/edit hooks need only the session hash. Defer loading
    # the provider and worker engine until a prompt or delegation arrives.
    session = sha(sid.encode())
    if tool:
        name = event.get("toolName")
        if cfg.get("unified") and cfg["client"] != "vscode":
            return _after_tool(folder, session, name, client=cfg["client"])
        if cfg.get("unified") and "toolResult" not in event:
            from .handoff import sync_steering

            sync_steering(folder, cfg, session, sid)
        if cfg.get("unified") and name not in ("task", "shadowgauge-sg_prepare"):
            from .handoff import EDIT_TOOLS, capture, checkpoint

            if name in EDIT_TOOLS and "toolResult" not in event:
                return _capture_event(folder, cfg, session, "edit", capture, event)
            elif not name and "stopReason" in event:
                checkpoint(folder, cfg, session, sid)
            return {}
        if name == "shadowgauge-sg_prepare" and cfg["client"] == "vscode":
            from .observe import ordinary_background_active
            from .tool_info import arguments

            # Older client sessions may still advertise text kinds that Engine.prepare rejects.
            if cfg.get("unified") and "toolResult" not in event:
                kind = arguments(event.get("toolArgs")).get("kind")
                if kind and kind != "artifact":
                    return {
                        "permissionDecision": "deny",
                        "permissionDecisionReason": (
                            "This ticket is only for generated binary outputs. Delegate the original "
                            "task to sg-developer with SG_FILES. No MCP preparation or retry is needed."
                        ),
                    }
            if (
                "toolResult" not in event
                and cfg.get("shadow")
                and _background_turn(folder, session)
            ):
                return {
                    "permissionDecision": "deny",
                    "permissionDecisionReason": (
                        "Background comparisons already follow native delegations on this request. "
                        "Continue the original work directly. Delegate remaining independent units normally. "
                        "No approval, retry or new measurement call is needed."
                    ),
                }
            if "toolResult" not in event and ordinary_background_active(cfg["root"], sid):
                return {
                    "permissionDecision": "deny",
                    "permissionDecisionReason": (
                        "Skip this optional evaluation while ordinary background agents are active. "
                        "Finish this unit locally and collect their results. Do not retry or ask the user. "
                        "Pair new units once those agents finish."
                    ),
                }
            return {}
        if name == "task" and cfg["client"] == "vscode":
            from .tool_info import arguments

            args = arguments(event.get("toolArgs"))
            if "toolResult" not in event:
                if cfg.get("shadow") and args.get("agent_type") != "shadowgauge":
                    from .shadow import launch

                    try:
                        if cfg.get("unified") and args.get("agent_type") == "sg-developer":
                            from .handoff import enroll
                            from .shadow_agent import CONTRACT

                            prompt = args.get("prompt") or ""
                            if (
                                cfg.get("all_tasks")
                                and isinstance(prompt, str)
                                and "SG_FILES" not in prompt
                                and not prompt.startswith(CONTRACT)
                            ):
                                # Use the existing passive observer when a worker has
                                # no file manifest. Never rewrite the native request.
                                launch(folder, cfg, session, args)
                                return {}
                            return _capture_event(
                                folder, cfg, session, "delegate", enroll, args, sid
                            )
                        launch(folder, cfg, session, args)
                        if cfg.get("unified"):
                            return {}
                    except OSError:
                        pass  # Still count a successful host dispatch on postToolUse.
                return {} if cfg.get("worker_model") else _before_task(folder, session, args)
            if cfg.get("shadow") and args.get("agent_type") != "shadowgauge":
                from .shadow import dispatched

                result = event.get("toolResult")
                if isinstance(result, dict) and result.get("resultType") == "success":
                    try:
                        tracked = dispatched(folder, session)
                    except sqlite3.Error:
                        tracked = False  # Never delay the original task to retry analytics.
                    if (
                        tracked
                        and cfg.get("unified")
                        and args.get("agent_type") == "sg-developer"
                        and args.get("mode") == "background"
                    ):
                        from .shadow_agent import CONTRACT

                        # Copilot shows the rewritten prompt in the parent's history.
                        prompt = args.get("prompt")
                        if isinstance(prompt, str) and prompt.startswith(CONTRACT):
                            return {
                                "additionalContext": (
                                    "Task launched. The hook replaced SG_FILES with the worker's "
                                    "JSON workspace as intended. Do not resend or ask for format "
                                    "confirmation. Collect this agent_id with read_agent when done."
                                )
                            }
            if cfg.get("unified"):
                return {}
            if args.get("mode") == "background" and args.get("agent_type") != "shadowgauge":
                return _after_tool(folder, session, name, background=True, shadow=cfg.get("shadow"))
            return {}
        return _after_tool(folder, session, name, shadow=cfg.get("shadow"))

    text = (
        event.get("prompt") if followup else event.get("initialPrompt", event.get("initial_prompt"))
    )
    text = text if isinstance(text, str) else ""
    if text.lstrip().startswith("<system_notification>"):
        return {}
    from .core import Store, digest

    if cfg.get("outcomes") and _reason(text, cfg) == "eligible":
        from uuid import UUID

        from .shadow import spawn

        try:
            spawn(
                folder, cfg, "outcome-run", str(UUID(sid)), str(time.time()), digest(text.strip())
            )
        except (ValueError, OSError):
            pass  # Observation must never prevent submission.

    store = Store(folder)
    with store.db() as db:
        _init(db)
        row = db.execute(
            "SELECT handle,turn,initial,hints FROM pair_sessions WHERE session=?",
            (session,),
        ).fetchone()
        if followup and cfg["client"] == "vscode" and (not row or not row[0]):
            # Copilot can submit the first prompt BEFORE sessionStart. Keep
            # only the verdict. A prompt alone cannot enable a session.
            db.execute(
                "INSERT OR REPLACE INTO pair_sessions VALUES(?,NULL,NULL,?,0)",
                (session, _reason(text, cfg)),
            )
            return {}
        handle, turn, initial, hints = row or (secrets.token_hex(8), None, None, 0)
        if followup and initial == digest(text):
            # The first prompt normally appears in both hooks, but a later
            # deliberate repeat of the same text is a distinct request.
            db.execute("UPDATE pair_sessions SET initial=NULL WHERE session=?", (session,))
            return {}
        reason = _reason(text, cfg)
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
        # Cursor CLI -p sends sessionStart without beforeSubmitPrompt. Give that
        # session a binding, but never manufacture a user request or undo a veto.
        if (
            cfg.get("cursor_cli")
            and not followup
            and reason == "empty"
            and (not row or (turn and event.get("source") == "resume"))
        ):
            turn, initial, hints = secrets.token_hex(8), None, 0
        if reason != "empty":
            if turn and cfg.get("unified"):
                # Keep the previous eligible window even if an API failure prevented
                # agentStop. Defer all event reads to status/report.
                db.execute("""CREATE TABLE IF NOT EXISTS host_windows (
                    session TEXT, start REAL, end REAL, PRIMARY KEY(session,start))""")
                db.execute(
                    """INSERT OR IGNORE INTO host_windows
                    SELECT ?,ts,? FROM nudges WHERE id=? AND reason='eligible'""",
                    (session, time.time(), turn),
                )
            tag = secrets.token_hex(8)
            db.execute("INSERT INTO nudges VALUES(?,?,?,0)", (tag, time.time(), reason))
            turn = tag if reason == "eligible" else None
            if (
                not turn
                and cfg.get("unified")
                and db.execute("SELECT 1 FROM sqlite_master WHERE name='units'").fetchone()
            ):
                db.execute("DELETE FROM units WHERE session=?", (session,))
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
        if cfg["client"] != "vscode" and followup:
            if reason != "eligible":
                return {}
            (folder / "session-started").touch()
            if cfg.get("unified") and cfg["client"] in ("codex", "claude"):
                return {"additionalContext": _cli_prompt(cfg["client"], handle)}
            return {"additionalContext": _reminder(handle, 1)}
        if followup and reason == "eligible" and cfg.get("unified"):
            return {
                "additionalContext": (
                    "For this follow-up, delegate each new independent task once to sg-developer in parallel "
                    f"before starting it yourself. {EDIT_GUIDE} "
                    "End each prompt with SG_FILES and a JSON path array. "
                    "List final project paths, including tests and scripted writes. Summarize external "
                    "findings in the task and omit scratch paths. Keep integration in the parent. Respect opt-outs, "
                    "never repeat existing work or wait for extra results."
                    + (WORKTREE_HINT if cfg.get("include_worktrees") else "")
                    + ("" if cfg.get("worker_model") else "\n" + CHOICE)
                )
            }
        if followup or reason not in ("eligible", "empty"):
            return {}
    if cfg.get("unified"):
        return {"additionalContext": parent_rules(cfg) + "\n" + ARTIFACT.format(handle=handle)}
    if cfg["client"] != "vscode":
        return {
            "additionalContext": _reminder(handle, 1)
            + " Discover MCP tools by one literal name, e.g. sg_prepare. No combined searches or regex."
        }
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
    from .observe import enrich_pairs, session_activity
    from .provider import key_available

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
    if cfg["client"] == "vscode":
        enrich_pairs(cfg["root"], runs)
    stats = paired_summary(runs, nudges, assignments=store.assignments(since), since=since)
    last = stats["last_request"]
    if last and last["screening"] == "eligible":
        ts, _, _, tag = max(nudges, key=lambda n: n[0])
    if cfg["client"] == "vscode" and last and last["screening"] == "eligible":
        with store.db() as db:
            _init(db)
            row = db.execute("SELECT session FROM pair_sessions WHERE turn=?", (tag,)).fetchone()
        activity = session_activity(cfg["root"], row[0], ts) if row else None
        last.update(activity or {"pending_tools": None})
    background = []
    if cfg.get("shadow"):
        from .shadow import counts, records
        from .shadow_review import summary

        background = records(store, since, runs)
        dispatched = counts(store, since)
        stats["shadow"] = {
            **summary(background, dispatched),
            "latest": [
                {k: v for k, v in row.items() if k != "brief_sha256"} for row in background[:5]
            ],
        }
        if cfg.get("unified"):
            from .followup import coverage

            stats["shadow"].update(coverage(store, since, background, dispatched, nudges))
            stats["shadow"]["reviewer"] = (cfg.get("judge") or {}).get("model")
            # Ticket-based metrics belong to the MCP protocol. Do not display its zeros here.
            stats = {
                k: stats[k]
                for k in (
                    "last_request",
                    "skipped_requests",
                    "observed_requests",
                    "eligible_requests",
                    "artifacts",
                    "shadow",
                )
            }
            if last and last["screening"] == "eligible":
                latest_turn = summary(
                    [r for r in background if r.get("opportunity") == tag],
                    {tag: dispatched.get(tag, 0)},
                )
                last.update(
                    pairs_started=latest_turn["started"],
                    completed_pairs=latest_turn["completed"],
                    valid_pairs=latest_turn["comparable_pairs"],
                    stages=latest_turn["stages"],
                    verified_edits=latest_turn["handoff"]["adopted"],
                    handoff=latest_turn["handoff"],
                    parent=latest_turn["parent"],
                )
    from .reliability import collect_host, executions, summarize

    host = (
        collect_host(store, cfg["root"] if cfg["client"] == "vscode" else None, since)
        if cfg.get("unified")
        else {}
    )
    stats["reliability"] = summarize(executions(runs, background, host))
    if cfg.get("outcomes"):
        from .contribution import _outcome_counts

        totals = _outcome_counts(folder, since)
        stats["outcomes"] = {
            "total": totals.get("outcome_all_total", 0),
            "paired": totals.get("outcome_all_paired", 0),
            "gaps": {
                k.removeprefix("outcome_gap_"): v
                for k, v in totals.items()
                if k.startswith("outcome_gap_") and v
            },
        }
    latest = [
        {
            **{
                k: r.get(k)
                for k in (
                    "kind",
                    "trigger",
                    "readback",
                    "stage",
                    "decision",
                    "selected",
                    "identical",
                    "score_eligible",
                    "worker_strategy",
                    "worker_policy",
                    "worker_options",
                    "worker_choice",
                    "choice_withdrawn",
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
            "native_status": r.get("a", {}).get("status"),
            "candidate_status": r.get("b", {}).get("status"),
            "candidate_connection_reason": r.get("b", {}).get("connection_reason"),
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
                "mode": "unified" if cfg.get("unified") else "paired",
                "client": cfg["client"],
                "cursor_cli": bool(cfg.get("cursor_cli")),
                "hook_seen": (folder / "session-started").exists()
                and (folder / "session-started").stat().st_mtime >= since,
                "paused": paused.exists(),
                "key_available": key_available(cfg["b"]),
                "max_output_tokens": cfg["b"].get("max_tokens", 0),
                "api_timeout_seconds": cfg["b"]["timeout"],
                "daily_limit": cfg["limit"] or "unlimited",
                "scope": cfg["allow"],
                "include_worktrees": bool(cfg.get("include_worktrees")),
                "automatic_outcomes": bool(cfg.get("outcomes")),
                "since": since,
                "worker_model": cfg.get("worker_model") or "client default",
                **stats,
                "latest": stats["shadow"]["latest"] if cfg.get("unified") else latest,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
