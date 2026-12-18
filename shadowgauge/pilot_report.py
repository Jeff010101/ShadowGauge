"""Write an offline Chinese pilot report (HTML and JSON) from redacted session rows."""

import html
import json
import re
import statistics
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

from .offload import calls_of as _calls
from .offload import offload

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
    "文件读取、历史查询和终端工具分别统计。结果令牌反映工具返回量，不计入 API 或主模型用量。记录不完整时该项留空。",
    "主会话的消息、轮次和用时排除嵌入式子代理。工具用量包含子代理。当前与关联工作树分别统计可定位的成功写操作，不含终端命令。",
    "原生子代理的用量和耗时来自完成事件。总令牌可能包含缓存或重复上下文，不能当作新增计费量，不与主模型相加。",
    "提交起算包含首条消息入账前的钩子开销，仅统计可匹配的提交事件。常规完成耗时与首轮等待从用户消息事件起算。不同计时有重叠，请勿相加。",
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


def _arm(row):
    arm = row.get("arm")
    return arm if arm in ARMS else "unassigned"


GROUPS = {
    "rate_limit": "限流",
    "upstream": "上游 5xx",
    "http": "其他 HTTP",
    "transport": "连接或超时",
    "response": "输出或校验",
    "local": "本地限制或文件变化",
    "unknown": "待确认",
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
            for key in ("ms", "started"):
                n = _num(call.get(key))
                if n is not None and n >= 0:
                    item[key] = n
            events.append(item)
    return events


def _incident_table(events):
    if not events:
        return "<p>台账中没有失败或待确认的调用。</p>"
    recent = sorted(events, key=lambda e: e.get("started", 0), reverse=True)[:30]
    return _table(
        ("本机时间", "会话", "任务", "观察类别", "状态", "耗时毫秒", "请求模型", "返回模型"),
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
    ("提交至完成P50秒", "p50_submit_to_done_s"),
    ("提交至首轮P50毫秒", "p50_submit_to_first_turn_ms"),
    ("完成耗时P50秒", "p50_wall_s"),
    ("已完成会话 nanoAIU P50", "p50_copilot_nano_aiu"),
    ("nanoAIU 样本", "copilot_nano_aiu_samples"),
    ("读取令牌P50", "p50_read_tokens"),
    ("历史查询次数P50", "p50_history_queries"),
    ("历史结果令牌P50", "p50_history_tokens"),
    ("终端调用次数P50", "p50_shell_calls"),
    ("终端结果令牌P50", "p50_shell_tokens"),
    ("原生子代理启动", "subagents"),
    ("子代理完成", "subagent_completions"),
    ("子代理失败", "subagent_failures"),
    ("子代理轮次", "subagent_turns"),
    ("子代理令牌P50", "p50_subagent_tokens"),
    ("子代理耗时P50毫秒", "p50_subagent_ms"),
    ("已完成子代理令牌覆盖", "subagent_token_coverage"),
    ("当前工作树写入", "workspace_writes"),
    ("关联工作树写入", "linked_worktree_writes"),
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
    ("首轮等待P50毫秒", "p50_first_turn_wait_ms"),
    ("Pilot内部P50毫秒", "p50_hook_ms"),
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
        return "<p>尚无 Hybrid 会话。</p>"
    return _table(
        (
            "模式",
            "策略",
            "Hybrid 会话",
            "请求",
            "单元回执",
            "收到至少一份的会话",
            "多单元会话",
            "后续委派会话",
            "整份补丁回读匹配",
            "新增行重合",
        ),
        body,
    )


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
                "后台处理中"
                if r.get("state") == "background"
                else "是"
                if r.get("complete") is True
                else "否",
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
        "incidents": incidents(rows),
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
        f"<h2>Hybrid 工作卸载</h2>{_offload_table(by_arm)}"
        "<p>回执来自宿主钩子。多单元要求同一会话至少两份回执，后续委派要求首轮之后收到结果。"
        "新增行重合只比较可观测编辑与先前候选在同文件的去重行，忽略首尾空白及不足 8 字符的行。"
        "重合和回读匹配不能证明采纳、任务正确或节省费用。无可测样本时显示横线。</p>"
        "<h2>异常与待确认调用</h2>"
        "<p>最近 30 条。started 可能仍在执行。超时、输出校验或本地限制均不能单独证明服务故障。</p>"
        f"{_incident_table(data['incidents'])}"
        f"<h2>按模式、策略与分组</h2>{_agg_table(by_arm, False)}"
        f"<h2>按类别细分</h2>{_agg_table(by_cat, True)}"
        f"<h2>近期会话</h2>{_recent(rows)}</body></html>"
    )
    path = out / "pilot.html"
    path.write_text(page, encoding="utf-8")
    return path
