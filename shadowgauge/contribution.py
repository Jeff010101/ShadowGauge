"""Voluntary, cumulative M1 counts. No uploads or changes to the task path."""

import json
import re
import secrets
import sqlite3
import time
from collections import Counter, defaultdict
from contextlib import closing

from . import outcomes as _outcomes
from .core import Store, digest
from .shadow import counts, records
from .shadow_review import summary

_ACTIONS = {"action_observed", "action_parent", "action_sent", "action_usable", "action_agreed"}
_VOTES = ("a", "b", "tie", "neither")
_GAPS = [
    "unobserved",
    "registered",
    "planning",
    "planned",
    "opt_out",
    "service_error",
    "reviewing",
    "revised",
    "paused",
    "sensitive",
    "unresolved_plan",
    "context_missing",
    "source_budget",
    "candidate_failed",
    "missing_artifact",
    "diverged_delivery",
    "missing_source",
    "unverified_checkout",
    "unverified_tools",
    "drift",
    "no_delivery",
    "existing_pair",
    "interrupted",
    "attachment",
    "untracked_edit",
    "unknown_evidence",
    "inconclusive",
    "review_failed",
    "execution_unmatched",
]
_JUDGES = ("both", "native_only", "candidate_only", "neither", "unknown")
_JUDGE_FIELDS = ("paired", "accepted_a", "accepted_b", *_VOTES)


def _fixed(out, prefix, values, labels):
    """Fixed labels only. Anything unexpected is folded into 'other'."""
    for label in labels:
        out[f"{prefix}_{label}"] = values.get(label, 0)
    out[f"{prefix}_other"] = sum(v for k, v in values.items() if k not in labels)


def _outcome_fields(data):
    """User-visible request outcomes, prefixed to keep them apart from delegations."""
    out = {}
    for actor, v in data["coverage"].items():
        out[f"outcome_{actor}_total"], out[f"outcome_{actor}_paired"] = v["total"], v["paired"]
    for actor, routes in data["paired_by_route"].items():
        # delegate = parent-visible proposals, background = final deliverables.
        for route in ("delegate", "background", "unknown"):
            out[f"outcome_{actor}_paired_{route}"] = routes.get(route, 0)
    _fixed(out, "outcome_vote", data["offline"], _VOTES)
    _fixed(out, "outcome_artifact_only", data["artifact_only"], _VOTES)
    _fixed(
        out, "outcome_parent_vote", data["parent_votes"], ("a", "b", "mix", "tie", "reject", "same")
    )
    _fixed(
        out,
        "outcome_verified_choice",
        data["verified_choices"],
        ("a", "b", "mix", "tie", "reject", "same"),
    )
    _fixed(out, "outcome_gap", data["gaps"], _GAPS)
    for arm in "ab":
        out[f"outcome_accepted_{arm}"] = data["accepted"].get(arm, 0)
    for kind, bucket in data["evidence"].items():
        out[f"outcome_evidence_{kind}"] = bucket["paired"]
    for arm in "ab":
        out[f"outcome_artifact_accepted_{arm}"] = data["artifact_accepted"].get(arm, 0)
    judges = data["by_judge"]
    for group in _JUDGES:
        for name in _JUDGE_FIELDS:
            out[f"outcome_judge_{group}_{name}"] = (judges.get(group) or {}).get(name, 0)
    return out


_OUTCOMES = set(_outcome_fields(_outcomes.summary([], 0)))


def _outcome_counts(folder, since):
    """Summarize each session separately so revisions never link across sessions."""
    path = folder / "outcomes.sqlite"
    if not path.is_file():
        return {}
    sessions = defaultdict(list)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='outcomes'").fetchone():
            return {}
        for session, raw in db.execute("SELECT session, row FROM outcomes"):
            row = json.loads(raw)
            if row.get("started", 0) >= since:
                sessions[session].append(row)
    total = Counter(dict.fromkeys(_OUTCOMES, 0))
    now = time.time()
    for rows in sessions.values():
        rows.sort(key=lambda r: r["started"])
        total.update(_outcome_fields(_outcomes.summary(rows, now)))
    return dict(total) if total["outcome_all_total"] else {}


