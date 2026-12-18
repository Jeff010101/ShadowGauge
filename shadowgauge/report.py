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


def token(worker):
    if "input" in worker and "output" in worker:
        return worker["input"] + worker["output"]
    return "—"


def section(rows, mode):
    judged, n, counts, applied = measure(rows)
    edits = sum(bool(r.get("decision")) and r["kind"] != "answer" for r in rows)
    speed = paired_latency(rows)
    median = speed["median_delta_ms"]
    if median is None:
        latency = "暂无耗时完整的可比样本。"
    else:
        latency = (
            f"在 {speed['count']} 对耗时完整的可比样本中，A 更快 {speed['a_faster']} 次，"
            f"B 更快 {speed['b_faster']} 次，耗时相同 {speed['ties']} 次。"
            f"逐对耗时差（B − A）的中位数为 {median:+,} ms。负值表示 B 更快。"
        )
    a = "原生子智能体" if mode == "native" else "基线 API"
    extra = [max(0, r["elapsed_ms"] - r["a"]["ms"]) for r in rows if "a" in r]
    good = sum(r.get("b", {}).get("status") == "ok" for r in rows)
    completed = sum("b" in r for r in rows)
    tiles = (
        card("候选独胜率", pct(counts["b"], n), f"{counts['b']} / {n} 份双路有效评审")
        + card(
            "候选实际采纳率",
            pct(applied["b"], edits),
            f"{applied['b']} / {edits} 份已决策的编辑 · 文件匹配",
        )
        + card("候选返回可用率", pct(good, completed), f"{good} / {completed} 次已记录调用")
        + card(
            "原生提交后等待 P50" if mode == "native" else "相对 A 的等待 P50",
            ms(extra, 0.5),
            "仅含两路汇合时间，未含主模型评审",
        )
    )
    labels = {
        "a": "A 独胜",
        "b": "B 独胜",
        "tie": "平局",
        "combined": "综合",
        "reject": "均拒绝",
    }
    bar = "".join(
        f'<span class="{k}" style="width:{100 * counts[k] / max(1, n):.3f}%"></span>'
        for k in labels
    )
    legend = "".join(
        f'<span><i class="{k}"></i>{v} <b>{counts[k]}</b></span>' for k, v in labels.items()
    )
    arms = []
    for arm, title in (("a", a), ("b", "候选 API")):
        ws = [r[arm] for r in rows if arm in r]
        ok = [w["ms"] for w in ws if w["status"] == "ok"]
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
                f"{tokens:,}  ({reported}/{len(ws)})" if reported else "未提供",
                f"{sum(cost):.6f}  ({len(cost)}/{len(ws)})" if cost else "未提供",
                applied[arm],
            ]
        )
    arm_table = table(
        [
            "执行端",
            "不可用",
            "P50",
            "P95",
            "已知 Token（覆盖）",
            "估算 USD（覆盖）",
            "文件匹配",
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
            "类别",
            "基线 A",
            "请求策略 B",
            "启动",
            "双路有效",
            "A 独胜",
            "B 独胜",
            "B 匹配",
            "B 采纳率",
        ],
        breakdown,
    )
    return f"""<h2>{a} <em>×</em> 候选 API</h2>
    <div class="cards">{tiles}</div>
    <section><h3>匿名评审分布 <small>{n} 对可比 · {judged - n} 对已决策但未计入胜率</small></h3>
    <div class="bar">{bar}</div><div class="legend">{legend}</div>{arm_table}
    <p>{latency}</p>
    <p>缺少输入一致性证据、收到额外要求或单边失败的配对仍保留实际采纳记录。平局可指定实际采用的一份。综合方案不给任一方单独记采纳。</p></section>
    <section><h3>按任务与候选策略拆分</h3>{detail}
    <p>其中 {sum(r["kind"] != "answer" and r.get("file_count", 1) > 1 for r in rows)} 对涉及多个文件的编辑。整组只计一次，全部文件匹配且至少一个文件有改动才记采纳。只读任务（answer）记录评审和选择，不计入文件采纳率。</p></section>"""


