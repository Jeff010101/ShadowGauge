"""Write an offline pilot report (HTML and JSON) from redacted session rows."""

import html
import json
import re
import statistics
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

from .offload import calls_of as _calls
from .offload import offload
from .pilot_metrics import METRICS, check_status, comparisons

ARMS = ("native", "hybrid", "observe")
REPORT_VERSION = 4
CSS = (
    "body{font:14px/1.5 system-ui,sans-serif;margin:0 auto;max-width:1200px;padding:16px;color:#222}"
    "h1{font-size:22px}h2{font-size:17px;margin-top:28px}.wrap{overflow-x:auto}"
    "table{border-collapse:collapse;width:100%;font-size:13px}th,td{border-bottom:1px solid #ddd;"
    "padding:4px 6px;text-align:left;vertical-align:top}th{background:#f3f5f8}"
    ".note{background:#fff8e1;border-left:4px solid #f0b400;padding:8px 12px}"
    "@media(max-width:600px){body{padding:8px}td,th{padding:3px}}"
)
CAVEATS = (
    "Samples are privacy summaries of local logs. Only concurrent compare groups can serve as randomized controls. If quality evidence or samples are insufficient, keep observing.",
    "Sessions with no message records are counted as “Trace missing” and their metrics are incomplete.",
    "Median duration counts only completed sessions. Median read tokens counts only sessions with complete token counts.",
    "File reads, history queries and terminal tools are counted separately. Result tokens reflect tool output volume and are not included in API or Copilot usage. Leave the field blank when records are incomplete.",
    "Main session messages, turns and time exclude embedded subagents. Tool usage includes subagents. The current and linked worktrees each count locatable successful writes, excluding terminal commands.",
    "Native subagent usage and duration come from completion events. Total tokens may include cache or repeated context, so keep these separate from the Copilot session meter.",
    "Submit timing starts at the first matching prompt hook. Normal completion duration and first-turn wait start from the user message event. Timings overlap, so do not add them together.",
    "Quality comes from optional external feedback. When missing, it is counted as unknown, which is not the same as failure.",
    "API subtotals include reported counts for failed attempts. Missing counts can make the subtotal incomplete. Check records only represent exit codes of recognized test or static check commands, and a matching read-back cannot prove business acceptance passed.",
)


def _e(value):
    return html.escape("" if value is None else str(value), quote=True)


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _p50(values):
    values = [v for v in values if _num(v) is not None]
    return round(statistics.median(values), 1) if values else None


def _short(row):
    return str(row.get("session") or "")[:12]


def _arm(row):
    arm = row.get("arm")
    return arm if arm in ARMS else "unassigned"


GROUPS = {
    "rate_limit": "Rate limited",
    "upstream": "Upstream 5xx",
    "http": "Other HTTP",
    "transport": "Connection or timeout",
    "response": "Output or validation",
    "local": "Local limit or file change",
    "unknown": "Unconfirmed",
}
STATUSES = {
    "rate_limit": {"http_429"},
    "http": {"request_too_large"},
    "transport": {"connection_error", "timeout"},
    "response": {
        "invalid",
        "invalid_schema",
        "invalid_format",
        "invalid_markers",
        "missing_header",
        "missing_end",
        "output_limit",
        "oversized",
        "incomplete",
        "invalid_anchors",
        "unsafe_response",
    },
    "local": {"deadline", "paused", "stale", "missing_key"},
    "unknown": {"error", "started"},
}


def _classify(status):
    for group, codes in STATUSES.items():
        if status in codes:
            return group, status
    if re.fullmatch(r"http_[1-5]\d\d", status):
        return ("upstream" if status.startswith("http_5") else "http"), status
    return "unknown", "unknown"


