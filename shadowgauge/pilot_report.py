"""Write an offline Chinese pilot report (HTML and JSON) from redacted session rows."""

import html
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path

ARMS = ("native", "hybrid", "observe")
CSS = (
    "body{font:14px/1.5 system-ui,sans-serif;margin:0 auto;max-width:1200px;padding:16px;color:#222}"
    "h1{font-size:22px}h2{font-size:17px;margin-top:28px}.wrap{overflow-x:auto}"
    "table{border-collapse:collapse;width:100%;font-size:13px}th,td{border-bottom:1px solid #ddd;"
    "padding:4px 6px;text-align:left;vertical-align:top}th{background:#f3f5f8}"
    ".note{background:#fff8e1;border-left:4px solid #f0b400;padding:8px 12px}"
    "@media(max-width:600px){body{padding:8px}td,th{padding:3px}}"
)
CAVEATS = (
    "样本为本地日志的隐私摘要，只有同期 compare 分组可作随机对照。质量证据或样本不足时请继续观察。",
    "缺少消息记录的会话计为“轨迹缺失”，其指标不完整。",
    "耗时中位数仅统计已完成会话，读取令牌中位数仅统计令牌数完整的会话。",
    "质量来自可选的外部反馈，缺失时计为未知，不等同于失败。",
    "API 用量按实际返回值汇总，主模型单列。检查记录仅代表识别到的测试或静态检查命令退出码，回读匹配也不能证明业务验收通过。",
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


def _calls(row):
    calls = row.get("calls")
    return [c for c in calls if isinstance(c, dict)] if isinstance(calls, list) else []


def _arm(row):
    arm = row.get("arm")
    return arm if arm in ARMS else "unassigned"


def _aggregate(rows):
    calls = [c for r in rows for c in _calls(r)]
    checks = Counter(c for r in rows for c in (r.get("checks") or []) if c in ("pass", "fail"))
    quality = Counter(
        r.get("quality") if r.get("quality") in ("pass", "fail") else "unknown" for r in rows
    )
    usage = [r.get("copilot_usage") or {} for r in rows]
    api_in = [_num(c.get("input")) for c in calls]
    api_out = [_num(c.get("output")) for c in calls]
    done = [r for r in rows if r.get("complete") is True]
    return {
        "sessions": len(rows),
        "independent": dict(Counter(r.get("independent", "unknown") for r in rows)),
        "generated": dict(Counter(r.get("generated", "unknown") for r in rows)),
        "candidate_failures": sum(
            c.get("status") not in ("advice", "proposed", "started") for c in calls
        ),
        "models": dict(Counter(str(c.get("model") or "unknown") for c in calls)),
        "main_models": dict(Counter(str(r.get("model") or "unknown") for r in rows)),
        "trace_missing": sum(1 for r in rows if not _num(r.get("messages"))),
        "completed": len(done),
        "packets": sum(1 for r in rows if r.get("packet") is True),
        "p50_wall_s": _p50(r.get("wall_s") for r in done),
        "p50_read_tokens": _p50(r.get("read_tokens") for r in rows),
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
            str(row.get("policy") or "-"),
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
    ("会话", "sessions"),
    ("轨迹缺失", "trace_missing"),
    ("完成", "completed"),
    ("收到提示", "packets"),
    ("候选失败", "candidate_failures"),
    ("独立验收", "independent"),
    ("生成测试", "generated"),
    ("完成耗时P50秒", "p50_wall_s"),
    ("读取令牌P50", "p50_read_tokens"),
    ("提问", "questions"),
    ("检查通过", "checks_pass"),
    ("检查失败", "checks_fail"),
    ("质量通过", "quality_pass"),
    ("质量失败", "quality_fail"),
    ("质量未知", "quality_unknown"),
    ("自动回读匹配", "matched_disk"),
    ("主动核对匹配", "verified_patches"),
    ("API输入", "api_input"),
    ("API输出", "api_output"),
    ("API覆盖", "api_coverage"),
    ("主模型输入P50", "p50_copilot_input"),
    ("主模型输出P50", "p50_copilot_output"),
    ("主模型覆盖", "copilot_coverage"),
    ("钩子P50毫秒", "p50_hook_ms"),
    ("补丁数", "candidates"),
    ("读取覆盖", "read_coverage"),
    ("错误", "errors"),
    ("中断", "interruptions"),
    ("状态", "status"),
    ("调用", "calls"),
    ("候选模型", "models"),
    ("主模型", "main_models"),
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
    keys = [("模式", "mode"), ("策略", "policy"), ("分组", "arm")] + (
        [("类别", "category")] if with_category else []
    )
    cols = keys + list(COLS)
    return _table([c[0] for c in cols], [[a.get(c[1]) for c in cols] for a in aggs])


def _recent(rows, limit=30):
    ordered = sorted(rows, key=lambda r: _num(r.get("started")) or 0, reverse=True)[:limit]
    heads = (
        "会话",
        "模式",
        "策略",
        "分组",
        "类别",
        "状态",
        "完成",
        "耗时秒",
        "质量",
        "调用数",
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
                "是" if r.get("complete") is True else "否",
                r.get("wall_s"),
                r.get("quality") or "unknown",
                len(_calls(r)),
            ]
            for r in ordered
        ],
    )


def make_report(rows, folder):
    rows = [r for r in (rows or []) if isinstance(r, dict)]
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    by_arm, by_cat = _group(rows, False), _group(rows, True)
    data = {
        "rows": rows,
        "aggregates": {
            "by_arm": by_arm,
            "by_category": by_cat,
            "total": _aggregate(rows),
        },
    }
    (out / "pilot.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    notes = "".join(f"<li>{_e(c)}</li>" for c in CAVEATS)
    totals = data["aggregates"]["total"]
    stats = _table(
        [
            "会话",
            "完成",
            "未关联宿主日志",
            "收到提示",
            "候选失败",
            "产出补丁",
            "自动回读匹配",
            "独立验收",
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
        "<!doctype html><html lang=zh-CN><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>ShadowGauge 试点报告</title><style>{CSS}</style></head><body>"
        f"<h1>ShadowGauge 试点报告</h1><p>共 {len(rows)} 个会话，含失败与轨迹缺失的会话。</p>"
        f"{stats}"
        f"<div class=note><strong>证据说明</strong><ul>{notes}</ul></div>"
        f"<h2>按模式、策略与分组</h2>{_agg_table(by_arm, False)}"
        f"<h2>按类别细分</h2>{_agg_table(by_cat, True)}"
        f"<h2>近期会话</h2>{_recent(rows)}</body></html>"
    )
    path = out / "pilot.html"
    path.write_text(page, encoding="utf-8")
    return path