def action_series(cfg):
    return digest(json.dumps([cfg["since"], cfg["b"]["url"], cfg["b"]["model"]]))


def _action_counts(folder, cfg):
    """Only live observations registered by this installation's task-context reader."""
    path = folder / "decisions.sqlite"
    if cfg["client"] != "vscode" or not path.is_file():
        return {}
    stats = dict.fromkeys(_ACTIONS, 0)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='action_observations'"
        ).fetchone():
            return {}
        for parent, raw in db.execute(
            "SELECT parent, result FROM action_observations LEFT JOIN decisions USING(id) WHERE series=?",
            (action_series(cfg),),
        ):
            row = json.loads(raw) if raw else {}
            sent = bool(row.get("dispatched"))
            usable = sent and row.get("status") == "ok"
            stats["action_observed"] += 1
            stats["action_parent"] += parent
            stats["action_sent"] += sent
            stats["action_usable"] += usable
            stats["action_agreed"] += usable and bool(row.get("kind_match"))
    return stats if stats["action_observed"] else {}


def _counters(rows, dispatches):
    # Only additive counts with fixed names leave the profile. Reuse the report
    # denominators and keep model labels, task identifiers and free text local.
    data = summary(rows, dispatches)
    handoff = data["handoff"]
    workers = data["worker_comparison"]
    out = {k: data[k] for k in ("observed", "started", "completed", "unmatched")}
    out.update(
        {k: workers[k] for k in ("timed", "api_first", "native_first", "tied", "missing_tokens")}
    )
    for arm in "ab":
        out[f"{arm}_ok"] = data["by_arm"][arm]["ok"]
        out[f"verified_{arm}"] = handoff["adopted"][arm]
        out[f"distinct_verified_{arm}"] = handoff["primary_adopted"][arm]
    for name, labels in (
        ("choice", "a b same mix tie reject unknown"),
        ("quality", "a b equal unknown"),
        ("acceptable", "a b both neither unknown"),
    ):
        for group, prefix in (("all", ""), ("different", "distinct_")):
            ratings = handoff["ratings"][group]
            out[prefix + "reviews"] = ratings["reviews"]
            for label in labels.split():
                out[f"{prefix}{name}_{label}"] = ratings[name].get(label, 0)
    for meter in ("codex_turn", "claude_messages", "host_total", "input_output"):
        scope = workers["tokens"].get(meter, {})
        for field in ("pairs", "a", "b"):
            out[f"{meter}_{field}"] = scope.get(field, 0)
    return out


def contribute(folder, cfg):
    if not cfg.get("unified"):
        raise ValueError("Run a task in a unified installation before exporting.")
    actions = _action_counts(folder, cfg)
    since = cfg["since"]
    if cfg.get("outcomes"):
        from .outcome_watch import settle_abandoned

        settle_abandoned(folder)
    outcomes = _outcome_counts(folder, since)
    metered = (folder / "metrics.sqlite").is_file()
    if not actions and not outcomes and not metered:
        raise ValueError("Run a task in a unified installation before exporting.")
    store = Store(folder)
    if metered:
        stats = _counters(records(store, since, store.metrics()[0]), counts(store, since))
    else:
        stats = _counters([], {})
    if not stats["observed"] and not actions and not outcomes:
        raise ValueError(
            "No observed delegations, outcomes or live actions in this installation yet."
        )
    # Compatible upgrades retain 'since'. A new experiment gets a new random
    # identity. Revisions let the collector replace earlier outcomes after edits.
    with store.db() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS exports (since REAL PRIMARY KEY, series TEXT, revision INTEGER)"
        )
        db.execute("INSERT OR IGNORE INTO exports VALUES (?, ?, 0)", (since, secrets.token_hex(16)))
        db.execute("UPDATE exports SET revision=revision+1 WHERE since=?", (since,))
        series, revision = db.execute(
            "SELECT series, revision FROM exports WHERE since=?", (since,)
        ).fetchone()
    route = digest({k: cfg["b"][k] for k in ("url", "model")})[:32]
    snapshot = {
        "version": 3 if outcomes else 2 if actions else 1,
        "client": cfg["client"],
        "route": route,
        "series": series,
        "revision": revision,
        "counts": stats,
    }
    if actions:
        stats.update(actions)
    if outcomes:
        snapshot["outcomes"] = outcomes
    path = folder / f"contribution-{series}-{revision}.json"
    with path.open("x", encoding="utf8") as f:
        json.dump(snapshot, f, indent=2, sort_keys=True)
    return path


