#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified PCC-style collapsible request/response evidence renderer for model capability reports.

Matches the protocol_cache_bench (pcc.py) / mimo_bench / admission_bench layout:
- Per-request collapsible `.req.{status}` block with colored left border
- Concise summary header: 请求 #0001 <label> · PASS · 成功 · HTTP 200 · 123.4 ms
- Meta lines: URL / 流式 / TTFB / TTFT / request_id / finish_reason(or stop_reason) / usage / 超时 / 结构解析
- Nested collapsible `<details>`:
    - 缓存参数与计量证据（完整） (when cache metrics/params are present or cache case)
    - 响应头（已脱敏）
    - 请求头（已脱敏）
    - 请求体（N 字符，完整）
    - 解析出的推理内容（N 字符） (when non-empty)
    - 解析出的正文（N 字符）
    - 响应原文（N 字符，完整）
- Concise collapsible 执行日志（N 行）

Pure presentation & redaction helper; never truncates stored evidence or alters verdicts.
"""
from __future__ import annotations

import html
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

import _protocol_config as PC


REQ_CSS = """
.req{border-left:3px solid #1f2a44;padding-left:10px;margin:8px 0}
.req.passed{border-left-color:rgba(22,163,74,.6)}.req.failed{border-left-color:rgba(220,38,38,.7)}.req.blocked,.req.warn{border-left-color:#fbbf24}
.req.skipped,.req.info{border-left-color:#475569}
.req .summary{color:#cbd5e1;font-size:12.5px;word-break:break-all;margin:4px 0}
.req .reason{display:inline-block;background:rgba(220,38,38,.2);color:#fca5a5;border-radius:6px;padding:0 6px;font-size:11px;margin-left:4px}
.req pre{background:#0a0f1a;padding:12px;border-radius:8px;overflow:auto;max-height:380px;font-size:11.5px;white-space:pre-wrap;word-break:break-all}
"""

_SENSITIVE_HDR_KEYS = {
    "authorization",
    "x-api-key",
    "api-key",
    "proxy-authorization",
    "cookie",
    "set-cookie",
}


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def format_ms(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return "—"
    try:
        return f"{float(value):.1f}"
    except (TypeError, ValueError):
        return "—"


def mask_key(key: str) -> str:
    key = key or ""
    if len(key) <= 8:
        return "***"
    return key[:4] + "*" * max(len(key) - 8, 3) + key[-4:]


def evidence_fence(text: Any, language: str = "") -> str:
    s = "" if text is None else str(text)
    mark = "`" * max(3, max((len(m.group()) for m in re.finditer(r"`+", s)), default=0) + 1)
    return mark + language + "\n" + s + "\n" + mark


def safe_headers(hdrs: Any) -> Dict[str, Any]:
    """Return redacted copy of HTTP headers without mutating caller dicts."""
    if not isinstance(hdrs, dict):
        return {}
    out: Dict[str, Any] = {}
    for k, v in hdrs.items():
        ks = str(k)
        kl = ks.lower()
        is_counter = (
            bool(re.search(r"(?:cache|prompt|completion|input|output|reasoning).*tokens?$", ks, re.I))
            and bool(re.fullmatch(r"\d+(?:\.\d+)?", str(v)))
            and not bool(re.search(r"auth|key|secret|cookie", ks, re.I))
        )
        if (kl in _SENSITIVE_HDR_KEYS or PC.HEADER_SECRET.search(ks)) and not is_counter:
            sv = str(v or "")
            if "***" in sv or "REDACTED" in sv:
                out[ks] = sv
            elif sv.lower().startswith("bearer "):
                out[ks] = "Bearer " + mask_key(sv[7:].strip())
            elif sv.lower().startswith("basic "):
                out[ks] = "Basic " + mask_key(sv[6:].strip())
            else:
                out[ks] = mask_key(sv) if sv else "***"
        else:
            out[ks] = v
    return out


def brief_tool_calls(tcs: Any) -> List[Dict[str, Any]]:
    brief: List[Dict[str, Any]] = []
    if not isinstance(tcs, list):
        return brief
    for t in tcs:
        if not isinstance(t, dict):
            continue
        fn = t.get("function") if isinstance(t.get("function"), dict) else {}
        item: Dict[str, Any] = {
            "id": t.get("id"),
            "name": fn.get("name") or t.get("name"),
        }
        if "arguments" in fn:
            item["arguments"] = fn.get("arguments")
        elif "raw_args" in t:
            item["raw_args"] = t.get("raw_args")
        elif "arguments" in t:
            item["arguments"] = t.get("arguments")
        elif "input" in t:
            item["input"] = t.get("input")
        brief.append(item)
    return brief


def pretty_json_or_raw(raw: Any, *, try_json: bool = True) -> Tuple[str, str]:
    if raw is None:
        return "", ""
    if isinstance(raw, str):
        text = raw
    else:
        text = json.dumps(raw, ensure_ascii=False, indent=2, default=str)
    if try_json and text.strip().startswith(("{", "[")):
        try:
            return json.dumps(json.loads(text), ensure_ascii=False, indent=2), "json"
        except Exception:
            pass
    return text, ""


def _parse_legacy_chat_response(raw_text: str, stream_flag: bool) -> Dict[str, Any]:
    """Best-effort parser for historical JSONL request rows lacking parsed content/reasoning/usage."""
    out: Dict[str, Any] = {"content": "", "reasoning": "", "tool_calls": [], "usage": {}, "finish_reason": "", "request_id": ""}
    if not raw_text or not isinstance(raw_text, str):
        return out
    stripped = raw_text.strip()
    if not stream_flag and stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict):
                out["request_id"] = str(obj.get("id") or obj.get("request_id") or "")
                if isinstance(obj.get("usage"), dict):
                    out["usage"] = obj["usage"]
                choices = obj.get("choices")
                if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                    ch = choices[0]
                    out["finish_reason"] = str(ch.get("finish_reason") or "")
                    msg = ch.get("message")
                    if isinstance(msg, dict):
                        out["content"] = str(msg.get("content") or "")
                        out["reasoning"] = str(msg.get("reasoning_content") or "")
                        if isinstance(msg.get("tool_calls"), list):
                            out["tool_calls"] = msg["tool_calls"]
                return out
        except Exception:
            pass
    if "data:" in raw_text:
        content_parts: List[str] = []
        reasoning_parts: List[str] = []
        tcs: List[Dict[str, Any]] = []
        finish_reasons: List[str] = []
        for line in raw_text.splitlines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                obj = json.loads(payload)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            if not out["request_id"] and (obj.get("id") or obj.get("request_id")):
                out["request_id"] = str(obj.get("id") or obj.get("request_id"))
            if isinstance(obj.get("usage"), dict):
                out["usage"] = obj["usage"]
            for ch in obj.get("choices") or []:
                if not isinstance(ch, dict):
                    continue
                if ch.get("finish_reason"):
                    finish_reasons.append(str(ch["finish_reason"]))
                delta = ch.get("delta")
                if isinstance(delta, dict):
                    if isinstance(delta.get("content"), str):
                        content_parts.append(delta["content"])
                    if isinstance(delta.get("reasoning_content"), str):
                        reasoning_parts.append(delta["reasoning_content"])
                    for tc in delta.get("tool_calls") or []:
                        if not isinstance(tc, dict):
                            continue
                        idx = tc.get("index", len(tcs))
                        if not isinstance(idx, int) or idx < 0:
                            idx = len(tcs)
                        while len(tcs) <= idx:
                            tcs.append({"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                        if tc.get("id"):
                            tcs[idx]["id"] = tc["id"]
                        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                        if isinstance(fn.get("name"), str):
                            tcs[idx]["function"]["name"] += fn["name"]
                        if isinstance(fn.get("arguments"), str):
                            tcs[idx]["function"]["arguments"] += fn["arguments"]
        out["content"] = "".join(content_parts)
        out["reasoning"] = "".join(reasoning_parts)
        out["tool_calls"] = tcs
        out["finish_reason"] = ", ".join(finish_reasons)
    return out


def _verdict_tuple(verdict: Optional[str], http_status: Any, error: Any, execution_status: Any = None, parser_error: Any = None) -> Tuple[str, str, str]:
    ev = str(verdict or "").strip().upper()
    if not ev:
        exec_st = str(execution_status or "").strip().lower()
        if exec_st == "blocked":
            ev = "BLOCKED"
        elif exec_st == "skipped":
            ev = "SKIP"
        elif parser_error:
            ev = "FAIL"
        elif http_status == 200 and not error:
            ev = "PASS"
        elif http_status in (None, 0):
            ev = "ERROR"
        else:
            ev = "FAIL"
    mapping = {
        "PASS": ("PASS", "成功", "passed"),
        "INFO": ("INFO", "仅记录", "info"),
        "WARN": ("WARN", "警告", "warn"),
        "NC": ("NC", "证据不足", "warn"),
        "SKIP": ("SKIP", "跳过", "skipped"),
        "BLOCKED": ("BLOCKED", "阻塞", "blocked"),
        "FAIL": ("FAIL", "失败", "failed"),
        "ERROR": ("ERROR", "失败", "failed"),
    }
    return mapping.get(ev, (ev or "FAIL", "失败", "failed"))


def _has_cache_signals(req_body: Any, usage: Any) -> bool:
    if isinstance(req_body, dict):
        if any(k in req_body for k in ("cache_control", "prompt_cache_key", "cached_content")):
            return True
        if '"cache_control"' in json.dumps(req_body, ensure_ascii=False, default=str):
            return True
    if isinstance(usage, dict):
        for k in ("cache_read_input_tokens", "cache_creation_input_tokens", "cached_tokens", "cache_write_tokens"):
            val = usage.get(k)
            if isinstance(val, (int, float)) and val > 0:
                return True
        for sub_key in ("prompt_tokens_details", "input_tokens_details"):
            sub = usage.get(sub_key)
            if isinstance(sub, dict):
                for k in ("cached_tokens", "cache_write_tokens", "cache_read_tokens"):
                    val = sub.get(k)
                    if isinstance(val, (int, float)) and val > 0:
                        return True
    return False


def _extract_cache_evidence(rec: Dict[str, Any], req_body: Any, usage: Any, is_cache_case: bool) -> Optional[Dict[str, Any]]:
    if isinstance(rec.get("cache_evidence"), dict):
        return rec["cache_evidence"]
    has_explicit = any(
        rec.get(k) is not None
        for k in ("ttl_evidence", "validation_evidence", "cache_metrics", "cache_field_missing")
    )
    if not (is_cache_case or has_explicit or _has_cache_signals(req_body, usage)):
        return None
    ev: Dict[str, Any] = {
        "protocol": rec.get("protocol") or "chat",
        "usage": usage if isinstance(usage, dict) else {},
    }
    if isinstance(rec.get("tokens"), dict):
        ev["tokens"] = rec["tokens"]
    elif isinstance(rec.get("u"), dict):
        u = rec["u"]
        ev["tokens"] = {
            "input_tokens": u.get("input"),
            "output_tokens": u.get("output"),
            "cached_tokens": u.get("cached"),
            "reasoning_tokens": u.get("reasoning"),
        }
        if isinstance(u.get("cache_metrics"), dict):
            ev["cache_metrics"] = u["cache_metrics"]
    for extra_key in (
        "ttl_evidence",
        "validation_evidence",
        "cache_metrics",
        "expected_http_status",
        "cache_field_missing",
        "cache_zero_filled",
    ):
        if rec.get(extra_key) is not None:
            ev[extra_key] = rec[extra_key]
    if isinstance(req_body, dict):
        req_cache = {k: req_body[k] for k in ("cache_control", "prompt_cache_key", "cached_content") if k in req_body}
        if req_cache:
            ev["request_cache_params"] = req_cache
    return ev


def _reasoning_tokens_str(usage: Any, u_norm: Any = None, output_diag: Any = None) -> str:
    if isinstance(usage, dict):
        for parent in ("completion_tokens_details", "output_tokens_details"):
            sub = usage.get(parent)
            if isinstance(sub, dict):
                for k in ("reasoning_tokens", "thinking_tokens"):
                    if sub.get(k) is not None:
                        return str(sub[k])
        if usage.get("reasoning_tokens") is not None:
            return str(usage["reasoning_tokens"])
    if isinstance(u_norm, dict) and u_norm.get("reasoning") is not None:
        return str(u_norm["reasoning"])
    if isinstance(output_diag, dict) and output_diag.get("reasoning_tokens") is not None:
        return str(output_diag["reasoning_tokens"])
    return "—"


def build_request_view(
    rec: Dict[str, Any],
    *,
    seq: int = 1,
    label: str = "",
    default_url: str = "",
    verdict_override: Optional[str] = None,
    is_cache_case: bool = False,
    request_headers_override: Optional[Dict[str, Any]] = None,
    request_body_override: Any = None,
) -> Dict[str, Any]:
    """Normalize a request record from GLM / DeepSeek / Kimi / Kimi-Cache into one canonical view."""
    req_body = (
        request_body_override
        if request_body_override is not None
        else (rec["request_body"] if "request_body" in rec and rec["request_body"] is not None else rec.get("request"))
    )
    if req_body is None:
        req_body = {}

    http_status = rec.get("http_status") if "http_status" in rec else rec.get("status")
    stream_flag = bool(
        rec["stream"]
        if "stream" in rec and rec["stream"] is not None
        else (req_body.get("stream") if isinstance(req_body, dict) else False)
    )
    raw_text = rec.get("raw_body")
    if raw_text is None:
        raw_text = rec.get("response_body")
    if raw_text is None:
        raw_text = rec.get("raw_text")
    raw_text_str = "" if raw_text is None else str(raw_text)

    # Backfill parsed fields for legacy JSONL rows that only persisted response_body
    needs_backfill = (
        "content" not in rec
        and "text" not in rec
        and "reasoning" not in rec
        and "reasoning_content" not in rec
        and bool(raw_text_str)
    )
    backfill = _parse_legacy_chat_response(raw_text_str, stream_flag) if needs_backfill else {}

    content_val = rec.get("content") if "content" in rec else (rec.get("text") if "text" in rec else backfill.get("content", ""))
    content = "" if content_val is None else str(content_val)

    reasoning_val = (
        rec.get("reasoning")
        if "reasoning" in rec
        else (rec.get("reasoning_content") if "reasoning_content" in rec else backfill.get("reasoning", ""))
    )
    reasoning = "" if reasoning_val is None else str(reasoning_val)

    tool_calls = rec.get("tool_calls") if isinstance(rec.get("tool_calls"), list) else backfill.get("tool_calls", [])

    usage = rec.get("usage")
    if not isinstance(usage, dict):
        usage = backfill.get("usage") if isinstance(backfill.get("usage"), dict) else {}
        if not usage and isinstance(rec.get("tokens"), dict):
            tk = rec["tokens"]
            usage = {k: v for k, v in tk.items() if v is not None}

    protocol = str(rec.get("protocol") or "chat")
    stop_label = "stop_reason" if protocol in ("messages", "responses") or ("stop_reason" in rec and "finish_reason" not in rec) else "finish_reason"
    finish_reason = rec.get("stop_reason") if rec.get("stop_reason") is not None else rec.get("finish_reason")
    if not finish_reason and isinstance(rec.get("finish_reasons"), list) and rec["finish_reasons"]:
        finish_reason = ", ".join(str(x) for x in rec["finish_reasons"] if x is not None)
    if not finish_reason:
        finish_reason = backfill.get("finish_reason", "")

    # Avoid confusing DeepSeek's integer sequence `request_id` with upstream HTTP request_id
    resp_rid = rec.get("response_request_id")
    if not resp_rid:
        cand = rec.get("request_id")
        if isinstance(cand, str):
            resp_rid = cand
    if not resp_rid:
        resp_rid = backfill.get("request_id", "")

    req_headers_raw = (
        request_headers_override
        if request_headers_override is not None
        else (rec.get("request_headers") or rec.get("request_headers_shown") or {})
    )
    resp_headers_raw = rec.get("response_headers") or rec.get("resp_headers") or {}

    ttfb_val = rec.get("ttfb_ms")
    ttft_raw = rec.get("ttft_ms")
    # For non-streaming requests where ttft_ms was stored as 0.0 / None, display "—"
    if not stream_flag and (ttft_raw is None or ttft_raw == 0 or ttft_raw == 0.0):
        ttft_val = None
    else:
        ttft_val = ttft_raw

    verdict, cn, css_cls = _verdict_tuple(
        verdict_override or rec.get("evidence_status"),
        http_status,
        rec.get("error"),
        rec.get("execution_status"),
        rec.get("parser_error"),
    )

    display_label = str(label or rec.get("label") or rec.get("step") or "").strip()
    if not display_label and rec.get("round") is not None:
        display_label = f"第 {rec['round']} 轮"

    url = str(rec.get("url") or default_url or "")
    method = str(rec.get("method") or "POST").upper()

    analysis = rec.get("analysis") or rec.get("protocol_analysis")
    if not isinstance(analysis, dict):
        analysis = None

    cache_ev = _extract_cache_evidence(rec, req_body, usage, is_cache_case)

    legacy_truncated = bool(rec.get("response_truncated"))
    incomplete_truncated = bool(rec.get("response_body_truncated"))
    try_json_raw = (not stream_flag or (isinstance(http_status, int) and http_status >= 400)) and not legacy_truncated
    raw_shown, raw_lang = pretty_json_or_raw(raw_text_str, try_json=try_json_raw)
    if legacy_truncated:
        raw_summary = f"响应原文（历史记录采集已截断，已保存的 {len(raw_text_str)} 字符全部展示，缺失内容无法恢复）"
    elif incomplete_truncated:
        raw_summary = f"响应原文（{len(raw_text_str)} 字符，完整展示已接收内容；响应采集不完整）"
    else:
        raw_summary = f"响应原文（{len(raw_text_str)} 字符，完整）"

    return {
        "seq": int(seq),
        "label": display_label,
        "verdict": verdict,
        "cn": cn,
        "cls": css_cls,
        "http_status": http_status,
        "latency_ms": rec.get("latency_ms"),
        "ttfb_ms": ttfb_val,
        "ttft_ms": ttft_val,
        "method": method,
        "url": url,
        "stream": stream_flag,
        "request_id": str(resp_rid or ""),
        "stop_label": stop_label,
        "finish_reason": str(finish_reason or ""),
        "error": rec.get("error"),
        "usage": usage,
        "timeout_s": rec.get("timeout_s"),
        "analysis": analysis,
        "tool_calls": tool_calls,
        "reasoning": reasoning,
        "reasoning_tokens": _reasoning_tokens_str(usage, rec.get("u"), rec.get("output_diagnostics")),
        "content": content,
        "cache_evidence": cache_ev,
        "response_headers": safe_headers(resp_headers_raw),
        "request_headers": safe_headers(req_headers_raw),
        "request_body": req_body,
        "raw_text": raw_text_str,
        "raw_shown": raw_shown,
        "raw_lang": raw_lang,
        "raw_summary": raw_summary,
        "expected_http_status": rec.get("expected_http_status"),
        "cache_validation": bool(rec.get("cache_validation")),
        "cache_field_missing": bool(rec.get("cache_field_missing")),
        "cache_zero_filled": bool(rec.get("cache_zero_filled")),
    }


def _structure_summary_html(view: Dict[str, Any]) -> str:
    an = view.get("analysis")
    if isinstance(an, dict) and ("block_order" in an or "thinking_blocks" in an):
        brief = brief_tool_calls(an.get("tool_calls"))
        tb = an.get("thinking_blocks", 0)
        ri = an.get("reasoning_items", 0)
        rt = an.get("reasoning_tokens")
        rt_s = "—" if rt is None else str(rt)
        order = json.dumps(an.get("block_order") or [], ensure_ascii=False)
        return (
            f'<div class="summary">结构解析：tool_calls <code>{_e(json.dumps(brief, ensure_ascii=False))}</code>'
            f' · thinking_blocks {_e(tb)} · reasoning_items {_e(ri)} · reasoning_tokens {_e(rt_s)}'
            f' · 顺序 <code>{_e(order)}</code></div>'
        )
    brief = brief_tool_calls(view.get("tool_calls"))
    return (
        f'<div class="summary">结构解析：tool_calls <code>{_e(json.dumps(brief, ensure_ascii=False))}</code>'
        f' · reasoning_len {len(view["reasoning"])} · reasoning_tokens {_e(view["reasoning_tokens"])}'
        f' · content_len {len(view["content"])}</div>'
    )


def _structure_summary_md(view: Dict[str, Any]) -> str:
    an = view.get("analysis")
    if isinstance(an, dict) and ("block_order" in an or "thinking_blocks" in an):
        brief = json.dumps(brief_tool_calls(an.get("tool_calls")), ensure_ascii=False)
        tb = an.get("thinking_blocks", 0)
        ri = an.get("reasoning_items", 0)
        rt = an.get("reasoning_tokens")
        rt_s = "—" if rt is None else str(rt)
        order = json.dumps(an.get("block_order") or [], ensure_ascii=False)
        return (
            f"- 结构解析：tool_calls `{brief[:300]}` · thinking_blocks {tb}"
            f" · reasoning_items {ri} · reasoning_tokens {rt_s} · 顺序 `{order}`"
        )
    brief = json.dumps(brief_tool_calls(view.get("tool_calls")), ensure_ascii=False)
    return (
        f"- 结构解析：tool_calls `{brief[:300]}` · reasoning_len {len(view['reasoning'])}"
        f" · reasoning_tokens {view['reasoning_tokens']} · content_len {len(view['content'])}"
    )


def render_request_html(anchor_id: str, view: Dict[str, Any]) -> str:
    """Render one PCC-style collapsible `.req` HTML block."""
    label_part = f" {_e(view['label'])}" if view["label"] else ""
    req_body_str = json.dumps(view["request_body"], ensure_ascii=False, indent=2, default=str)
    resp_hdrs_str = json.dumps(view["response_headers"], ensure_ascii=False, indent=2, default=str)
    req_hdrs_str = json.dumps(view["request_headers"], ensure_ascii=False, indent=2, default=str)
    usage_str = json.dumps(view["usage"], ensure_ascii=False, default=str)

    timeout_s = view.get("timeout_s")
    timeout_part = f" · 超时 {timeout_s:g}s" if isinstance(timeout_s, (int, float)) else ""
    cache_miss_part = (
        '<span class="reason">cache_field_missing' + ("，已按 0 计" if view.get("cache_zero_filled") else "") + "</span>"
        if view.get("cache_field_missing")
        else ""
    )
    err_html = (
        f'<div class="summary" style="color:#fca5a5">错误：{_e(view["error"])}</div>'
        if view.get("error")
        else ""
    )
    val_html = (
        f'<div class="summary">参数验收检查：期望 HTTP {_e(view.get("expected_http_status"))}；非法参数返回 400 按拒绝规则判定。</div>'
        if view.get("cache_validation")
        else ""
    )
    cache_html = (
        f'<details><summary>缓存参数与计量证据（完整）</summary><pre>{_e(json.dumps(view["cache_evidence"], ensure_ascii=False, indent=2, default=str))}</pre></details>'
        if view.get("cache_evidence") is not None
        else ""
    )
    reasoning_html = (
        f'<details><summary>解析出的推理内容（{len(view["reasoning"])} 字符）</summary><pre>{_e(view["reasoning"])}</pre></details>'
        if view["reasoning"]
        else ""
    )

    return (
        f'<div class="req {_e(view["cls"])}" id="{_e(anchor_id)}"><details>'
        f'<summary>请求 #{view["seq"]:04d}{label_part} · {_e(view["verdict"])} · {_e(view["cn"])}'
        f' · HTTP {_e(view["http_status"])} · {format_ms(view["latency_ms"])} ms</summary>'
        f'<div class="summary">{_e(view["method"])} <code>{_e(view["url"])}</code>'
        f' · 流式 {"是" if view["stream"] else "否"}'
        f' · TTFB {format_ms(view["ttfb_ms"])} ms · TTFT {format_ms(view["ttft_ms"])} ms'
        f' · request_id <code>{_e(view["request_id"])}</code>'
        f' · {_e(view["stop_label"])} <code>{_e(view["finish_reason"])}</code></div>'
        f'{err_html}'
        f'<div class="summary">usage：<code>{_e(usage_str)}</code>{timeout_part}{cache_miss_part}</div>'
        f'{_structure_summary_html(view)}'
        f'{val_html}'
        f'{cache_html}'
        f'<details><summary>响应头（已脱敏）</summary><pre>{_e(resp_hdrs_str)}</pre></details>'
        f'<details><summary>请求头（已脱敏）</summary><pre>{_e(req_hdrs_str)}</pre></details>'
        f'<details><summary>请求体（{len(req_body_str)} 字符，完整）</summary><pre>{_e(req_body_str)}</pre></details>'
        f'{reasoning_html}'
        f'<details><summary>解析出的正文（{len(view["content"])} 字符）</summary><pre>{_e(view["content"])}</pre></details>'
        f'<details><summary>{_e(view["raw_summary"])}</summary><pre>{_e(view["raw_shown"])}</pre></details>'
        f'</details></div>'
    )


def render_request_md(view: Dict[str, Any]) -> List[str]:
    """Render one PCC-style collapsible Markdown block."""
    label_part = f" {view['label']}" if view["label"] else ""
    req_body_str = json.dumps(view["request_body"], ensure_ascii=False, indent=2, default=str)
    resp_hdrs_str = json.dumps(view["response_headers"], ensure_ascii=False, indent=2, default=str)
    req_hdrs_str = json.dumps(view["request_headers"], ensure_ascii=False, indent=2, default=str)
    usage_str = json.dumps(view["usage"], ensure_ascii=False, default=str)
    timeout_s = view.get("timeout_s")
    timeout_part = f" · 超时 {timeout_s:g}s" if isinstance(timeout_s, (int, float)) else ""

    L = [
        f"<details><summary>请求 #{view['seq']:04d}{label_part} · {view['verdict']} · {view['cn']} · HTTP {view['http_status']} · {format_ms(view['latency_ms'])} ms</summary>",
        "",
        f"- {view['method']} `{view['url']}` · 流式 {'是' if view['stream'] else '否'} · TTFB {format_ms(view['ttfb_ms'])} ms · TTFT {format_ms(view['ttft_ms'])} ms · request_id `{view['request_id']}` · {view['stop_label']} `{view['finish_reason']}`",
        f"- usage：`{usage_str}`{timeout_part}",
        _structure_summary_md(view),
    ]
    if view.get("error"):
        L.append(f"- 错误：{view['error']}")
    if view.get("cache_validation"):
        L.append(f"- 参数验收检查：期望 HTTP {view.get('expected_http_status')}；非法参数返回 400 按拒绝规则判定。")
    if view.get("cache_evidence") is not None:
        L += [
            "",
            "**缓存参数与计量证据（完整）**：",
            "",
            evidence_fence(json.dumps(view["cache_evidence"], ensure_ascii=False, indent=2, default=str), "json"),
        ]
    L += [
        "",
        "**响应头（已脱敏）**：",
        "",
        evidence_fence(resp_hdrs_str, "json"),
        "",
        "**请求头（已脱敏）**：",
        "",
        evidence_fence(req_hdrs_str, "json"),
        "",
        f"**请求体（{len(req_body_str)} 字符，完整）**：",
        "",
        evidence_fence(req_body_str, "json"),
    ]
    if view["reasoning"]:
        L += [
            "",
            f"**解析出的推理内容（{len(view['reasoning'])} 字符）**：",
            "",
            evidence_fence(view["reasoning"], ""),
        ]
    L += [
        "",
        f"**解析出的正文（{len(view['content'])} 字符）**：",
        "",
        evidence_fence(view["content"], ""),
        "",
        f"**{view['raw_summary']}**：",
        "",
        evidence_fence(view["raw_shown"], view["raw_lang"]),
        "",
        "</details>",
        "",
    ]
    return L


def render_exec_log_html(lines: Iterable[str]) -> str:
    items = [str(x) for x in lines if x is not None]
    if not items:
        return ""
    return f'<details><summary>执行日志（{len(items)} 行）</summary><pre>{_e(chr(10).join(items))}</pre></details>'


def render_exec_log_md(lines: Iterable[str]) -> List[str]:
    items = [str(x) for x in lines if x is not None]
    if not items:
        return []
    return [f"<details><summary>执行日志（{len(items)} 行）</summary>", "", evidence_fence("\n".join(items), ""), "", "</details>", ""]


def synthesize_case_logs(case_dict: Dict[str, Any], views: List[Dict[str, Any]]) -> List[str]:
    """Build concise execution log lines when a bench case does not record raw line logs."""
    existing = case_dict.get("logs") or case_dict.get("log")
    if isinstance(existing, list) and existing:
        return [str(x) for x in existing]
    if isinstance(existing, str) and existing.strip():
        return existing.splitlines()
    lines: List[str] = []
    for v in views:
        lbl = f" {v['label']}" if v["label"] else ""
        err = f"；错误：{v['error']}" if v.get("error") else ""
        lines.append(
            f"请求 #{v['seq']:04d}{lbl}: HTTP {v['http_status']}, {v['verdict']}, "
            f"latency={format_ms(v['latency_ms'])}ms, finish={v['finish_reason'] or '-'}{err}"
        )
    for ck in case_dict.get("checks") or []:
        st = ck.get("evidence_status") or ("PASS" if ck.get("ok") is True else "INFO" if ck.get("ok") is None else "FAIL")
        lines.append(f"[{st}] {ck.get('name', '')}: {ck.get('detail', '')}")
    return lines
