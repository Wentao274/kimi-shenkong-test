"""Cache-parameter rejection probes with a matching valid control.

Only one cache parameter changes per negative request. Configured rejection
HTTP statuses (default 400) are expected contract results, not transport failures.
All test values and judgment rules are configurable via
config/protocol_thinking_config.yaml (cache_ttl section).
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import time

if __package__:
    from .pcc_cache_ttl import (
        analyze_cache_response,
        resolve_vendor_profile,
        _node_def,
        _node_cfg,
        _node_rules,
        _protocol_controls,
        _vendor_allowed,
    )
else:
    from pcc_cache_ttl import (
        analyze_cache_response,
        resolve_vendor_profile,
        _node_def,
        _node_cfg,
        _node_rules,
        _protocol_controls,
        _vendor_allowed,
    )

REFERENCES = {
    "chat": "https://platform.kimi.com/docs/api/chat",
    "messages": "https://platform.kimi.com/docs/api/messages",
    "responses": "https://platform.kimi.com/docs/api/responses",
}
ERROR_REFERENCE = "https://www.kimi.com/en/help/kimi-api/api-error-codes"
CONTROL_MODE = "cache_control_valid"
CONTROL_MODE_1H = "cache_control_valid_1h"
CONTROL_MODES = (CONTROL_MODE, CONTROL_MODE_1H)
LABELS = {
    CONTROL_MODE: "合法缓存参数对照（5m）",
    CONTROL_MODE_1H: "合法缓存参数对照（1h）",
    "invalid_cache_type": "非法缓存类型 readonly",
    "invalid_cache_mode": "非法缓存模式 ephemeral",
    "invalid_cache_ttl": "非法 TTL 30M",
}


def modes_for(protocol, *, include_1h_control=False):
    if protocol not in REFERENCES:
        raise ValueError("缓存非法参数校验仅支持 Chat / Messages / Responses")
    invalid_first = "invalid_cache_type" if protocol == "messages" else "invalid_cache_mode"
    if include_1h_control:
        return [CONTROL_MODE, invalid_first, CONTROL_MODE_1H, "invalid_cache_ttl"]
    return [CONTROL_MODE, invalid_first, "invalid_cache_ttl"]


def ordered_modes(protocol, modes, *, require_control=True, include_1h_control=False):
    requested = list(modes)
    use_1h = bool(include_1h_control) or (CONTROL_MODE_1H in requested)
    allowed = modes_for(protocol, include_1h_control=use_1h)
    if set(requested) - set(allowed):
        raise ValueError("当前协议不支持所选非法缓存参数用例")
    if not requested:
        return []
    need_5m_ctrl = require_control and any(m != CONTROL_MODE_1H for m in requested)
    need_1h_ctrl = use_1h and require_control and ("invalid_cache_ttl" in requested or CONTROL_MODE_1H in requested)
    if use_1h and set(requested) == {"invalid_cache_ttl"}:
        need_5m_ctrl = False
    return [
        mode for mode in allowed
        if mode in requested
        or (mode == CONTROL_MODE and need_5m_ctrl)
        or (mode == CONTROL_MODE_1H and need_1h_ctrl)
    ]


def _effective_field_mode(cfg, rules):
    if cfg.get("_cli_require_field_name") is True:
        return "enforce"
    mode = rules.get("field_name_check_mode")
    if isinstance(mode, str) and mode.strip():
        return mode.strip().lower()
    default_mode = cfg.get("default_field_name_check_mode")
    if isinstance(default_mode, str) and default_mode.strip().lower() in ("off", "info"):
        return default_mode.strip().lower()
    if cfg.get("cache_validation_require_field_name") is True:
        return "enforce"
    if isinstance(default_mode, str) and default_mode.strip():
        return default_mode.strip().lower()
    return "warn"


def _pctrl(cfg, protocol):
    ctrls = _protocol_controls(cfg)
    p = ctrls.get(protocol)
    return p if isinstance(p, dict) else {}


def _clean_cache_markers(value):
    if isinstance(value, dict):
        return {key: _clean_cache_markers(child) for key, child in value.items()
                if key not in {"cache_control", "prompt_cache_options", "prompt_cache_breakpoint",
                               "prompt_cache_key", "prompt_cache_retention"}}
    if isinstance(value, list):
        return [_clean_cache_markers(child) for child in value]
    return value


def request_body(pcc, cfg, protocol, mode, nkey=None):
    if mode not in modes_for(protocol, include_1h_control=True):
        raise ValueError("非法缓存参数用例与协议不匹配")
    ncfg = _node_cfg(cfg, nkey)
    ctrls = _protocol_controls(cfg)
    pctrl = _pctrl(cfg, protocol)
    prompt_text = ctrls.get("validation_user_prompt") or "只回复 OK。"
    message = [{"role": "user", "content": prompt_text}]
    budget = ncfg.get("max_output_tokens") or cfg.get("cache_validation_max_output_tokens", 256)
    valid_ttl = (
        (pctrl.get("control_valid_ttl_1h") or "1h")
        if mode == CONTROL_MODE_1H
        else (pctrl.get("control_valid_ttl") or "5m")
    )
    if protocol == "chat":
        payload = {"model": cfg["model_id"], "max_completion_tokens": budget,
                   "stream": False, "messages": message}
        key = pctrl.get("control_field") or "prompt_cache_options"
        control = copy.deepcopy(pctrl.get("valid_control") or {"mode": "implicit"})
        control["ttl"] = valid_ttl
    elif protocol == "messages":
        payload = {"model": cfg["model_id"], "max_tokens": budget, "stream": False, "messages": message}
        key = pctrl.get("control_field") or "cache_control"
        control = copy.deepcopy(pctrl.get("valid_control") or {"type": "ephemeral"})
        control["ttl"] = valid_ttl
    else:
        payload = {"model": cfg["model_id"], "max_output_tokens": budget, "stream": False,
                   "store": False, "input": message}
        key = pctrl.get("control_field") or "prompt_cache_options"
        control = copy.deepcopy(pctrl.get("valid_control") or {"mode": "implicit"})
        control["ttl"] = valid_ttl
    body = _clean_cache_markers(pcc.PC.prepare_payload(cfg, protocol, payload))
    for name in ("tools", "tool_choice", "parallel_tool_calls", "response_format", "text",
                 "system", "instructions", "stream_options", "max_completion_tokens"):
        body.pop(name, None)
    if protocol == "chat":
        for name in ("max_tokens", "max_output_tokens", "input", "store"):
            body.pop(name, None)
        body.update(messages=message, stream=False, max_completion_tokens=budget)
    elif protocol == "messages":
        body.pop("max_output_tokens", None)
        body.pop("input", None)
    else:
        body.pop("max_tokens", None)
        body.pop("messages", None)
    if mode == "invalid_cache_type":
        control["type"] = pctrl.get("invalid_type_value") or "readonly"
    elif mode == "invalid_cache_mode":
        control["mode"] = pctrl.get("invalid_mode_value") or "ephemeral"
    elif mode == "invalid_cache_ttl":
        control["ttl"] = pctrl.get("invalid_ttl_value") or "30M"
    body[key] = control
    return body


def target_for(protocol, mode, cfg=None):
    if mode in CONTROL_MODES:
        return None, None
    pctrl = _pctrl(cfg or {}, protocol)
    parent = pctrl.get("control_field") or ("cache_control" if protocol == "messages" else "prompt_cache_options")
    field = "ttl" if mode == "invalid_cache_ttl" else "type" if protocol == "messages" else "mode"
    if field == "ttl":
        val = pctrl.get("invalid_ttl_value") or "30M"
    elif field == "type":
        val = pctrl.get("invalid_type_value") or "readonly"
    else:
        val = pctrl.get("invalid_mode_value") or "ephemeral"
    return parent + "." + field, val


def _label_for(protocol, mode, cfg=None):
    if mode in CONTROL_MODES:
        return LABELS[mode]
    _, val = target_for(protocol, mode, cfg)
    if mode == "invalid_cache_type":
        return f"非法缓存类型 {val}"
    if mode == "invalid_cache_mode":
        return f"非法缓存模式 {val}"
    if mode == "invalid_cache_ttl":
        return f"非法 TTL {val}"
    return LABELS.get(mode, mode)


def _check(name, ok, detail, reason=None, status=None):
    result = {"name": name, "ok": ok, "detail": detail, "reason": reason}
    if status:
        result["evidence_status"] = status
    return result


def _parse_error(pcc, raw):
    def unique_fields(pairs):
        value = {}
        for key, child in pairs:
            if key in value:
                raise ValueError("重复的 JSON 字段使错误响应不明确")
            value[key] = child
        return value

    try:
        value = pcc._load_json(raw)
        json.loads(raw, object_pairs_hook=unique_fields)
    except (TypeError, ValueError, RecursionError):
        return None, "响应体不是完整、合法的 JSON"
    error = value.get("error") if isinstance(value, dict) else None
    if not isinstance(error, dict):
        return error, "响应缺少结构化 error 对象"
    if not isinstance(error.get("message"), str) or not error["message"].strip():
        return error, "error.message 必须为非空字符串"
    return error, None


def _field_observation(error, target):
    """Inspect error locations, never the unrelated error.type classifier."""
    reported = {}
    if isinstance(error, dict):
        for key in ("param", "field", "parameter", "path"):
            value = error.get(key)
            if value is not None and value != "":
                reported[key] = value
    parent, leaf = target.rsplit(".", 1)
    states = []
    for value in reported.values():
        if isinstance(value, list) and all(isinstance(part, str) for part in value):
            value = ".".join(value)
        if not isinstance(value, str):
            states.append(False)
            continue
        path = re.sub(r"[^a-z0-9_]+", ".", value.lower()).strip(".")
        if path == leaf or path == target or path.endswith("." + target):
            states.append(True)
        elif path == parent or path.endswith("." + parent):
            states.append(None)  # Container-only location does not identify the field.
        else:
            states.append(False)
    explicit_mismatch = False in states
    message = error.get("message", "") if isinstance(error, dict) else ""

    def mentions(name):
        return isinstance(message, str) and re.search(
            r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", message, re.I)

    message_match = bool(mentions(parent) and mentions(leaf))
    identified = not explicit_mismatch and (True in states or message_match)
    return {"reported_fields": reported, "explicit_field_mismatch": explicit_mismatch,
            "target_field_identified": identified, "message_mentions_target": message_match}


def _runtime_failure(record, error_object=None):
    code = record.get("http_status")
    if record.get("error_kind") or record.get("error"):
        return True
    if code is None or code in (401, 403, 404, 408, 429) or (isinstance(code, int) and code >= 500):
        return True
    if isinstance(error_object, dict):
        return error_object.get("type") in {"authentication_error", "permission_error", "rate_limit_error",
                                             "server_error", "overloaded_error"}
    return False


def evaluate(pcc, cfg, protocol, record, nkey=None):
    nrules = _node_rules(cfg, nkey)
    mode, code = record["mode"], record.get("http_status")
    target, invalid = target_for(protocol, mode, cfg)
    expected_control = list(nrules.get("expected_control_status") or [200])
    expected_reject = list(nrules.get("expected_reject_status") or [400])
    expected_list = expected_control if mode in CONTROL_MODES else expected_reject
    expected = expected_list[0] if len(expected_list) == 1 else expected_list
    field_mode = _effective_field_mode(cfg, nrules)
    error_body_mode = str(nrules.get("error_body_check_mode") or "enforce").lower()
    fail_on_wrong_field = bool(nrules.get("fail_on_explicit_wrong_field", True))
    body = record.get("request_body")
    pctrl = _pctrl(cfg, protocol)
    ctrl_key = pctrl.get("control_field") or ("cache_control" if protocol == "messages" else "prompt_cache_options")
    control_keys = tuple(dict.fromkeys(("cache_control", "prompt_cache_options", ctrl_key)))
    use_1h_ctrl = bool(nrules.get("include_1h_control", False)) and mode in (CONTROL_MODE_1H, "invalid_cache_ttl")
    ctrl_mode_ref = CONTROL_MODE_1H if use_1h_ctrl else CONTROL_MODE
    evidence = {"probe_kind": "cache_parameter_validation", "control_case": pcc.PROTO_SHORT[protocol] + "_" + ctrl_mode_ref,
                "target_parameter": target, "invalid_value": invalid, "expected_http_status": expected,
                "actual_http_status": code,
                "request_controls": {key: copy.deepcopy(body[key]) for key in control_keys
                                     if isinstance(body, dict) and key in body},
                "request_body_sha256": hashlib.sha256(pcc.encode_body(body)).hexdigest() if body is not None else None,
                "response_error": None, "error_field_required": field_mode == "enforce",
                "field_name_check_mode": field_mode}
    checks = []
    error_object, error_shape = _parse_error(pcc, record.get("response_body") or "") if code not in expected_control else (None, None)
    runtime = _runtime_failure(record, error_object)
    if runtime:
        detail = record.get("error") or f"HTTP {code}：运行/接入错误，不能据此判断参数拒绝能力"
        checks.append(_check("请求执行完成", False, detail, "validation_operational_error", "ERROR"))
        evidence["response_error"] = error_object
        return checks, evidence, True, detail
    status_matched = code in expected_list
    exp_text = f"HTTP {expected_list[0]}" if len(expected_list) == 1 else f"HTTP {expected_list}"
    checks.append(_check("HTTP 状态符合预期", status_matched,
                         f"期望 {exp_text}；实际 HTTP {code}",
                         "invalid_cache_parameter_accepted" if mode not in CONTROL_MODES and code in expected_control else "validation_http_status_mismatch"))
    if mode in CONTROL_MODES:
        if status_matched:
            analysis, budget = analyze_cache_response(pcc, protocol, False, record.get("response_body") or "")
            record.update(analysis=analysis, text=analysis["text"], usage=analysis["usage"],
                          stop_reason=analysis["stop_reason"], protocol_error=analysis["error"])
            checks.append(_check("合法参数对照协议结构", analysis["structure_ok"],
                                 analysis["error"] or ("合法生成预算终态；参数已接受" if budget else f"HTTP {code}，协议结构正确"),
                                 "validation_control_protocol_invalid"))
            evidence["control_generation_budget_limited"] = budget
        else:
            evidence["response_error"] = error_object
    else:
        evidence["response_error"] = error_object
        if status_matched:
            if error_body_mode != "off":
                eb_ok = (error_shape is None) if error_body_mode == "enforce" else (True if error_shape is None else None)
                checks.append(_check("结构化参数错误响应", eb_ok,
                                     error_shape or "error 对象与非空 message 已返回", "validation_error_body_invalid"))
            if error_shape is None and field_mode != "off":
                field = _field_observation(error_object, target)
                evidence.update(field)
                require = field_mode == "enforce"
                if field["explicit_field_mismatch"]:
                    ok = False if fail_on_wrong_field else (None if field_mode in ("warn", "info") else False)
                    status_tag = "FAIL" if ok is False else ("WARN" if field_mode == "warn" else "INFO")
                    reason = "validation_wrong_error_field"
                    detail = "错误明确指向其他字段，不能归因为目标参数被正确拒绝"
                elif field["target_field_identified"]:
                    ok = True
                    status_tag = "PASS"
                    reason = None
                    detail = "错误已定位到被修改字段"
                elif require:
                    ok = False
                    status_tag = "FAIL"
                    reason = "validation_error_field_missing"
                    detail = "参数已拒绝，但未满足显式启用的严格字段定位要求"
                elif field_mode == "info":
                    ok = None
                    status_tag = "INFO"
                    reason = "validation_error_field_missing"
                    detail = "参数已拒绝；错误未指出具体字段（配置为 info 仅观察）"
                else:
                    ok = None
                    status_tag = "WARN"
                    reason = "validation_error_field_missing"
                    detail = "参数已拒绝；错误未指出具体字段，仅作 WARN 提示，不影响参数拒绝判定"
                checks.append(_check("错误定位到被修改字段", ok,
                                     f"目标 {target}；显式定位={field['reported_fields']!r}；message 提及目标={field['message_mentions_target']}；" + detail,
                                     reason, status_tag))
        elif code in expected_control:
            analysis, _ = analyze_cache_response(pcc, protocol, False, record.get("response_body") or "")
            record.update(analysis=analysis, text=analysis["text"], usage=analysis["usage"],
                          stop_reason=analysis["stop_reason"], protocol_error=analysis["error"])
    failures = [check["detail"] for check in checks if check["ok"] is False]
    return checks, evidence, False, "；".join(failures) or None


def _tokens(pcc, protocol, usage, cfg):
    safe = copy.deepcopy(usage) if isinstance(usage, dict) else {}
    if protocol == "responses" and not isinstance(safe.get("input_tokens_details"), dict):
        safe["input_tokens_details"] = {}
    result = pcc.token_metrics(protocol, safe, cfg)
    result["raw_usage"] = copy.deepcopy(usage)
    return result


def run(pcc, nkey, cfg, modes, dry_run=False):
    node = _node_def(pcc, nkey)
    nrules = _node_rules(cfg, nkey)
    protocol = node["protocol"]
    require_control = bool(nrules.get("require_valid_control", True))
    include_1h = bool(nrules.get("include_1h_control", False)) or (CONTROL_MODE_1H in modes)
    modes = ordered_modes(protocol, modes, require_control=require_control, include_1h_control=include_1h)
    url, headers = pcc.endpoint(cfg, protocol), pcc.headers(cfg, protocol)
    records, logs = [], []
    started_at, started = pcc.now_iso(), time.perf_counter()
    cfg["_active_node"] = (nkey, records, logs, started_at, started)
    allowed, deny_reason = _vendor_allowed(pcc, cfg)
    if allowed:
        vkey, vprof = resolve_vendor_profile(pcc, cfg)
        if vprof.get("supports_validation") is False:
            allowed = False
            deny_reason = (
                f"当前通道匹配厂商档位【{vprof.get('label', vkey)}】（隐式自动缓存），"
                "官方无显式 TTL 非法参数 400 拒绝契约，自动跳过（如需强制测显式契约请设 cache_ttl.execution.vendor_profile: kimi）"
            )
    expected_control = list(nrules.get("expected_control_status") or [200])
    expected_reject = list(nrules.get("expected_reject_status") or [400])
    control_passed_5m = (not require_control) or (CONTROL_MODE not in modes)
    control_passed_1h = (not require_control) or (CONTROL_MODE_1H not in modes)
    for mode in modes:
        session_key = f"{nkey}-{mode}"
        req_hdrs = pcc.headers(cfg, protocol, session_id=session_key, req_id=session_key)
        body = request_body(pcc, cfg, protocol, mode, nkey=nkey)
        target, invalid = target_for(protocol, mode, cfg)
        is_control = mode in CONTROL_MODES
        uses_1h_gate = (mode == "invalid_cache_ttl") and (CONTROL_MODE_1H in modes)
        ctrl_mode_ref = CONTROL_MODE_1H if (mode == CONTROL_MODE_1H or uses_1h_gate) else CONTROL_MODE
        active_control_passed = control_passed_1h if uses_1h_gate else control_passed_5m
        exp_status_list = expected_control if is_control else expected_reject
        exp_status = exp_status_list[0] if len(exp_status_list) == 1 else exp_status_list
        record = {"seq": len(records) + 1, "case": pcc.case_key(node, mode), "mode": mode, "round": 1,
                  "stream": False, "status": "prepared", "sent": False, "method": "POST", "url": url,
                  "request_headers": pcc.masked_headers(req_hdrs, cfg["api_key"]), "request_body": body,
                  "http_status": None, "latency_ms": None, "ttfb_ms": None, "ttft_ms": None, "request_id": "",
                  "response_headers": {}, "response_body": "", "text": "", "usage": {}, "stop_reason": None,
                  "tokens": pcc.token_metrics(protocol, {}), "error": None, "protocol_error": None, "analysis": None,
                  "cache_validation": True, "expected_http_status": exp_status,
                  "validation_runtime_error": False, "validation_checks": [],
                  "validation_evidence": {"target_parameter": target,
                                          "invalid_value": invalid,
                                          "control_case": pcc.case_key(node, ctrl_mode_ref),
                                          "control_passed": active_control_passed}}
        records.append(record)
        unavailable = (cfg.get("_protocol_unavailable") or {}).get(protocol)
        if not allowed:
            record.update(status="skipped", request_body=None, error=deny_reason)
        elif unavailable or (require_control and not is_control and not active_control_passed and not dry_run):
            block_msg = (
                "合法 1h 参数对照未通过，不能将其他失败归因于非法 TTL，未发送"
                if uses_1h_gate
                else "合法参数对照未通过，不能将其他失败归因于非法缓存参数，未发送"
            )
            record.update(status="blocked", request_body=None, error=unavailable or block_msg)
        if record["status"] != "prepared":
            print(f"    [{record['case']}] {pcc.request_verdict(record)}（{record['error']}）", flush=True)
            if not dry_run:
                pcc._save_request(cfg, nkey, record)
            continue
        if dry_run:
            print(f"\n  --- [{node['id']} / {record['case']}] POST {url}；期望 HTTP {record['expected_http_status']}")
            print("  headers:", json.dumps(record["request_headers"], ensure_ascii=False))
            print("  body:", json.dumps(body, ensure_ascii=False))
            continue
        pcc._send_request(cfg, nkey, record, req_hdrs, copy.deepcopy(body))
        checks, evidence, runtime, error = evaluate(pcc, cfg, protocol, record, nkey=nkey)
        record.update(validation_checks=checks, validation_evidence={**evidence, "control_passed": active_control_passed},
                      validation_runtime_error=runtime, error=error,
                      status="passed" if not error else "failed")
        record["tokens"] = _tokens(pcc, protocol, record["usage"], cfg)
        if mode == CONTROL_MODE:
            control_passed_5m = record["status"] == "passed"
            record["validation_evidence"]["control_passed"] = control_passed_5m
        elif mode == CONTROL_MODE_1H:
            control_passed_1h = record["status"] == "passed"
            record["validation_evidence"]["control_passed"] = control_passed_1h
        logs.append(f"{record['case']}：期望 HTTP {record['expected_http_status']}，实际 {record['http_status']}；{pcc.request_verdict(record)}"
                    + (f"；{error}" if error else ""))
        print("    " + logs[-1], flush=True)
        pcc._save_request(cfg, nkey, record)
    if dry_run:
        return None
    return pcc.finish_evidence(judge(pcc, node, nkey, cfg, modes, records, logs, url, started_at,
                                     time.perf_counter() - started), cfg)


def _validation_dimensions(checks, state, mode):
    """Keep rejection evidence separate from the optional location requirement."""
    location = next((check for check in checks if check["name"] == "错误定位到被修改字段"), None)
    location_state = (location.get("evidence_status") or
                      ("PASS" if location["ok"] else "FAIL" if location["ok"] is False else "WARN")) if location else "INFO"
    if mode in CONTROL_MODES:
        rejection_state = "INFO"
    elif state in ("ERROR", "BLOCKED", "SKIP"):
        rejection_state = state
    else:
        functional_failures = [check for check in checks if check["ok"] is False
                               and check.get("reason") != "validation_error_field_missing"]
        rejection_state = "FAIL" if functional_failures else "PASS"
    return {"parameter_rejection": rejection_state, "error_field_location": location_state}


def _dimension_status(states):
    states = list(states)
    return next((status for status in ("ERROR", "FAIL", "BLOCKED", "WARN", "PASS", "INFO", "SKIP")
                 if status in states), "INFO")


def judge(pcc, node, nkey, cfg, modes, records, logs, url, started_at, elapsed):
    ncfg = _node_cfg(cfg, nkey)
    nrules = _node_rules(cfg, nkey)
    require_control = bool(nrules.get("require_valid_control", True))
    include_1h = bool(nrules.get("include_1h_control", False)) or (CONTROL_MODE_1H in modes)
    modes = ordered_modes(node["protocol"], modes, require_control=require_control, include_1h_control=include_1h)
    cases = []
    for mode in modes:
        rows = [record for record in records if record["mode"] == mode]
        checks = []
        if rows and all(record["status"] == "skipped" for record in rows):
            state, ok = "SKIP", None
            checks.append(_check("适用契约", None, rows[0].get("error") or "未满足运行前置，未发送请求"))
        elif rows and all(record["status"] == "blocked" for record in rows):
            state, ok = "BLOCKED", False
            checks.append(_check("合法参数对照与接入前置", None, rows[0].get("error") or "未发送请求", status="BLOCKED"))
        else:
            checks.append(_check("请求证据齐全", len(rows) == 1 and rows[0].get("sent", False),
                                 f"已记录 {len(rows)} 次请求；实际发送 {sum(bool(row.get('sent')) for row in rows)} 次", "validation_request_missing"))
            for record in rows:
                record["cache_validation"] = True
                if record.get("validation_checks"):
                    checks.extend(record["validation_checks"])
                else:
                    checks.append(_check("请求完成", False, record.get("error") or "请求未完成", "request_failed"))
            operational = any(record.get("validation_runtime_error") or record.get("status") == "interrupted"
                              or record.get("error_kind") in ("runtime_error", "interrupted") for record in rows)
            ok = bool(rows) and all(check["ok"] is not False for check in checks)
            state = "ERROR" if operational else "PASS" if ok else "FAIL"
        reasons = sorted({check["reason"] for check in checks if check["ok"] is False and check.get("reason")})
        label = _label_for(node["protocol"], mode, cfg)
        name = node["title"] + " · " + label
        dimensions = _validation_dimensions(checks, state, mode)
        warnings = [check for check in checks if check.get("evidence_status") == "WARN"]
        summary = label + "：" + state
        if mode not in CONTROL_MODES:
            summary += ("；参数拒绝 " + dimensions["parameter_rejection"]
                        + "；错误字段定位 " + dimensions["error_field_location"])
            if "validation_error_field_missing" in reasons:
                summary += "（严格字段定位要求未满足）"
        cases.append({"key": pcc.case_key(node, mode), "mode": mode, "name": name, "ok": ok,
                      "evidence_status": state, "summary": summary + ("；" + ", ".join(reasons) if reasons else ""),
                      "validation_dimensions": dimensions, "warning_count": len(warnings),
                      "checks": checks, "metrics": None, "reasons": reasons})
    counted = [case for case in cases if case["ok"] is not None]
    state = pcc.EV.aggregate(pcc.EV.status(case) for case in cases) if cases else "BLOCKED"
    ok = all(case["ok"] for case in counted) if counted else None if cases else False
    negatives = [case for case in cases if case["mode"] not in CONTROL_MODES]
    controls = [case for case in cases if case["mode"] in CONTROL_MODES]
    controls_ok = (not require_control) or (bool(controls) and all(case["evidence_status"] == "PASS" for case in controls))
    verified = (bool(negatives) and controls_ok
                and all(case["validation_dimensions"]["parameter_rejection"] == "PASS" for case in negatives))
    dimensions = {name: _dimension_status(case["validation_dimensions"][name] for case in negatives)
                  for name in ("parameter_rejection", "error_field_location")}
    warning_count = sum(case["warning_count"] for case in cases)
    exp_reject = list(nrules.get("expected_reject_status") or [400])
    conclusion = (f"非法缓存参数按预期返回 HTTP {exp_reject} 与结构化错误" if verified else
                  "仅完成合法参数对照，未执行非法参数检查" if ok and not negatives else
                  "未满足运行前置，已跳过" if ok is None else
                  "非法缓存参数校验未全部通过；合法对照失败时负向请求阻断，运行错误单列")
    if negatives:
        conclusion += ("；参数拒绝 " + dimensions["parameter_rejection"]
                       + "；错误字段定位 " + dimensions["error_field_location"])
    if warning_count:
        conclusion += f"（{warning_count} 项 WARN，仅提示，不影响参数拒绝判定）"
    elif verified and dimensions["error_field_location"] == "FAIL":
        conclusion += "（严格字段定位要求未满足）"
    logs.append(conclusion)
    parameters = pcc.parameters(cfg, node)
    parameters.update({
        "cache_validation_max_output_tokens": ncfg.get("max_output_tokens") or cfg.get("cache_validation_max_output_tokens", 256),
        "field_name_check_mode": _effective_field_mode(cfg, nrules),
        "cache_validation_require_field_name": _effective_field_mode(cfg, nrules) == "enforce",
        "official_reference": REFERENCES[node["protocol"]], "error_reference": ERROR_REFERENCE,
        "valid_control_required": require_control,
        "rules": copy.deepcopy(nrules),
    })
    return {"node": nkey, "id": node["id"], "title": node["title"], "icon": node["icon"],
            "protocol": node["protocol"], "url": url, "report_status_source": "缓存参数契约与负向校验规则",
            "report_status": node.get("report_status", "新增"), "ok": ok, "evidence_status": state,
            "summary": {"ok": ok, "conclusion": conclusion, "negative_validation_verified": verified,
                        "validation_dimensions": dimensions, "warning_count": warning_count,
                        "cases": {case["key"]: case["ok"] for case in cases}},
            "cases": cases, "records": records, "logs": logs, "started_at": started_at, "ended_at": pcc.now_iso(),
            "elapsed_s": elapsed, "pass_n": sum(bool(case["ok"]) for case in cases), "total_n": len(counted),
            "parameters": parameters}