CSS = """
*{box-sizing:border-box}body{margin:0;background:#f3f5f6;color:#162c35;font:14px/1.6 system-ui,'Microsoft YaHei',sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1130px;padding:32px 4% 60px;margin:auto}header,nav,.legend,h3,footer{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap}
header{border-bottom:1px solid #cfdadd;padding-bottom:18px;letter-spacing:.02em}header b{font-size:18px}small,p,label,footer{color:#566d76}label,small{display:block;font-size:12px;font-weight:450}
em{font-style:normal;color:#087d72}nav{margin:26px 0 14px}h1,h2,h3,p{margin:0}h1{font-size:30px;letter-spacing:-.03em}h2{font-size:18px;margin:26px 0 12px}h3{font-size:16px;margin-bottom:12px}
mark{color:#7b4a11;background:#fff0d0;padding:5px 12px;font-weight:650;border-radius:6px}section,article{background:white;border:1px solid #dee5e8;border-radius:12px;padding:20px}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}strong{font-size:29px;display:block;letter-spacing:-1px;color:#006c60;margin:4px 0}section{margin-top:14px}
.bar{height:17px;display:flex;border-radius:5px;overflow:hidden;background:#edf0f1;gap:1px}.a{background:#395daa}.b{background:#008576}.tie{background:#93bbb9}.combined{background:#e4a042}.reject{background:#b85543}
.legend{justify-content:flex-start;gap:12px 30px;margin:14px 0}.legend i{display:inline-block;border-radius:3px;width:10px;height:10px;margin-right:7px}
.scroll{overflow:auto}table{border-collapse:collapse;width:100%;white-space:nowrap;text-align:right;font-size:13px}td,th{padding:9px;border-bottom:1px solid #edf0f2}
th{background:#f6f8fa;color:#4d606b;font-weight:550}td:first-child,th:first-child{text-align:left}tr:hover{background:#edf9f7}p{font-size:13px;margin:10px 0 0}
summary{cursor:pointer;font-weight:600}details[open] summary{margin-bottom:14px}footer{margin-top:18px;font-size:12px}.hint{border-left:3px solid #087d72;padding:4px 12px}
@media(max-width:900px){.cards{grid-template-columns:1fr 1fr}}@media(max-width:500px){.cards{grid-template-columns:1fr}section{padding:14px}h1{font-size:23px}}@media print{section,.cards{break-inside:avoid}body{background:white}}
"""


JUDGE_GROUPS = {
    "neither": "评审与两路均不同",
    "native_only": "评审仅与 A 相同",
    "candidate_only": "评审仅与 B 相同",
    "both": "三方同型号",
    "unknown": "型号证据不足",
}


def judge_section(rows, summary):
    """Lead with the comparison the user wants, and retain all valid judgments by stratum."""
    groups = summary["judge_groups"]
    primary = groups["neither"]
    n = primary["valid"]
    headline = (
        f"有效 {n} 对，选择 A {primary['selected']['a']} 次，选择 B {primary['selected']['b']} 次。"
        if n
        else "暂无符合条件的配对。暂时无法比较选择率。"
    )

    def outcomes(stats):
        k = stats["valid"]
        votes = stats["verdicts"]
        return [
            k,
            *(votes.get(choice, 0) for choice in ("a", "b", "tie", "combined", "reject")),
            *(
                f"{stats['selected'][arm]} ({pct(stats['selected'][arm], k)})" if k else "—"
                for arm in ("a", "b")
            ),
            *(stats["verified_edits"].get(arm, 0) for arm in ("a", "b")),
        ]

    cols = [
        "有效",
        "A 独胜",
        "B 独胜",
        "平局",
        "综合",
        "均拒绝",
        "选择 A",
        "选择 B",
        "A 写入",
        "B 写入",
    ]
    group_table = table(
        ["评审与执行型号", *cols],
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
        ["任务", "候选策略", "原生 A", "候选 B", "评审", "分组", *cols],
        [[*key, *outcomes(choice_summary(group))] for key, group in sorted(buckets.items())],
    )
    return f"""<section><h3>主要对照 · 评审与两路执行型号均不同</h3>
    <p>{headline} A 为客户端原生子代理，B 为候选 API。只计入三方型号可核实的有效盲评。</p>
    {group_table}
    <p>各组选择率以本组全部有效盲评为分母。平局后选用计入选择，独胜另计。综合和均拒绝不归到任一路。写入只计文件回读匹配。</p>
    <details><summary>按任务、执行模型与评审模型查看</summary>{detail}</details>
    <p>以宿主事件和服务返回的型号为准。型号不同仍可能属于同一系列。任务难度和候选质量也会影响选择率，单凭分组差异无法确认偏好。</p></section>"""


