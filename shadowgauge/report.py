"""Generate a local, self-contained, content-free personal report."""

import csv
import datetime as dt
import html
import math
import time

from .metrics import (
    WORKER_POLICY,
    choice_summary,
    exclusion,
    is_count,
    judge_group,
    judge_match,
    judge_sample,
    measure,
    paired_latency,
    paired_summary,
    primary_comparison,
    usage_summary,
)


def pct(n, d):
    return f"{n / d:.0%}" if d else "—"


def ms(values, q):
    seq = sorted(x for x in values if x is not None)
    return f"{seq[math.ceil(q * len(seq)) - 1]:,} ms" if seq else "—"


def esc(value):
    return html.escape(str(value))


def card(title, value, sub):
    return f"<article><label>{esc(title)}</label><strong>{esc(value)}</strong><small>{esc(sub)}</small></article>"


def table(head, body, cls=""):
    h = "".join(f"<th>{esc(c)}</th>" for c in head)
    data = "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in row) + "</tr>" for row in body)
    return f'<div class="scroll"><table class="{cls}"><thead><tr>{h}</tr></thead><tbody>{data}</tbody></table></div>'


def stamp(ts):
    return dt.datetime.fromtimestamp(ts).astimezone().strftime("%m-%d %H:%M:%S")


WORKER_FIELDS = {
    "A usage source": "usage_source",
    "A usage calls": "usage_calls",
    "A cache read": "cache_read",
    "A cache write": "cache_write",
    "A host counter": "host_reported_tokens",
    "A host model": "host_model",
    "A model evidence": "model_source",
}
WORKER_COLUMNS = [
    *WORKER_FIELDS,
    "A reported models",
    "Parent host model",
    "Parent model evidence",
    "Brief parts served",
    "Review parts served",
    "B lead at review ms",
    "CLI native-only reason",
    "CLI configured origin vs B",
]


def _worker_evidence(row):
    worker = row.get("a") or {}
    models = worker.get("models")
    return [
        *(worker.get(k) for k in WORKER_FIELDS.values()),
        ", ".join(m for m in models if isinstance(m, str)) if isinstance(models, list) else None,
        row.get("host_judge_model"),
        row.get("judge_model_source"),
        *(
            "/".join(map(str, row.get("pages", {}).get(key, []))) or None
            for key in ("worker", "review")
        ),
        row.get("review_lead_ms"),
        row.get("native_only_reason"),
        row.get("configured_origin"),
    ]


def token(worker):
    if is_count(worker.get("input")) and is_count(worker.get("output")):
        return worker["input"] + worker["output"]
    return "—"


def _arm_tokens(arm):
    if arm["total_tokens"] is None:
        return "—"
    return f"{arm['total_tokens']:,} ({arm['with_tokens']}/{arm['attempts']} attempts)"


def _review_tokens(usage):
    if not usage["calls"]:
        return "no calls"
    value = "not reported" if usage["tokens"] is None else f"{usage['tokens']:,}"
    return f"{value} ({usage['with_usage']}/{usage['calls']} calls)"


def _duration(value):
    return value if is_count(value) else None


def section(rows, mode):
    judged, n, counts, applied = measure(rows)
    edits = sum(bool(r.get("decision")) and r["kind"] != "answer" for r in rows)
    speed = paired_latency(rows)
    median = speed["median_delta_ms"]
    if median is None:
        latency = "No comparable samples with complete timing yet."
    else:
        latency = (
            f"Comparable pairs with complete timing: {speed['count']}. A was faster {speed['a_faster']} times, "
            f"B was faster {speed['b_faster']} times, and timing tied {speed['ties']} times. "
            f"The median per-pair time difference (B − A) is {median:+,} ms. A negative value means B is faster."
        )
    a = "Native subagent" if mode == "native" else "Baseline API"
    # Unified CLI pairs deliver immediately. Redispatch time precedes submission.
    extra = []
    for row in rows:
        if "a" not in row:
            continue
        elapsed = _duration(row.get("elapsed_ms"))
        native = _duration(row["a"].get("ms"))
        if row.get("cli_pair"):
            extra.append(0)
        elif elapsed is not None and native is not None:
            extra.append(max(0, elapsed - native))
    good = sum(r.get("b", {}).get("status") == "ok" for r in rows)
    completed = sum("b" in r for r in rows)
    tiles = (
        card(
            "Sole wins for the API",
            pct(counts["b"], n),
            f"{counts['b']} / {n} valid dual-arm reviews",
        )
        + card(
            "Candidate adoption rate",
            pct(applied["b"], edits),
            f"{applied['b']} / {edits} decided edits · {applied['same']} matched both",
        )
        + card("Usable API responses", pct(good, completed), f"{good} / {completed} recorded calls")
        + card(
            "Native post-submit wait P50" if mode == "native" else "Wait P50 vs A",
            ms(extra, 0.5),
            "Covers only the two-arm join time, excludes main-model review",
        )
    )
    labels = {
        "a": "A wins",
        "b": "B wins",
        "tie": "Tie",
        "same": "Identical",
        "combined": "Combined",
        "reject": "Both rejected",
    }
    bar = "".join(
        f'<span class="{k}" style="width:{100 * counts[k] / max(1, n):.3f}%"></span>'
        for k in labels
    )
    legend = "".join(
        f'<span><i class="{k}"></i>{v} <b>{counts[k]}</b></span>' for k, v in labels.items()
    )
    arms = []
    for arm, title in (("a", a), ("b", "Candidate API")):
        ws = [r[arm] for r in rows if arm in r]
        ok = [_duration(w.get("ms")) for w in ws if w["status"] == "ok"]
        usage = usage_summary(ws)
        reported = usage["with_usage"]
        tokens = usage["input_tokens"] + usage["output_tokens"] if reported else None
        cost = [w["estimated_usd"] for w in ws if "estimated_usd" in w]
        arms.append(
            [
                arm.upper() + " · " + title,
                len(ws) - len(ok),
                ms(ok, 0.5),
                ms(ok, 0.95),
                f"{tokens:,}  ({reported}/{len(ws)})" if reported else "Not provided",
                f"{sum(cost):.6f}  ({len(cost)}/{len(ws)})" if cost else "Not provided",
                applied[arm],
            ]
        )
    arm_table = table(
        [
            "Executor",
            "Unavailable",
            "P50",
            "P95",
            "Known tokens (coverage)",
            "Est. USD (coverage)",
            "File match",
        ],
        arms,
    )
    breakdown = []
    for kind, base, model in sorted(
        {(r["kind"], r.get("baseline", "—"), r["service"]) for r in rows}
    ):
        group = [
            r
            for r in rows
            if (r["kind"], r.get("baseline", "—"), r["service"]) == (kind, base, model)
        ]
        j, both, ctr, used = measure(group)
        adoption = ["—", "—"] if kind == "answer" else [used["b"], pct(used["b"], j)]
        breakdown.append([kind, base, model, len(group), both, ctr["a"], ctr["b"], *adoption])
    detail = table(
        [
            "Category",
            "Baseline A",
            "Requested policy B",
            "Started",
            "Valid pairs",
            "A wins",
            "B wins",
            "B match",
            "B adoption",
        ],
        breakdown,
    )
    return f"""<h2>{a} <em>×</em> Candidate API</h2>
    <div class="cards">{tiles}</div>
    <section><h3>Blind review distribution <small>{n} comparable pairs · {judged - n} decided but not included in win rate</small></h3>
    <div class="bar">{bar}</div><div class="legend">{legend}</div>{arm_table}
    <p>{latency}</p>
    <p>Pairs with missing input consistency evidence, extra requirements received, or one-sided failure still keep adoption records. A tie may designate the copy actually used. A combined solution does not record adoption for either side alone.</p></section>
    <section><h3>Breakdown by task and candidate policy</h3>{detail}
    <p>Of these, {sum(r["kind"] != "answer" and r.get("file_count", 1) > 1 for r in rows)} pairs involve edits to multiple files. The whole group counts once, and adoption is recorded only when all files match and at least one file changed. Read-only tasks (answer) record review and choice, and are not counted in the file adoption rate.</p></section>"""


