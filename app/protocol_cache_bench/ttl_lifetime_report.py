"""Presentation-only TTL reports; original verdicts and evidence remain intact."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import html
import json
import math
from pathlib import Path
import re
import shutil
from urllib.parse import quote

if __package__:
    from . import pcc
else:
    import pcc


STATUS_CN = {"PASS": "通过", "FAIL": "未通过", "ERROR": "执行错误",
             "INCONCLUSIVE": "无法判断", "INTERRUPTED": "已中断", "RUNNING": "未完成"}
PROTO_CN = {"chat": "OpenAI Chat", "messages": "Anthropic Messages"}
KIND_CN = {"beyond_5m": "超过 5 分钟仍存活", "before_expiry": "到期前存活",
           "after_expiry": "闲置后过期", "renewal": "命中后续期",
           "retention_probe": "隐式缓存留存梯度实测"}
REASONS = {
    "cache_survived": "缓存仍命中，且没有重新写入",
    "expired_and_rewritten": "原缓存已不命中，并按所选 TTL 重新写入",
    "cache_expired_early_or_partial_hit": "命中量不足或出现重新写入，未达到存活要求",
    "not_expired_or_not_rewritten_at_checkpoint": "该观测时点仍有命中，或未完成足量重新写入",
    "implicit_cache_baseline_hit": "隐式缓存短时基线回读命中，建立留存观测基线",
    "implicit_cache_baseline_miss": "隐式缓存短时基线回读未达命中率要求",
    "implicit_cache_survived": "该观测时点隐式缓存仍保持命中（存活）",
    "implicit_cache_expired_observed": "该观测时点隐式缓存已衰减或过期（实测记录）",
    "implicit_cache_expired_before_floor": "隐式缓存在最低要求留存时长之前即失效",
    "clock_changed_or_host_suspended": "时钟变化或电脑休眠，无法可靠判断空闲时长",
    "missed_observation_window": "观测响应超出计划时间窗口，无法据此判断该时点的缓存状态",
    "missed_pre_expiry_window": "观测跨过到期边界，无法判断到期前是否存活",
    "not_beyond_5m": "尚未越过 5 分钟，无法排除 1h 被按 5m 执行",
    "renewal_not_beyond_original_ttl": "尚未超过原始有效期，无法确认续期",
    "not_past_expiry": "尚未越过有效期，无法确认过期",
    "unusable_response_evidence": "响应证据不完整，无法作时效判断",
    "cold_write_unusable": "冷写响应不可用于建立缓存基线",
    "cold_prefix_contaminated": "首次请求已有缓存命中，样本不是干净的独立前缀",
    "cold_write_missing": "首次请求未观察到缓存写入",
    "baseline_read_unusable": "基线回读响应不可用",
    "baseline_hit_failed": "短时基线回读未达到命中要求，后续时效未测完",
    "user_interrupted": "测试被中断，未完成部分不能判为通过",
    "cohort_runtime_error": "本组执行发生错误",
    "protocol_structure_invalid": "JSON / SSE 响应结构不完整或不符合协议",
    "invalid_cache_evidence": "缓存计量证据格式不正确",
    "interrupted_request_may_have_reached_server": "请求被中断，可能已触碰服务端缓存",
    "ttl_header_missing": "缺少要求返回的缓存创建响应头",
    "ttl_header_invalid": "缓存创建响应头不是有效的非负整数",
    "ttl_header_body_mismatch": "缓存创建响应头与响应体计量不一致",
    "ttl_header_sum_mismatch": "两个缓存创建头合计与总写入量不一致",
    "ttl_usage_field_missing": "缺少缓存计量字段",
    "ttl_usage_invalid": "缓存计量值无效",
    "ttl_write_sum_mismatch": "5m / 1h 写入分项与总量不一致",
    "ttl_wrong_write_bucket": "缓存写入了非请求的 TTL 档位",
    "ttl_token_sum_invalid": "缓存读写合计超过总输入量",
    "timeout": "请求超时，不能把超时当作缓存失效",
}
STATUS_ORDER = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2, "ERROR": 3,
                "INTERRUPTED": 4, "RUNNING": 4}

EXTRA_CSS = """
html{scroll-behavior:smooth}header .lead{font-size:15px;line-height:1.8;margin:14px 0 4px}
.ttl-nav{display:flex;gap:9px;flex-wrap:wrap;margin:15px 0}.ttl-nav a{padding:5px 11px;background:#0e1626;border:1px solid #1f2a44;border-radius:8px;text-decoration:none;font-size:12px}
.stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:16px 0}.stat{background:var(--card);border:1px solid #1f2a44;border-radius:12px;padding:14px 18px}.stat strong{display:block;font-size:25px}.stat span{font-size:12px;color:var(--muted)}
.flow.ttl-flow{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}.ttl-flow .nodecard{width:auto;min-width:0}.nodecard .name{font-size:15px}.nodecard .sub{line-height:1.7;font-size:12px}
.scroll-table{overflow-x:auto}table.matrix{min-width:980px}table.matrix th{white-space:nowrap}.matrix td{min-width:92px;line-height:1.6;padding:10px 8px}.matrix td.metric{min-width:150px}.matrix small{display:block;color:var(--muted);margin-top:4px;font-size:11px}.badge-inline{display:inline-block;border-radius:6px;padding:1px 7px;font-weight:700;font-size:11px;white-space:nowrap}.badge-inline.ok{background:rgba(22,163,74,.18);color:#86efac}.badge-inline.fail{background:rgba(220,38,38,.18);color:#fca5a5}.badge-inline.info{background:rgba(251,191,36,.12);color:#fcd34d}
.banner.info{background:rgba(251,191,36,.12);color:#fcd34d;border:1px solid #854d0e}.muted{color:var(--muted)}.note{font-size:12px;color:#cbd5e1;line-height:1.8}.warning{border-left:3px solid #f59e0b;padding:8px 12px;background:rgba(245,158,11,.07)}.issues li{margin:9px 0;line-height:1.7}.evidence-case{border:1px solid #26334e;border-radius:10px;padding:12px 15px;margin:10px 0}.evidence-case>summary{font-size:14px;color:var(--fg);font-weight:600}.evidence-case>summary .badge-inline{margin-left:8px}.evidence-case .body{padding-top:12px}.raw-box>summary{font-size:12px}.req-list{margin:12px 0}.req-list>summary{font-size:13px}.request-detail{padding:10px 0;border-top:1px solid #1f2a44}.request-detail>summary{font-size:12px}.request-detail pre{max-height:340px}.fact-list{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:5px 20px;font-size:12px;line-height:1.8}.fact-list code{color:#cbd5e1}.hash{font-size:11px;overflow-wrap:anywhere}.section-intro{line-height:1.8;font-size:13px;color:#cbd5e1}.node h2{margin-bottom:12px}.node h3{font-size:14px}footer{color:#64748b;font-size:12px;margin-top:24px;line-height:1.8}
@media(max-width:900px){.stats,.flow.ttl-flow{grid-template-columns:repeat(2,minmax(0,1fr))}.fact-list{grid-template-columns:1fr}.wrap{padding:18px 12px 35px}header{padding:18px}.node{padding:15px}}
@media print{body{background:white;color:#111}.wrap{max-width:none;padding:0}header,.node,.stat,.nodecard{background:white!important;border-color:#bbb!important;color:#111!important}pre{background:#f5f5f5;color:#111;max-height:none}.muted,.meta,.note,.section-intro,.summary{color:#444!important}a,summary{color:#174a7c!important}.ttl-nav{display:none}.scroll-table{overflow:visible}table{font-size:9px}details{break-inside:avoid}}
"""


def esc(value):
    return html.escape("—" if value is None else str(value), quote=True)


def md(value):
    return html.escape("—" if value is None else str(value)).replace("|", "\\|").replace("\n", "<br>")


def number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        return None
    return value


def count(value):
    return f"{value:,}" if type(value) is int else "—"


def elapsed(seconds, *, decimal=False):
    seconds = number(seconds)
    if seconds is None:
        return "未记录"
    if decimal:
        return f"{seconds / 60:.2f} 分钟"
    seconds = int(round(max(0, seconds)))
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes} 分 {seconds:02d} 秒" if minutes else f"{seconds} 秒"


def date_text(value):
    if not value:
        return "未记录"
    try:
        moment = datetime.fromisoformat(value)
        zone = timezone(timedelta(hours=8))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=zone)
        return moment.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return str(value)


def run_duration(summary):
    try:
        return (datetime.fromisoformat(summary["finished_at"]) - datetime.fromisoformat(summary["started_at"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return None


def state(value):
    return value if value in STATUS_CN else "INCONCLUSIVE"


def status_text(value):
    value = state(value)
    return f"{STATUS_CN[value]}（{value}）"


def css_status(value):
    return "ok" if value == "PASS" else "fail" if value == "FAIL" else "info"


def badge(value):
    return f'<span class="badge-inline {css_status(value)}">{esc(status_text(value))}</span>'


def aggregate(cases, field="status"):
    if not cases:
        return "INCONCLUSIVE"
    return max((state(c.get(field)) for c in cases), key=lambda x: STATUS_ORDER[x])


def reason_text(value):
    if not value:
        return "未记录具体原因"
    return REASONS.get(value, f"已记录原因：{value}")


def case_title(case):
    return " · ".join([PROTO_CN.get(case.get("protocol"), str(case.get("protocol") or "未记录协议")),
                       str(case.get("ttl") or "未记录 TTL"), "流式" if case.get("stream") else "非流式",
                       KIND_CN.get(case.get("kind"), str(case.get("kind") or "未记录观测类型"))])


def case_rule(case):
    kind, ttl = case.get("kind"), case.get("ttl")
    obs = case.get("observations") or []
    offsets = [number(o.get("offset_s")) for o in obs if number(o.get("offset_s")) is not None]
    if kind == "beyond_5m":
        wait = elapsed(offsets[0]) if offsets else "7 分钟"
        return f"基线回读后静置 {wait} 仍命中，用于排除 1h 被按 5m 执行。"
    if kind == "before_expiry":
        wait = elapsed(offsets[0]) if offsets else f"{'4' if ttl == '5m' else '55'} 分钟"
        return f"基线回读后静置 {wait} 仍命中。"
    if kind == "after_expiry":
        wait = elapsed(offsets[0]) if offsets else f"{'7' if ttl == '5m' else '65'} 分钟"
        return f"基线回读后静置 {wait}，原缓存不再命中，并重新写入。"
    if kind == "renewal":
        if len(offsets) >= 2:
            gap = elapsed(max(0.0, offsets[1] - offsets[0]))
            return f"在基线后 {elapsed(offsets[0])}、{elapsed(offsets[1])} 访问，两次都应命中；第二次距上次命中约 {gap}。"
        return ("在基线后第 4、8 分钟访问，两次都应命中；第二次距上次命中约 4 分钟。" if ttl == "5m" else
                "在基线后第 55、65 分钟访问，两次都应命中；第二次距上次命中约 10 分钟。")
    if kind == "retention_probe":
        wait = elapsed(offsets[0]) if offsets else "配置时长"
        return f"隐式自动缓存留存实测：基线回读后静置 {wait} 观测缓存读命中率（判断是否存活或已衰减）。"
    return "以本组记录的计划和实际证据为准。"


def _phase(phase):
    if phase == "write":
        return "冷写"
    if phase == "baseline":
        return "基线回读"
    return "定时观测"


def _preview(value, limit=None):
    """Compatibility helper: report evidence is always retained in full."""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)


def _md_code(text, language="text"):
    """Choose a fence longer than any untrusted response content."""
    longest = max((len(m.group(0)) for m in re.finditer(r"`+", text)), default=0)
    fence = "`" * max(4, longest + 1)
    return [fence + language, text, fence]


def load_events(path):
    cohorts, lines = {}, defaultdict(list)
    if path is None or not Path(path).exists():
        return cohorts, lines
    with Path(path).open(encoding="utf-8") as f:
        for line_no, line in enumerate(f, 1):
            if not line.strip():
                continue
            event = json.loads(line)
            if not isinstance(event, dict):
                continue
            case_id = event.get("case_id") or (event.get("request") or {}).get("case_id") or (event.get("case") or {}).get("id")
            if case_id:
                lines[case_id].append(line_no)
            if event.get("type") == "cohort_created" and case_id:
                cohorts[case_id] = dict(event, evidence_line=line_no)
    return cohorts, lines


def _grouped(cases):
    groups = defaultdict(list)
    for case in cases:
        groups[(case.get("protocol"), case.get("ttl"), bool(case.get("stream")))].append(case)
    return sorted(groups.items(), key=lambda row: ({"chat": 0, "messages": 1}.get(row[0][0], 2),
                                                   {"5m": 0, "1h": 1}.get(row[0][1], 2), row[0][2]))


def observation_summary(case, obs):
    metrics = obs.get("metrics") or {}
    timing = f"基线后 {elapsed(obs.get('offset_s'))}"
    ratio = "未记录"
    reference = number(case.get("baseline_write_tokens"))
    read = number(metrics.get("read"))
    if reference and read is not None:
        ratio = f"{read / reference:.1%}"
    if obs.get("expect") == "expired":
        actual = f"读 {count(metrics.get('read'))} / 重写 {count(metrics.get('write'))} token"
    else:
        actual = f"读 {count(metrics.get('read'))} / 新写 {count(metrics.get('write'))} token；命中 {ratio}"
    return timing, actual


def _cell(cases, kinds, html_mode=False):
    relevant = [c for c in cases if c.get("kind") in kinds]
    if not relevant:
        return "未选择此项"
    pieces = []
    for c in relevant:
        observations = c.get("observations") or []
        status = state(c.get("lifetime_status"))
        text = "；".join(f"{elapsed(o.get('offset_s'))} {STATUS_CN[state(o.get('status'))]}，读 {count((o.get('metrics') or {}).get('read'))} / 写 {count((o.get('metrics') or {}).get('write'))}" for o in observations)
        if not observations:
            text = "未记录定时观测"
        if html_mode:
            pieces.append(f'<div>{badge(status)}<small>{esc(text)}</small></div>')
        else:
            pieces.append(f"{status_text(status)}；{text}")
    return "<br>".join(pieces) if html_mode else " / ".join(pieces)


def build_view(summary, cohort_events):
    cases = list(summary.get("cases") or [])
    requests = list(summary.get("requests") or [])
    observations = [(c, o) for c in cases for o in c.get("observations") or []]
    count_status = Counter(state(c.get("status")) for c in cases)
    execution = summary.get("execution_mode")
    mode = "真实通道测试" if execution == "live" else "离线模拟（不代表真实通道通过）" if execution == "simulation" else "执行方式未记录"
    contract_failed = [c for c in cases if c.get("contract_status") == "FAIL"]
    lifetime_failed = [c for c in cases if c.get("lifetime_status") == "FAIL"]
    incomplete = [c for c in cases if state(c.get("status")) in ("ERROR", "INCONCLUSIVE", "INTERRUPTED", "RUNNING")]
    if cases and summary.get("status") == "PASS" and count_status["PASS"] == len(cases):
        conclusion = "本次已执行的缓存响应契约、存活、过期和续期观测均通过。"
        if execution != "live":
            conclusion = "本次模拟检查通过；此报告不能证明真实通道的缓存时效。"
    else:
        conclusion = f"本次 {count_status['PASS']} / {len(cases)} 组通过。"
        if contract_failed:
            conclusion += f" {len(contract_failed)} 组响应头或计量检查未通过。"
        if lifetime_failed:
            conclusion += f" {len(lifetime_failed)} 组时效观测未达到要求。"
        if incomplete:
            conclusion += f" {len(incomplete)} 组因执行问题或证据不足，无法完整判断。"
    issues = []
    for c in cases:
        if state(c.get("status")) == "PASS":
            continue
        fragments = []
        if c.get("reason"):
            fragments.append(reason_text(c["reason"]))
        fragments += [reason_text(o.get("reason")) for o in c.get("observations") or [] if state(o.get("status")) != "PASS"]
        for req in requests:
            if req.get("case_id") != c.get("id"):
                continue
            ev = req.get("evidence") or {}
            fragments += [reason_text(ck.get("reason")) for ck in ev.get("checks") or [] if ck.get("ok") is False]
            if ev.get("reason"):
                fragments.append(reason_text(ev["reason"]))
        issues.append((c, list(dict.fromkeys(fragments)) or ["详见本组逐请求检查和原始证据"]))
    warnings = []
    if summary.get("headers_required") is False:
        warnings.append("本次允许响应头缺失：通过结果不代表缓存创建头已完整透传；已返回的头仍按一致性检查。")
    if not cohort_events:
        warnings.append("未找到组创建事件，无法在本页还原请求体；请求侧证据需要另行核对。")
    if number(summary.get("cohorts")) != len(cases):
        warnings.append("计划组数与已记录组数不一致，未记录组不能算作通过。")
    if number(summary.get("actual_requests")) != len(requests):
        warnings.append("请求计数与逐请求记录条数不一致，完整性需要核对。")
    if not cases:
        warnings.append("没有已记录用例，不能据此确认缓存正常。")
    return {"cases": cases, "requests": requests, "observations": observations,
            "counts": count_status, "mode": mode, "conclusion": conclusion,
            "issues": issues, "warnings": warnings, "groups": _grouped(cases)}


def _observation_rows(case, html_mode=False):
    rows = []
    for obs in case.get("observations") or []:
        metrics = obs.get("metrics") or {}
        lower, upper = number(obs.get("idle_age_min_s")), number(obs.get("idle_age_max_s"))
        interval = "未记录" if lower is None or upper is None else f"{lower:.3f}–{upper:.3f} 秒"
        anchor = "距上次命中" if obs.get("anchor") == "previous" else "距基线回读"
        lag = number(obs.get("completion_lag_s"))
        rows.append([f"基线后 {elapsed(obs.get('offset_s'))}",
                     "应过期并重写" if obs.get("expect") == "expired" else ("隐式留存观测" if obs.get("expect") == "observe_retention" else "应继续命中"),
                     status_text(obs.get("status")), f"{anchor}：{interval}",
                     count(metrics.get("read")), count(metrics.get("write")),
                     "未记录" if lag is None else f"{lag:.3f} 秒", reason_text(obs.get("reason"))])
    return rows


def _table(headers, rows, *, cls=""):
    return (f'<div class="scroll-table"><table class="{cls}"><thead><tr>' +
            "".join(f"<th>{esc(x)}</th>" for x in headers) + "</tr></thead><tbody>" +
            "".join("<tr>" + "".join(f"<td>{esc(x)}</td>" for x in row) + "</tr>" for row in rows) +
            "</tbody></table></div>")


def _md_table(headers, rows):
    return ["| " + " | ".join(md(x) for x in headers) + " |", "|" + "---|" * len(headers)] + [
        "| " + " | ".join(md(x) for x in row) + " |" for row in rows]


def _controls(event):
    body = event.get("request_body") or {}
    return {k: body[k] for k in ("model", "stream", "max_tokens", "max_completion_tokens",
                                 "max_output_tokens", "cache_control", "prompt_cache_options", "stream_options") if k in body}


def _request_rows(requests):
    rows = []
    for req in requests:
        response, evidence = req.get("response") or {}, req.get("evidence") or {}
        metrics = evidence.get("metrics") or {}
        headers = metrics.get("headers") or {}
        rows.append([_phase(req.get("phase")), status_text(req.get("status")), response.get("http_status"),
                     date_text(req.get("started_at")), date_text(req.get("finished_at")),
                     count(metrics.get("read")), count(metrics.get("write")),
                     headers.get("5m"), headers.get("1h"), response.get("request_id")])
    return rows


OBS_HEADERS = ["计划时点", "预期", "结果", "实际空闲时长区间", "缓存读 token", "缓存写 token", "完成迟延", "说明"]
REQ_HEADERS = ["阶段", "响应契约", "HTTP", "请求开始", "响应完成", "缓存读", "缓存写", "创建头 5m", "创建头 1h", "服务端 request_id"]


def _request_html(req):
    response, ev = req.get("response") or {}, req.get("evidence") or {}
    checks = ev.get("checks") or []
    ckrows = [[ck.get("name"), "通过" if ck.get("ok") is True else "未通过" if ck.get("ok") is False else "未要求 / 证据不足",
               ck.get("detail"), f"{reason_text(ck.get('reason'))}（{ck.get('reason') or '未记录原因码'}）" if ck.get("ok") is False else "—"] for ck in checks]
    blocks = [f'<details class="request-detail"><summary>{esc(_phase(req.get("phase")))} · {esc(req.get("id"))} {badge(req.get("status"))}</summary>',
              f'<p class="hash">请求体 SHA-256：<code>{esc(req.get("request_body_sha256"))}</code></p>',
              _table(["检查项 / 预期", "结果", "实际证据", "未通过原因"], ckrows) if ckrows else '<p class="muted">未记录字段检查结果。</p>']
    if ev.get("reason"):
        blocks.append(f'<p class="warning">{esc(reason_text(ev["reason"]))} <code>{esc(ev["reason"])}</code></p>')
    for title, raw in [("缓存计量与分档", ev.get("metrics")), ("HTTP 响应头", response.get("response_headers")),
                       ("原始响应正文（JSON / SSE）", response.get("response_body")),
                       ("请求时间与元数据（完整响应见上方）", {k: v for k, v in req.items() if k not in ("response", "evidence")})]:
        rendered = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, indent=2)
        blocks.append(f'<details class="raw-box"><summary>{esc(title)}</summary><pre>{esc(rendered)}</pre></details>')
    return "".join(blocks) + "</details>"


def _method_html(summary):
    rules = summary.get("effective_rules") or {}
    hit_pct = f"{float(rules.get('min_hit_ratio', 0.9)) * 100:g}%"
    rew_pct = f"{float(rules.get('min_rewrite_ratio', 0.9)) * 100:g}%"
    zero_write = "，新写入量为 0" if rules.get("require_zero_write_on_hit", True) else ""
    zero_read = "缓存读为 0，" if rules.get("require_zero_read_on_expiry", True) else ""
    rows = [["冷写与基线", "首次缓存读为 0（按配置检查），写入量大于 0；随后相同请求回读，建立本组基线。"],
            ["存活 / 续期", f"读命中量至少为本组初始写入量的 {hit_pct}{zero_write}。"],
            ["闲置过期", f"{zero_read}重新写入至少为初始写入量的 {rew_pct}，并匹配请求 TTL 档位。"],
            ["响应头与 usage", "核对 Msh 两个写入头、响应体缓存计量及 Messages 的 5m / 1h 分项；原始检查结果逐请求保留。"],
            ["计时", f"实际空闲时长给出上下界；观测完成迟于计划 {summary.get('max_observation_completion_lag_s', '未记录')} 秒以上或计时异常时，不能作通过结论。"],
            ["结论边界", "定时观测窗口由配置决定；本测试不声称在精确到期秒删除。续期组与过期组使用独立前缀。"]]
    return _table(["检查范围", "判定方法"], rows)


def render_html(summary, view, cohort_events, evidence_lines, files):
    cases, requests = view["cases"], view["requests"]
    total_obs = len(view["observations"])
    passed_obs = sum(o.get("status") == "PASS" for _, o in view["observations"])
    nav = [("overview", "结论总览"), ("matrix", "协议矩阵"), ("issues", "异常与边界"), ("evidence", "用例与证据"), ("method", "判定口径")]
    parts = ['<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">',
             f'<title>TTL 缓存真实时效验证 — {esc(status_text(summary.get("status")))}</title>',
             f'<style>{pcc.CSS}{EXTRA_CSS}</style></head><body><div class="wrap">',
             '<header id="overview"><h1>TTL 缓存真实时效验证</h1>',
             f'<div class="meta">通道：{esc(summary.get("channel_name"))} &nbsp;|&nbsp; 模型：{esc(summary.get("model_id"))}<br>',
             f'时间：{esc(date_text(summary.get("started_at")))} — {esc(date_text(summary.get("finished_at")))}（UTC+8） &nbsp;|&nbsp; 并发上限：{esc(summary.get("concurrency"))}<br>',
             f'Run：{esc(summary.get("run_id"))} &nbsp;|&nbsp; 测试版本：{esc(summary.get("version"))}</div>',
             f'<div class="banner {css_status(summary.get("status"))}">{esc(status_text(summary.get("status")))}</div>',
             f'<span class="profile {"strict" if summary.get("headers_required") else "default"}">{esc(view["mode"])} · {"严格响应头" if summary.get("headers_required") else "响应头要求未开启或未记录"}</span>',
             f'<p class="lead">{esc(view["conclusion"])}</p>',
             '<p class="note">结论只适用于本次通道、模型、所选协议和观测窗口。缓存响应是否符合约定，与缓存实际是否存活，分别展示。</p>',
             '<nav class="ttl-nav">' + "".join(f'<a href="#{key}">{text}</a>' for key, text in nav) + '</nav></header>',
             '<div class="stats">' + "".join(f'<div class="stat"><strong>{esc(a)}</strong><span>{esc(b)}</span></div>' for a, b in [
                 (f"{view['counts']['PASS']} / {len(cases)}", "通过组数 / 已记录组数"),
                 (f"{count(summary.get('actual_requests'))} / {count(summary.get('planned_requests'))}", "实际请求 / 计划请求"),
                 (f"{passed_obs} / {total_obs}", "通过定时观测 / 已记录观测"),
                 (elapsed(run_duration(summary)), "本次总耗时")]) + '</div>', '<div class="flow ttl-flow">']
    by_pair = defaultdict(list)
    for c in cases:
        by_pair[(c.get("protocol"), c.get("ttl"))].append(c)
    for protocol, ttl in sorted(by_pair, key=lambda x: ({"chat": 0, "messages": 1}.get(x[0], 2), {"5m": 0, "1h": 1}.get(x[1], 2))):
        group = by_pair[(protocol, ttl)]
        transport_rows = []
        for stream in (False, True):
            selected = [c for c in group if bool(c.get("stream")) == stream]
            transport_rows.append(f'{"流式" if stream else "非流式"}：{sum(c.get("status") == "PASS" for c in selected)} / {len(selected)} 组通过' if selected else f'{"流式" if stream else "非流式"}：未选择')
        parts.append(f'<a class="nodecard {css_status(aggregate(group))}" href="#matrix"><div class="name">{esc(PROTO_CN.get(protocol, protocol))} · {esc(ttl)}</div><div class="badge">{esc(status_text(aggregate(group)))}</div><div class="sub">{esc(transport_rows[0])}<br>{esc(transport_rows[1])}</div></a>')
    parts += ['</div><section class="node" id="matrix"><h2>协议与 TTL 结果矩阵</h2>',
              '<p class="section-intro">先看每种协议、TTL 和传输的结论。定时观测以各自基线回读完成为起点；续期的第二次观测按上次命中重新计时。</p>',
              '<div class="scroll-table"><table class="matrix"><thead><tr><th>协议</th><th>TTL</th><th>传输</th><th>存活</th><th>过期与重写</th><th>命中续期</th><th>响应契约</th><th>综合</th></tr></thead><tbody>']
    for (protocol, ttl, stream), group in view["groups"]:
        parts.append(f'<tr><td>{esc(PROTO_CN.get(protocol, protocol))}</td><td>{esc(ttl)}</td><td>{"流式" if stream else "非流式"}</td>' +
                     "".join(f'<td class="metric">{_cell(group, kinds, True)}</td>' for kinds in (("beyond_5m", "before_expiry", "retention_probe"), ("after_expiry",), ("renewal",))) +
                     f'<td>{badge(aggregate(group, "contract_status"))}</td><td>{badge(aggregate(group))}</td></tr>')
    parts += ['</tbody></table></div></section><section class="node" id="issues"><h2>异常与结论边界</h2>']
    if view["issues"]:
        parts.append('<ul class="issues">' + "".join(f'<li><a href="#case-{quote(str(c.get("id")), safe="")}">{esc(case_title(c))}</a> {badge(c.get("status"))}<br>{esc("；".join(notes))}<br><span class="muted">响应契约：{esc(status_text(c.get("contract_status")))}；时效：{esc(status_text(c.get("lifetime_status")))}</span></li>' for c, notes in view["issues"]) + '</ul>')
    else:
        parts.append('<p class="concl">本次已记录用例未发现未通过项、执行错误或无法判断项。</p>' if cases else '<p class="warning">没有已记录用例，无法确认通过。</p>')
    parts += [f'<p class="warning">{esc(text)}</p>' for text in view["warnings"]]
    parts.append('<p class="note">“响应契约未通过”可能是缺头或计量问题，并不自动表示缓存失效；“无法判断 / 执行错误 / 已中断”也不等于缓存功能失败。1h 在第 65 分钟的续期组命中，距上次命中约 10 分钟，不是闲置 65 分钟后仍命中。</p></section>')
    parts += ['<section class="node" id="evidence"><h2>用例明细与证据</h2>',
              '<p class="section-intro">每组单独生成前缀。展开可查看计划、实测读写量、时间范围、创建头、逐项检查及原始 JSON / SSE。英文用例 ID 保留用于定位原始记录。</p>']
    for c in cases:
        cid = str(c.get("id", ""))
        event = cohort_events.get(cid, {})
        selected = [r for r in requests if r.get("case_id") == cid]
        line_refs = evidence_lines.get(cid, [])
        line_note = f"原始 JSONL：本组事件位于第 {', '.join(str(n) for n in line_refs)} 行。" if line_refs else "未找到本组原始事件行号。"
        parts += [f'<details class="evidence-case" id="case-{quote(cid, safe="")}"{" open" if state(c.get("status")) != "PASS" else ""}><summary>{esc(case_title(c))} {badge(c.get("status"))}</summary><div class="body">',
                  f'<p class="note">{esc(case_rule(c))}</p><div class="fact-list"><span>响应契约：{badge(c.get("contract_status"))}</span><span>时效：{badge(c.get("lifetime_status"))}</span>',
                  f'<span>初始缓存写入：{count(c.get("baseline_write_tokens"))} token</span><span>基线回读完成：{esc(date_text(c.get("baseline_at")))}</span></div>',
                  f'<p class="hash">用例 ID：<code>{esc(cid)}</code><br>请求体 SHA-256：<code>{esc(c.get("request_body_sha256"))}</code></p>',
                  _table(OBS_HEADERS, _observation_rows(c)) if c.get("observations") else '<p class="warning">未记录定时观测，不能据此确认时效正常。</p>',
                  f'<p class="note">{esc(line_note)}</p>',
                  '<details class="raw-box"><summary>请求参数与完整请求体（组内重复使用）</summary>',
                  f'<p class="note">接口：{esc(event.get("endpoint"))}；创建事件行号：{esc(event.get("evidence_line"))}</p>',
                  f'<h3>关键控制参数</h3><pre>{esc(json.dumps(_controls(event), ensure_ascii=False, indent=2))}</pre>',
                  f'<h3>请求头（脱敏）</h3><pre>{esc(json.dumps(event.get("request_headers"), ensure_ascii=False, indent=2))}</pre>',
                  f'<h3>完整请求体</h3><pre>{esc(json.dumps(event.get("request_body"), ensure_ascii=False, indent=2))}</pre></details>',
                  f'<details class="req-list"><summary>逐请求证据（{len(selected)} 个）</summary>',
                  _table(REQ_HEADERS, _request_rows(selected)), "".join(_request_html(r) for r in selected), '</details></div></details>']
    parts += ['</section><section class="node" id="method"><h2>判定口径与文件说明</h2>', _method_html(summary),
              '<p class="note">PASS 通过；FAIL 已取得证据但未达到要求；ERROR 执行错误；INCONCLUSIVE 证据或时间窗口不足；INTERRUPTED 中断。展示层沿用原始判定，不重新计算或修改测试结果。</p>',
              '<p class="note">文件：' + ' · '.join(f'<a href="{quote(Path(path).name)}">{esc(label)}</a>' for label, path in [("Markdown 报告", files["markdown"]), ("完整原始事件 JSONL", files["jsonl"]), ("结构化结果 summary.json", files["summary"])]) + '</p>',
              '<p class="note">规范依据：<a href="https://platform.kimi.com/docs/guide/context-caching">Kimi 上下文缓存</a> · <a href="https://platform.kimi.com/docs/api/chat">Chat API</a> · <a href="https://platform.kimi.com/docs/api/messages">Messages API</a></p></section>',
              '<footer>protocol_cache_bench · TTL 缓存真实时效验证 · 与协议兼容与缓存套件统一样式<br>缓存响应契约和时效结果分开展示；完整证据见同名 JSONL。报告重新排版不会重发模型请求。</footer></div></body></html>']
    return "".join(parts)


def render_markdown(summary, view, cohort_events, evidence_lines, files):
    cases, requests = view["cases"], view["requests"]
    observations = view["observations"]
    lines = ["# TTL 缓存真实时效验证", "", f"**结果：{status_text(summary.get('status'))}**", "", view["conclusion"], "",
             f"- 通道 / 模型：{md(summary.get('channel_name'))} / {md(summary.get('model_id'))}",
             f"- 执行方式：{view['mode']}；严格响应头：{'开启' if summary.get('headers_required') else '未开启或未记录'}",
             f"- 测试时间：{date_text(summary.get('started_at'))} — {date_text(summary.get('finished_at'))}（UTC+8）",
             f"- 总耗时：{elapsed(run_duration(summary))}；HTTP 并发上限：{md(summary.get('concurrency'))}",
             f"- 已记录组：{view['counts']['PASS']} / {len(cases)} 通过；计划组数：{count(summary.get('cohorts'))}",
             f"- 请求：{count(summary.get('actual_requests'))} / {count(summary.get('planned_requests'))}；定时观测：{sum(o.get('status') == 'PASS' for _, o in observations)} / {len(observations)} 通过",
             f"- Run：`{md(summary.get('run_id'))}`；测试版本：{md(summary.get('version'))}", "",
             "结论只适用于本次通道、模型、协议和观测窗口。响应头或计量问题与缓存时效问题分别展示；7 / 65 分钟观测不能证明服务端恰好在第 300 / 3600 秒删除缓存。", "",
             "## 协议与 TTL 结果矩阵", ""]
    rows = []
    for (protocol, ttl, stream), group in view["groups"]:
        rows.append([PROTO_CN.get(protocol, protocol), ttl, "流式" if stream else "非流式",
                     _cell(group, ("beyond_5m", "before_expiry", "retention_probe")), _cell(group, ("after_expiry",)),
                     _cell(group, ("renewal",)), status_text(aggregate(group, "contract_status")), status_text(aggregate(group))])
    lines += _md_table(["协议", "TTL", "传输", "存活", "过期与重写", "续期", "响应契约", "综合"], rows)
    lines += ["", "## 异常与结论边界", ""]
    if view["issues"]:
        for c, notes in view["issues"]:
            lines += [f"- **{case_title(c)}：{status_text(c.get('status'))}**。{'；'.join(notes)}。响应契约：{status_text(c.get('contract_status'))}；时效：{status_text(c.get('lifetime_status'))}。"]
    else:
        lines += ["本次已记录用例未发现未通过项、执行错误或无法判断项。" if cases else "没有已记录用例，无法确认通过。"]
    lines += ["", *[f"- {text}" for text in view["warnings"]], "",
              "续期的第二次观测以最近一次命中为计时锚点：1h 的第 65 分钟命中，距前次第 55 分钟命中约 10 分钟，并非闲置 65 分钟仍命中。", "",
              "## 用例明细与证据", "", "每组独立前缀；以下保留英文 ID 和原始证据行号以便复核。"]
    for c in cases:
        cid = str(c.get("id", ""))
        event = cohort_events.get(cid, {})
        selected = [r for r in requests if r.get("case_id") == cid]
        lines += ["", f"### {case_title(c)}", "", f"**综合：{status_text(c.get('status'))}；响应契约：{status_text(c.get('contract_status'))}；时效：{status_text(c.get('lifetime_status'))}**", "",
                  case_rule(c), "", f"- 用例 ID：`{md(cid)}`",
                  f"- 初始写入：{count(c.get('baseline_write_tokens'))} token；基线完成：{date_text(c.get('baseline_at'))}",
                  f"- 请求体 SHA-256：`{md(c.get('request_body_sha256'))}`",
                  f"- 原始 JSONL 本组事件行：{', '.join(str(n) for n in evidence_lines.get(cid, [])) or '未记录'}", ""]
        lines += _md_table(OBS_HEADERS, _observation_rows(c)) if c.get("observations") else ["未记录定时观测，不能据此确认时效正常。"]
        lines += ["", "<details>", "<summary>请求参数与逐请求证据</summary>", "", "关键控制参数：", "", "```json", json.dumps(_controls(event), ensure_ascii=False, indent=2), "```", ""]
        lines += _md_table(REQ_HEADERS, _request_rows(selected))
        for req in selected:
            ev, response = req.get("evidence") or {}, req.get("response") or {}
            lines += ["", f"#### {_phase(req.get('phase'))} · `{md(req.get('id'))}`", "", f"响应契约：{status_text(req.get('status'))}", ""]
            ckrows = [[ck.get("name"), "通过" if ck.get("ok") is True else "未通过" if ck.get("ok") is False else "未要求 / 证据不足",
                       ck.get("detail"), f"{reason_text(ck.get('reason'))}（{ck.get('reason') or '未记录原因码'}）" if ck.get("ok") is False else "—"] for ck in ev.get("checks") or []]
            lines += _md_table(["检查项 / 预期", "结果", "实际证据", "未通过原因"], ckrows) if ckrows else ["未记录字段检查结果。"]
            if ev.get("reason"):
                lines += ["", f"原因：{reason_text(ev['reason'])}（`{md(ev['reason'])}`）"]
            lines += ["", "响应头：", "", "```json", json.dumps(response.get("response_headers"), ensure_ascii=False, indent=2), "```", "",
                      "缓存计量：", "", "```json", json.dumps(ev.get("metrics"), ensure_ascii=False, indent=2), "```", "",
                      "原始响应（完整展示已接收内容）：", "", *_md_code(_preview(response.get("response_body"))), ""]
        lines += ["完整请求体（组内重复使用）：", "", *_md_code(_preview(event.get("request_body")), "json"), "", "</details>"]
    rules = summary.get("effective_rules") or {}
    hit_pct = f"{float(rules.get('min_hit_ratio', 0.9)) * 100:g}%"
    rew_pct = f"{float(rules.get('min_rewrite_ratio', 0.9)) * 100:g}%"
    lines += ["", "## 判定口径与文件", "",
              f"- 存活 / 续期：读命中不少于本组初始写入的 {hit_pct}" + ("，且新写入为 0。" if rules.get("require_zero_write_on_hit", True) else "。"),
              f"- 闲置过期：{'读为 0，' if rules.get('require_zero_read_on_expiry', True) else ''}重新写入不少于本组初始写入的 {rew_pct}，TTL 分档匹配。",
              f"- 时间窗口：响应完成迟于计划 {summary.get('max_observation_completion_lag_s', '未记录')} 秒以上或计时异常时，无法可靠判断。",
              "- 通过 / 未通过沿用原判定；执行错误、证据不足、中断不能等同缓存功能失败。展示层不改动测试结果。",
              "", f"完整原始事件：[同名 JSONL]({quote(Path(files['jsonl']).name)})；结构化结果：[summary.json]({quote(Path(files['summary']).name)})；交互报告：[HTML]({quote(Path(files['html']).name)})。", "",
              "规范依据：[Kimi 上下文缓存](https://platform.kimi.com/docs/guide/context-caching)、[Chat API](https://platform.kimi.com/docs/api/chat)、[Messages API](https://platform.kimi.com/docs/api/messages)。", ""]
    return "\n".join(lines)


def render_reports(directory, summary, events_path, basename=None):
    """Render from saved evidence only. Return the four artifact paths as strings.

    ``summary.json`` is never rewritten if it already exists. The same-name
    JSONL is an exact byte copy of the event log (or the log itself on new runs).
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    basename = str(basename or directory.name)
    if not basename or basename in (".", "..") or Path(basename).name != basename or "/" in basename or "\\" in basename:
        raise ValueError("报告 basename 必须为单个文件名，不能包含路径")
    files = {"html": str(directory / (basename + ".html")),
             "markdown": str(directory / (basename + ".md")),
             "jsonl": str(directory / (basename + ".jsonl")),
             "summary": str(directory / "summary.json")}
    events_path = Path(events_path) if events_path is not None else None
    if events_path is None or not events_path.is_file():
        raise FileNotFoundError("缺少原始事件 JSONL，不能生成可追溯报告")
    summary_path = Path(files["summary"])
    if summary_path.exists() and json.loads(summary_path.read_text(encoding="utf-8")) != summary:
        raise ValueError("已保存 summary.json 与待展示结果不一致；停止渲染以保护原始结果")
    cohorts, line_refs = load_events(events_path)
    destination = Path(files["jsonl"])
    if events_path.resolve() != destination.resolve():
        shutil.copyfile(events_path, destination)
    if not summary_path.exists():
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    view = build_view(summary, cohorts)
    Path(files["html"]).write_text(render_html(summary, view, cohorts, line_refs, files), encoding="utf-8")
    Path(files["markdown"]).write_text(render_markdown(summary, view, cohorts, line_refs, files), encoding="utf-8")
    return files
