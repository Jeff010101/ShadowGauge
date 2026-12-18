"""Measure delivered work. Never interpret token volume or a similar edit as a win."""

import json
import re
from collections import Counter
from pathlib import Path

from .core import digest


def _lines(path, before, after):
    def meaningful(text):
        return {s for line in text.splitlines() if len(s := line.strip()) >= 8}

    return {(path, line) for line in meaningful(after) - meaningful(before)}


class Evidence:
    """Ephemeral, session-local comparison. Export only counts and opaque receipts."""

    def __init__(self):
        self.receipts = set()
        self.proposed = set()
        self.pending = {}
        self.added = set()
        self.shared = set()
        self.observed = 0

    def receive(self, text):
        for line in text.splitlines():
            match = re.fullmatch(r"Worker ([a-f0-9]{20}) (.+)", line)
            if not match:
                continue
            try:
                data = json.loads(match[2])
            except (ValueError, RecursionError):
                continue
            if not isinstance(data, dict) or data.get("ref") != match[1]:
                continue
            self.receipts.add(digest(match[1]))
            if data.get("status") != "proposed" or not isinstance(data.get("edits"), list):
                continue
            for edit in data["edits"]:
                if isinstance(edit, dict) and all(
                    isinstance(edit.get(k), str) for k in ("path", "before", "after")
                ):
                    self.proposed.update(_lines(Path(edit["path"]), edit["before"], edit["after"]))

    def begin(self, key, name, args, root):
        if not root or name not in ("edit", "create", "str_replace_editor"):
            return
        path = Path(args["path"])
        if path.is_absolute():
            if not path.is_relative_to(root):
                return
            path = path.relative_to(root)
        before = args.get("old_str", "" if name == "create" else None)
        after = args.get("new_str", args.get("file_text"))
        if isinstance(before, str) and isinstance(after, str):
            added = _lines(path, before, after)
            # Only credit work received before the edit, never a retrospective review.
            self.pending[key] = added, added & self.proposed

    def complete(self, key, success):
        pending = self.pending.pop(key, None)
        if pending and success:
            self.observed += 1
            self.added.update(pending[0])
            self.shared.update(pending[1])

    def summary(self):
        return {
            "receipts": sorted(self.receipts),
            "measured_writes": self.observed,
            "added_lines": len(self.added),
            "overlap_lines": len(self.shared),
        }


def _fraction(a, b):
    return round(a / b, 4) if b else None


def calls_of(row):
    calls = row.get("calls")
    return [c for c in calls if isinstance(c, dict)] if isinstance(calls, list) else []


def offload(rows):
    """Count all assigned Hybrid sessions, including failures and missing traces."""
    hybrid = [r for r in rows if r.get("arm") == "hybrid"]
    calls, multi, follow, covered = [], 0, 0, 0
    for row in hybrid:
        group = calls_of(row)
        calls.extend(group)
        seen = [
            c
            for c in group
            if c.get("received") is True and c.get("status") in ("advice", "proposed")
        ]
        covered += bool(seen)
        multi += len(seen) >= 2
        follow += any(str(c.get("phase") or "").startswith("after_") for c in seen)
    patches = [c for c in calls if c.get("status") == "proposed" and c.get("edits")]
    matched = sum(c.get("matched_disk") is True for c in patches)
    # Old inline packets have no per-unit receipts. Do not infer line coverage from them.
    measured = [
        r for r in hybrid if any(c.get("phase") for c in calls_of(r)) and r.get("measured_writes")
    ]
    added = sum(r.get("added_lines", 0) for r in measured)
    shared = sum(r.get("overlap_lines", 0) for r in measured)
    return {
        "hybrid_sessions": len(hybrid),
        "with_receipts": covered,
        "multiple_units_received": multi,
        "followup_received": follow,
        "multiple_unit_rate": _fraction(multi, len(hybrid)),
        "followup_rate": _fraction(follow, len(hybrid)),
        "attempts": len(calls),
        "phases": dict(Counter(c.get("phase") or "legacy" for c in calls)),
        "received": sum(c.get("received") is True for c in calls),
        "patches": len(patches),
        "matched": matched,
        "exact_match_rate": _fraction(matched, len(patches)),
        "measured_sessions": len(measured),
        "added_lines": added,
        "overlap_lines": shared,
        "overlap_rate": _fraction(shared, added),
    }