CSS = """
*{box-sizing:border-box}body{margin:0;background:#f3f5f6;color:#162c35;font:14px/1.6 system-ui,'Microsoft YaHei',sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1130px;padding:32px 4% 60px;margin:auto}header,nav,.legend,h3,footer{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap}
header{border-bottom:1px solid #cfdadd;padding-bottom:18px;letter-spacing:.02em}header b{font-size:18px}small,p,label,footer{color:#566d76}label,small{display:block;font-size:12px;font-weight:450}
em{font-style:normal;color:#087d72}nav{margin:26px 0 14px}h1,h2,h3,p{margin:0}h1{font-size:30px;letter-spacing:-.03em}h2{font-size:18px;margin:26px 0 12px}h3{font-size:16px;margin-bottom:12px}
mark{color:#7b4a11;background:#fff0d0;padding:5px 12px;font-weight:650;border-radius:6px}section,article{background:white;border:1px solid #dee5e8;border-radius:12px;padding:20px}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}strong{font-size:29px;display:block;letter-spacing:-1px;color:#006c60;margin:4px 0}section{margin-top:14px}
.bar{height:17px;display:flex;border-radius:5px;overflow:hidden;background:#edf0f1;gap:1px}.a{background:#395daa}.b{background:#008576}.tie{background:#93bbb9}.same{background:#8895a9}.combined{background:#e4a042}.reject{background:#b85543}
.legend{justify-content:flex-start;gap:12px 30px;margin:14px 0}.legend i{display:inline-block;border-radius:3px;width:10px;height:10px;margin-right:7px}
.scroll{overflow:auto}table{border-collapse:collapse;width:100%;white-space:nowrap;text-align:right;font-size:13px}td,th{padding:9px;border-bottom:1px solid #edf0f2}
th{background:#f6f8fa;color:#4d606b;font-weight:550}td:first-child,th:first-child{text-align:left}tr:hover{background:#edf9f7}p{font-size:13px;margin:10px 0 0}
summary{cursor:pointer;font-weight:600}details[open] summary{margin-bottom:14px}footer{margin-top:18px;font-size:12px}.hint{border-left:3px solid #087d72;padding:4px 12px}
@media(max-width:900px){.cards{grid-template-columns:1fr 1fr}}@media(max-width:500px){.cards{grid-template-columns:1fr}section{padding:14px}h1{font-size:23px}}@media print{section,.cards{break-inside:avoid}body{background:white}}
"""


JUDGE_GROUPS = {
    "neither": "Reviewer differs from both arms",
    "native_only": "Reviewer matches A only",
    "candidate_only": "Reviewer matches B only",
    "both": "All three same model",
    "unknown": "Insufficient model evidence",
}


def judge_section(rows, summary):
    """Lead with the comparison the user wants, and retain all valid judgments by stratum."""
    groups = summary["judge_groups"]
    primary = groups["neither"]
    n = primary["valid"]
    headline = (
        f"{n} valid pairs, A chosen {primary['selected']['a']} times, B chosen {primary['selected']['b']} times. "
        if n
        else "No eligible pairs yet. Choice rate cannot be compared for now."
    )

    def outcomes(stats):
        k = stats["valid"]
        votes = stats["verdicts"]
        return [
            k,
            *(votes.get(choice, 0) for choice in ("a", "b", "tie", "same", "combined", "reject")),
            *(
                f"{stats['selected'][arm]} ({pct(stats['selected'][arm], k)})" if k else "—"
                for arm in ("a", "b")
            ),
            *(stats["verified_edits"].get(arm, 0) for arm in ("a", "b")),
        ]

    cols = [
        "Valid",
        "A wins",
        "B wins",
        "Tie",
        "Identical",
        "Combined",
        "Both rejected",
        "Chose A",
        "Chose B",
        "A writes",
        "B writes",
    ]
    group_table = table(
        ["Reviewer and executor model", *cols],
        [[label, *outcomes(groups[key])] for key, label in JUDGE_GROUPS.items()],
    )
    buckets = {}
    for row in rows:
        if not judge_sample(row):
            continue
        fields = (
            row["kind"],
            row.get("service", "—"),
            row["a"].get("model") or "—",
            row["b"].get("model") or "—",
            row.get("judge_model") or "—",
            JUDGE_GROUPS[judge_group(row)],
        )
        buckets.setdefault(fields, []).append(row)
    detail = table(
        ["Task", "Candidate strategy", "Native (A)", "API (B)", "Judge", "Group", *cols],
        [[*key, *outcomes(choice_summary(group))] for key, group in sorted(buckets.items())],
    )
    return f"""<section><h3>Primary comparison · Judge model differs from both execution models</h3>
    <p>{headline} A is the client-native subagent and B is the candidate API. The primary comparison requires reported model IDs for all three parties.</p>
    {group_table}
    <p>Choice rates use all valid blind reviews in each group. A pick after a tie counts as a choice when proposals differ. Identical proposals cannot earn a sole win or exclusive adoption. The export preserves the original decision and pick.</p>
    <details><summary>View by task, execution model, and judge model</summary>{detail}</details>
    <p>Model IDs come from host events and service responses. Different labels can route to the same backend. Task difficulty and candidate quality also affect choice rates, so group differences alone cannot confirm a preference.</p></section>"""


