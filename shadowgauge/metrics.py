"""Content-free aggregate statistics for ShadowGauge reports."""

import re
from collections import Counter

WORKER_POLICY = "catalog_dispatch"
ALIGNMENT_ISSUES = (
    "missing_criteria",
    "private_hints",
    "different_sources",
    "different_tools",
    "other",
)


# Only these labels can cross the boundary into reports and offline counts.
INPUT_GAPS = (
    *ALIGNMENT_ISSUES,
    "parent_different",
    "parent_unknown",
    "native_extra",
    "native_unknown",
    "observed_tools",
    "partial_brief",
    "partial_review",
)


def delivery_gaps(row):
    return [
        "partial_brief" if view == "worker" else "partial_review"
        for view, (served, total) in row.get("pages", {}).items()
        if served < total
    ]


def incomplete_delivery(row):
    """Scoring keeps its original first exclusion reason."""
    gaps = delivery_gaps(row)
    return gaps[0] if gaps else ""


def exclusion(row):
    if not row.get("decision"):
        return "pending"
    if not all(row.get(k, {}).get("status") == "ok" for k in ("a", "b")):
        return "missing_candidate"
    if row.get("score_eligible") is not True:
        return row.get("exclude_reason") or "legacy_unverified"
    if not row.get("brief_sha256") or row.get("alignment") != "matched":
        return "unverified"
    if row["mode"] == "native" and row["a"].get("context") != "shared_only":
        return "extra_or_unknown_context"
    return ""


def attributed(row, value):
    """The parent can pick a label even when the deliverables are indistinguishable."""
    if value in ("a", "b") and (row.get("identical") or row.get("selected") == "same"):
        return "same"
    return value


def verdicts(rows):
    return Counter(attributed(r, r["decision"]) for r in rows)


def verified_edits(rows):
    """A verified copy of identical proposals cannot be attributed to either worker."""
    return Counter(
        attributed(r, r["selected"])
        for r in rows
        if r["stage"] == "verified" and r.get("kind") != "answer"
    )


def measure(rows):
    decided = [r for r in rows if r.get("decision")]
    valid = [r for r in decided if not exclusion(r)]
    return len(decided), len(valid), verdicts(valid), verified_edits(rows)


def paired_latency(rows):
    """Summarize eligible latency pairs using the median of b.ms - a.ms.

    Consume rows once without modifying them. Only nonnegative integer
    timings count; booleans are not timings, despite being int subclasses.
    A positive delta means A was faster, and a negative delta means B was.
    """
    result = {
        "count": 0,
        "a_faster": 0,
        "b_faster": 0,
        "ties": 0,
        "median_delta_ms": None,
    }
    deltas = []
    for row in rows:
        if exclusion(row):
            continue
        a_ms = row["a"].get("ms")
        b_ms = row["b"].get("ms")
        if not all(
            isinstance(ms, int) and not isinstance(ms, bool) and ms >= 0 for ms in (a_ms, b_ms)
        ):
            continue
        delta = b_ms - a_ms
        deltas.append(delta)
        if delta > 0:
            result["a_faster"] += 1
        elif delta < 0:
            result["b_faster"] += 1
        else:
            result["ties"] += 1

    count = len(deltas)
    result["count"] = count
    if count:
        deltas.sort()
        middle = count // 2
        result["median_delta_ms"] = (
            deltas[middle] if count % 2 else (deltas[middle - 1] + deltas[middle]) / 2
        )
    return result


def model_key(value):
    """Compare reported model IDs, never requested models or routing aliases."""
    if not isinstance(value, str):
        return None
    token = value.strip().casefold()
    for prefix in ("anthropic/", "openai/", "google/"):
        if token.startswith(prefix):
            token = token[len(prefix) :]
            break
    if not re.fullmatch(r"[a-z0-9][a-z0-9._ -]*", token):
        return None
    token = re.sub(r"[._ -]+", "-", token)
    if token in {
        "auto",
        "default",
        "unknown",
        "inherit",
        "none",
        "null",
        "native",
    }:
        return None
    return token


