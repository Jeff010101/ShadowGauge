"""Nonblocking MCP delivery. Only a pair ID crosses the process boundary."""

import ast
import http.client
import json
import os
import sqlite3
import time
from contextlib import suppress
from urllib.parse import urlsplit

from . import handoff, shadow
from .core import Store, _replacements, digest, scrub, shared_brief
from .integrations import load
from .metrics import ALIGNMENT_ISSUES, INPUT_GAPS, delivery_gaps
from .provider import expand, timed_request


def configured_origin(cfg):
    """Compare the CLI environment with B without storing addresses or inferring providers."""

    def origin(value):
        if not isinstance(value, str) or any(c.isspace() for c in value):
            return None
        with suppress(ValueError):
            url = urlsplit(value)
            if url.scheme in ("http", "https") and url.hostname and url.username is None:
                default = 443 if url.scheme == "https" else 80
                return url.scheme, url.hostname, url.port if url.port is not None else default
        return None

    env = {"codex": "OPENAI_BASE_URL", "claude": "ANTHROPIC_BASE_URL"}
    a = origin(os.environ.get(env[cfg["client"]]))
    b = origin(cfg["b"].get("url"))
    if a and b:
        return "same" if a == b else "different"
    return None


def launch(store, cfg, row):
    # A native subagent's MCP server may disappear before the HTTP request returns.
    rid, p, turn = row["id"], row["payload"], row["opportunity"]
    with store.db() as db:
        owner = db.execute("SELECT session FROM pair_sessions WHERE turn=?", (turn,)).fetchone()
    if not owner:
        with store.edit(rid) as r:
            r["b"] = r["payload"]["candidate"] = {"status": "stale"}
        return
    base = p["base"] if isinstance(p["base"], dict) else {p["file"]: p["base"]}
    handoff.save(
        store,
        rid,
        owner[0],
        turn,
        {
            "source": "delegate",
            "settled": True,
            "backup": cfg["backup"],
            "task": p["task"],
            "base": base,
            "seed": digest(base),
            "file": p["file"],
            "kind": row["kind"],
            "read_only": row["kind"] == "answer",
        },
    )
    try:
        if shadow.spawn(store.folder, cfg, "pair-run", rid) is False:
            raise OSError("Stale installation")
    except OSError:
        with store.edit(rid) as r:
            r["b"] = r["payload"]["candidate"] = {"status": "launch_failed"}


def _proposal(unit, value):
    if unit["read_only"]:
        return {"files": {}, "answer": value}
    files = value if isinstance(value, dict) else {unit["file"]: value}
    return {"files": files, "answer": ""}


def delivered(store, cfg, row, arm, result):
    """The second successful delivery schedules checks outside the MCP call."""
    if result.get("status") != "ok":
        return
    rid = row["id"]
    with suppress(ValueError, OSError, sqlite3.Error):
        with store.db() as db:
            found = db.execute("SELECT data FROM units WHERE id=?", (rid,)).fetchone()
            if not found:
                return
            unit = json.loads(found[0])
            if arm in unit:
                return
            unit[arm] = _proposal(unit, result["content"])
            db.execute("UPDATE units SET data=? WHERE id=?", (json.dumps(unit), rid))
        if "a" in unit and "b" in unit:
            if arm == "b":
                run(store.folder, rid, True)
            else:
                shadow.spawn(store.folder, cfg, "pair-run", rid, "--review")


def run(folder, rid, review=False):
    cfg = load(folder)
    if not cfg.get("unified") or cfg["client"] not in ("codex", "claude"):
        return
    store = Store(folder)
    unit = handoff.get(store, rid)

    def active():
        try:
            return (
                not (folder / "paused").exists()
                and load(folder)["backup"] == cfg["backup"]
                and handoff.get(store, rid) is not None
            )
        except (OSError, ValueError, KeyError, sqlite3.Error):
            # Preserve paid usage, but don't release a result without a live owner.
            return False

    if not unit or unit.get("backup") != cfg["backup"] or not active():
        return
    path, base = unit["file"], unit["base"]
    brief = shared_brief(
        path, unit["task"], base[path] if isinstance(path, str) else base, unit["kind"], exact=True
    )
    with store.edit(rid) as row:
        if (
            not row.get("cli_pair")
            or digest(json.dumps(brief, ensure_ascii=False)) != row["brief_sha256"]
        ):
            return
        flag = "check_started" if review else "started"
        if row.get(flag):
            return
        row[flag] = time.time()
    if review:
        evidence = {"handoff": row["handoff"]}
        handoff.evaluate(cfg, evidence, unit, active)
        with store.edit(rid) as row:
            row["evaluation"] = evidence
        return
    sent = time.time()
    try:
        result = timed_request(cfg["b"], brief)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, http.client.HTTPException):
        # A detached process has no caller to record an unexpected adapter failure.
        result = {"status": "internal_error"}
    if type(result.get("ms")) in (int, float):
        result["request_ms"] = result["ms"]
        result["ms"] += round(1000 * max(0, sent - row["ts"]))
    live = active()
    with store.edit(rid) as row:
        row["b"] = scrub(result)
        row["candidate_finished"] = time.time()
        if live and row["stage"] == "running":
            row["payload"]["candidate"] = result
        elif (
            live
            and row["stage"] == "ready"
            and row["handoff"] == "native"
            and result.get("status") == "ok"
            and result.get("content") is not None
        ):
            # The parent has only an ID. Its first review takes this same lock
            # and freezes the visible labels without waiting for the candidate.
            p = row["payload"]
            p["attempts"]["b"] = result["content"]
            row.update(
                handoff="review",
                presented_first=p["map"]["X"],
                identical=p["attempts"]["a"] == result["content"],
            )
    if live:
        delivered(store, cfg, row, "b", result)