def experiment_section(groups):
    def distribution(counts):
        return ", ".join(f"{model} × {n}" for model, n in sorted(counts.items())) or "—"

    def summary(label, g):
        seen = g["models_observed"]
        switched = g["different_model"]
        calls = g["dispatches_observed"]
        return [
            label,
            g["started"],
            f"{g['explicit_model_requests']}/{calls}" if calls else "—",
            f"{switched}/{seen} ({pct(switched, seen)})" if seen else "—",
            g["candidate_ok"],
            g["valid"],
            g["primary"],
            *(
                f"{g['selected'][arm]} ({pct(g['selected'][arm], g['valid'])})"
                if g["valid"]
                else "—"
                for arm in ("a", "b")
            ),
            *(g["verified_edits"].get(arm, 0) for arm in ("a", "b")),
        ]

    head = [
        "Group",
        "Started",
        "Delegation args include model",
        "Model switched",
        "B returned usable",
        "Valid",
        "Primary",
        "Choice A",
        "Choice B",
        "A writes",
        "B writes",
    ]
    current, models, history, totals = [], [], [], []
    for name, label in (("default", "Default choice"), ("encouraged", "Encouraged switch")):
        group = groups[name]
        totals.append([label, group["assigned"], group["started"]])
        for policy, g in group["by_policy"].items():
            if policy == WORKER_POLICY:
                current.append(summary(label, g))
                models.append(
                    [
                        label,
                        g["catalogs_reported"],
                        distribution(g["parent_choices"]),
                        distribution(g["requested_models"]),
                        distribution(g["executed_models"]),
                        f"{g['choices_matched']}/{g['choices_observed']}"
                        if g["choices_observed"]
                        else "—",
                    ]
                )
            else:
                history.append([policy, *summary(label, g)])

    body = (
        table(head, current)
        + table(
            [
                "Group",
                "Report list",
                "Main model choice",
                "Delegation arg model",
                "Native actual model",
                "Choice matches run",
            ],
            models,
        )
        if current
        else "<p>No self-selected model samples yet.</p>"
    )
    earlier = (
        "<details><summary>Past model-selection policies (counted separately)</summary>"
        + table(["Policy version", *head], history)
        + "</details>"
        if history
        else ""
    )
    counts = table(["Group", "Assigned", "Started"], totals)
    return f"""<section><h3>Random encouragement · Self-selected model</h3>{body}
    <p>Counts only {WORKER_POLICY}. Each subtask has a 50% chance of prompting the main model to check the current task.model candidates and choose a model itself. Both groups are compared with B.
    The choice-run match rate compares the parent's request with the worker ID reported by the host. A model switch requires both parent and worker IDs. Mixed or incomplete worker identities are excluded from single-model counts.
    Choice rates use valid blind reviews in each group. The primary comparison requires the judge ID to differ from each worker ID.</p>
    {earlier}<details><summary>Task assignment and starts for all policies</summary>{counts}
    <p>Tasks not started after assignment may still be waiting to be claimed or authorized. Fixed execution models do not take part in random grouping.</p></details></section>"""


def _csv(path, head, lines):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(head)
        for row in lines:
            writer.writerow(
                [
                    "'" + v
                    if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@"))
                    else v
                    for v in row
                ]
            )


def _acceptance(counts, arm):
    measured = sum(counts.get(k, 0) for k in ("both", "a", "b", "neither"))
    accepted = counts.get("both", 0) + counts.get(arm, 0)
    return f"{accepted}/{measured} ({pct(accepted, measured)})" if measured else "\u2014"


def _quality_table(h):
    checks = h["edit_checks"]
    rows = []
    for key, title in [
        ("all", "All"),
        ("same", "Parent matches a worker"),
        ("different", "Parent differs from both"),
        ("unknown", "Model unknown"),
    ]:
        group = h["ratings"][key]
        choices = group["choices_when_both_equal"]
        rows.append(
            [
                title,
                group["reviews"],
                *[group["acceptable"].get(k, 0) for k in ("both", "a", "b", "neither", "unknown")],
                _acceptance(group["acceptable"], "a"),
                _acceptance(group["acceptable"], "b"),
                group["quality"].get("equal", 0),
                sum(choices.values()),
                choices.get("a", 0),
                choices.get("b", 0),
                choices.get("same", 0),
            ]
        )
    return (
        "<h3>Did both proposals meet the requirements?</h3>"
        + table(
            [
                "Model group",
                "Comparable reviews",
                "Both acceptable",
                "A only",
                "B only",
                "Neither",
                "Unrated",
                "Native acceptance",
                "API acceptance",
                "Equal quality",
                "Both acceptable and equal",
                "Chose A in this subset",
                "Chose B in this subset",
                "Picked between identical proposals",
            ],
            rows,
        )
        + "<p>Acceptance counts each usable proposal, including both when both qualify. Only unrated reviews are excluded. The parent can rate both equally and still choose one. "
        "Identical proposals give no evidence of preference for either worker. Model groups compare reported IDs. A proxy can route different IDs to the same backend.</p>"
        + f"<p>Python cross-checks on comparable live edits: both passed {checks['pass']}, "
        f"at least one failed {checks['fail']}, incomplete {checks['incomplete']}. "
        "Passing the same tests alone does not establish equal quality.</p>"
    )