def incidents(rows):
    """Keep only typed metadata. Failures and outstanding calls are observations, not diagnoses."""
    events = []
    for row in rows:
        for call in _calls(row):
            status = str(call.get("status"))
            if status in ("advice", "proposed"):
                continue
            group, status = _classify(status)
            item = {"session": _short(row), "status": status, "group": group}
            for key in ("kind", "model", "requested"):
                value = (row if key == "requested" else call).get(key)
                if isinstance(value, str) and re.fullmatch(
                    r"[a-zA-Z0-9_][a-zA-Z0-9_:/.-]{0,99}", value
                ):
                    item[key] = value
            if status == "deadline":
                outcome = call.get("request_status")
                if isinstance(outcome, str) and (
                    outcome == "ok" or _classify(outcome)[1] != "unknown"
                ):
                    item["request_status"] = outcome
                    duration = _num(call.get("request_ms"))
                    if duration is not None and 0 <= duration < float("inf"):
                        item["request_ms"] = duration
            for key in ("ms", "started"):
                n = _num(call.get(key))
                if n is not None and n >= 0:
                    item[key] = n
            events.append(item)
    return events


def _incident_table(events):
    if not events:
        return "<p>No failed or unconfirmed calls in the ledger.</p>"
    recent = sorted(events, key=lambda e: e.get("started", 0), reverse=True)[:30]
    return _table(
        (
            "Local time",
            "Session",
            "Task",
            "Category",
            "Status",
            "Duration ms",
            "Request outcome",
            "Request ms",
            "Requested model",
            "Returned model",
        ),
        [
            [
                datetime.fromtimestamp(e["started"], tz=UTC)
                .astimezone()
                .strftime("%Y-%m-%d %H:%M:%S")
                if 0 < e.get("started", 0) < 32503680000
                else None,
                e["session"],
                e.get("kind"),
                GROUPS[e["group"]],
                e["status"],
                e.get("ms"),
                e.get("request_status"),
                e.get("request_ms"),
                e.get("requested"),
                e.get("model"),
            ]
            for e in recent
        ],
    )


def _aggregate(rows):
    calls = [c for r in rows for c in _calls(r)]
    checks = Counter(c for r in rows for c in (r.get("checks") or []) if c in ("pass", "fail"))
    quality = Counter(
        r.get("quality") if r.get("quality") in ("pass", "fail") else "unknown" for r in rows
    )
    usage = [r.get("copilot_usage") or {} for r in rows]
    workers = [u for row in rows for u in (row.get("subagent_usage") or []) if isinstance(u, dict)]
    api_in = [_num(c.get("input")) for c in calls]
    api_out = [_num(c.get("output")) for c in calls]
    done = [r for r in rows if r.get("complete") is True]
    return {
        "sessions": len(rows),
        "offload": offload(rows),
        "independent": dict(Counter(check_status(r.get("independent")) for r in rows)),
        "generated": dict(Counter(check_status(r.get("generated")) for r in rows)),
        "candidate_failures": sum(
            c.get("status") not in ("advice", "proposed", "started") for c in calls
        ),
        "models": dict(Counter(str(c.get("model") or "unknown") for c in calls)),
        "main_models": dict(Counter(str(r.get("model") or "unknown") for r in rows)),
        "trace_missing": sum(1 for r in rows if not _num(r.get("messages"))),
        "completed": len(done),
        "packets": sum(1 for r in rows if r.get("packet") is True),
        "p50_wall_s": _p50(r.get("wall_s") for r in done),
        "p50_submit_to_done_s": _p50(r.get("submit_to_done_s") for r in done),
        "p50_submit_to_first_turn_ms": _p50(r.get("submit_to_first_turn_ms") for r in rows),
        "p50_copilot_nano_aiu": _p50(r.get("copilot_nano_aiu") for r in done),
        "copilot_nano_aiu_samples": sum(_num(r.get("copilot_nano_aiu")) is not None for r in done),
        "p50_read_tokens": _p50(r.get("read_tokens") for r in rows),
        "p50_history_queries": _p50(r.get("history_queries") for r in rows),
        "p50_history_tokens": _p50(r.get("history_result_tokens") for r in rows),
        "p50_shell_calls": _p50(r.get("shell_calls") for r in rows),
        "p50_shell_tokens": _p50(r.get("shell_result_tokens") for r in rows),
        "p50_subagent_tokens": _p50(u.get("totalTokens") for u in workers),
        "p50_subagent_ms": _p50(u.get("durationMs") for u in workers),
        "subagent_token_coverage": f"{sum(_num(u.get('totalTokens')) is not None for u in workers)}/{len(workers)}",
        "subagents": sum(_num(r.get("subagents")) or 0 for r in rows),
        "subagent_completions": sum(_num(r.get("subagent_completions")) or 0 for r in rows),
        "subagent_failures": sum(_num(r.get("subagent_failures")) or 0 for r in rows),
        "subagent_turns": sum(_num(r.get("subagent_turns")) or 0 for r in rows),
        "linked_worktree_writes": sum(_num(r.get("linked_worktree_writes")) or 0 for r in rows),
        "workspace_writes": sum(_num(r.get("workspace_writes")) or 0 for r in rows),
        "questions": sum(_num(r.get("questions")) or 0 for r in rows),
        "checks_pass": checks["pass"],
        "checks_fail": checks["fail"],
        "quality_pass": quality["pass"],
        "quality_fail": quality["fail"],
        "quality_unknown": quality["unknown"],
        "matched_disk": sum(c.get("matched_disk") is True for c in calls),
        "verified_patches": sum(1 for c in calls if c.get("verified") is True),
        "api_input": sum(v for v in api_in if v is not None)
        if any(v is not None for v in api_in)
        else None,
        "api_output": sum(v for v in api_out if v is not None)
        if any(v is not None for v in api_out)
        else None,
        "api_coverage": f"{sum(i is not None and o is not None for i, o in zip(api_in, api_out))}/{len(calls)}",
        "copilot_coverage": f"{sum('inputTokens' in u and 'outputTokens' in u for u in usage)}/{len(rows)}",
        "p50_copilot_input": _p50(u.get("inputTokens") for u in usage),
        "p50_copilot_output": _p50(u.get("outputTokens") for u in usage),
        "p50_first_turn_wait_ms": _p50(r.get("first_turn_wait_ms") for r in rows),
        "p50_hook_ms": _p50(r.get("hook_ms") for r in rows),
        "candidates": sum(bool(c.get("edits")) for c in calls),
        "read_coverage": f"{sum(r.get('read_tokens') is not None for r in rows)}/{len(rows)}",
        "errors": sum(_num(r.get("errors")) or 0 for r in rows),
        "interruptions": sum(1 for r in rows if r.get("interrupted") is True),
        "status": dict(Counter(str(r.get("status") or "unknown") for r in rows)),
        "calls": dict(Counter(f"{c.get('kind') or '?'}/{c.get('status') or '?'}" for c in calls)),
    }