def _worker_models(worker):
    models = worker.get("models", [])
    if not isinstance(models, list) or worker.get("model_incomplete"):
        return set()
    keys = {model_key(m) for m in [worker.get("model"), *models]}
    return set() if None in keys else keys


def judge_match(row, arm, field="judge_model"):
    judge = model_key(row.get(field))
    worker = row.get(arm) or {}
    keys = _worker_models(worker)
    if not judge or not keys:
        return None
    if (
        row.get("cli_pair")
        and arm == "a"
        and field in ("parent_model", "judge_model", "review_model")
    ):
        # A configured alias can differ from the model reported for that very same call.
        sources = {row.get("judge_model_source"), worker.get("model_source")}
        if sources == {"post_tool_use", "response"} and judge not in keys:
            return None
    return judge in keys


def judge_group(row, field="judge_model"):
    """Model relationship only. Eligibility and real execution are checked separately."""
    a, b = judge_match(row, "a", field), judge_match(row, "b", field)
    if a is None or b is None:
        return "unknown"
    if a and b:
        return "both"
    if a or b:
        return "native_only" if a else "candidate_only"
    return "neither"


def judge_sample(row):
    return row["mode"] == "native" and not row.get("fixture") and not exclusion(row)


def primary_comparison(row):
    return judge_sample(row) and judge_group(row) == "neither"


def choice_summary(group):
    """Selection includes tie-breaks. Combined and rejected pairs stay in the denominator."""
    n = len(group)
    selected = Counter(attributed(r, r.get("selected")) for r in group)
    return {
        "valid": n,
        "verdicts": dict(verdicts(group)),
        "identical_choices": selected["same"],
        "selected": {arm: selected[arm] for arm in ("a", "b")},
        "selection_rate": {arm: selected[arm] / n if n else None for arm in ("a", "b")},
        "verified_edits": dict(verified_edits(group)),
    }


def worker_experiment(runs, assignments, since=0):
    """Group by the random draw, never by whether the worker obeyed it."""
    out = {}
    for strategy in ("default", "encouraged"):
        group = [
            r
            for r in runs
            if r.get("worker_strategy") == strategy
            and r.get("assignment_ts", r.get("ts", 0)) >= since
            and r["mode"] == "native"
        ]
        policies = {}
        for row in group:
            policies.setdefault(row.get("worker_policy") or "generic", []).append(row)
        out[strategy] = {
            "assigned": assignments.get(strategy, 0) if assignments is not None else None,
            **_worker_results(group),
            "by_policy": {key: _worker_results(subset) for key, subset in policies.items()},
        }
    return out


def _worker_results(group):
    valid = [r for r in group if not exclusion(r)]
    workers = [r.get("a", {}) for r in group]
    # A single dispatch choice cannot be attributed to a mixed or incomplete run.
    known, compared, executed = [], [], Counter()
    for row, worker in zip(group, workers):
        models = _worker_models(worker)
        if len(models) != 1:
            continue
        actual = next(iter(models))
        executed[actual] += 1
        if parent := model_key(worker.get("dispatch_model")):
            known.append(parent != actual)
        if not row.get("choice_withdrawn") and (wanted := model_key(row.get("worker_choice"))):
            compared.append(wanted == actual)
    return {
        "started": len(group),
        "catalogs_reported": sum(bool(r.get("worker_options")) for r in group),
        "choices_observed": len(compared),
        "choices_matched": sum(compared),
        "parent_choices": dict(
            Counter(r["worker_choice"] for r in group if r.get("worker_choice"))
        ),
        "dispatches_observed": sum("task_model" in w for w in workers),
        "explicit_model_requests": sum(bool(w.get("task_model")) for w in workers),
        "requested_models": dict(Counter(w["task_model"] for w in workers if w.get("task_model"))),
        "executed_models": dict(executed),
        "light_dispatches": sum(w.get("task_agent") == "shadowgauge-light" for w in workers),
        "models_observed": len(known),
        "different_model": sum(known),
        "different_rate": sum(known) / len(known) if known else None,
        "primary": sum(primary_comparison(r) for r in valid),
        "candidate_ok": sum(r.get("b", {}).get("status") == "ok" for r in group),
        "by_arm": {arm: usage_summary(r.get(arm) for r in group) for arm in ("a", "b")},
        "latency": paired_latency(group),
        **choice_summary(valid),
    }