def _evidence(h):
    pref, audit = h["preference"], h["audits"]
    n, d = pref["b_at_least_as_good"], pref["quality_known"]
    labels = {
        "native_only": "Native only",
        "candidate_only": "API only",
        "both": "Both",
        "neither": "Neither",
        "unknown": "Unknown",
        "a": "Native first",
        "b": "API first",
    }
    choices = [
        [
            name,
            labels[key],
            sum(counts.values()),
            *[counts.get(k, 0) for k in ("a", "b", "mix", "tie", "reject", "unknown")],
        ]
        for name, groups in [("Parent matches", pref["by_model"]), ("Order", pref["by_first"])]
        for key, counts in groups.items()
        if counts
    ]
    body = (
        f"<p>Candidate rated equal or better in {n}/{d} explicit quality ratings ({pct(n, d)}). Check acceptability separately.</p>"
        if d
        else "<p>No explicit quality ratings yet.</p>"
    )
    if files := h.get("file_matches"):
        body += (
            "<p>Files in matched live reviews with readback: "
            f"{files['a']} native only, {files['b']} API only, {files['same']} identical proposals, "
            f"{files['unchanged']} unchanged, {files['other']} other edits. "
            "Partial matches never count as an adopted task.</p>"
        )
        if combined := h.get("combined_files"):
            body += (
                f"<p>Confirmed contributions to combined files ({combined}). "
                "Each contributing review counts once per file under other edits. "
                "The combined file matches two selected changes together.</p>"
            )
    matches = [
        [label, counts["a"], counts["b"]]
        for mode, label in (
            ("review", "Live review"),
            ("native", "Native only"),
            ("recover", "API only"),
            ("pre_applied", "Applied before choice"),
        )
        if (counts := h.get("verified_by_delivery", {}).get(mode)) and any(counts.values())
    ]
    if matches:
        body += "<h3>Verified edits by delivery</h3>" + table(
            ["Delivery", "Native", "API"], matches
        )
        body += "<p>Each match covers a whole edit. Single deliveries give no evidence of preference.</p>"
    if conflicts := h.get("test_conflicts"):
        body += (
            f"<p>Rated acceptable despite a failed check: Native {conflicts.get('a', 0)}, "
            f"API {conflicts.get('b', 0)}. Inspect the failing suite before attributing a defect.</p>"
        )
    if h["late_judged"]:
        late = h["late_distinct"]
        body += (
            f"<p>Late results with matching conditions and a judge distinct from both workers: "
            f"{sum(late.values())}/{h['late_judged']}. The judge preferred B in {late.get('b', 0)} of these.</p>"
        )
    if choices:
        body += "<h3>Choices when both were acceptable and equal</h3>" + table(
            ["Split", "Group", "Total", "Native", "API", "Mix", "Tie", "Reject", "Unknown"], choices
        )
    if audit["attempted"]:
        body += (
            "<h3>Second opinions</h3>"
            f"<p>{audit['completed']}/{audit['attempted']} returned a verdict. "
            f"{audit['models'].get('different', 0)} reported a model distinct from both workers and the parent. "
            f"Agreement with the parent's quality rating on comparable distinct reviews was {audit['agreed']}/{audit['compared']}. "
            "A different model can share the same provider.</p>"
        )
    if audit["usage"]["calls"]:
        body += (
            f"<p>Reported review tokens {_review_tokens(audit['usage'])} across all second opinions, "
            "including attempts excluded from quality scores.</p>"
        )
    if any(h["followup"].values()):
        body += (
            "<h3>After verified adoption</h3>"
            + table(
                [
                    "Worker",
                    "Verified",
                    "Observed again",
                    "Changed",
                    "Original restored",
                    "Later validation",
                    "Any failure",
                ],
                [
                    [
                        label,
                        *[
                            h["followup"][k].get(key, 0)
                            for key in (
                                "verified",
                                "followup_seen",
                                "later_changed",
                                "later_restored",
                                "later_validation",
                                "later_failure",
                            )
                        ],
                    ]
                    for k, label in [("a", "Native"), ("b", "API")]
                ],
            )
            + "<p>Later edits and validation failures are signals. They can concern unrelated work. Unobserved outcomes remain unknown.</p>"
        )
    return body