def experiment_section(groups):
    def distribution(counts):
        return "、".join(f"{model} × {n}" for model, n in sorted(counts.items())) or "—"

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
        "分组",
        "已启动",
        "委派参数含型号",
        "实际换型",
        "B 返回可用",
        "有效",
        "主要对照",
        "选择 A",
        "选择 B",
        "A 写入",
        "B 写入",
    ]
    current, models, history, totals = [], [], [], []
    for name, label in (("default", "默认选择"), ("encouraged", "鼓励换型")):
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
                "分组",
                "回报列表",
                "主模型选型",
                "委派参数型号",
                "原生实际执行型号",
                "选型与执行一致",
            ],
            models,
        )
        if current
        else "<p>暂无自主选模样本。</p>"
    )
    earlier = (
        "<details><summary>历史选模策略（单独统计）</summary>"
        + table(["策略版本", *head], history)
        + "</details>"
        if history
        else ""
    )
    counts = table(["分组", "已分配", "已启动"], totals)
    return f"""<section><h3>随机鼓励 · 自主选模</h3>{body}
    <p>仅统计 {WORKER_POLICY}。每个子任务有 50% 概率提醒主模型查看当前 task.model 候选项并自主选型。两组均与 B 对照。
    委派参数取自宿主日志，可能早于钩子补传。选型与执行一致率只统计主模型选择和实际型号均可核实的任务。
    实际换型要求同时识别委派主模型和执行型号。未知型号不计入型号分布。
    选择率按组内有效盲评计算，主要对照另要求评审与两路型号均不同。</p>
    {earlier}<details><summary>全部策略的任务分配与启动</summary>{counts}
    <p>分配后未启动的任务可能还在等待领取或授权。固定执行型号不参加随机分组。</p></details></section>"""


