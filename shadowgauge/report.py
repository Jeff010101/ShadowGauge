"""Generate a local, self-contained, content-free personal report."""

import csv
import datetime as dt
import html
import math
import time
from collections import Counter


def pct(n, d):
    return f"{n / d:.0%}" if d else "—"


def ms(values, q):
    seq = sorted(x for x in values if x is not None)
    return f"{seq[math.ceil(q * len(seq)) - 1]:,} ms" if seq else "—"


def esc(value):
    return html.escape(str(value))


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
    a = "原生子智能体" if mode == "native" else "基线 API"
    extra = [max(0, r["elapsed_ms"] - r["a"]["ms"]) for r in rows if "a" in r]
    good = sum(r.get("b", {}).get("status") == "ok" for r in rows)
    completed = sum("b" in r for r in rows)
    tiles = (
        card("候选独胜率", pct(counts["b"], n), f"{counts['b']} / {n} 份双路有效评审")
        + card(
            "候选实际采纳率",
            pct(applied["b"], judged),
            f"{applied['b']} / {judged} 份已决策 · 文件匹配",
        )
        + card("候选返回可用率", pct(good, completed), f"{good} / {completed} 次已记录调用")
        + card(
            "原生提交后等待 P50" if mode == "native" else "相对 A 的等待 P50",
            ms(extra, 0.5),
            "仅含两路汇合时间，未含主模型评审",
        )
    )
    labels = {"a": "A 独胜", "b": "B 独胜", "tie": "平局", "combined": "综合", "reject": "均拒绝"}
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
        tokens = [token(w) for w in ws if token(w) != "—"]
        cost = [w["estimated_usd"] for w in ws if "estimated_usd" in w]
        arms.append(
            [
                arm.upper() + " · " + title,
                len(ws) - len(ok),
                ms(ok, 0.5),
                ms(ok, 0.95),
                f"{sum(tokens):,}  ({len(tokens)}/{len(ws)})" if tokens else "未提供",
                f"{sum(cost):.6f}  ({len(cost)}/{len(ws)})" if cost else "未提供",
                applied[arm],
            ]
        )
    arm_table = table(
        ["执行端", "不可用", "P50", "P95", "已知 Token（覆盖）", "估算 USD（覆盖）", "文件匹配"],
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
        breakdown.append(
            [kind, base, model, len(group), both, ctr["a"], ctr["b"], used["b"], pct(used["b"], j)]
        )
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
    <p>缺少输入一致性证据、收到额外要求或单边失败的配对仍保留实际采纳记录。平局可指定实际采用的一份。综合方案不给任一方单独记采纳。</p></section>
    <section><h3>按任务与候选策略拆分</h3>{detail}
    <p>其中 {sum(r.get("file_count", 1) > 1 for r in rows)} 对涉及多个文件。整组只计一次，全部文件匹配且至少一个文件有改动才记采纳。</p></section>"""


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


def generate(store, days=30):
    if days < 1:
        raise ValueError("days must be positive.")
    rows, nudges = store.metrics()
    now = time.time()
    cutoff = now - days * 86400
    rows = [r for r in rows if r["ts"] >= cutoff]
    nudges = [x for x in nudges if x[0] >= cutoff]
    eligible = [x for x in nudges if x[1] == "eligible"]
    linked = sum(x[2] for x in eligible)
    mark = "<mark>本地模拟数据 · 仅验证流程</mark>" if any(r["fixture"] for r in rows) else ""
    note = (
        f"提示触发记录 {len(nudges)} 条　·　规则判为适合委派 {len(eligible)} 条　·　"
        f"已关联配对 {linked} 条（{pct(linked, len(eligible))}）"
        if nudges
        else "本次没有提示钩子记录，无法推算适合委派的任务总数。"
    )
    content = "".join(
        section([r for r in rows if r["mode"] == mode], mode)
        for mode in sorted({r["mode"] for r in rows})
    )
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
    ]
    lines = []
    for r in rows:
        a, b = r.get("a", {}), r.get("b", {})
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
    <p>独胜率仅统计有共享输入摘要、两端有效且主模型确认要求完整的评审。原生子代理还需声明仅使用共享要求。旧记录和无法确认的记录不计入胜率。声明无法证明客户端没有注入额外上下文。实际采纳率以所有已决策任务为分母，仅在编辑后的文件与选中版本完全匹配时计入，统一 CRLF 和 LF。回读只证明当时的文件内容，无法证明长期保留或用户满意度。</p>
    <p>原生模式下 A 从启动配对计到提交，包含客户端往返。B 从请求发送计到响应解析。两端执行环境不同。API 对照模式下两端共用请求逻辑。耗时分位数仅统计可用结果。评审耗时从首次取回候选到作出选择。</p>
    <p>原生子智能体的完整 Token 账单在 MCP 中不可见。未知用量与费用保留为空，无法由此推算节省金额。评审数据可能受主模型偏好和任务分布影响。提示关联率依赖机会 ID 回传。</p></details></section>
    <footer>本地生成 · 不含代码、原始任务或密钥<span>ShadowGauge 0.3</span></footer></main></html>"""
    target = store.folder / "report.html"
    target.write_text(page, encoding="utf-8")
    return target