def shadow_section(summary, rows, folder):
    from .shadow_review import (
        FILE_MATCH_KEYS,
        SELECTION_COLUMNS,
        audit_group,
        late_group,
        parent_group,
        parent_overlap,
        readback_label,
        review_usage,
        selection_evidence,
        test_conflicts,
    )

    dash = "—"

    def v(x):
        return dash if x is None or x == "" else x

    cov = summary.get("coverage")
    assessed = summary.get("review_coverage")
    stats = [
        [
            v(summary.get("observed")),
            v(summary.get("started")),
            v(summary.get("completed")),
            v(summary.get("live_decisions")),
            v(summary.get("judged")),
            v(summary.get("reviewed")),
            dash if cov is None else f"{cov:.0%}",
            dash if assessed is None else f"{assessed:.0%}",
        ]
    ]
    verdicts = {"a": "A", "b": "B", "tie": "Tie", "neither": "Neither"}
    keys = (
        "status",
        "ms",
        "host_total_tokens",
        "input",
        "output",
        "model",
        "format_reason",
        "format_recovered",
    )

    def arm(w):
        w = w or {}
        return [v(w.get(k)) for k in keys]

    lines = []
    for r in rows:
        t = r.get("tests") or {}
        lines.append(
            [
                stamp(r["ts"]),
                v(r.get("id", "")[:12]),
                v(r.get("source", "background")),
                v(r.get("stage")),
                v(r.get("handoff")),
                v(r.get("presented_first")),
                v(r.get("acceptable")),
                v(r.get("quality")),
                v(r.get("parent_vote")),
                v(readback_label(r)),
                v(r.get("parity")),
                v(r.get("lead_ms")),
                v(r.get("delivery_ms")),
                v(r.get("parent_model")),
                v(r.get("worker_strategy")),
                v(r.get("worker_choice")),
                *arm(r.get("a")),
                *arm(r.get("b")),
                v(r.get("judge_model")),
                v(r.get("judge_status")),
                v(r.get("judge_format_reason")),
                v(r.get("judge_format_recovered")),
                v(r.get("judge_input")),
                v(r.get("judge_output")),
                v(r.get("comparable")),
                v(r.get("native_used_shell")),
                v(r.get("scope_verified")),
                verdicts.get(r.get("verdict"), dash),
                v(t.get("a")),
                v(t.get("b")),
                v(r.get("reason")),
            ]
        )
    cols = [
        "Status",
        "Duration ms",
        "Host total tokens",
        "Input",
        "Output",
        "Model",
        "Format error",
        "Recovered format",
    ]
    head = [
        "Time",
        "ID",
        "Source",
        "Stage",
        "Delivery",
        "Shown first",
        "Acceptable",
        "Quality",
        "Parent choice",
        "Readback",
        "Env match",
        "B lead ms",
        "Handoff ms",
        "Main model",
        "Selection policy",
        "Requested model",
    ]
    head += ["A " + c for c in cols] + ["B " + c for c in cols]
    head += [
        "Judge model",
        "Judge status",
        "Judge format error",
        "Judge format recovered",
        "Judge input",
        "Judge output",
        "No known extra input",
        "Native used terminal",
        "Terminal readback match",
        "Judge verdict",
        "A tests",
        "B tests",
        "Reason",
    ]
    # Keep analysis fields in the export without making the HTML table wider.
    extra = [
        "Full ID",
        "Replay source ID",
        "Review model",
        "Model group",
        "Verified",
        "B reported models",
        "B calls",
        "B estimated USD",
        "Parent matches",
        "Judge source",
        "Audit source",
        "Audit model",
        "Audit overlap",
        "Audit status",
        "Audit verdict",
        "Audit input",
        "Audit output",
        "Audit ms",
        "Observed again",
        "Later change",
        "Original restored",
        "Later validation",
        "Any later failure",
        "Accepted despite failed checks",
        "Linked worktree",
        "Partial inputs",
        "Applied before choice",
        "Parent decision",
        "Identical proposals",
    ]
    for role in ("Judge", "Audit"):
        extra.extend([f"{role} known tokens", f"{role} calls with usage", f"{role} calls"])
    extra.extend("Files " + k for k in FILE_MATCH_KEYS)
    extra.append("Files combined")
    extra.extend(WORKER_COLUMNS)
    extra.extend(["Native turns", "Native turns without visible output", "Last native turn end"])
    extra.extend(["B calls with usage", "B request ms", "Read only", "Late judge group"])
    extra.extend(SELECTION_COLUMNS)
    extra.extend(["Native redispatched", "Input gaps"])
    exported = []
    for line, row in zip(lines, rows):
        candidate = row.get("b") or {}
        exported.append(
            line
            + [
                v(row.get("id")),
                v(row.get("reference_id")),
                v(row.get("review_model")),
                parent_overlap(row) if row.get("handoff") == "review" else dash,
                v(row.get("verified")),
                v(
                    ", ".join(m for m in candidate["models"] if isinstance(m, str))
                    if isinstance(candidate.get("models"), list)
                    else None
                ),
                v(candidate.get("calls")),
                v(candidate.get("estimated_usd")),
                parent_group(row) if row.get("handoff") == "review" else dash,
                v(row.get("judge_source")),
                v(row.get("audit_source")),
                v(row.get("audit_model")),
                audit_group(row) if row.get("audit_status") else dash,
                *[
                    v(row.get(k))
                    for k in (
                        "audit_status",
                        "audit_verdict",
                        "audit_input",
                        "audit_output",
                        "audit_ms",
                        "followup_seen",
                        "later_changed",
                        "later_restored",
                        "later_validation",
                        "later_failure",
                    )
                ],
                v(", ".join(test_conflicts(row))),
                v(row.get("linked_worktree")),
                v(row.get("partial_inputs")),
                v(row.get("applied_before_choice")),
                v(row.get("decision")),
                v(row.get("identical")),
            ]
        )
        for role in ("judge", "audit"):
            usage = review_usage([row], role)
            exported[-1].extend([v(usage["tokens"]), usage["with_usage"], usage["calls"]])
        matches = row.get("file_matches") or {}
        exported[-1].extend(v(matches.get(k)) for k in FILE_MATCH_KEYS)
        exported[-1].append(v(row.get("combined_files")))
        exported[-1].extend(v(value) for value in _worker_evidence(row))
        exported[-1].extend(
            [
                v(row.get("native_turns")),
                v(row.get("native_silent_turns")),
                stamp(row["last_native_turn"]) if row.get("last_native_turn") else dash,
                v(candidate.get("usage_calls")),
                v(candidate.get("request_ms")),
                v(row.get("read_only")),
                v(late_group(row)),
                *(v(value) for value in selection_evidence(row)),
                v(row.get("retried", False) if row.get("source") == "delegate" else None),
                v(" ".join(row.get("input_gaps", ()))),
            ]
        )
    _csv(folder / "shadow.csv", head + extra, exported)
    primary = summary["primary_verdicts"]
    checked = summary["cross_tests"]
    votes = table(
        ["Samples", "Native (A)", "API (B)", "Tie", "Neither"],
        [
            [label, *[dist.get(k, 0) for k in verdicts]]
            for label, dist in (
                ("All background reviews", summary["verdicts"]),
                ("Primary comparison", primary),
            )
        ],
    )
    top = table(
        [
            "Observed",
            "Started",
            "Completed",
            "Live decisions",
            "Background verdicts",
            "Delegations reviewed",
            "Launch coverage",
            "Review coverage",
        ],
        stats,
    )
    repeats = summary["input_repeats"]
    if repeats["repeated"]:
        top += (
            f"<p>{repeats['repeated']} of {repeats['checked']} checked launches repeated "
            "the same task and file snapshot within one request. Each attempt counts toward "
            "usage and coverage. These attempts are not independent samples.</p>"
        )
    gaps = summary["launch_gaps"]
    if gaps["reasons"]:
        top += table(
            ["Delegations without a recorded launch", "Count"],
            [[k.replace("_", " "), v] for k, v in sorted(gaps["reasons"].items())],
        )
        top += (
            f"<p>{gaps['missed_in_partial_requests']} of these occurred in "
            f"{gaps['partial_requests']} requests where another comparison started. "
            "An untracked dispatch has no matching observer record. Its cause is unknown.</p>"
        )
    if skips := summary.get("hook_skips"):
        top += table(
            ["Skipped hook or preparation event", "Count"],
            [[k.replace("_", " "), v] for k, v in sorted(skips.items())],
        )
        top += "<p>Retries or repeated edits can produce several events in one request. Skips do not count as API failures or votes.</p>"
    if requests := summary.get("requests"):
        missing = ", ".join(
            f"{k.replace('_', ' ')} ({n})" for k, n in sorted(requests["reasons"].items())
        )
        top += table(
            ["Eligible requests", "Delegated A/B", "Direct only", "No launch", "Review offered"],
            [[requests[k] for k in ("eligible", "launched", "direct_only", "unmeasured", "live")]],
        )
        if missing:
            top += f"<p>No launch observed so far: {esc(missing)}.</p>"
        if observed := requests.get("skips_by_request"):
            breakdown = ", ".join(
                f"{k.replace('_', ' ')} ({n})" for k, n in sorted(observed.items())
            )
            top += (
                f"<p>{requests['unmeasured_with_skips']} of {requests['unmeasured']} requests without a launch "
                f"also had skipped hook events. The counts for {esc(breakdown)} include each request once per reason. "
                "These events alone cannot explain a missing comparison.</p>"
            )
    h = summary["handoff"]
    if reasons := h.get("native_only_reasons"):
        top += "<h3>CLI reviews with only the native result</h3>"
        top += table(
            ["Candidate outcome", "Reviews"],
            [[k.replace("_", " "), n] for k, n in sorted(reasons.items())],
        )
        top += "<p>Only successful deliveries with observed timestamps enter the timing median. A missing result can still arrive after export.</p>"
    if issues := h.get("input_gaps"):
        top += "<h3>CLI input differences and missing evidence</h3>"
        top += table(
            ["Observation", "Reviews"],
            [[k.replace("_", " "), n] for k, n in sorted(issues.items())],
        )
        top += "<p>One review can have several observations. Unknown inputs indicate missing evidence.</p>"
    if groups := h.get("model_selection"):
        top += "<h3>Native worker model selection</h3>"
        top += table(
            [
                "Random assignment",
                "Delegations",
                "Suggested / known",
                "Requested / known",
                "Different / observed",
            ],
            [
                [
                    name,
                    g["assigned"],
                    f"{g['suggested']} / {g['suggestion_known']}",
                    f"{g['requested']} / {g['request_known']}",
                    f"{g['different']} / {g['observed']}",
                ]
                for name, g in sorted(groups.items())
            ],
        )
        top += (
            "<p>A suggestion can stay unused. A named request does not establish which model ran. "
            "The last column compares the native worker with the main model at dispatch. "
            "Missing model evidence stays outside that denominator.</p>"
        )
    if h["delegated"]:
        top += "<h3>Worker usage across all delegations</h3>"
        top += table(
            ["Worker", "Delegations with token counts", "Reported tokens"],
            [
                [
                    "Native" if key == "a" else "API",
                    f"{usage['with_tokens']}/{h['delegated']}",
                    dash if usage["total_tokens"] is None else f"{usage['total_tokens']:,}",
                ]
                for key, usage in h["worker_usage"].items()
            ],
        )
        top += (
            "<p>Includes failed and one-sided deliveries with complete worker counts. "
            "Matched pairs are a subset. Missing counts and earlier native attempts on "
            "redispatched tasks are excluded. These totals cannot establish savings.</p>"
        )
    workers = summary["worker_comparison"]
    if workers["pairs"]:
        top += "<h3>Matched worker comparisons</h3>"
        token_rows = [
            [label, source, group["pairs"], f"{group['a']:,}", f"{group['b']:,}"]
            for label, field in (
                ("No redispatch", "tokens"),
                ("Redispatched, final worker only", "redispatched_tokens"),
                ("Unknown redispatch history", "unknown_scope_tokens"),
            )
            for source, group in workers[field].items()
        ]
        if token_rows:
            top += table(
                [
                    "Native scope",
                    "Native counter",
                    "Pairs with both totals",
                    "Native tokens",
                    "API tokens",
                ],
                token_rows,
            )
        if workers["redispatched"]:
            top += (
                f"<p>The native worker was relaunched on {workers['redispatched']} tasks. "
                "The final worker's token count excludes the earlier attempt. "
                "Timing and adoption still include these tasks.</p>"
            )
        top += (
            f"<p>Both workers completed {workers['pairs']} comparable tasks. "
            f"{workers['missing_tokens']} lacked complete token counts. "
            + (
                f"Of these, {workers['native_only_missing']} lacked native counts only, "
                f"{workers['api_only_missing']} lacked API counts only, "
                f"and {workers['both_missing']} lacked both. "
                if workers["missing_tokens"]
                else ""
            )
            + "Worker totals can include cached inputs and exclude parent work. "
            "They cannot establish session savings or billing.</p>"
        )
        if workers["timed"]:
            top += (
                f"<p>Of {workers['timed']} timed tasks, the API finished first on "
                f"{workers['api_first']}, native finished first on {workers['native_first']}, "
                f"and they tied at millisecond resolution on {workers['tied']}. "
                f"Median API lead was {workers['lead_ms_median']:,} ms "
                "(positive means the API finished first). Late completions are included.</p>"
            )
    if h["choices_without_readback"]:
        top += (
            f"<p>Blind edit choices without a recorded file check: {h['choices_without_readback']}. "
            "These count as choices only. The check may still be pending.</p>"
        )
    if h["candidate_pending_native"]:
        top += (
            f"<p>API result recorded, native completion still unobserved for "
            f"{h['candidate_pending_native']} delegated tasks. No decision recorded yet.</p>"
        )
    detail = ""
    if (
        h["delegated"]
        or summary["parent"]["attempts"]
        or summary["replay"]["attempts"]
        or summary["passive"]["attempts"]
    ):
        detail = (
            "<h3>Live comparisons</h3>"
            + table(
                [
                    "B ready at handoff",
                    "Environment matched",
                    "Dual delivery",
                    "Native-only delivery",
                    "API-only delivery",
                    "Native adopted",
                    "API adopted",
                    "Unattributed",
                    "API fallback adoption",
                    "Median handoff ms",
                ],
                [
                    [
                        f"{h['ready']}/{h['decisions']}",
                        f"{h['parity']}/{h['delegated']}",
                        h["reviews"],
                        h["paths"].get("native", 0),
                        h["paths"].get("recover", 0),
                        h["adopted"]["a"],
                        h["adopted"]["b"],
                        h["unattributed"],
                        h["recovered"],
                        v(h["delivery_ms_median"]),
                    ]
                ],
            )
            + (
                f"<p>Adoption requires comparable inputs, both proposals and a unique match across the entire edit. "
                f"{h['applied_before_choice']} edits already on disk at selection are shown separately from blind choices. "
                f"When the parent differed from both workers, {h['primary_adopted']['a']} native and {h['primary_adopted']['b']} API edits matched. "
                f"Of {h['late_judged']} late comparisons, the background judge preferred the API in {h['late_b_preferred']}. "
                "Handoff time excludes startup and the parent’s review. A positive B lead means the API finished first.</p>"
            )
            + (
                f"<p>Across {h['review_lead_samples']} timed CLI deliveries, "
                f"median API lead at first review was {h['review_lead_ms_median']:,} ms. "
                f"In {h['ready_between']} cases the API finished after native submission "
                "but in time for a blind choice. A negative lead at review means it arrived later.</p>"
                if h["review_lead_samples"]
                else ""
            )
            + _quality_table(h)
            + _evidence(h)
            + table(
                [
                    "Read-only decisions",
                    "Native",
                    "API",
                    "Combined",
                    "Tie",
                    "Rejected",
                    "Identical",
                    "Unconfirmed",
                ],
                [
                    [
                        label,
                        *[h[key].get(k, 0) for k in ("a", "b", "mix", "tie", "reject", "same")],
                        h[key].get("unknown", 0) if key == "answer_votes" else "—",
                    ]
                    for key, label in (
                        ("answer_votes", "All read-only reviews"),
                        ("primary_answer_votes", "Distinct parent, matched inputs"),
                    )
                ],
            )
            + table(
                [
                    "Other evaluations",
                    "Attempts",
                    "A better",
                    "B better",
                    "Tie",
                    "Neither chosen",
                    "API tokens",
                    "Review tokens",
                ],
                [
                    [
                        name,
                        summary[k]["attempts"],
                        *[summary[k]["verdicts"].get(vote, 0) for vote in verdicts],
                        _arm_tokens(summary[k]["by_arm"]),
                        _review_tokens(summary[k]["judge_usage"]),
                    ]
                    for k, name in (
                        ("passive", "Regular subagent with host tools"),
                        ("parent", "Workspace edits at stop"),
                        ("replay", "Replay"),
                    )
                ],
            )
        )
    parent = summary["parent"]
    if parent["attempts"]:
        done = sum(parent["verdicts"].values())
        detail += (
            f"<p>Background reviews returned a verdict for {done} of {parent['attempts']} "
            "direct workspace edits. The parent received no choice between proposals. "
            f"Reviews without a verdict ({parent['judge_no_verdict']}). "
            f"Edits without a recorded review ({parent['unjudged']}).</p>"
        )
    if partial := parent.get("partial_inputs"):
        detail += (
            f"<p>{partial} workspace comparisons omitted external inputs. "
            "These are offline reviews of the project changes only.</p>"
        )
    return (
        f"<section><h3>Delegation coverage</h3>{top}{detail}<h3>Background evaluation</h3>{votes}"
        f"<p>Dispatched without tracking records: {summary['unmatched']} items. Launch coverage is computed over observed Native delegations. "
        "The primary comparison requires the judge to differ from both path models, with no extra reads observed. Host total tokens and API usage are measured differently. "
        "Cross tests list Native and candidate test set results in order, and an identical test set runs only once.</p>"
        f"<p>Both paths passed in {checked['pass']} items, and at least one check failed in {checked['fail']} items, "
        f"with incomplete checks in {checked['incomplete']} items. Unscored and blind review results are recorded separately. Reported review tokens {_review_tokens(summary['judge_usage'])}.</p>"
        f"<details open><summary>Item records {len(rows)}</summary>{table(head, lines)}</details></section>"
    )