def generate(store, days=30, *, since=0, paired_root=None):
    if days < 1:
        raise ValueError("days must be positive.")
    rows, nudges = store.metrics()
    now = time.time()
    cutoff = max(since, now - days * 86400)
    rows = [r for r in rows if r["ts"] >= cutoff]
    nudges = [x for x in nudges if x[0] >= cutoff]
    eligible = [x for x in nudges if x[1] == "eligible"]
    if paired_root:
        from .observe import enrich_pairs

        enrich_pairs(paired_root, rows)
    summary = paired_summary(
        rows, nudges, assignments=store.assignments(cutoff) if paired_root else None, since=cutoff
    )
    linked = summary["requests_with_pairs"]
    mark = "<mark>本地模拟数据 · 仅验证流程</mark>" if any(r["fixture"] for r in rows) else ""
    note = (
        f"本地观察 {len(nudges)} 条请求，规则初筛通过 {len(eligible)} 条。"
        f"其中 {linked} 条启动过配对（{pct(linked, len(eligible))}），"
        f"{summary['requests_with_valid_pairs']} 条产生有效对照。"
        f"共启动 {len(rows)} 对，完成 {summary['blind_decisions']} 次评审，"
        f"有效 {summary['valid_pairs']} 对。每条请求可产生多对，无法据此推算全部子任务的覆盖率。"
        if nudges
        else "本次没有提示钩子记录，无法推算适合委派的任务总数。"
    )
    if summary["session_only_pairs"]:
        note += f" 其中 {summary['session_only_pairs']} 对仅有会话标识，计入配对结果，未计入请求覆盖率。"
    content = "".join(
        section([r for r in rows if r["mode"] == mode], mode)
        for mode in sorted({r["mode"] for r in rows})
    )
    if paired_root:
        skipped = summary["skipped_requests"]
        note += (
            f" 明确或可能禁止外发 {skipped.get('opt_out', 0)} 条，疑似敏感 {skipped.get('sensitive', 0)} 条。"
            f"通过初筛但尚未启动对照 {len(eligible) - linked} 条。"
        )
        stats = summary["artifacts"]
        content = (
            judge_section(rows, summary)
            + experiment_section(summary["worker_experiment"])
            + "<h2>全部配对 · 含同型号和型号未知</h2>"
            + content
        )
        content += f"""<section><p>子代理总用量可能包含缓存，不并入 API 账单。</p>
        <h2>生成产物</h2><p>启动 {stats["started"]} 对，检查 {stats["inspected"]} 对，有效比较 {stats["valid"]} 对，整组写入匹配 {stats["verified"]} 对。文件匹配不代表视觉或业务验收通过。</p></section>"""
    head = [
        "时间",
        "配对 ID",
        "模式",
        "类型",
        "A 状态",
        "B 状态",
        "决策",
        "选择",
        "文件状态",
        "A ms",
        "B ms",
        "A Token",
        "B Token",
        "评审 ms",
        "请求 A",
        "请求 B",
        "服务报告 A",
        "服务报告 B",
        "A 输入",
        "A 输出",
        "B 输入",
        "B 输出",
        "A 估算 USD",
        "B 估算 USD",
        "配对耗时 ms",
        "计入胜率",
        "排除原因",
        "任务字节",
        "源码字节",
        "共享输入 SHA256",
        "子代理上下文",
        "主模型核对",
        "文件数",
        "评审模型",
        "A 模型来源",
        "A 与评审同型号",
        "A 子代理总 Token（宿主）",
        "产物数",
        "A 产物齐备",
        "B 产物齐备",
        "产物写入匹配",
        "B 与评审同型号",
        "评审分组",
        "计入主要对照",
        "原生选模分组",
        "委派时主模型",
        "委派时指定型号",
        "选模策略版本",
        "委派子代理",
        "主模型回报可选数量",
        "主模型选型",
        "B 请求输出上限",
        "B 输出上限来源",
        "客户端",
        "触发来源",
        "回读结果",
    ]
    lines = []
    for r in rows:
        a, b = r.get("a", {}), r.get("b", {})
        matches = {
            arm: {True: "是", False: "否", None: "—"}[judge_match(r, arm)] for arm in ("a", "b")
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
                "否" if exclusion(r) else "是",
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
                "是" if primary_comparison(r) else "否",
                r.get("worker_strategy", "—"),
                a.get("dispatch_model") or "—",
                (a["task_model"] or "未指定") if "task_model" in a else "—",
                (r.get("worker_policy") or "generic") if r.get("worker_strategy") else "—",
                a.get("task_agent") or "—",
                r.get("worker_options", "—"),
                r.get("worker_choice") or "—",
                b.get("output_budget") or "—",
                b.get("budget_source") or "—",
                "cursor-cli" if r.get("cursor_cli") else r.get("client", "—"),
                r.get("trigger", "—"),
                r.get("readback", "—"),
            ]
        )
    with (store.folder / "pairs.csv").open("w", encoding="utf-8-sig", newline="") as f:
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
    page = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>ShadowGauge · 个人评测</title><style>{CSS}</style><main>
    <header><b><em>◩</em> ShadowGauge</b><small>PERSONAL EVALUATION　/　{stamp(now)} 本地时间</small></header>
    <nav><h1>子任务评测报告</h1>{mark}</nav>
    <p class="hint">近 {days} 天启动 {len(rows)} 对　·　{note}</p>
    {content}<section><details open><summary>逐项记录　{len(rows)}</summary>{table(head, lines)}</details></section>
    <section><details><summary>口径与限制</summary>
    <p>独胜率仅统计有共享输入摘要、两端有效且主模型确认要求完整的评审。原生子代理还需声明仅使用共享要求。旧记录和无法确认的记录不计入胜率。声明无法证明客户端没有注入额外上下文。实际采纳率以所有已决策的编辑任务为分母，仅在编辑后的文件与选中版本完全匹配时计入，统一 CRLF 和 LF。回读只证明当时的文件内容，无法证明长期保留或用户满意度。</p>
    <p>原生模式下 A 从启动配对计到提交，包含客户端往返。B 从请求发送计到响应解析。两端执行环境不同。API 对照模式下两端共用请求逻辑。耗时分位数仅统计可用结果。评审耗时从首次取回候选到作出选择。</p>
    <p>原生子智能体的完整 Token 账单在 MCP 中不可见。未知用量与费用保留为空，无法由此推算节省金额。评审数据可能受主模型偏好和任务分布影响。提示关联率依赖机会 ID 回传。</p></details></section>
    <footer>本地生成 · 不含代码、原始任务或密钥<span>ShadowGauge 0.3</span></footer></main></html>"""
    target = store.folder / "report.html"
    target.write_text(page, encoding="utf-8")
    return target