def _group(rows, with_category):
    groups = defaultdict(list)
    for row in rows:
        key = [
            str(row.get("mode") or "unknown"),
            str(row.get("assigned_policy") or row.get("policy") or "-"),
            _arm(row),
        ]
        if with_category:
            key.append(str(row.get("category") or "-"))
        groups[tuple(key)].append(row)
    return [
        dict(zip(("mode", "policy", "arm", "category"), k), **_aggregate(v))
        for k, v in sorted(groups.items())
    ]


COLS = (
    ("Sessions", "sessions"),
    ("Trace missing", "trace_missing"),
    ("Completed", "completed"),
    ("Hints received", "packets"),
    ("Candidate failures", "candidate_failures"),
    ("Independent checks", "independent"),
    ("Generated tests", "generated"),
    ("Submit to done P50 s", "p50_submit_to_done_s"),
    ("Submit to first turn P50 ms", "p50_submit_to_first_turn_ms"),
    ("Wall time P50 s", "p50_wall_s"),
    ("Completed sessions nanoAIU P50", "p50_copilot_nano_aiu"),
    ("nanoAIU samples", "copilot_nano_aiu_samples"),
    ("Read tokens P50", "p50_read_tokens"),
    ("History queries P50", "p50_history_queries"),
    ("History result tokens P50", "p50_history_tokens"),
    ("Shell calls P50", "p50_shell_calls"),
    ("Shell result tokens P50", "p50_shell_tokens"),
    ("Native subagent starts", "subagents"),
    ("Subagent completions", "subagent_completions"),
    ("Subagent failures", "subagent_failures"),
    ("Subagent turns", "subagent_turns"),
    ("Subagent tokens P50", "p50_subagent_tokens"),
    ("Subagent time P50 ms", "p50_subagent_ms"),
    ("Completed subagent token coverage", "subagent_token_coverage"),
    ("Current worktree writes", "workspace_writes"),
    ("Linked worktree writes", "linked_worktree_writes"),
    ("Questions", "questions"),
    ("Checks passed", "checks_pass"),
    ("Checks failed", "checks_fail"),
    ("Quality pass", "quality_pass"),
    ("Quality fail", "quality_fail"),
    ("Quality unknown", "quality_unknown"),
    ("Auto readback matches", "matched_disk"),
    ("Active check matches", "verified_patches"),
    ("Known API input", "api_input"),
    ("Known API output", "api_output"),
    ("API coverage", "api_coverage"),
    ("Copilot input P50", "p50_copilot_input"),
    ("Copilot output P50", "p50_copilot_output"),
    ("Copilot coverage", "copilot_coverage"),
    ("First turn wait P50 ms", "p50_first_turn_wait_ms"),
    ("Pilot internal P50 ms", "p50_hook_ms"),
    ("Patches", "candidates"),
    ("Read coverage", "read_coverage"),
    ("Errors", "errors"),
    ("Interruptions", "interruptions"),
    ("Status", "status"),
    ("Calls", "calls"),
    ("Candidate models", "models"),
    ("Main models", "main_models"),
)