def edit_targets(payload, current):
    """Seal only the union of proposed writes. Both workers keep their full frozen brief."""
    paths, base = payload["file"], payload["base"]
    proposals = [v for v in payload["attempts"].values() if v is not None]
    targets = [k for k in paths if any(v[k] != base[k] for v in proposals)]
    if not targets or targets == paths:
        return current
    refs = [k for k in paths if current[k] != base[k] and k not in targets]
    if refs:
        payload["changed_references"] = refs
    payload["file"] = targets
    payload["base"] = {k: base[k] for k in targets}
    payload["base_hash"] = digest(payload["base"])
    for arm, files in payload["attempts"].items():
        if files is not None:
            payload["attempts"][arm] = {k: files[k] for k in targets}
    return {k: current[k] for k in targets}


def _parallel_definitions(path, old, now, proposal):
    """Keep verified definitions first when both workers insert at the same boundary."""
    if not path.endswith(".py"):
        return None
    base, first, second = (s.splitlines(True) for s in (old, now, proposal))
    at = next((i for i, (a, b) in enumerate(zip(base, first)) if a != b), len(base))
    middle = at + len(first) - len(base)
    end = at + len(second) - len(base)
    if not (at < middle and at < end and first[middle:] == second[end:] == base[at:]):
        return None
    if second[:at] != base[:at] or not first[middle - 1].endswith(("\n", "\r")):
        return None
    merged = "".join(first[:middle] + second[at:])
    last = middle + end - at
    try:
        tree = ast.parse(merged)
        for scope in [tree, *(n for n in tree.body if isinstance(n, ast.ClassDef))]:
            body = scope.body
            left = [n for n in body if at < n.lineno <= middle]
            right = [n for n in body if middle < n.lineno <= last]
            if not left or not right:
                continue
            added = left + right
            names = {getattr(n, "name", None) for n in body if n not in added}
            for node in ast.walk(scope):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    names.add(node.id)
                if isinstance(node, ast.alias):
                    names.add(node.asname or node.name.split(".")[0])
            for node in added:
                if (
                    not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    or node.name in names
                    or node.decorator_list
                    or any(isinstance(n, ast.Call) for n in ast.walk(node.args))
                ):
                    return None
                names.add(node.name)
            # Each side must survive intact, including indentation and scope.
            for removed, source in ((left, proposal), (right, now), (added, old)):
                scope.body = [n for n in body if n not in removed]
                if ast.dump(tree) != ast.dump(ast.parse(source)):
                    return None
            return merged
    except (SyntaxError, ValueError, RecursionError):
        return None
    return None


def preserve_siblings(db, rid, payload, current):
    """Project the frozen proposals onto verified sibling edits, without touching disk."""
    from .followup import sibling_write

    single = payload["file"] if isinstance(payload["file"], str) else None

    def files(value):
        return {single: value} if single else dict(value)

    attempts = {arm: files(v) for arm, v in payload["attempts"].items() if v is not None}
    base = files(payload["base"])
    changed = []
    for path, now in files(current).items():
        old = base[path]
        if now == old:
            continue
        if not old or not now or not sibling_write(db, rid, path, old, now):
            return
        changed.append(path)
        sibling = _replacements(old, now)
        try:
            if expand(old, sibling) != now:
                return
            for proposal in attempts.values():
                text = proposal[path]
                if text == old:
                    proposal[path] = now
                    continue
                edits = _replacements(old, text)
                if expand(old, edits) != text:
                    return
                merged = None
                with suppress(ValueError):
                    candidate = expand(text, sibling)
                    if expand(now, edits) == candidate:
                        merged = candidate
                if merged is None:
                    merged = _parallel_definitions(path, old, now, text)
                    if merged is None:
                        return
                proposal[path] = merged
        except ValueError:
            return  # Missing, overlapping or ambiguous anchors. Keep the conflict guard.
    payload.update(base=current, base_hash=digest(current), parallel_changes=changed)
    for arm, result in attempts.items():
        payload["attempts"][arm] = result[single] if single else result


