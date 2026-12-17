"""Content-free aggregate statistics for ShadowGauge reports."""

from collections import Counter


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


def measure(rows):
    decided = [r for r in rows if r.get("decision")]
    valid = [r for r in decided if not exclusion(r)]
    counts = Counter(r["decision"] for r in valid)
    applied = Counter(r["selected"] for r in rows if r["stage"] == "verified")
    return len(decided), len(valid), counts, applied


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