def _cell(value):
    if isinstance(value, dict):
        return "<br>".join(f"{_e(k)} {_e(v)}" for k, v in sorted(value.items())) or "-"
    return "-" if value is None else _e(value)


def _table(heads, rows):
    head = "".join(f"<th>{_e(h)}</th>" for h in heads)
    body = "".join("<tr>" + "".join(f"<td>{_cell(v)}</td>" for v in r) + "</tr>" for r in rows)
    return (
        f"<div class=wrap><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"
    )


def _agg_table(aggs, with_category):
    keys = [("Mode", "mode"), ("Policy", "policy"), ("Group", "arm")] + (
        [("Category", "category")] if with_category else []
    )
    cols = keys + list(COLS)
    return _table([c[0] for c in cols], [[a.get(c[1]) for c in cols] for a in aggs])


def _offload_table(groups):
    def rate(num, denominator):
        return f"{num}/{denominator} ({num / denominator:.1%})" if denominator else None

    body = []
    for group in groups:
        if group["arm"] != "hybrid":
            continue
        m = group["offload"]
        sessions = m["hybrid_sessions"]
        tagged = m["attempts"] - m["phases"].get("legacy", 0)
        body.append(
            [
                group["mode"],
                group["policy"],
                sessions,
                m["attempts"],
                rate(m["received"], tagged),
                rate(m["with_receipts"], sessions) if tagged else None,
                rate(m["multiple_units_received"], sessions) if tagged else None,
                rate(m["followup_received"], sessions) if tagged else None,
                rate(m["matched"], m["patches"]),
                rate(m["overlap_lines"], m["added_lines"]),
            ]
        )
    if not body:
        return "<p>No Hybrid sessions yet.</p>"
    return _table(
        (
            "Mode",
            "Policy",
            "Hybrid sessions",
            "Requests",
            "Unit receipts",
            "Sessions with at least one receipt",
            "Multi-unit sessions",
            "Follow-up delegation sessions",
            "Full patch readback matches",
            "New line overlap",
        ),
        body,
    )


def _recent(rows, limit=30):
    ordered = sorted(rows, key=lambda r: _num(r.get("started")) or 0, reverse=True)[:limit]
    heads = (
        "Session",
        "Mode",
        "Policy",
        "Group",
        "Category",
        "Status",
        "Done",
        "Time s",
        "Quality",
        "Calls",
    )
    return _table(
        heads,
        [
            [
                _short(r),
                r.get("mode") or "unknown",
                r.get("policy"),
                _arm(r),
                r.get("category"),
                r.get("status") or "unknown",
                "Processing in background"
                if r.get("state") == "background"
                else "Yes"
                if r.get("complete") is True
                else "No",
                r.get("wall_s"),
                r.get("quality") or "unknown",
                len(_calls(r)),
            ]
            for r in ordered
        ],
    )