def _consistent(c):
    """Verify partitions without conflating acceptability and preference."""
    total, paired = c["outcome_all_total"], c["outcome_all_paired"]
    actors = ("parent", "mixed", "delegated")
    for field in ("total", "paired"):
        if c[f"outcome_all_{field}"] != sum(c[f"outcome_{a}_{field}"] for a in actors):
            return False
    for a in actors:
        prefix = f"outcome_{a}_paired"
        if c[prefix] > c[f"outcome_{a}_total"] or c[prefix] != sum(
            c[prefix + "_" + route] for route in ("delegate", "background", "unknown")
        ):
            return False
    return (
        total == paired + sum(v for k, v in c.items() if k.startswith("outcome_gap_"))
        and paired == sum(v for k, v in c.items() if k.startswith("outcome_evidence_"))
        and paired == sum(c["outcome_vote_" + v] for v in _VOTES)
        and paired == sum(c[f"outcome_judge_{g}_paired"] for g in _JUDGES)
        and all(
            c[f"outcome_judge_{g}_paired"] == sum(c[f"outcome_judge_{g}_{v}"] for v in _VOTES)
            for g in _JUDGES
        )
    )


def pool(paths):
    """Select one complete snapshot per series. A correction can lower a count.

    Older snapshots lack some sections. Those stay unknown: the *_series
    counters give the number of series behind each section.
    """
    fields = _counters([], {}).keys()
    base = {"version", "client", "route", "series", "revision", "counts"}

    def valid_counts(item):
        version = item["version"]
        if version == 3:
            if item.keys() != base | {"outcomes"} or not isinstance(item["outcomes"], dict):
                return False
            if item["outcomes"].keys() != _OUTCOMES:
                return False
        elif item.keys() != base:
            return False
        if item["counts"].keys() == fields:
            return version != 2
        return (
            version != 1
            and item["client"] == "vscode"
            and item["counts"].keys() == fields | _ACTIONS
        )

    latest = {}
    for path in paths:
        item = json.loads(path.read_text("utf8"))
        if not (
            isinstance(item, dict)
            and base <= item.keys()
            and type(item["version"]) is int
            and item["version"] in (1, 2, 3)
            and item["client"] in ("codex", "claude", "vscode")
            and all(
                isinstance(item[k], str) and re.fullmatch("[0-9a-f]{32}", item[k])
                for k in ("route", "series")
            )
            and type(item["revision"]) is int
            and item["revision"] > 0
            and isinstance(item["counts"], dict)
            and valid_counts(item)
            and all(
                type(v) is int and v >= 0
                for k in ("counts", "outcomes")
                for v in item.get(k, {}).values()
            )
            and ("outcomes" not in item or _consistent(item["outcomes"]))
        ):
            raise ValueError("Expected a ShadowGauge contribution with integer counters.")
        old = latest.get(item["series"])
        if old and (
            old["client"] != item["client"]
            or old["route"] != item["route"]
            or old["revision"] == item["revision"]
            and old != item
        ):
            raise ValueError("Conflicting contribution snapshots.")
        if not old or item["revision"] > old["revision"]:
            latest[item["series"]] = item
    totals = defaultdict(Counter)
    for item in latest.values():
        group = totals[item["client"], item["route"]]
        group["series"] += 1
        group["action_series"] += "action_observed" in item["counts"]
        group["outcome_series"] += "outcomes" in item
        group.update(item["counts"])
        group.update(item.get("outcomes", {}))
    return [
        {"client": client, "route": route, "counts": totals[client, route]}
        for client, route in sorted(totals)
    ]