def reliability_section(rows, folder):
    from .reliability import summarize

    columns = (
        "actor",
        "route",
        "model",
        "status",
        "group",
        "reason",
        "parameter",
        "http",
        "outer_http",
        "ms",
        "calls",
        "retries",
        "retry_wait_ms",
        "retry_ms",
        "retry_reason",
        "redispatches",
        "request_id",
        "request_time",
        "retry_of_id",
        "retry_of_time",
        "pair_id",
        "before_recovery_ms",
        "resume_ms",
        "invalid_submissions",
        "replacements",
        "json_error",
        "finish_reason",
        "observed_tokens",
        "token_source",
        "anchor_error",
        "repeated_action",
    )
    _csv(
        folder / "reliability.csv",
        ["time", *columns],
        (
            [dt.datetime.fromtimestamp(r["ts"]).astimezone().isoformat(), *(r[k] for k in columns)]
            for r in rows
        ),
    )
    if not rows:
        return ""

    def show(value):
        return "—" if value is None else value

    stats = summarize(rows)
    totals = table(
        [
            "Role",
            "Succeeded",
            "Failed",
            "Compatibility",
            "Interrupted",
            "Recoverable events",
            "Worker relaunches",
            "Known retries",
            "Wait (ms)",
            "Retry calls (ms)",
            "Failed work (ms)",
            "Failures with duration",
        ],
        [
            [
                actor,
                *(
                    show(data[key])
                    for key in (
                        "successes",
                        "failures",
                        "compatibility",
                        "interrupted",
                        "recoverable",
                        "redispatches",
                        "retries",
                        "retry_wait_ms",
                        "retry_ms",
                        "failed_ms",
                    )
                ),
                f"{data['failed_ms_known']}/{data['failures']}",
            ]
            for actor, data in stats.items()
        ],
    )
    usage = [
        [
            actor,
            source,
            f"{meter['attempts']}/{data['failures'] + data['interrupted']}",
            f"{meter['tokens']:,}",
        ]
        for actor, data in stats.items()
        for source, meter in sorted(data["non_success_tokens"].items())
    ]
    if usage:
        totals += table(
            [
                "Role",
                "Counter",
                "Failed or interrupted attempts with this counter",
                "Observed tokens",
            ],
            usage,
        )
        totals += "<p>Failed and interrupted attempts can have partial counters. Keep these observations separate from matched worker totals and session costs.</p>"
    failures = [
        [
            stamp(r["ts"]),
            r["actor"],
            r["route"] or "—",
            r["model"] or "—",
            r["group"],
            r["reason"] or r["retry_reason"],
            show(r["parameter"]),
            show(r["outer_http"]),
            show(r["http"]),
            show(r["retries"]),
            show(r["retry_wait_ms"]),
        ]
        for r in rows
        if r["reason"] or r["retry_reason"]
    ]
    detail = (
        table(
            [
                "Local time",
                "Role",
                "Requested route",
                "Reported model",
                "Group",
                "Reason",
                "Parameter",
                "Outer HTTP",
                "HTTP",
                "Retries",
                "Wait (ms)",
            ],
            failures,
        )
        if failures
        else ""
    )
    return f"""<section><h2>API compatibility and execution reliability</h2>
    {totals}<p>Compatibility failures are included in failures.
    Recoverable model events are separate. They establish neither a final failure nor a retry count.
    Host rows cover observed errors only. No host success rate can be inferred.
    Retry waits, repeated calls and failed work can overlap. Their sums do not measure time added to your session.
    Missing measurements appear as a dash. See reliability.csv for individual records.</p>
    {detail}</section>"""


