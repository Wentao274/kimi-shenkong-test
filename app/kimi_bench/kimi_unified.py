#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified config-driven plan & rule evaluator for Kimi K3 and Kimi K3.1 capability suites.
Kimi K3 / K3.1 统一配置驱动的节点构建与可配置规则引擎。

Reads `kimi_k3` or `kimi_k3_1` sections from `config/model_capability_config.yaml`:
- Cleanly separates Kimi K3 (13 deduplicated core nodes) and Kimi K3.1 (15 deduplicated nodes).
- Removes legacy pre-K3 workarounds, duplicate dynamic_tools/tool_loop/schema nodes, and duplicate Chat TTL nodes.
- Adds offline native multimodal vision (single-image OCR + multi-image comparison) alongside video understanding.
- Makes every node's parameters, judgment rules, and thresholds configurable via YAML.
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any, Dict, List, Optional, Tuple

import _multimodal_assets as MA

ORDER_SCHEMA = {
    "type": "object",
    "properties": {
        "order_id": {"type": "string"},
        "amount": {"type": "number"},
        "paid": {"type": "boolean"},
        "phone": {"type": ["string", "null"]},
        "note": {"type": "string"},
    },
    "required": ["order_id", "amount", "paid", "phone", "note"],
    "additionalProperties": False,
}
ORDER_VALUE = {
    "order_id": "A-102",
    "amount": 108.5,
    "paid": False,
    "phone": None,
    "note": '客户备注 "VIP-05"',
}
WEATHER_SCHEMA_EXACT = {
    "type": "object",
    "properties": {"city": {"type": "string", "enum": ["北京"]}},
    "required": ["city"],
    "additionalProperties": False,
}
TOOL_WEATHER_FREE = [{
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "查询指定城市的当前天气",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string", "description": "城市名，例如 北京"}},
            "required": ["city"],
        },
    },
}]
TOOL_WEATHER_EXACT = [{
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "查询指定城市的温度。",
        "parameters": copy.deepcopy(WEATHER_SCHEMA_EXACT),
    },
}]
TOOL_CALC = [{
    "type": "function",
    "function": {
        "name": "Calculator",
        "description": "计算器，只支持单个算术表达式的求值",
        "parameters": {
            "type": "object",
            "properties": {
                "expr": {
                    "type": "string",
                    "description": "算术表达式，支持四则运算、指数运算、对数函数、三角函数，使用 javascript 语法",
                }
            },
            "required": ["expr"],
        },
    },
}]

TWO_DIGIT_Q1 = "我有一个两位数，十位比个位大 3，十位与个位之和是 9。这个数字是多少？"
TWO_DIGIT_Q2 = "如果把它的十位和个位交换，得到的新数字是多少？"


def _effective_mode(mode: Any, strict_mode: bool, default: str = "enforce") -> str:
    m = str(mode or default).strip().lower()
    if m == "warn" and strict_mode:
        return "enforce"
    return m if m in ("enforce", "warn", "info", "off") else default


def _answer_assertion(expected: str, match_mode: str, strict_mode: bool) -> Dict[str, Any]:
    mm = "exact" if strict_mode and match_mode == "exact" else str(match_mode or "exact").lower()
    if mm == "number":
        return {"type": "k31_answer_number", "value": str(expected)}
    return {"type": "content_eq", "value": str(expected)}


def _apply_rule_mode(verdict: str, detail: str, mode: str) -> Tuple[str, str]:
    if mode == "off":
        return "INFO", f"[规则已关闭 / off] {detail}"
    if mode == "info":
        return ("INFO" if verdict in ("PASS", "FAIL", "WARN") else verdict), f"[观察 / info] {detail}"
    if mode == "warn" and verdict == "FAIL":
        return "WARN", f"[警告 / warn] {detail}"
    return verdict, detail


def _extract_reasoning_tokens(usage: Any) -> Optional[int]:
    """Extract reasoning/thinking token count from Chat/Messages/Responses usage dicts."""
    if not isinstance(usage, dict):
        return None
    for path in (
        ("completion_tokens_details", "reasoning_tokens"),
        ("output_tokens_details", "reasoning_tokens"),
        ("output_tokens_details", "thinking_tokens"),
        ("reasoning_tokens",),
        ("thinking_tokens",),
    ):
        cur: Any = usage
        for key in path:
            cur = cur.get(key) if isinstance(cur, dict) else None
        if isinstance(cur, (int, float)) and not isinstance(cur, bool):
            return int(cur)
    return None