def _independent_summary(arm):
    sessions = arm["sessions"]
    checks = arm["independent"]
    passed, failed = checks["pass"], checks["fail"]
    missing = checks["unknown"]
    return f"{passed}/{sessions} passed, {failed} failed, {missing} missing"


def _comparison_table(cohorts):
    if not cohorts:
        return ""
    parts = [
        (
            "<h2>Native and Hybrid by assigned policy</h2>"
            "<p>Each figure is a mean per assigned session. Coverage shows measured sessions / assigned sessions. "
            "A missing measurement leaves the mean and difference blank. Positive differences mean lower Hybrid usage. "
            "These observations alone cannot establish savings or equal quality.</p>"
            "<p>Parent usage is part of Copilot usage. Combined tokens count Copilot once plus external API calls. "
            "Costs use different units and stay separate.</p>"
        )
    ]

    def display(key, value):
        if value is None:
            return None
        return f"{value:,.6f}" if key == "candidate_usd" else f"{value:,.2f}"

    for cohort in cohorts:
        arms = [cohort[k] for k in ("native", "hybrid")]
        parts.append(f"<h3>{_e(cohort['policy'])}</h3>")
        parts.append(
            _table(
                [
                    "Arm",
                    "Assigned",
                    "Completed",
                    "No API dispatch",
                    "Changed policy",
                    "Independent checks",
                    "Initial models",
                ],
                [
                    [
                        label,
                        a["sessions"],
                        a["completed"],
                        a["no_dispatch"],
                        a["changed_policy"],
                        _independent_summary(a),
                        a["models"],
                    ]
                    for label, a in zip(("Native", "Hybrid"), arms)
                ],
            )
        )
        blocks = cohort["blocks"]
        if blocks["complete"]:
            mix = cohort["composition"]
            parts.append(
                f"<p>Across complete blocks, {mix['same']} shared the same observed parent model "
                f"and task category, {mix['different']} differed and {mix['unknown']} lacked "
                "stable evidence. All assignments remain in the comparison.</p>"
            )
        if blocks["complete"] or blocks["incomplete"]:
            parts.append(
                f"<p>This window contains {blocks['complete']} complete and "
                f"{blocks['incomplete']} incomplete randomized blocks. Each complete block compares one Native session "
                "with the mean of its Hybrid sessions. Counts below require every measurement "
                "in a block. Different tasks can vary in difficulty.</p>"
                "<p>Only fully measured blocks contribute to the direction counts. "
                "If failed sessions lack usage more often, the measured results may look too favorable. "
                "A dash means missing counts are unavailable.</p>"
            )
            parts.append(
                _table(
                    [
                        "Tokens per session",
                        "Measured blocks",
                        "Hybrid lower",
                        "Equal",
                        "Hybrid higher",
                        "Missing in Native only",
                        "Missing in Hybrid only",
                        "Missing in both",
                    ],
                    [
                        [
                            METRICS[key],
                            blocks[key]["measured"],
                            blocks[key]["positive"],
                            blocks[key]["zero"],
                            blocks[key]["negative"],
                            *(
                                blocks.get("missing_counts", {}).get(key, {}).get(side)
                                for side in ("native_only", "hybrid_only", "both")
                            ),
                        ]
                        for key in ("parent_tokens", "combined_tokens")
                    ],
                )
            )
        if blocks["complete"]:
            labels = {
                "all_pass": "All passed",
                "any_fail": "At least one failed",
                "unknown": "Incomplete checks, no known failure",
            }
            parts.append(
                "<h4>Token use by independent check result</h4>"
                "<p>Each row counts complete blocks. Missing usage stays visible even when "
                "all checks passed. These groups describe outcomes after assignment.</p>"
                + _table(
                    [
                        "Independent checks",
                        "Tokens per session",
                        "Hybrid lower",
                        "Equal",
                        "Hybrid higher",
                        "Unmeasured",
                    ],
                    [
                        [
                            labels[group],
                            METRICS[metric],
                            *(counts[k] for k in ("positive", "zero", "negative", "missing")),
                        ]
                        for group, metrics in blocks["by_check"].items()
                        for metric, counts in metrics.items()
                        if any(counts.values())
                    ],
                )
            )
        records = []
        for key, label in METRICS.items():
            values = [label]
            for a in arms:
                values.extend([display(key, a["mean"][key]), f"{a['known'][key]}/{a['sessions']}"])
            records.append([*values, display(key, cohort["difference"][key])])
        parts.append(
            _table(
                ["Per session", "Native", "Coverage", "Hybrid", "Coverage", "Native minus Hybrid"],
                records,
            )
        )
    return "".join(parts)