def paired_summary(runs, nudges, *, assignments=None, since=0):
    """One request can lead to multiple pairs. Self-reported alignment is required to score."""
    eligible = {row[3] for row in nudges if row[1] == "eligible"}
    valid = [r for r in runs if not exclusion(r)]
    dispatched = eligible.intersection(r.get("opportunity") for r in runs)
    artifacts = [r for r in runs if r["kind"] == "artifact"]
    latest = max(nudges, key=lambda n: n[0], default=None)
    latest_runs = [r for r in runs if latest and r.get("opportunity") == latest[3]]
    samples = [r for r in valid if judge_sample(r)]
    groups = {key: [] for key in ("neither", "native_only", "candidate_only", "both", "unknown")}
    overlap = {"same": [], "different": [], "unknown": []}
    for row in samples:
        groups[judge_group(row)].append(row)
        match = judge_match(row, "a")
        overlap["unknown" if match is None else "same" if match else "different"].append(row)
    return {
        "last_request": {
            "screening": latest[1],
            "pairs_started": len(latest_runs),
            "valid_pairs": sum(not exclusion(r) for r in latest_runs),
            "stages": dict(Counter(r["stage"] for r in latest_runs)),
            "verified_edits": dict(verified_edits(latest_runs)),
        }
        if latest
        else None,
        "skipped_requests": dict(Counter(row[1] for row in nudges if row[1] != "eligible")),
        "worker_experiment": worker_experiment(runs, assignments, since),
        "judge_groups": {key: choice_summary(group) for key, group in groups.items()},
        "judge_overlap": {key: choice_summary(group) for key, group in overlap.items()},
        "artifacts": {
            "started": len(artifacts),
            "inspected": sum(bool(r.get("artifacts_inspected")) for r in artifacts),
            "valid": sum(not exclusion(r) for r in artifacts),
            "verified": sum(r.get("artifacts_verified") is True for r in artifacts),
        },
        "observed_requests": len(nudges),
        "eligible_requests": len(eligible),
        "requests_with_pairs": len(dispatched),
        "request_coverage": len(dispatched) / len(eligible) if eligible else None,
        "requests_with_valid_pairs": len(
            eligible.intersection(r.get("opportunity") for r in valid)
        ),
        "pairs_started": len(runs),
        "session_only_pairs": sum(r.get("trigger") == "session_only" for r in runs),
        "by_arm": {arm: usage_summary(r.get(arm) for r in runs) for arm in ("a", "b")},
        "blind_decisions": sum(bool(r.get("decision")) for r in runs),
        "valid_pairs": len(valid),
        "valid_by_kind": dict(Counter(r["kind"] for r in valid)),
        "verdicts": dict(verdicts(valid)),
        "verified_edits": dict(verified_edits(runs)),
        "exclusions": dict(Counter(reason for r in runs if (reason := exclusion(r)))),
    }


def is_count(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def usage_summary(attempts):
    """Summarize per-arm results from a single-pass iterable.

    None entries (pending/missing arms) are skipped. Token sums only include
    records where both 'input' and 'output' are nonnegative ints; missing usage
    is never treated as zero.
    """
    count = ok = with_usage = 0
    failures = {}
    input_tokens = output_tokens = None

    for attempt in attempts:
        if attempt is None:
            continue
        count += 1
        status = attempt.get("status")
        if status == "ok":
            ok += 1
        else:
            failures[status] = failures.get(status, 0) + 1

        tokens_in = attempt.get("input")
        tokens_out = attempt.get("output")
        if is_count(tokens_in) and is_count(tokens_out):
            with_usage += 1
            input_tokens = (input_tokens or 0) + tokens_in
            output_tokens = (output_tokens or 0) + tokens_out

    return {
        "attempts": count,
        "ok": ok,
        "failures": failures,
        "with_usage": with_usage,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
    }