def end_turn(store, cfg, session, turn, units):
    """Recover missing confirmations and count merged files without awarding a winner."""
    from .core import Engine, _file_hashes, file_matches, snapshot

    with store.db() as db:
        pending = db.execute(
            """SELECT r.id,json_quote(json_extract(r.data,'$.payload.file'))
            FROM units u JOIN runs r USING(id)
            WHERE u.session=? AND u.turn=? AND json_extract(r.data,'$.cli_pair')=1
            AND json_extract(r.data,'$.stage') IN ('selected','decided')
            AND json_extract(r.data,'$.payload.offered') IS NOT NULL""",
            (session, turn),
        ).fetchall()
    if not pending:
        return
    engine = Engine(cfg, store.folder)
    for rid, selected_paths in pending:
        unit = units.get(rid)
        if not unit or unit.get("read_only") or unit.get("backup") != cfg["backup"]:
            continue
        with suppress(KeyError, ValueError, TypeError, OSError, sqlite3.Error):
            # Reading a checkout can invoke Git. Never hold up a concurrent delivery.
            path = json.loads(selected_paths) or unit["file"]
            current = snapshot(cfg, path, verification=True)
            with store.locked_run(rid) as (db, row):
                if row["stage"] == "selected":
                    engine._confirm(db, row, current)
                elif row["stage"] == "decided" and not row.get("readback"):
                    offered = row["payload"]["offered"]
                    counts = file_matches(current=_file_hashes(path, current), **offered)
                    row.update(readback="observed", readback_ts=time.time(), file_matches=counts)
                    del row["payload"]


def _input_gaps(row, delivery):
    """Preserve independent evidence, including disagreements with self-reports."""
    gaps = sorted(delivery)
    if row.get("alignment") == "different":
        issue = row.get("alignment_issue")
        gaps.append(issue if issue in ALIGNMENT_ISSUES else "parent_different")
    elif row.get("alignment") != "matched":
        gaps.append("parent_unknown")
    native = row.get("a") or {}
    if native.get("extra_sources"):
        gaps.append("observed_tools")
    context = native.get("reported_context", native.get("context"))
    if context != "shared_only":
        gaps.append("native_extra" if context == "extra" else "native_unknown")
    return [g for g in dict.fromkeys(gaps) if g in INPUT_GAPS]


def observation(r):
    """Project a content-free MCP record onto the common handoff reporting fields."""
    gaps = delivery_gaps(r)
    aligned = (
        not gaps
        and r.get("alignment") == "matched"
        and r.get("a", {}).get("context") == "shared_only"
    )
    out = {k: v for k, v in r.items() if k not in ("payload", "evaluation", "judge_model")}
    out.update(
        source="delegate",
        runtime="frozen",
        read_only=r["kind"] == "answer",
        parity=aligned,
        comparable=aligned,
        parent_model=r.get("judge_model"),
        verified=r["stage"] == "verified" and not r.get("identical"),
        parent_vote=(r.get("selected") or r.get("decision"))
        if r.get("handoff") == "review" and not r.get("applied_before_choice")
        else None,
        source_count=r.get("file_count"),
    )
    if not r.get("started") and (r.get("b") or {}).get("status") in ("stale", "launch_failed"):
        out.setdefault("reason", r["b"]["status"])
    # The shared report uses selected for file evidence. A vote alone has no readback.
    out.pop("selected", None)
    if r.get("handoff") == "review" and r.get("decision"):
        out["input_gaps"] = _input_gaps(r, gaps)
    if r["stage"] == "verified":
        out["selected"] = "same" if r.get("identical") else r.get("selected")
    elif r["stage"] == "unchanged":
        out["selected"] = "unchanged"
    elif r.get("readback") in ("text_mismatch", "artifact_mismatch"):
        out["selected"] = "unmatched"
    if r.get("candidate_finished") and r.get("cutoff"):
        out["lead_ms"] = round(1000 * (r["cutoff"] - r["candidate_finished"]))
    out.update(r.get("evaluation", {}))
    if gaps and r.get("decision"):
        out.setdefault("reason", gaps[0])
    # A worker can finish without the parent ever fetching a proposal.
    # Only the first review freezes delivery, including when B arrived in the gap.
    if r.get("handoff") and r.get("review_ts"):
        out["ready"] = r["handoff"] != "native"
        finished = r.get("candidate_finished")
        # Paused or stale jobs may still report paid usage without ever being offered.
        if (
            finished
            and (r.get("b") or {}).get("status") == "ok"
            and (
                r["handoff"] == "review" or (r["handoff"] == "native" and finished > r["review_ts"])
            )
        ):
            out["review_lead_ms"] = round(1000 * (r["review_ts"] - finished))
        if r["handoff"] == "native":
            # A missing delivery has no measurable lead. Do not infer a loss.
            status = (r.get("b") or {}).get("status")
            if "review_lead_ms" in out:
                out["native_only_reason"] = "completed_late"
            elif status == "ok":
                out["native_only_reason"] = "not_offered"
            elif status:
                out["native_only_reason"] = "unsuccessful"
            else:
                out["native_only_reason"] = "no_result_yet"
    else:
        out.pop("handoff", None)
        out.pop("presented_first", None)
    return out
