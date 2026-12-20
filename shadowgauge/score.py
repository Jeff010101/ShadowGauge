"""Recompute paired observations from one local CSV without loading a profile."""

import csv
import re
from collections import Counter

from .metrics import INPUT_GAPS, model_key
from .shadow_review import (
    FILE_MATCH_KEYS,
    SELECTION_COLUMNS,
    VERDICTS,
    handoffs,
    late_distinct,
    model_selection,
    offline_summary,
    review_usage,
    verified_by_delivery,
    worker_comparison,
)

REQUIRED = {
    "Source",
    "Full ID",
    "Delivery",
    "Applied before choice",
    "Env match",
    "No known extra input",
    "Model group",
    "Quality",
    "Acceptable",
    "Parent choice",
    "Readback",
    "Verified",
    "Judge verdict",
    "B lead ms",
    "B calls",
    *(f"{arm} {key}" for arm in "AB" for key in ("Status", "Host total tokens", "Input", "Output")),
}


def _number(value, signed=False):
    if value in (None, "", "—"):
        return None
    if not re.fullmatch(r"-?[0-9]+" if signed else r"[0-9]+", value):
        raise ValueError("Invalid counter in shadow.csv.")
    return int(value)


def _sample(r):
    def arm(label):
        return {
            "status": "ok" if r[label + " Status"] == "ok" else "unknown",
            "host_total_tokens": _number(r[label + " Host total tokens"]),
            "input": _number(r[label + " Input"]),
            "output": _number(r[label + " Output"]),
        }

    a, b = arm("A"), arm("B")
    a["usage_source"] = r.get("A usage source")
    if (calls := _number(r["B calls"])) is not None:
        b["calls"] = calls
        if (metered := _number(r.get("B calls with usage"))) is not None:
            b["usage_calls"] = metered
    vote = r["Parent choice"]
    usage = {}
    for role in ("judge", "audit"):
        label = role.title()
        if calls := _number(r.get(label + " calls")):
            usage[role + "_status"] = r.get(label + " status")
            usage[role + "_calls"] = calls
            usage[role + "_usage_calls"] = _number(r.get(label + " calls with usage"))
            usage[role + "_known_tokens"] = _number(r.get(label + " known tokens"))
    if r["Source"] == "parent":
        b["ms"] = _number(r.get("B Duration ms"))
        return {
            **usage,
            "b": b
            if r["B Status"] not in ("", "—")
            or any(value is not None for k, value in b.items() if k != "status")
            else None,
            "partial_inputs": r.get("Partial inputs") == "True",
            "verdict": r["Judge verdict"].lower(),
        }
    matches = {k: _number(r.get(f"Files {k}")) for k in FILE_MATCH_KEYS}
    identical = {"True": True, "False": False}.get(r.get("Identical proposals"))
    verified = r["Verified"] == "True" and not identical
    # Legacy readback already distinguished a unique whole edit from "same".
    # A worker-specific file match can also establish that the proposals differed.
    if (
        "Identical proposals" not in r
        and vote in ("a", "b")
        and r["Readback"] != "same"
        and not (verified and r["Readback"] in ("a", "b"))
        and not (matches["a"] or matches["b"])
    ):
        vote = None
    return {
        **usage,
        "retried": {"True": True, "False": False}.get(r.get("Native redispatched")),
        "file_matches": matches,
        "combined_files": _number(r.get("Files combined")),
        "source": "delegate",
        "input_gaps": set(r.get("Input gaps", "").split()).intersection(INPUT_GAPS),
        "handoff": r["Delivery"],
        "selection": (
            r.get("Selection policy"),
            *({"True": True, "False": False}.get(r.get(k)) for k in SELECTION_COLUMNS),
        ),
        "a": a,
        "b": b,
        "parity": r["Env match"] == "True",
        "comparable": r["No known extra input"] == "True",
        "read_only": r.get("Read only") == "True",
        "applied_before_choice": r["Applied before choice"] == "True",
        "verified": verified,
        "selected": None if r["Readback"] in ("", "—") else r["Readback"],
        "parent_vote": vote if vote in ("a", "b", "combined", "mix", "tie", "reject") else None,
        "quality": r["Quality"] if r["Quality"] in ("a", "b", "equal") else "unknown",
        "acceptable": r["Acceptable"]
        if r["Acceptable"] in ("a", "b", "both", "neither")
        else "unknown",
        "identical": identical,
        "lead_ms": _number(r["B lead ms"], signed=True),
        "review_lead_ms": _number(r.get("B lead at review ms"), signed=True),
        "native_only_reason": r.get("CLI native-only reason"),
        "verdict": r["Judge verdict"].lower(),
        # Older CLI exports put the decision model in Main model. Older editor
        # exports could infer a different reviewer from the dispatch model alone.
        "distinct": r["Model group"] == "different"
        and (
            model_key(r.get("Review model")) is not None
            or (
                r.get("Parent model evidence") in ("post_tool_use", "response")
                and model_key(r.get("Main model")) is not None
            )
        ),
        "late_group": r.get("Late judge group") or "unknown",
    }