def generate(store, days=30, *, since=0, paired_root=None, unified=False, client=None):
    if days < 1:
        raise ValueError("days must be positive.")
    rows, nudges = store.metrics()
    now = time.time()
    cutoff = max(since, now - days * 86400)
    rows = [r for r in rows if r["ts"] >= cutoff]
    nudges = [x for x in nudges if x[0] >= cutoff]
    eligible = [x for x in nudges if x[1] == "eligible"]
    if paired_root and client in (None, "vscode"):
        from .observe import enrich_pairs

        enrich_pairs(paired_root, rows)
    summary = paired_summary(
        rows, nudges, assignments=store.assignments(cutoff) if paired_root else None, since=cutoff
    )
    linked = summary["requests_with_pairs"]
    mark = (
        "<mark>Local simulated data · flow validation only</mark>"
        if any(r["fixture"] for r in rows)
        else ""
    )
    note = (
        f"Observed {len(nudges)} local requests, and {len(eligible)} passed rule screening. "
        f"Of these, {linked} launched pairs ({pct(linked, len(eligible))}), "
        f"and {summary['requests_with_valid_pairs']} produced valid comparisons. "
        f"Launched {len(rows)} pairs in total, completed {summary['blind_decisions']} reviews, "
        f"with {summary['valid_pairs']} valid pairs. One request can yield multiple pairs, so coverage of all subtasks cannot be inferred from this."
        if nudges
        else "No prompt hook records this time, so the total number of delegable tasks cannot be estimated."
    )
    if summary["session_only_pairs"]:
        note += f" Of these, {summary['session_only_pairs']} pairs have only a session ID and are counted in pairing results but not in request coverage."
    content = "".join(
        section([r for r in rows if r["mode"] == mode], mode)
        for mode in sorted({r["mode"] for r in rows})
    )
    if paired_root:
        skipped = summary["skipped_requests"]
        note += (
            f" Explicitly or possibly opted out of external sending: {skipped.get('opt_out', 0)}. Suspected sensitive: {skipped.get('sensitive', 0)}. "
            f"Passed screening but no comparison launched yet: {len(eligible) - linked}."
        )
        stats = summary["artifacts"]
        content = (
            judge_section(rows, summary)
            + experiment_section(summary["worker_experiment"])
            + "<h2>Online pairs · including same-model and unknown-model</h2>"
            + content
        )
        content += f"""<section><p>Total subagent usage may include cache and is not merged into the API bill.</p>
        <h2>Generated artifacts</h2><p>Launched {stats["started"]} pairs, inspected {stats["inspected"]} pairs, {stats["valid"]} valid comparisons, and whole-set write matches for {stats["verified"]} pairs. A file match does not mean visual or business acceptance passed.</p></section>"""
    head = [
        "Time",
        "Pair ID",
        "Mode",
        "Type",
        "A status",
        "B status",
        "Decision",
        "Choice",
        "File status",
        "A ms",
        "B ms",
        "A tokens",
        "B tokens",
        "Judge ms",
        "Request A",
        "Request B",
        "Service report A",
        "Service report B",
        "A input",
        "A output",
        "B input",
        "B output",
        "A est USD",
        "B est USD",
        "Pair ms",
        "Included in win rate",
        "Exclusion reason",
        "Task bytes",
        "Source bytes",
        "Shared input SHA256",
        "Subagent context",
        "Primary check",
        "Files",
        "Judge model",
        "A model source",
        "A same model as judge",
        "A subagent total tokens (host)",
        "Artifacts",
        "A artifacts ready",
        "B artifacts ready",
        "Artifact write match",
        "B same model as judge",
        "Judge group",
        "In primary comparison",
        "Native model group",
        "Primary model at delegation",
        "Model specified at delegation",
        "Model policy version",
        "Delegated subagent",
        "Primary-reported options",
        "Primary model choice",
        "B output cap",
        "B output cap source",
        "Client",
        "Trigger source",
        "Readback result",
        "Identical proposals",
        *WORKER_COLUMNS,
    ]
    lines = []
    for r in rows:
        a, b = r.get("a", {}), r.get("b", {})
        matches = {
            arm: {True: "Yes", False: "No", None: "—"}[judge_match(r, arm)] for arm in ("a", "b")
        }
        lines.append(
            [
                stamp(r["ts"]),
                r["id"][:8],
                r["mode"],
                r["kind"],
                a.get("status", "—"),
                b.get("status", "—"),
                r.get("decision", "—").upper(),
                (r.get("selected") or "—").upper(),
                r["stage"],
                a.get("ms", "—"),
                b.get("ms", "—"),
                token(a),
                token(b),
                r.get("judged_ms", "—"),
                r.get("baseline", "—"),
                r["service"],
                a.get("model", "—"),
                b.get("model", "—"),
                a.get("input", "—"),
                a.get("output", "—"),
                b.get("input", "—"),
                b.get("output", "—"),
                a.get("estimated_usd", "—"),
                b.get("estimated_usd", "—"),
                r.get("elapsed_ms", "—"),
                "No" if exclusion(r) else "Yes",
                exclusion(r) or "—",
                r.get("task_bytes", "—"),
                r.get("source_bytes", "—"),
                r.get("brief_sha256", "—"),
                a.get("context", "—"),
                r.get("alignment", "—"),
                r.get("file_count", 1),
                r.get("judge_model") or "—",
                a.get("selection_source") or "—",
                matches["a"],
                a.get("host_total_tokens", "—"),
                r.get("artifact_count", "—"),
                a.get("artifacts_ready", "—"),
                b.get("artifacts_ready", "—"),
                r.get("artifacts_verified", "—"),
                matches["b"],
                JUDGE_GROUPS[judge_group(r)] if r["mode"] == "native" else "—",
                "Yes" if primary_comparison(r) else "No",
                r.get("worker_strategy", "—"),
                a.get("dispatch_model") or "—",
                (a["task_model"] or "Unspecified") if "task_model" in a else "—",
                (r.get("worker_policy") or "generic") if r.get("worker_strategy") else "—",
                a.get("task_agent") or "—",
                r.get("worker_options", "—"),
                r.get("worker_choice") or "—",
                b.get("output_budget") or "—",
                b.get("budget_source") or "—",
                "cursor-cli" if r.get("cursor_cli") else r.get("client", "—"),
                r.get("trigger", "—"),
                r.get("readback", "—"),
                r.get("identical", "—"),
                *(v if v is not None and v != "" else "—" for v in _worker_evidence(r)),
            ]
        )
    _csv(store.folder / "pairs.csv", head, lines)
    background = []
    if paired_root:
        from .shadow import counts, records
        from .shadow_review import summary as background_summary

        background = records(store, cutoff, rows)
        dispatches = counts(store, cutoff)
        if unified:
            from .followup import coverage

            stats = background_summary(background, dispatches)
            stats.update(coverage(store, cutoff, background, dispatches, nudges))
            paired_turns = {
                r.get("opportunity")
                for r in background
                if r.get("started") and r.get("source") not in ("parent", "replay")
            }
            note = (
                f"Observed {len(nudges)} requests locally, {len(eligible)} passed initial screening, and "
                f"{sum(n[3] in paired_turns for n in eligible)} of them started a delegation comparison. "
                "Direct edits and replays are separate. Adoption requires a verified file match."
            )
            content = shadow_section(stats, background, store.folder)
            if summary["artifacts"]["started"]:
                content += table(
                    ["Artifact start", "Check", "Valid reviews", "Group write"],
                    [
                        [
                            summary["artifacts"][k]
                            for k in ("started", "inspected", "valid", "verified")
                        ]
                    ],
                )
        else:
            # A previous unified installation can still have pairs in this time window.
            separate = [r for r in background if not r.get("cli_pair")]
            if separate or dispatches or (store.folder / "shadow.csv").is_file():
                content = (
                    shadow_section(background_summary(separate, dispatches), separate, store.folder)
                    + content
                )
    from .reliability import collect_host, executions

    host = (
        collect_host(store, paired_root if client in (None, "vscode") else None, cutoff)
        if unified and paired_root
        else {}
    )
    content += reliability_section(executions(rows, background, host), store.folder)
    prefix = "Unified handoff" if unified else f"{len(rows)} live pairs started"
    page = f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>ShadowGauge · Personal Evaluation</title><style>{CSS}</style><main>
    <header><b><em>◩</em> ShadowGauge</b><small>PERSONAL EVALUATION / {stamp(now)} local time</small></header>
    <nav><h1>Subtask Evaluation Report</h1>{mark}</nav>
    <p class="hint">Last {days} days: {prefix} · {note}</p>
    {content}"""
    if not unified:
        page += f"""<section><details open><summary>Item records {len(rows)}</summary>{table(head, lines)}</details></section>
    <section><details><summary>Scope and limitations</summary>
    <p>Win rate counts only reviews that have a shared input digest, valid results on both sides, and a main-model confirmation that the requirements were complete. Native subagents must also declare that they used only the shared requirements. Legacy records and unconfirmable records are excluded from the win rate. A declaration cannot prove that the client did not inject extra context. The actual adoption rate uses all decided edit tasks as the denominator and counts a task only when the edited file exactly matches the selected version, with CRLF and LF normalized. Readback proves only the file content at that time and cannot prove long-term retention or user satisfaction.</p>
    <p>In Native mode, A is timed from launch pairing to submission, including client round trips. B is timed from request send to response parse. The two sides run in different environments. In API comparison mode, both sides share request logic. Duration percentiles use only available results. Review duration runs from the first candidate retrieval to the moment a choice is made.</p>
    <p>The full token bill for native subagents is not visible in MCP. Unknown usage and cost are left blank, so savings cannot be inferred from them. Review data may be affected by main-model preference and task distribution. The hint correlation rate depends on opportunity ID echo-back.</p></details></section>
    """
    page += """<footer>Generated locally · Contains no code, raw tasks, or secrets<span>ShadowGauge 0.3</span></footer></main></html>"""
    target = store.folder / "report.html"
    target.write_text(page, encoding="utf-8")
    return target
