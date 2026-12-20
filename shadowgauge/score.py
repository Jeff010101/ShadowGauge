"""Recompute paired observations from one local CSV without loading a profile."""

import csv
import re
from collections import Counter

from .metrics import INPUT_GAPS
from .shadow_review import (
    FILE_MATCH_KEYS,
    SELECTION_COLUMNS,
    VERDICTS,
    handoffs,
    late_distinct,
    model_selection,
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
    "Identical proposals",
    "Judge verdict",
    "B lead ms",
    "A usage source",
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
    a["usage_source"] = r["A usage source"]
    if (calls := _number(r["B calls"])) is not None:
        b["calls"] = calls
        if (metered := _number(r.get("B calls with usage"))) is not None:
            b["usage_calls"] = metered
    vote = r["Parent choice"]
    return {
        "retried": {"True": True, "False": False}.get(r.get("Native redispatched")),
        "file_matches": {k: _number(r.get(f"Files {k}")) for k in FILE_MATCH_KEYS},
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
        "verified": r["Verified"] == "True" and r["Identical proposals"] != "True",
        "selected": None if r["Readback"] in ("", "—") else r["Readback"],
        "parent_vote": vote if vote in ("a", "b", "combined", "mix", "tie", "reject") else None,
        "quality": r["Quality"] if r["Quality"] in ("a", "b", "equal") else "unknown",
        "acceptable": r["Acceptable"]
        if r["Acceptable"] in ("a", "b", "both", "neither")
        else "unknown",
        "identical": r["Identical proposals"] == "True",
        "lead_ms": _number(r["B lead ms"], signed=True),
        "verdict": r["Judge verdict"].lower(),
        "distinct": r["Model group"] == "different",
        "late_group": r.get("Late judge group") or "unknown",
    }


def score_export(path):
    """Keep the denominator at recorded delegations. Unlogged dispatches need the ledger."""
    rows, seen = [], set()
    try:
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f, strict=True)
            names = reader.fieldnames or []
            if len(set(names)) != len(names) or not REQUIRED.issubset(names):
                raise ValueError("Expected a ShadowGauge shadow.csv with worker evidence.")
            for r in reader:
                if None in r or None in r.values():
                    raise ValueError("Incomplete row in shadow.csv.")
                if r["Source"] != "delegate":
                    continue
                if r["Full ID"] in ("", "—") or r["Full ID"] in seen:
                    raise ValueError("Missing or duplicate delegation ID in shadow.csv.")
                seen.add(r["Full ID"])
                rows.append(_sample(r))
    except (OSError, UnicodeError, csv.Error) as error:
        raise ValueError("Cannot read shadow.csv.") from error

    paired = [r for r in rows if r["a"]["status"] == r["b"]["status"] == "ok"]

    def outcomes(evidence):
        return {
            **evidence["ratings"]["all"],
            "adopted": evidence["adopted"],
        }

    live = handoffs(paired)
    return {
        "recorded_delegations": len(rows),
        "native_ok": sum(r["a"]["status"] == "ok" for r in rows),
        "api_ok": sum(r["b"]["status"] == "ok" for r in rows),
        "completed_pairs": len(paired),
        "workers": worker_comparison(paired),
        "model_selection": model_selection(r["selection"] for r in rows),
        "live": outcomes(live),
        "choices_without_readback": live["choices_without_readback"]
        if "Read only" in names
        else None,
        "input_gaps": live["input_gaps"] if "Input gaps" in names else None,
        "file_matches": live["file_matches"],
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