def report_data(rows):
    """Pure calculation of the report data from session rows (no IO)."""
    rows = [r for r in (rows or []) if isinstance(r, dict)]
    return {
        "report_version": REPORT_VERSION,
        "rows": rows,
        "incidents": incidents(rows),
        "comparisons": comparisons(rows),
        "aggregates": {
            "by_arm": _group(rows, False),
            "by_category": _group(rows, True),
            "total": _aggregate(rows),
        },
    }


def verify_report(saved):
    """Check derived sections against saved rows without contacting a client."""
    rows = saved.get("rows") if isinstance(saved, dict) else None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("Expected a pilot report with a list of session rows.")

    def canonical(value):
        # Python equality treats boolean true as a count of one.
        return json.dumps(value, sort_keys=True, allow_nan=False)

    fresh = report_data(rows)
    # Project the recomputed data onto the historical schema, never alter the input.
    version = saved.get("report_version")
    if "report_version" in saved and (
        type(version) is not int or version not in (2, 3, REPORT_VERSION)
    ):
        raise ValueError("Unsupported pilot report version.")
    for cohort in fresh["comparisons"]:
        if version is None or version < 4:
            del cohort["blocks"]["by_check"]
        if version is None or version == 2:
            del cohort["composition"]
        if version is None:
            del cohort["blocks"]["missing_counts"]
    return [
        key
        for key in ("incidents", "comparisons", "aggregates")
        if canonical(saved.get(key)) != canonical(fresh[key])
    ]


def make_report(rows, folder):
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    data = report_data(rows)
    rows = data["rows"]
    by_arm, by_cat = data["aggregates"]["by_arm"], data["aggregates"]["by_category"]
    (out / "pilot.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    notes = "".join(f"<li>{_e(c)}</li>" for c in CAVEATS)
    totals = data["aggregates"]["total"]
    stats = _table(
        [
            "Session",
            "Done",
            "Unlinked host logs",
            "Hints received",
            "Candidate failures",
            "Patches produced",
            "Auto readback matches",
            "Independent checks",
        ],
        [
            [
                totals[k]
                for k in (
                    "sessions",
                    "completed",
                    "trace_missing",
                    "packets",
                    "candidate_failures",
                    "candidates",
                    "matched_disk",
                    "independent",
                )
            ]
        ],
    )
    page = (
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>ShadowGauge Pilot Report</title><style>{CSS}</style></head><body>"
        f"<h1>ShadowGauge Pilot Report</h1><p>{len(rows)} sessions in total, including failed sessions and sessions with missing traces.</p>"
        f"{stats}{_comparison_table(data['comparisons'])}"
        f"<div class=note><strong>Evidence notes</strong><ul>{notes}</ul></div>"
        f"<h2>Hybrid work offloading</h2>{_offload_table(by_arm)}"
        "<p>Receipts come from the host hook. Multi-unit requires at least two receipts in the same session, and follow-up delegation requires a result received after the first turn. "
        "New line overlap only compares observable edits against deduplicated lines from earlier candidates in the same file, ignoring leading and trailing whitespace and lines shorter than 8 characters. "
        "Overlap and readback matches do not prove adoption, task correctness, or cost savings. A dash is shown when no measurable sample exists.</p>"
        "<h2>Anomalous and pending calls</h2>"
        "<p>Latest 30. A started call may still be running. Timeouts, output validation failures, or local limits alone do not prove a service fault.</p>"
        f"{_incident_table(data['incidents'])}"
        f"<h2>By mode, policy, and group</h2>{_agg_table(by_arm, False)}"
        f"<h2>Breakdown by category</h2>{_agg_table(by_cat, True)}"
        f"<h2>Recent sessions</h2>{_recent(rows)}</body></html>"
    )
    path = out / "pilot.html"
    path.write_text(page, encoding="utf-8")
    return path
