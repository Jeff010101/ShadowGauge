"""Compare all assigned sessions within the policy that randomized them."""

import math
from collections import Counter, defaultdict

from .offload import calls_of

METRICS = {
    "parent_tokens": "Parent tokens",
    "client_tokens": "Copilot tokens including agents",
    "candidate_tokens": "External API tokens",
    "combined_tokens": "Copilot + external tokens",
    "failed_candidate_tokens": "External API tokens on failed calls",
    "copilot_nano_aiu": "Copilot nanoAIU",
    "candidate_usd": "External API estimated USD",
    "submit_to_done_s": "Session span from submission (s)",
    "parent_turn_s": "Time in parent turns (s)",
    "parent_failed_checks": "Failed parent checks",
    "parent_repairs": "Parent writes after failed checks",
}


def _total(values, *, integer=True):
    total = 0
    for v in values:
        if type(v) is not int and (integer or type(v) is not float or not math.isfinite(v)):
            return None
        if v < 0:
            return None
        total += v
    return total


def session_values(row):
    """Keep missing fields unknown. Cache and reasoning counters overlap other counts."""
    calls = [c for c in calls_of(row) if c.get("dispatched") is not False]
    values = {}
    for part in ("input", "output"):
        key = part + "Tokens"
        # Older summaries measured only the initially selected model. The
        # observer now emits parent_usage even if the main meter is missing.
        for scope, field in (("parent", "parent_usage"), ("client", "copilot_usage")):
            usage = (row.get(field) or {}) if "parent_usage" in row else {}
            values[f"{scope}_{part}"] = _total([usage.get(key)])
        external = _total(c.get(part) for c in calls)
        values[f"candidate_{part}"] = external
        values[f"combined_{part}"] = _total([values[f"client_{part}"], external])
    for scope in ("parent", "client", "candidate", "combined"):
        values[f"{scope}_tokens"] = _total(values[f"{scope}_{k}"] for k in ("input", "output"))
    # Failed tokens are a subset of candidate_tokens; never add them again.
    failed, pending = [], False
    for c in calls:
        status = c.get("status")
        if not status or status == "started":
            pending = True
        elif status not in ("advice", "proposed"):
            failed.extend((c.get("input"), c.get("output")))
    values["failed_candidate_tokens"] = None if pending else _total(failed)
    values["candidate_usd"] = _total((c.get("estimated_usd") for c in calls), integer=False)
    # Checkpoints can precede an interrupted or unobserved final turn.
    values["copilot_nano_aiu"] = (
        _total([row.get("copilot_nano_aiu")], integer=False)
        if row.get("usage_source") == "shutdown"
        else None
    )
    for key in ("submit_to_done_s", "parent_turn_s"):
        values[key] = _total([row.get(key)], integer=False) if row.get("complete") is True else None
    for key in ("parent_failed_checks", "parent_repairs"):
        values[key] = _total([row.get(key)])
    if row.get("state") in ("open", "background"):
        return dict.fromkeys(values)
    return values


def comparisons(rows):
    """Native minus Hybrid. Don't estimate a difference from a subset of either arm."""
    groups = defaultdict(lambda: {"native": [], "hybrid": []})
    for row in rows:
        if row.get("mode") == "compare" and row.get("arm") in ("native", "hybrid"):
            policy = row.get("assigned_policy") or row.get("policy") or "unknown"
            groups[policy][row["arm"]].append(row)
    result = []
    fields = tuple(METRICS) + tuple(
        f"{scope}_{part}"
        for scope in ("parent", "client", "candidate", "combined")
        for part in ("input", "output")
    )
    for policy, arms in sorted(groups.items()):
        item = {"policy": policy, "native": {}, "hybrid": {}, "difference": {}}
        for arm, members in arms.items():
            checks = Counter(r.get("independent") for r in members)
            totals = [session_values(r) for r in members]
            counts, means = {}, {}
            for key in fields:
                known = [t[key] for t in totals if t[key] is not None]
                counts[key] = len(known)
                means[key] = (
                    sum(known) / len(known) if known and len(known) == len(members) else None
                )
            item[arm] = {
                "sessions": len(members),
                "completed": sum(r.get("complete") is True for r in members),
                "changed_policy": sum(
                    (r.get("assigned_policy") or r.get("policy")) != r.get("policy")
                    for r in members
                ),
                "no_dispatch": sum(
                    not any(c.get("dispatched") is not False for c in calls_of(r)) for r in members
                ),
                "models": dict(Counter(r.get("model") or "unknown" for r in members)),
                "independent": {
                    "pass": checks["pass"],
                    "fail": checks["fail"],
                    "unknown": len(members) - checks["pass"] - checks["fail"],
                },
                "known": counts,
                "mean": means,
            }
        for key in fields:
            a, b = (item[arm]["mean"].get(key) for arm in arms)
            item["difference"][key] = (
                a - b if a is not None and b is not None and policy != "unknown" else None
            )
        result.append(item)
    return result
