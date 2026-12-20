"""Voluntary, cumulative M1 counts. No uploads or changes to the task path."""

import json
import re
import secrets
from collections import Counter, defaultdict

from .core import Store, digest
from .shadow import counts, records
from .shadow_review import summary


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
    if not cfg.get("unified") or not (folder / "metrics.sqlite").is_file():
        raise ValueError("Run a task in a unified installation before exporting.")
    store = Store(folder)
    since = cfg["since"]
    rows = records(store, since, store.metrics()[0])
    stats = _counters(rows, counts(store, since))
    if not stats["observed"]:
        raise ValueError("No observed delegations in this installation yet.")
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
        "version": 1,
        "client": cfg["client"],
        "route": route,
        "series": series,
        "revision": revision,
        "counts": stats,
    }
    path = folder / f"contribution-{series}-{revision}.json"
    with path.open("x", encoding="utf8") as f:
        json.dump(snapshot, f, indent=2, sort_keys=True)
    return path


def pool(paths):
    """Select one complete snapshot per series. A correction can lower a count."""
    fields = _counters([], {}).keys()
    latest = {}
    for path in paths:
        item = json.loads(path.read_text("utf8"))
        if not (
            isinstance(item, dict)
            and item.keys() == {"version", "client", "route", "series", "revision", "counts"}
            and type(item["version"]) is int
            and item["version"] == 1
            and item["client"] in ("codex", "claude", "vscode")
            and all(
                isinstance(item[k], str) and re.fullmatch("[0-9a-f]{32}", item[k])
                for k in ("route", "series")
            )
            and type(item["revision"]) is int
            and item["revision"] > 0
            and isinstance(item["counts"], dict)
            and item["counts"].keys() == fields
            and all(type(v) is int and v >= 0 for v in item["counts"].values())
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
        group.update(item["counts"])
    return [
        {"client": client, "route": route, "counts": totals[client, route]}
        for client, route in sorted(totals)
    ]