def evaluate_unified_assertion(a: Dict[str, Any], r: Dict[str, Any], http: Dict[str, Any], ev: Any, cfg: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """Evaluate extended unified assertions (multimodal tokens, configurable rejection rules, rule modes)."""
    t = a.get("type")
    strict = bool(cfg.get("strict_mode", False))
    mode = _effective_mode(a.get("mode"), strict, "enforce")
    content = r.get("content") or ""
    trunc = ev.truncated(r)

    if t == "kimi_thinking_disabled":
        if mode == "off":
            return "INFO", "kimi_thinking_disabled: 关闭思考校验已关闭（mode=off）"
        reasoning_text = str(r.get("reasoning") or "")
        asst_msg = r.get("assistant_message") if isinstance(r.get("assistant_message"), dict) else {}
        if not reasoning_text.strip():
            for fld in ("reasoning_content", "reasoning"):
                val = asst_msg.get(fld)
                if isinstance(val, str) and val.strip():
                    reasoning_text = val
                    break
        rt = _extract_reasoning_tokens(r.get("usage"))
        has_reasoning_text = bool(reasoning_text.strip())
        has_reasoning_tokens = rt is not None and rt > 0
        if not has_reasoning_text and not has_reasoning_tokens:
            rt_desc = "未上报" if rt is None else str(rt)
            return _apply_rule_mode(
                "PASS",
                f"kimi_thinking_disabled: 思考已关闭（reasoning_content 为空，reasoning_tokens={rt_desc}）",
                mode,
            )
        reasons = []
        if has_reasoning_text:
            reasons.append(f"reasoning_content 非空（{len(reasoning_text.strip())} 字）")
        if has_reasoning_tokens:
            reasons.append(f"reasoning_tokens={rt} > 0")
        detail = (
            "kimi_thinking_disabled: Partial Mode 期望关闭思考（reasoning_content 为空且 reasoning_tokens 为 0 或不存在），"
            f"但实测{'、'.join(reasons)}，疑似通道忽略 partial: true 未关闭思维链"
        )
        return _apply_rule_mode("FAIL", detail, mode)

    if t == "content_contains_all":
        if not content.strip():
            return "NC", ev.NC_TEXT
        tokens = [str(x) for x in (a.get("tokens") or [])]
        low_content = content.lower()
        missing = [tok for tok in tokens if tok.lower() not in low_content]
        if trunc and missing:
            return "NC", ev.NC_TEXT + f"；截断导致缺失关键项 {missing}"
        verdict = "PASS" if not missing else "FAIL"
        detail = f"content_contains_all: 期望均含 {tokens}" + ("，全部命中" if not missing else f"，缺失 {missing}；实测 {content[:180]!r}")
        return _apply_rule_mode(verdict, detail, mode)

    if t == "prefixed_content_json_eq":
        if not content.strip() and not r.get("tool_calls"):
            return "NC", ev.NC_TEXT + "; " + str(ev.diagnostics(r))
        prefix = str(a.get("prefix") or "{")
        expected = a.get("value")
        raw_stripped = content.lstrip()
        if prefix and raw_stripped.startswith(prefix):
            return _apply_rule_mode(
                "FAIL",
                f"prefixed_content_json_eq: 模型正文重复输出了前缀 {prefix!r}（实测 {content[:120]!r}），疑似通道未生效 Partial Mode",
                mode,
            )
        combined = prefix + content
        try:
            parsed = json.loads(combined)
        except Exception as exc:  # noqa: BLE001
            if trunc:
                return "NC", ev.NC_TEXT + f"；截断导致前缀拼接 JSON 不完整：{combined[:160]!r}"
            return _apply_rule_mode(
                "FAIL",
                f"prefixed_content_json_eq: 前缀拼接后不是合法 JSON（{type(exc).__name__}）：{combined[:180]!r}",
                mode,
            )
        ok = parsed == expected
        detail = f"prefixed_content_json_eq: 前缀拼接解析={parsed!r}，期望 {expected!r}"
        return _apply_rule_mode("PASS" if ok else "FAIL", detail, mode)

    if t == "kimi_partial_continuation":
        if not content.strip() and not r.get("tool_calls"):
            return "NC", ev.NC_TEXT + "; " + str(ev.diagnostics(r))
        prefix = str(a.get("prefix") or "")
        expected_full = str(a.get("expected_full") or "")
        expected_token = str(a.get("expected_token") or "")
        if not expected_token and prefix and expected_full.startswith(prefix):
            expected_token = expected_full[len(prefix):]
        mm = "exact" if strict else str(a.get("match_mode") or "semantic").strip().lower()
        max_chars = int(a.get("max_continuation_chars") or 40)
        raw_stripped = content.lstrip()
        if prefix and raw_stripped.startswith(prefix):
            return _apply_rule_mode(
                "FAIL",
                f"kimi_partial_continuation: 模型正文重复输出了前缀 {prefix!r}（实测 {content[:120]!r}），疑似通道未生效 Partial Mode",
                mode,
            )
        combined = prefix + content
        if mm == "exact":
            ok = combined == expected_full
            detail = f"kimi_partial_continuation(exact): 前缀拼接后={combined[:200]!r}，期望 {expected_full!r}"
            return _apply_rule_mode("PASS" if ok else "FAIL", detail, mode)
        trimmed = content.strip()
        if expected_token.isdigit():
            tok_ok = bool(re.search(rf"(?<![\d.]){re.escape(expected_token)}(?![\d.])", trimmed))
        else:
            tok_ok = expected_token in trimmed
        len_ok = len(trimmed) <= max_chars
        ok = tok_ok and len_ok
        if ok:
            detail = (
                f"kimi_partial_continuation(semantic): 未重复前缀 {prefix!r}，"
                f"续写={content[:120]!r}（拼接={combined[:140]!r}），命中目标 {expected_token!r}"
            )
        elif not tok_ok:
            detail = f"kimi_partial_continuation(semantic): 续写={content[:160]!r} 未命中目标 {expected_token!r}"
        else:
            detail = f"kimi_partial_continuation(semantic): 续写长度 {len(trimmed)} 超过简洁上限 {max_chars}（实测 {content[:120]!r}）"
        return _apply_rule_mode("PASS" if ok else "FAIL", detail, mode)

    if t == "kimi_fixed_param_rejection":
        if mode == "off":
            return "INFO", "固定参数校验已关闭（mode=off）"
        parameter = str(a["parameter"])
        expected = str(a["allowed"])
        exp_status = int(a.get("expected_status", 400))
        req_allowed = bool(a.get("require_allowed_value", True))
        sig = http.get("signature") or {}
        if http.get("state") == "NC":
            return _apply_rule_mode("NC", http.get("reason") or "拒绝文案不足以确认允许值", mode)
        if http.get("state") != "REJECTED" or r.get("status") != exp_status:
            return _apply_rule_mode(
                "FAIL",
                f"固定参数 {parameter} 反向校验：期望 HTTP {exp_status} 拒绝，实际 HTTP {r.get('status')}（state={http.get('state')}）",
                mode,
            )
        if sig.get("kind") != "parameter_constraint" or sig.get("parameter") != parameter:
            if not req_allowed:
                return _apply_rule_mode("WARN" if strict else "PASS", f"已返回 HTTP {exp_status} 拒绝，但未明确解析参数 {parameter}", mode)
            return _apply_rule_mode(
                "FAIL",
                f"固定参数反向检查：要求 HTTP {exp_status} 且拒绝原因对应 {parameter}；实测 {sig}",
                mode,
            )
        values = sig.get("allowed_values") or ([sig["allowed"]] if sig.get("allowed") is not None else None)
        if not values:
            if not req_allowed:
                return _apply_rule_mode("PASS", f"已确认 HTTP {exp_status} 且定位参数 {parameter}（配置不强制提取允许值）", mode)
            return _apply_rule_mode("NC", f"已确认 HTTP {exp_status} 及参数 {parameter}，但错误文案未给出可提取的完整允许值（官方要求 {expected}）", mode)
        ok = values == [expected]
        detail = f"已确认 HTTP {exp_status}，参数 {parameter}；官方固定值 {expected}，文案声明 {values}"
        return _apply_rule_mode("PASS" if ok else "FAIL", detail, mode)

    if t == "kimi_specified_tool_rejection":
        if mode == "off":
            return "INFO", "specified 工具负向校验已关闭（mode=off）"
        exp_status = int(a.get("expected_status", 400))
        unloc = str(a.get("unlocated_verdict") or "nc").lower()
        if strict and unloc == "nc":
            unloc = "fail"
        sig = http.get("signature") or {}
        if http.get("state") == "REJECTED" and r.get("status") == exp_status:
            if sig.get("kind") == "specified_tool_incompatible_with_thinking":
                return _apply_rule_mode("PASS", f"已返回 HTTP {exp_status} 且明确匹配 specified 工具与 thinking 冲突", mode)
            if sig.get("kind") == "api_rejection":
                if unloc == "pass":
                    return _apply_rule_mode("PASS", f"已返回 HTTP {exp_status} 结构化拒绝（配置 unlocated_rejection_verdict=pass）", mode)
                if unloc == "fail":
                    return _apply_rule_mode("FAIL", f"返回 HTTP {exp_status} 但未定位到 specified/thinking 冲突参数（严格判定失败）", mode)
                return _apply_rule_mode("NC", f"已确认 HTTP {exp_status} 拒绝，但错误信息未定位具体参数（NC）", mode)
        return _apply_rule_mode(
            "FAIL",
            f"specified 工具与思考冲突负向检查失败：期望 HTTP {exp_status} 匹配冲突，实测 HTTP {r.get('status')} / {sig}",
            mode,
        )

    if t == "kimi_reasoning_observation":
        n = len(r.get("reasoning") or "")
        if mode == "enforce":
            return ("PASS" if n > 0 else "FAIL"), f"reasoning_content 长度 {n}"
        return "INFO", f"reasoning_content 观察：长度 {n} 字符（官方为 may be returned）"

    if t == "kimi_order_json_eq":
        if not content.strip() and not r.get("tool_calls"):
            return "NC", ev.NC_TEXT + "; " + str(ev.diagnostics(r))
        expected = a.get("value")
        norm_quotes = bool(a.get("normalize_cjk_quotes", True)) and not strict
        raw_txt = content.strip()
        m_fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", raw_txt, re.S | re.I)
        if m_fence:
            raw_txt = m_fence.group(1)
        try:
            parsed = json.loads(raw_txt)
        except Exception as exc:  # noqa: BLE001
            if trunc:
                return "NC", ev.NC_TEXT + f"；截断导致 JSON 不完整（{type(exc).__name__}）"
            return _apply_rule_mode("FAIL", f"kimi_order_json_eq: content 不是合法 JSON（{type(exc).__name__}）", mode)

        def _norm(v: Any) -> Any:
            if isinstance(v, dict):
                return {k: _norm(val) for k, val in v.items()}
            if isinstance(v, list):
                return [_norm(x) for x in v]
            if isinstance(v, str) and norm_quotes:
                return v.replace("\u201c", '"').replace("\u201d", '"')
            return v

        def _eq_strict_type(x: Any, y: Any) -> bool:
            if type(x) is bool or type(y) is bool:
                return type(x) is type(y) and x == y
            if isinstance(x, dict) and isinstance(y, dict):
                return x.keys() == y.keys() and all(_eq_strict_type(x[k], y[k]) for k in x)
            if isinstance(x, list) and isinstance(y, list):
                return len(x) == len(y) and all(_eq_strict_type(i, j) for i, j in zip(x, y))
            return x == y

        ok = _eq_strict_type(_norm(parsed), _norm(expected))
        detail = f"kimi_order_json_eq: {repr(parsed)[:300]}；期望 {expected!r}"
        if ok and norm_quotes and not _eq_strict_type(parsed, expected):
            detail += "（已兼容中英文引号形态差异）"
        return _apply_rule_mode("PASS" if ok else "FAIL", detail, mode)

    if t == "kimi_stop_adherence":
        forbid = str(a.get("value") or "")
        reasoning = r.get("reasoning") or ""
        if content.strip():
            if forbid and forbid in content:
                return _apply_rule_mode("FAIL", f"kimi_stop_adherence: 正文包含停止词 {forbid!r}，stop 未生效", mode)
            return _apply_rule_mode("PASS", f"kimi_stop_adherence: 正文非空（{len(content)} 字符）且不含停止词 {forbid!r}", mode)
        frs = r.get("finish_reasons") or []
        if reasoning.strip() and "stop" in frs:
            if forbid and forbid in reasoning:
                return _apply_rule_mode("FAIL", f"kimi_stop_adherence: 无正文且思考内容包含停止词 {forbid!r}，stop 未生效", mode)
            return _apply_rule_mode(
                "PASS",
                f"kimi_stop_adherence: 思考阶段命中停止词提前截断（reasoning={len(reasoning)} 字符，finish_reason=stop，未出现 {forbid!r}），stop 已生效",
                mode,
            )
        return "NC", ev.NC_TEXT + "; " + str(ev.diagnostics(r))

    return None


def _node_cfg(section_doc: Dict[str, Any], key: str) -> Dict[str, Any]:
    nodes = section_doc.get("nodes") or {}
    val = nodes.get(key)
    return copy.deepcopy(val) if isinstance(val, dict) else {}


def build_plan(cfg: Dict[str, Any], section_doc: Dict[str, Any], variant: str) -> Dict[str, Dict[str, Any]]:
    """Build the ordered, deduplicated, config-driven node plan for kimi-k3 or kimi-k3.1."""
    ex = section_doc.get("execution") or {}
    strict = bool(cfg.get("strict_mode", ex.get("strict_mode", False)))
    default_budget = int(ex.get("default_max_completion_tokens") or 8192)
    assets_cfg = section_doc.get("multimodal_assets") or {}
    is_k31 = variant == "kimi-k3.1"
    prefix = "kimi_k31" if is_k31 else "kimi_k3"

    plan: Dict[str, Dict[str, Any]] = {}

    # 1. reasoning_effort
    nc = _node_cfg(section_doc, "reasoning_effort")
    if nc:
        rules = nc.get("rules") or {}
        efforts = nc.get("efforts") if isinstance(nc.get("efforts"), list) else ["low", "high", "max", None]
        reps = max(1, int(nc.get("repeats_per_effort") or (3 if is_k31 else 2)))
        default_prompt = str(nc.get("prompt") or "已知两个正整数之和为 50，之差为 14，求较大数的 3 倍加上较小数的结果。只输出最终数字，不要解释、Markdown或其他文字。")
        budget = int(nc.get("max_completion_tokens") or default_budget)
        exp_status = int(rules.get("expected_http_status", 200))
        default_ans = str(rules.get("expected_answer", "114"))
        default_mm = str(rules.get("match_mode", "exact"))
        exp_fr = str(rules.get("expected_finish_reason", "stop"))
        r_mode = _effective_mode(rules.get("reasoning_check_mode"), strict, "info")

        raw_samples = nc.get("samples")
        if isinstance(raw_samples, list) and raw_samples:
            sample_list = [s for s in raw_samples if isinstance(s, dict) and s.get("enabled", True) is not False]
        else:
            sample_list = [{"id": "s1", "label": "", "prompt": default_prompt, "expected_answer": default_ans}]

        multi_sample = len(sample_list) > 1
        steps = []
        for s_idx, smp in enumerate(sample_list, 1):
            s_id = str(smp.get("id") or f"s{s_idx}")
            s_label = str(smp.get("label") or (f"样本{s_idx}" if multi_sample else ""))
            s_prompt = str(smp.get("prompt") or default_prompt)
            s_ans = str(smp.get("expected_answer") if smp.get("expected_answer") is not None else default_ans)
            s_mm = str(smp.get("match_mode") or default_mm)
            s_efforts = smp.get("efforts") if isinstance(smp.get("efforts"), list) else efforts
            s_reps = max(1, int(smp.get("repeats_per_effort") or reps))
            for eff in s_efforts:
                cnt = 1 if eff is None else s_reps
                base_key = "effort_" + (str(eff) if eff is not None else "default")
                if multi_sample:
                    base_key = f"{s_id}_{base_key}"
                for i in range(1, cnt + 1):
                    req: Dict[str, Any] = {
                        "messages": [{"role": "user", "content": s_prompt}],
                        "max_completion_tokens": budget,
                        "stream": False,
                    }
                    if eff is not None:
                        req["reasoning_effort"] = eff
                    assertions: List[Dict[str, Any]] = [
                        {"type": "status_eq", "value": exp_status},
                        _answer_assertion(s_ans, s_mm, strict),
                        {"type": "finish_reason_eq", "value": exp_fr},
                    ]
                    if r_mode != "off":
                        assertions.append({"type": "kimi_reasoning_observation", "mode": r_mode})
                    name_prefix = f"[{s_label}] " if (multi_sample and s_label) else ""
                    steps.append({
                        "key": base_key if i == 1 else f"{base_key}_repeat{i}",
                        "name": f"{name_prefix}reasoning_effort={eff or '缺省'} / 样本 {i}",
                        "request": req,
                        "assertions": assertions,
                        "description": "按统一配置校验 reasoning_effort 参数接受、精确答案与重复稳定性。",
                    })
        plan["reasoning_effort"] = {
            "title": str(nc.get("title") or "思考强度 reasoning_effort"),
            "icon": str(nc.get("icon") or "🧠"),
            "report_case": f"capability/{prefix}_reasoning_effort",
            "request_timeout_s": nc.get("timeout_s"),
            "enabled": nc.get("enabled", True),
            "steps": steps,
        }

    # 2. streaming_final_answer
    nc = _node_cfg(section_doc, "streaming_final_answer")
    if nc:
        rules = nc.get("rules") or {}
        reps = max(1, int(nc.get("repeats_per_mode") or (3 if is_k31 else 2)))
        prompt = str(nc.get("prompt") or "计算23*47，仅输出结果整数，不要解释、Markdown或其他文字。")
        budget = int(nc.get("max_completion_tokens") or 4096)
        exp_status = int(rules.get("expected_http_status", 200))
        exp_ans = str(rules.get("expected_answer", "1081"))
        match_mode = str(rules.get("match_mode", "exact"))
        exp_fr = str(rules.get("expected_finish_reason", "stop"))
        steps = []
        for mode_name, is_stream in (("stream", True), ("nonstream", False)):
            for i in range(1, reps + 1):
                steps.append({
                    "key": f"final_{mode_name}" if i == 1 else f"final_{mode_name}_repeat{i}",
                    "name": f"{'流式' if is_stream else '非流式'}最终答案 / 样本 {i}",
                    "request": {
                        "messages": [{"role": "user", "content": prompt}],
                        "stream": is_stream,
                        "max_completion_tokens": budget,
                    },
                    "assertions": [
                        {"type": "status_eq", "value": exp_status},
                        _answer_assertion(exp_ans, match_mode, strict),
                        {"type": "finish_reason_eq", "value": exp_fr},
                    ],
                })
        plan["streaming_final_answer"] = {
            "title": str(nc.get("title") or "流式 / 非流式最终正文完整性"),
            "icon": str(nc.get("icon") or "🌊"),
            "report_case": f"capability/{prefix}_streaming_final_answer",
            "request_timeout_s": nc.get("timeout_s"),
            "enabled": nc.get("enabled", True),
            "steps": steps,
        }

    # 3. json_mode
    nc = _node_cfg(section_doc, "json_mode")
    if nc:
        rules = nc.get("rules") or {}
        budget = int(nc.get("max_completion_tokens") or 4096)
        fields = list(rules.get("required_fields") or ["title", "author", "summary"])
        assertions = [
            {"type": "status_eq", "value": int(rules.get("expected_http_status", 200))},
            {"type": "content_json"},
            {"type": "content_json_has_fields", "fields": fields},
        ]
        if rules.get("require_normal_stop", True):
            assertions.append({"type": "finish_reason_eq", "value": "stop"})
        plan["json_mode"] = {
            "title": str(nc.get("title") or "JSON Mode（json_object）"),
            "icon": str(nc.get("icon") or "🧾"),
            "report_case": f"capability/{prefix}_json_mode",
            "request_timeout_s": nc.get("timeout_s"),
            "enabled": nc.get("enabled", True),
            "steps": [{
                "key": "json_object",
                "name": "json_object 输出与必填字段",
                "request": {
                    "messages": [
                        {"role": "system", "content": f"请输出 JSON，包含 {', '.join(fields)} 字段。"},
                        {"role": "user", "content": "总结一下：大语言模型正在改变软件测试的方式。"},
                    ],
                    "response_format": {"type": "json_object"},
                    "max_completion_tokens": budget,
                    "stream": False,
                },
                "assertions": assertions,
            }],
        }

    # 4. structured_output (deduplicated strict order schema across stream & nonstream)
    nc = _node_cfg(section_doc, "structured_output")
    if nc:
        rules = nc.get("rules") or {}
        budget = int(nc.get("max_completion_tokens") or 8192)
        modes = list(nc.get("modes") or ["nonstream", "stream"])
        verify_exact = bool(rules.get("verify_exact_value", True))
        norm_cjk_quotes = bool(rules.get("normalize_cjk_quotes", True))
        exp_fr = str(rules.get("expected_finish_reason", "stop"))
        steps = []
        for m in modes:
            is_stream = str(m).lower() == "stream"
            assertions = [
                {"type": "status_eq", "value": int(rules.get("expected_http_status", 200))},
                {"type": "content_json_schema", "schema": copy.deepcopy(ORDER_SCHEMA)},
                {"type": "finish_reason_eq", "value": exp_fr},
            ]
            if verify_exact:
                assertions.insert(2, {
                    "type": "kimi_order_json_eq",
                    "value": copy.deepcopy(ORDER_VALUE),
                    "normalize_cjk_quotes": norm_cjk_quotes,
                })
            steps.append({
                "key": f"schema_order_{'stream' if is_stream else 'nonstream'}",
                "name": f"订单严格 Schema 提取 / {'流式' if is_stream else '非流式'}",
                "request": {
                    "messages": [{
                        "role": "user",
                        "content": (
                            '按schema提取订单。订单编号：A-102；金额：108.5；尚未付款；没有提供电话。'
                            'note字段必须逐字保留以下两个标记之间的内容（保留英文半角双引号 "，不要改为中文引号），'
                            '不包括标记，不补句号：<note>客户备注 "VIP-05"</note>。'
                            'paid使用布尔值，phone缺失使用null，不要补造信息。'
                        ),
                    }],
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {"name": "order_info", "strict": True, "schema": copy.deepcopy(ORDER_SCHEMA)},
                    },
                    "stream": is_stream,
                    "max_completion_tokens": budget,
                },
                "assertions": assertions,
            })
        plan["structured_output"] = {
            "title": str(nc.get("title") or "结构化输出（json_schema strict）"),
            "icon": str(nc.get("icon") or "📐"),
            "report_case": f"capability/{prefix}_structured_output",
            "request_timeout_s": nc.get("timeout_s"),
            "enabled": nc.get("enabled", True),
            "steps": steps,
        }

    # 5. partial_mode
    nc = _node_cfg(section_doc, "partial_mode")
    if nc:
        rules = nc.get("rules") or {}
        budget = int(nc.get("max_completion_tokens") or 8192)
        c1_pre = str(rules.get("case1_prefix", "答案："))
        c1_full = str(rules.get("case1_expected_full", "答案：7"))
        c1_prompt = str(nc.get("case1_prompt") or rules.get("case1_prompt") or "计算3+4，请只输出：答案：7")
        c2_pre = str(rules.get("case2_prefix", "BEGIN:"))
        c2_json = rules.get("case2_expected_json")
        c2_full = rules.get("case2_expected_full")
        if c2_json is None and c2_full is None:
            c2_full = "BEGIN:OK"
        c2_prompt = str(
            nc.get("case2_prompt")
            or rules.get("case2_prompt")
            or "请只输出BEGIN:OK。"
        )
        exp_fr = str(rules.get("expected_finish_reason", "stop"))
        p_match = str(rules.get("match_mode", "semantic")).strip().lower()
        p_max_chars = int(rules.get("max_continuation_chars", 40))
        p_rule_mode = _effective_mode(rules.get("mode"), strict, "enforce")
        req_thinking_off = bool(rules.get("require_thinking_disabled", True))
        thinking_off_mode = _effective_mode(rules.get("thinking_disabled_mode"), strict, "enforce")
        thinking_off_assertions = (
            [{"type": "kimi_thinking_disabled", "mode": thinking_off_mode}]
            if req_thinking_off and thinking_off_mode != "off"
            else []
        )
        steps = [{
            "key": "partial_continue",
            "name": f"Partial 数值续写（{c1_pre} → {c1_full}）",
            "request": {
                "messages": [
                    {"role": "user", "content": c1_prompt},
                    {"role": "assistant", "content": c1_pre, "partial": True},
                ],
                "stream": False,
                "max_completion_tokens": budget,
            },
            "assertions": [
                {"type": "status_eq", "value": int(rules.get("expected_http_status", 200))},
                {
                    "type": "kimi_partial_continuation",
                    "prefix": c1_pre,
                    "expected_full": c1_full,
                    "match_mode": p_match,
                    "max_continuation_chars": p_max_chars,
                    "mode": p_rule_mode,
                },
                *copy.deepcopy(thinking_off_assertions),
                {"type": "finish_reason_eq", "value": exp_fr},
            ],
        }]
        if nc.get("enable_prefix_contract_case", True):
            if c2_json is not None:
                c2_assert = {"type": "prefixed_content_json_eq", "prefix": c2_pre, "value": copy.deepcopy(c2_json), "mode": p_rule_mode}
                c2_target_show = json.dumps(c2_json, ensure_ascii=False, separators=(",", ":"))
                c2_kind = "JSON 前缀"
            else:
                c2_assert = {
                    "type": "kimi_partial_continuation",
                    "prefix": c2_pre,
                    "expected_full": str(c2_full),
                    "match_mode": p_match,
                    "max_continuation_chars": p_max_chars,
                    "mode": p_rule_mode,
                }
                c2_target_show = str(c2_full)
                c2_kind = "文本前缀"
            steps.append({
                "key": "partial_prefix_contract",
                "name": f"Partial {c2_kind}续写（{c2_pre} → {c2_target_show}）",
                "request": {
                    "messages": [
                        {"role": "user", "content": c2_prompt},
                        {"role": "assistant", "content": c2_pre, "partial": True},
                    ],
                    "stream": False,
                    "max_completion_tokens": budget,
                },
                "assertions": [
                    {"type": "status_eq", "value": int(rules.get("expected_http_status", 200))},
                    c2_assert,
                    *copy.deepcopy(thinking_off_assertions),
                    {"type": "finish_reason_eq", "value": exp_fr},
                    {"type": "tool_calls_empty"},
                ],
            })
        plan["partial_mode"] = {
            "title": str(nc.get("title") or "Partial Mode 前缀续写"),
            "icon": str(nc.get("icon") or "✂️"),
            "report_case": f"capability/{prefix}_partial_mode",
            "request_timeout_s": nc.get("timeout_s"),
            "enabled": nc.get("enabled", True),
            "steps": steps,
        }

    # 6. tool_choice
    nc = _node_cfg(section_doc, "tool_choice")
    if nc:
        rules = nc.get("rules") or {}
        budget = int(nc.get("max_completion_tokens") or 4096)
        spec_mode = _effective_mode(rules.get("specified_conflict_mode"), strict, "enforce")
        spec_status = int(rules.get("specified_conflict_expected_status", 400))
        unloc = str(rules.get("unlocated_rejection_verdict", "nc"))
        steps = [
            {
                "key": "tool_choice_required",
                "name": "tool_choice=required 必调工具",
                "request": {
                    "messages": [{"role": "user", "content": "北京今天天气怎么样？"}],
                    "tools": copy.deepcopy(TOOL_WEATHER_FREE),
                    "tool_choice": "required",
                    "max_completion_tokens": budget,
                },
                "assertions": [
                    {"type": "status_eq", "value": int(rules.get("expected_http_status", 200))},
                    {"type": "k31_tool_finish"},
                    {"type": "tool_called", "name": "get_weather"},
                    {"type": "k31_tool_arguments", "name": "get_weather", "required": ["city"]},
                ],
            },
            {
                "key": "tool_choice_none",
                "name": "tool_choice=none 禁止调用工具",
                "request": {
                    "messages": [{"role": "user", "content": "请查询北京的天气，必须调用 get_weather 工具，不要直接回答。"}],
                    "tools": copy.deepcopy(TOOL_WEATHER_FREE),
                    "tool_choice": "none",
                    "max_completion_tokens": budget,
                },
                "assertions": [
                    {"type": "status_eq", "value": int(rules.get("expected_http_status", 200))},
                    {"type": "tool_calls_empty"},
                    {"type": "content_nonempty"},
                ],
            },
            {
                "key": "tool_choice_function",
                "name": "tool_choice 指定函数与始终思考冲突（反向 400）",
                "request": {
                    "messages": [{"role": "user", "content": "北京今天天气怎么样？"}],
                    "tools": copy.deepcopy(TOOL_WEATHER_FREE),
                    "tool_choice": {"type": "function", "function": {"name": "get_weather"}},
                    "max_completion_tokens": budget,
                },
                "assertions": [
                    {
                        "type": "kimi_specified_tool_rejection",
                        "expected_status": spec_status,
                        "mode": spec_mode,
                        "unlocated_verdict": unloc,
                    }
                ],
            },
        ]
        plan["tool_choice"] = {
            "title": str(nc.get("title") or "tool_choice 控制"),
            "icon": str(nc.get("icon") or "🛠️"),
            "report_case": f"capability/{prefix}_tool_choice",
            "request_timeout_s": nc.get("timeout_s"),
            "enabled": nc.get("enabled", True),
            "steps": steps,
        }

    # 7. tool_loop (merged stream + nonstream)
    nc = _node_cfg(section_doc, "tool_loop")
    if nc:
        rules = nc.get("rules") or {}
        budget = int(nc.get("max_completion_tokens") or 4096)
        modes = list(nc.get("modes") or ["stream", "nonstream"])
        exp_count = int(rules.get("expected_call_count", 1))
        exp_ans = str(rules.get("expected_final_answer", "24"))
        match_mode = str(rules.get("match_mode", "exact"))
        steps = []
        for m in modes:
            is_stream = str(m).lower() == "stream"
            tag = "stream" if is_stream else "nonstream"
            cn = "流式" if is_stream else "非流式"
            user_msg = {"role": "user", "content": "查询北京温度，请调用get_weather且仅调用一次。"}
            call_idx = len(steps)
            steps.append({
                "key": f"tool_loop_{tag}_call",
                "name": f"{cn}工具闭环 · 第 1 步（精确调用 get_weather）",
                "request": {
                    "messages": [copy.deepcopy(user_msg)],
                    "tools": copy.deepcopy(TOOL_WEATHER_EXACT),
                    "tool_choice": "required",
                    "stream": is_stream,
                    "max_completion_tokens": budget,
                },
                "assertions": [
                    {"type": "status_eq", "value": int(rules.get("expected_http_status", 200))},
                    {"type": "tool_called", "name": "get_weather"},
                    {"type": "tool_arguments_schema", "name": "get_weather", "count": exp_count, "schema": copy.deepcopy(WEATHER_SCHEMA_EXACT)},
                    {"type": "finish_reason_eq", "value": "tool_calls"},
                ],
            })
            steps.append({
                "key": f"tool_loop_{tag}_final",
                "name": f"{cn}工具闭环 · 第 2 步（完整回传并核对 {exp_ans}）",
                "depends_on": [call_idx],
                "request": {
                    "messages": [
                        copy.deepcopy(user_msg),
                        {"$from_step": call_idx},
                        {"$tool_results_from_step": call_idx, "fixture": {"city": "北京", "weather": "晴", "temperature_c": 24}},
                        {"role": "user", "content": "只输出工具结果中的温度数字，不要单位、解释、Markdown或其他文字。"},
                    ],
                    "tools": copy.deepcopy(TOOL_WEATHER_EXACT),
                    "tool_choice": "none",
                    "stream": is_stream,
                    "max_completion_tokens": budget,
                },
                "assertions": [
                    {"type": "status_eq", "value": int(rules.get("expected_http_status", 200))},
                    _answer_assertion(exp_ans, match_mode, strict),
                    {"type": "finish_reason_eq", "value": "stop"},
                    {"type": "tool_calls_empty"},
                ],
            })
        plan["tool_loop"] = {
            "title": str(nc.get("title") or "工具调用与结果回传闭环"),
            "icon": str(nc.get("icon") or "🔁"),
            "report_case": f"capability/{prefix}_tool_loop",
            "request_timeout_s": nc.get("timeout_s"),
            "enabled": nc.get("enabled", True),
            "steps": steps,
        }

    # 8. dynamic_tools (consolidated & deduplicated)
    nc = _node_cfg(section_doc, "dynamic_tools")
    if nc:
        rules = nc.get("rules") or {}
        budget = int(nc.get("max_completion_tokens") or 4096)
        tool_name = str(rules.get("expected_tool_name", "Calculator"))
        auto_ans = str(rules.get("auto_direct_answer", "1081"))
        exp_status = int(rules.get("expected_http_status", 200))
        base_msgs_req = [
            {"role": "system", "content": "你是一个乐于助人的助手。"},
            {"role": "user", "content": "请调用 Calculator 工具计算 23 * 47，不要心算直接回答。"},
            {"role": "system", "tools": copy.deepcopy(TOOL_CALC)},
        ]
        base_msgs_auto = [
            {"role": "system", "content": "你是一个乐于助人的助手。"},
            {"role": "user", "content": "帮我计算一下 23 * 47 的结果。"},
            {"role": "system", "tools": copy.deepcopy(TOOL_CALC)},
        ]
        steps = [
            {
                "key": "dynamic_required",
                "name": "动态注入工具 · tool_choice=required 必调",
                "request": {
                    "messages": base_msgs_req,
                    "tool_choice": "required",
                    "max_completion_tokens": budget,
                },
                "assertions": [
                    {"type": "status_eq", "value": exp_status},
                    {"type": "k31_tool_finish"},
                    {"type": "tool_called", "name": tool_name},
                    {"type": "k31_tool_arguments", "name": tool_name, "required": ["expr"]},
                ],
            },
            {
                "key": "dynamic_auto",
                "name": "动态注入工具 · tool_choice=auto 合法可选路径",
                "request": {
                    "messages": base_msgs_auto,
                    "tool_choice": "auto",
                    "max_completion_tokens": budget,
                },
                "assertions": [
                    {"type": "status_eq", "value": exp_status},
                    {"type": "k31_auto_result", "value": auto_ans, "name": tool_name, "required": ["expr"]},
                ],
            },
        ]
        if nc.get("include_low_nonstream_control", False):
            steps.append({
                "key": "dynamic_low_nonstream_required",
                "name": "动态注入工具 · 非流式 reasoning_effort=low required 对照",
                "preserve_request_budget": True,
                "request": {
                    "messages": copy.deepcopy(base_msgs_auto),
                    "tool_choice": "required",
                    "reasoning_effort": "low",
                    "stream": False,
                    "max_completion_tokens": 8192,
                },
                "assertions": [
                    {"type": "status_eq", "value": exp_status},
                    {"type": "k31_tool_finish"},
                    {"type": "tool_called", "name": tool_name},
                    {"type": "k31_tool_arguments", "name": tool_name, "required": ["expr"]},
                ],
            })
        if nc.get("include_low_nonstream_default_control", False):
            steps.append({
                "key": "dynamic_low_nonstream_default",
                "name": "动态注入工具 · 缺省 tool_choice 非流式 reasoning_effort=low 对照",
                "preserve_request_budget": True,
                "request": {
                    "messages": copy.deepcopy(base_msgs_auto),
                    "reasoning_effort": "low",
                    "stream": False,
                    "max_completion_tokens": 8192,
                },
                "assertions": [
                    {"type": "status_eq", "value": exp_status},
                    {"type": "k31_customer_auto_result", "value": auto_ans, "name": tool_name, "required": ["expr"]},
                ],
                "description": (
                    "不传 tool_choice（缺省，等价 auto）、stream=false、reasoning_effort=low、max_completion_tokens=8192，"
                    "补齐缺省 tool_choice 边界；允许合法调用 Calculator（tool_calls）或直接答出正确结果（stop），HTTP 400 或异常直接判 FAIL。"
                ),
            })
        plan["dynamic_tools"] = {
            "title": str(nc.get("title") or "动态注入工具 system.tools"),
            "icon": str(nc.get("icon") or "🧩"),
            "report_case": f"capability/{prefix}_dynamic_tools",
            "request_timeout_s": nc.get("timeout_s"),
            "enabled": nc.get("enabled", True),
            "steps": steps,
        }

    # 9. fixed_params_negative
    nc = _node_cfg(section_doc, "fixed_params_negative")
    if nc:
        rules = nc.get("rules") or {}
        budget = int(nc.get("max_completion_tokens") or 64)
        mode = _effective_mode(rules.get("mode"), strict, "enforce")
        exp_status = int(rules.get("expected_http_status", 400))
        req_allowed = bool(rules.get("require_allowed_value_in_error", True))
        probes = rules.get("probes") or [
            {"key": "neg_temperature", "parameter": "temperature", "probe_value": 0.7, "allowed": "1"},
            {"key": "neg_top_p", "parameter": "top_p", "probe_value": 0.5, "allowed": "0.95"},
            {"key": "neg_n", "parameter": "n", "probe_value": 2, "allowed": "1"},
            {"key": "neg_presence_penalty", "parameter": "presence_penalty", "probe_value": 0.5, "allowed": "0"},
            {"key": "neg_frequency_penalty", "parameter": "frequency_penalty", "probe_value": 0.5, "allowed": "0"},
        ]
        steps = []
        for p in probes:
            param = str(p["parameter"])
            pval = p["probe_value"]
            allowed = str(p["allowed"])
            steps.append({
                "key": str(p.get("key") or f"neg_{param}"),
                "name": f"{param}={pval}（固定允许 {allowed}）",
                "request": {
                    "messages": [{"role": "user", "content": "你好"}],
                    param: pval,
                    "max_completion_tokens": budget,
                },
                "assertions": [{
                    "type": "kimi_fixed_param_rejection",
                    "parameter": param,
                    "allowed": allowed,
                    "expected_status": exp_status,
                    "require_allowed_value": req_allowed,
                    "mode": mode,
                }],
            })
        plan["fixed_params_negative"] = {
            "title": str(nc.get("title") or "固定采样参数反向边界"),
            "icon": str(nc.get("icon") or "🌡️"),
            "report_case": f"capability/{prefix}_fixed_params_negative",
            "request_timeout_s": nc.get("timeout_s"),
            "enabled": nc.get("enabled", True),
            "steps": steps,
        }

    # 10. multiturn_reasoning
    nc = _node_cfg(section_doc, "multiturn_reasoning")
    if nc:
        rules = nc.get("rules") or {}
        budget = int(nc.get("max_completion_tokens") or 4096)
        exp_status = int(rules.get("expected_http_status", 200))
        n1 = str(rules.get("turn1_expected_number", "63"))
        n2 = str(rules.get("turn2_expected_number", "36"))
        steps = [
            {
                "key": "passback_turn1",
                "name": f"第 1 轮推理求解（期望 {n1}）",
                "request": {"messages": [{"role": "user", "content": TWO_DIGIT_Q1}], "max_completion_tokens": budget},
                "assertions": [{"type": "status_eq", "value": exp_status}, {"type": "k31_answer_number", "value": n1}],
            },
            {
                "key": "passback_turn2",
                "name": f"第 2 轮原样回传 reasoning_content（期望 {n2}）",
                "depends_on": [0],
                "request": {
                    "messages": [{"role": "user", "content": TWO_DIGIT_Q1}, {"$from_step": 0}, {"role": "user", "content": TWO_DIGIT_Q2}],
                    "max_completion_tokens": budget,
                },
                "assertions": [{"type": "status_eq", "value": exp_status}, {"type": "k31_answer_number", "value": n2}],
            },
        ]
        drop_mode = str(rules.get("drop_observation_mode", "info")).lower()
        if nc.get("include_drop_observation", True) and drop_mode != "off":
            steps.append({
                "key": "drop_reasoning_turn2",
                "name": "第 2 轮丢弃 reasoning_content（兼容观察 INFO）",
                "depends_on": [0],
                "request": {
                    "messages": [
                        {"role": "user", "content": TWO_DIGIT_Q1},
                        {"$from_step": 0, "drop": ["reasoning_content"]},
                        {"role": "user", "content": TWO_DIGIT_Q2},
                    ],
                    "max_completion_tokens": budget,
                },
                "assertions": [{"type": "k31_compatibility_observation"}],
            })
        plan["multiturn_reasoning"] = {
            "title": str(nc.get("title") or "多轮 reasoning_content 回传与观察"),
            "icon": str(nc.get("icon") or "🔄"),
            "report_case": f"capability/{prefix}_multiturn_reasoning",
            "request_timeout_s": nc.get("timeout_s"),
            "enabled": nc.get("enabled", True),
            "steps": steps,
        }

    # 11. multiturn_order_state (K3.1)
    nc = _node_cfg(section_doc, "multiturn_order_state")
    if nc:
        rules = nc.get("rules") or {}
        budget = int(nc.get("max_completion_tokens") or 4096)
        exp_status = int(rules.get("expected_http_status", 200))
        t1_txt = str(rules.get("turn1_expected_text", "OK"))
        t2_json = rules.get("turn2_expected_json") or {"order_id": "A-102", "amount": 108}
        exp_fr = str(rules.get("expected_finish_reason", "stop"))
        first_msg = {"role": "user", "content": "记住：订单编号A-102，原金额100元。只回复OK。"}
        plan["multiturn_order_state"] = {
            "title": str(nc.get("title") or "多轮订单状态更新"),
            "icon": str(nc.get("icon") or "📦"),
            "report_case": f"capability/{prefix}_multiturn_order_state",
            "request_timeout_s": nc.get("timeout_s"),
            "enabled": nc.get("enabled", True),
            "steps": [
                {
                    "key": "state_remember",
                    "name": "第 1 轮记住订单与金额",
                    "request": {"messages": [copy.deepcopy(first_msg)], "stream": False, "max_completion_tokens": budget},
                    "assertions": [
                        {"type": "status_eq", "value": exp_status},
                        {"type": "content_eq", "value": t1_txt},
                        {"type": "finish_reason_eq", "value": exp_fr},
                    ],
                },
                {
                    "key": "state_update",
                    "name": "第 2 轮回传并更新金额输出 JSON",
                    "depends_on": [0],
                    "request": {
                        "messages": [
                            copy.deepcopy(first_msg),
                            {"$from_step": 0},
                            {"role": "user", "content": "原金额加8元。仅输出JSON对象，恰好包含order_id和amount两个字段，使用记住的订单编号和更新后的数值金额。"},
                        ],
                        "stream": False,
                        "max_completion_tokens": budget,
                        "response_format": {"type": "json_object"},
                    },
                    "assertions": [
                        {"type": "status_eq", "value": exp_status},
                        {"type": "content_json_eq", "value": copy.deepcopy(t2_json)},
                        {"type": "finish_reason_eq", "value": exp_fr},
                    ],
                },
            ],
        }

    # 12. stop_sequence
    nc = _node_cfg(section_doc, "stop_sequence")
    if nc:
        rules = nc.get("rules") or {}
        budget = int(nc.get("max_completion_tokens") or 1024)
        stops = list(nc.get("stop_words") or ["1007"])
        forbid = str(rules.get("forbidden_text") or (stops[0] if stops else "1007"))
        exp_fr = str(rules.get("expected_finish_reason", "stop"))
        stop_prompt = str(
            nc.get("prompt")
            or "请从 1001 开始，依次逐个加 1 连续输出 15 个整数，用英文逗号分隔，直接输出不要复述题目或解释。"
        )
        stop_effort = nc.get("reasoning_effort", "low")
        stop_req: Dict[str, Any] = {
            "messages": [{"role": "user", "content": stop_prompt}],
            "stop": stops,
            "max_completion_tokens": budget,
        }
        if stop_effort:
            stop_req["reasoning_effort"] = str(stop_effort)
        plan["stop_sequence"] = {
            "title": str(nc.get("title") or "stop 停止词遵循"),
            "icon": str(nc.get("icon") or "🛑"),
            "report_case": f"capability/{prefix}_stop_sequence",
            "request_timeout_s": nc.get("timeout_s"),
            "enabled": nc.get("enabled", True),
            "steps": [{
                "key": "stop_orange",
                "name": f"stop={stops} 遵循",
                "request": stop_req,
                "assertions": [
                    {"type": "status_eq", "value": int(rules.get("expected_http_status", 200))},
                    {"type": "kimi_stop_adherence", "value": forbid, "mode": _effective_mode(rules.get("mode"), strict, "enforce")},
                    {"type": "finish_reason_eq", "value": exp_fr},
                ],
            }],
        }

    # 13. regression_budget_truncation (K3.1)
    nc = _node_cfg(section_doc, "regression_budget_truncation")
    if nc:
        rules = nc.get("rules") or {}
        budgets = [int(x) for x in (nc.get("budgets") or [1, 5, 32])]
        exp_fr = str(rules.get("expected_finish_reason", "length"))
        plan["regression_budget_truncation"] = {
            "title": str(nc.get("title") or "极小输出预算截断回归"),
            "icon": str(nc.get("icon") or "🧪"),
            "report_case": f"capability/{prefix}_regression_budget",
            "request_timeout_s": nc.get("timeout_s"),
            "enabled": nc.get("enabled", True),
            "steps": [{
                "key": f"budget_{b}",
                "name": f"max_tokens={b} 截断验证",
                "request": {
                    "messages": [{"role": "user", "content": "详细介绍太阳系的八大行星，至少写500字。"}],
                    "stream": False,
                    "max_tokens": b,
                },
                "assertions": [
                    {"type": "status_eq", "value": int(rules.get("expected_http_status", 200))},
                    {"type": "finish_reason_eq", "value": exp_fr},
                ],
            } for b in budgets],
        }

    # 14. thinking_field_compat
    nc = _node_cfg(section_doc, "thinking_field_compat")
    if nc:
        rules = nc.get("rules") or {}
        c_budget = int(nc.get("control_max_completion_tokens") or 8192)
        p_budget = int(nc.get("probe_max_tokens") or 2048)
        ctrl_txt = str(rules.get("control_expected_content", "OK"))
        obs_mode = str(rules.get("observation_mode", "info")).lower()
        steps = [{
            "key": "thinking_control",
            "name": "同入口基础正例（不携带 thinking 字段）",
            "request": {
                "messages": [{"role": "user", "content": f"只回复{ctrl_txt}。"}],
                "reasoning_effort": "low",
                "stream": False,
                "max_completion_tokens": c_budget,
            },
            "assertions": [
                {"type": "status_eq", "value": 200},
                {"type": "content_eq", "value": ctrl_txt},
                {"type": "finish_reason_eq", "value": "stop"},
            ],
        }]
        if obs_mode != "off":
            probes = (
                [("thinking_disabled_effective", "只回复OK", "只回复OK。"),
                 ("thinking_disabled_greeting", "寒暄", "你好。"),
                 ("thinking_disabled_math", "数学", "计算23乘以47，只输出结果。")]
                if is_k31
                else [("thinking_disabled_effective", "只回复OK", "只回复OK。")]
            )
            for k, nm, prm in probes:
                steps.append({
                    "key": k,
                    "name": f"thinking=disabled 兼容观察 / {nm}",
                    "depends_on": [0],
                    "request": {
                        "messages": [{"role": "user", "content": prm}],
                        "thinking": {"type": "disabled"},
                        "stream": False,
                        "max_tokens": p_budget,
                    },
                    "assertions": [{"type": "k31_compatibility_observation"}],
                })
            if nc.get("enable_invalid_value_probe") or cfg.get("thinking_invalid_value_check"):
                steps.append({
                    "key": "thinking_invalid_value",
                    "name": "thinking={type:foo} 非法值兼容观察",
                    "depends_on": [0],
                    "request": {
                        "messages": [{"role": "user", "content": "你好"}],
                        "thinking": {"type": "foo"},
                        "stream": False,
                        "max_tokens": 64,
                    },
                    "assertions": [{"type": "k31_compatibility_observation"}],
                })
        plan["thinking_field_compat"] = {
            "title": str(nc.get("title") or "不支持 thinking 字段兼容性观察"),
            "icon": str(nc.get("icon") or "🔍"),
            "report_case": f"capability/{prefix}_thinking_field_compat",
            "request_timeout_s": nc.get("timeout_s"),
            "enabled": nc.get("enabled", True),
            "observation_only": True,
            "steps": steps,
        }

    # 15. multimodal_vision_video
    nc = _node_cfg(section_doc, "multimodal_vision_video")
    if nc:
        rules = nc.get("rules") or {}
        img_budget = int(nc.get("image_max_completion_tokens") or 2048)
        vid_budget = int(nc.get("video_max_completion_tokens") or 2048)
        exp_status = int(rules.get("expected_http_status", 200))
        mm_mode = _effective_mode(rules.get("mode"), strict, "enforce")
        ocr_asset = str(nc.get("image_asset") or assets_cfg.get("vision_ocr_card") or "vision_ocr_card.png")
        cmp_a = str(nc.get("image_a_asset") or assets_cfg.get("vision_compare_a") or "vision_compare_a.png")
        cmp_b = str(nc.get("image_b_asset") or assets_cfg.get("vision_compare_b") or "vision_compare_b.png")
        vid_asset = str(nc.get("video_asset") or assets_cfg.get("video_sample") or "video_sample.mp4")
        steps = []
        if nc.get("enable_single_image", True):
            steps.append({
                "key": "multimodal_single_image_ocr",
                "name": "单图 OCR 与视觉计数（image_url）",
                "request": {
                    "messages": [{
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": f"{{{{asset:{ocr_asset}}}}}"}},
                            {"type": "text", "text": "请观察图片，准确回答：1) 蓝色横幅中的四位数字代码是多少？2) 下方共有几个红色方块？请清晰写出代码数字与方块数量。"},
                        ],
                    }],
                    "stream": False,
                    "max_completion_tokens": img_budget,
                },
                "assertions": [
                    {"type": "status_eq", "value": exp_status},
                    {"type": "content_contains_all", "tokens": list(rules.get("single_image_required_tokens") or ["7394", "3"]), "mode": mm_mode},
                ],
            })
        if nc.get("enable_multi_image", True):
            steps.append({
                "key": "multimodal_multi_image_compare",
                "name": "多图对比推理（多张 image_url）",
                "request": {
                    "messages": [{
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": f"{{{{asset:{cmp_a}}}}}"}},
                            {"type": "image_url", "image_url": {"url": f"{{{{asset:{cmp_b}}}}}"}},
                            {"type": "text", "text": "请对比两张图片中的商品卡片，回答：图 1（ITEM A）和图 2（ITEM B）的 PRICE 价格分别是多少？哪一项价格更高？请明确写出两个价格数字与更高项的标签。"},
                        ],
                    }],
                    "stream": False,
                    "max_completion_tokens": img_budget,
                },
                "assertions": [
                    {"type": "status_eq", "value": exp_status},
                    {"type": "content_contains_all", "tokens": list(rules.get("multi_image_required_tokens") or ["120", "350", "B"]), "mode": mm_mode},
                ],
            })
        if nc.get("enable_video", True):
            kws = list(rules.get("video_any_keywords") or ["火车", "纸板", "城市", "灯光"])
            steps.append({
                "key": "video_six_dim",
                "name": "视频内容六维总结（video_url）",
                "request": {
                    "messages": [
                        {"role": "system", "content": "你是一个视频内容理解助手，请准确识别视频中的场景、人物、动作、文字和关键信息。"},
                        {
                            "role": "user",
                            "content": [
                                {"type": "video_url", "video_url": {"url": f"{{{{asset:{vid_asset}}}}}"}},
                                {"type": "text", "text": "请识别并总结这个视频的内容，包括：1. 视频主题；2. 主要场景；3. 人物/物体；4. 关键动作；5. 视频中出现的文字；6. 可能的时间线。"},
                            ],
                        },
                    ],
                    "max_completion_tokens": vid_budget,
                },
                "assertions": [
                    {"type": "status_eq", "value": exp_status},
                    {"type": "content_nonempty"},
                    {"type": "any_of", "any": [{"type": "content_contains", "value": v} for v in kws]},
                ],
            })
        plan["multimodal_vision_video"] = {
            "title": str(nc.get("title") or "原生多模态理解（图像 + 视频）"),
            "icon": str(nc.get("icon") or "🎬"),
            "report_case": f"capability/{prefix}_multimodal_vision_video",
            "request_timeout_s": nc.get("timeout_s") or 600,
            "enabled": nc.get("enabled", True),
            "steps": steps,
        }

    # Preserve configured enabled_nodes order
    ordered_keys = list(ex.get("enabled_nodes") or []) + [k for k in plan if k not in (ex.get("enabled_nodes") or [])]
    return {k: plan[k] for k in ordered_keys if k in plan}


def resolve_asset_url(token_value: str, cfg: Dict[str, Any], here: str) -> str:
    """Resolve `{{asset:...}}` using shared offline multimodal asset helper."""
    m = re.fullmatch(r"\{\{asset:(.+?)\}\}", token_value)
    if not m:
        return token_value
    name = m.group(1)
    if name.endswith(".mp4") and cfg.get("video_path"):
        name = str(cfg["video_path"])
    return MA.asset_data_url(name, extra_search_dirs=[cfg.get("_config_dir") or "", here])
