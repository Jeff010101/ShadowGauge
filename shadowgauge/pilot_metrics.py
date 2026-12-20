"""Compare all assigned sessions within the policy that randomized them."""

import math
from collections import Counter, defaultdict

from .metrics import model_key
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


def check_status(value):
    return value if isinstance(value, str) and value in ("pass", "fail") else "unknown"


def _valid_block_id(value):
    return type(value) is int and value > 0


def _composition(members):
    """Describe the assigned sessions without filtering the comparison."""
    profiles = set()
    for row in members:
        policy = row.get("policy")
        observed = row.get("actual_models")
        category = row.get("category")
        if (
            (row.get("assigned_policy") or policy) != policy
            or row.get("model_changed")
            or not isinstance(observed, list)
            or len(observed) != 1
            or not (model := model_key(observed[0]))
            or not isinstance(category, str)
            or category.strip().casefold() in ("", "unknown", "skipped")
        ):
            return "unknown"
        profiles.add((model, category.strip()))
    return "same" if len(profiles) == 1 else "different"


def _classify(native, hybrid):
    """Return (kind, side): sign of Native minus mean Hybrid, or the missing side."""
    if native is None or None in hybrid:
        if native is None:
            return "missing", "both" if None in hybrid else "native_only"
        return "missing", "hybrid_only"
    # n - sum(h)/len(h) compared to zero, without float rounding.
    delta = native * len(hybrid) - sum(hybrid)
    return "positive" if delta > 0 else "negative" if delta < 0 else "zero", None


def _check_group(members):
    statuses = [check_status(r.get("independent")) for r in members]
    if "fail" in statuses:
        return "any_fail"
    return "all_pass" if all(s == "pass" for s in statuses) else "unknown"


def _summarize_blocks(by_id):
    """Count complete/incomplete blocks and sign of Native minus mean Hybrid."""
    out = {"complete": 0, "incomplete": 0, "missing_counts": {}}
    composition = {"same": 0, "different": 0, "unknown": 0}
    metrics = ("combined_tokens", "parent_tokens")
    for metric in metrics:
        out[metric] = {"measured": 0, "positive": 0, "zero": 0, "negative": 0}
        out["missing_counts"][metric] = {"native_only": 0, "hybrid_only": 0, "both": 0}
    out["by_check"] = {
        group: {
            metric: {"positive": 0, "zero": 0, "negative": 0, "missing": 0} for metric in metrics
        }
        for group in ("all_pass", "any_fail", "unknown")
    }
    for members in by_id.values():
        sizes = [r.get("block_size") for r in members]
        size = sizes[0]
        natives = [r for r in members if r.get("arm") == "native"]
        hybrids = [r for r in members if r.get("arm") == "hybrid"]
        ok = (
            type(size) is int
            and size in (2, 4)
            and all(type(s) is int and s == size for s in sizes)
            and len(natives) == 1
            and len(hybrids) == size - 1
        )
        if not ok:
            out["incomplete"] += 1
            continue
        out["complete"] += 1
        composition[_composition(members)] += 1
        native = session_values(natives[0])
        hybrid = [session_values(r) for r in hybrids]
        checked = out["by_check"][_check_group(members)]
        for metric in metrics:
            kind, side = _classify(native[metric], [v[metric] for v in hybrid])
            checked[metric][kind] += 1
            if kind == "missing":
                out["missing_counts"][metric][side] += 1
                continue
            out[metric]["measured"] += 1
            out[metric][kind] += 1
    return out, composition


def comparisons(rows):
    """Native minus Hybrid. Don't estimate a difference from a subset of either arm."""
    groups = defaultdict(lambda: {"native": [], "hybrid": []})
    block_groups = defaultdict(lambda: defaultdict(list))
    for row in rows:
        if row.get("mode") == "compare" and row.get("arm") in ("native", "hybrid"):
            policy = row.get("assigned_policy") or row.get("policy") or "unknown"
            groups[policy][row["arm"]].append(row)
            if policy != "unknown" and _valid_block_id(row.get("block")):
                block_groups[policy][row["block"]].append(row)
    result = []
    fields = tuple(METRICS) + tuple(
        f"{scope}_{part}"
        for scope in ("parent", "client", "candidate", "combined")
        for part in ("input", "output")
    )
    for policy, arms in sorted(groups.items()):
        item = {"policy": policy, "native": {}, "hybrid": {}, "difference": {}}
        for arm, members in arms.items():
            checks = Counter(check_status(r.get("independent")) for r in members)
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
                    "unknown": checks["unknown"],
                },
                "known": counts,
                "mean": means,
            }
        for key in fields:
            a, b = (item[arm]["mean"].get(key) for arm in arms)
            item["difference"][key] = (
                a - b if a is not None and b is not None and policy != "unknown" else None
            )
        item["blocks"], item["composition"] = _summarize_blocks(block_groups.get(policy, {}))
        result.append(item)
    return result