def score_export(path):
    """Keep the denominator at recorded delegations. Unlogged dispatches need the ledger."""
    rows, parents, seen = [], [], set()
    try:
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f, strict=True)
            names = reader.fieldnames or []
            if len(set(names)) != len(names) or not REQUIRED.issubset(names):
                raise ValueError("Expected a ShadowGauge shadow.csv with worker evidence.")
            for r in reader:
                if None in r or None in r.values():
                    raise ValueError("Incomplete row in shadow.csv.")
                if r["Source"] not in ("delegate", "parent"):
                    continue
                if r["Full ID"] in ("", "—") or r["Full ID"] in seen:
                    raise ValueError("Missing or duplicate comparison ID in shadow.csv.")
                seen.add(r["Full ID"])
                group = parents if r["Source"] == "parent" else rows
                group.append(_sample(r))
    except (OSError, UnicodeError, csv.Error) as error:
        raise ValueError("Cannot read shadow.csv.") from error

    paired = [r for r in rows if r["a"]["status"] == r["b"]["status"] == "ok"]

    def outcomes(evidence):
        return {
            **evidence["ratings"]["all"],
            "adopted": evidence["adopted"],
        }

    def has_usage(role):
        columns = (" status", " calls", " calls with usage", " known tokens")
        return all(role.title() + field in names for field in columns)

    # Handoffs filters blind comparisons internally. Untimed and failed attempts
    # still contribute to delivery evidence and paid review usage.
    live = handoffs(rows)
    return {
        "recorded_delegations": len(rows),
        "native_ok": sum(r["a"]["status"] == "ok" for r in rows),
        "api_ok": sum(r["b"]["status"] == "ok" for r in rows),
        "completed_pairs": len(paired),
        "worker_usage": live["worker_usage"],
        "workers": worker_comparison(paired),
        "model_selection": model_selection(r["selection"] for r in rows),
        "live": outcomes(live),
        "native_only_reasons": live["native_only_reasons"]
        if "CLI native-only reason" in names
        else None,
        "parent": offline_summary(parents)
        if has_usage("judge")
        and {"Partial inputs", "B Duration ms", "B calls with usage"} <= set(names)
        else None,
        "judge_usage": review_usage(rows) if has_usage("judge") else None,
        "audit_usage": review_usage(rows, "audit") if has_usage("audit") else None,
        "review_timing": {
            k: live[k] for k in ("review_lead_samples", "review_lead_ms_median", "ready_between")
        }
        if "B lead at review ms" in names
        else None,
        "choices_without_readback": live["choices_without_readback"]
        if "Read only" in names
        else None,
        "input_gaps": live["input_gaps"] if "Input gaps" in names else None,
        "file_matches": live["file_matches"],
        "combined_files": live["combined_files"],
        "verified_by_delivery": verified_by_delivery(rows),
        "late_distinct": late_distinct(paired),
        "distinct_reviewer": outcomes(handoffs([r for r in paired if r["distinct"]])),
        "late_verdicts": dict(
            Counter(
                r["verdict"]
                for r in paired
                if r["handoff"] == "native" and r["verdict"] in VERDICTS
            )
        ),
    }
