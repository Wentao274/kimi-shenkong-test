"""Protocol tool-choice boundary probes for Messages (/v1/messages) and Responses (/v1/responses).

Covers Kimi K3/K3.1 official tool-choice contracts:
- Messages (`protocol_kimi_messages_tools`, 8 checks):
  1. tool_force_any: tool_choice={type: any} -> HTTP 200 + tool_use(zqx_lookup_receipt, key=LCM-42)
  2. tool_result_roundtrip: tool_result passback with tool_choice={type: none} -> HTTP 200 + receipt reply
  3. tool_choice_none: tool_choice={type: none} -> HTTP 200 + text only, no tool_use
  4. tool_choice_invalid: tool_choice={type: zqx_bogus_choice} -> HTTP 400 + structured error
  5. tool_specified_thinking_on: tool_choice={type: tool, name:...} + thinking=enabled -> HTTP 400
  6. tool_specified_thinking_off: tool_choice={type: tool, name:...} + thinking=disabled -> HTTP 200 + tool_use + thinking closed
  7. tool_choice_auto: tool_choice={type: auto} -> HTTP 200 + valid tool_use or text
  8. tool_choice_default: omitted tool_choice -> HTTP 200 + valid tool_use or text
- Responses (`protocol_kimi_responses_tools`, 7 checks):
  1. tool_choice_required_reject: tool_choice="required" -> HTTP 400 (unsupported on Kimi official Responses)
  2. tool_choice_none_reject: tool_choice="none" -> HTTP 400 (unsupported on Kimi official Responses)
  3. tool_choice_invalid: tool_choice={type: zqx_bogus_choice} -> HTTP 400
  4. tool_specified_thinking_on: tool_choice={type: function, name:...} + thinking=enabled -> HTTP 400
  5. tool_specified_thinking_off_reject: tool_choice={type: function, name:...} + thinking=disabled -> HTTP 400
  6. tool_choice_auto: tool_choice="auto" -> HTTP 200 + valid function_call or text
  7. tool_choice_default: omitted tool_choice -> HTTP 200 + valid function_call or text

Scoped by `applicable_vendors` (default `["kimi"]`) in config/protocol_thinking_config.yaml;
non-matching vendors cleanly SKIP with zero requests.
"""
from __future__ import annotations

import copy
import json
import time
import uuid

DEFAULT_TOOL_NAME = "zqx_lookup_receipt"
DEFAULT_KEY_VALUE = "LCM-42"
DEFAULT_INVALID_CHOICE_TYPE = "zqx_bogus_choice"

MSG_MODES = [
    "tool_force_any",
    "tool_result_roundtrip",
    "tool_choice_none",
    "tool_choice_invalid",
    "tool_specified_thinking_on",
    "tool_specified_thinking_off",
    "tool_choice_auto",
    "tool_choice_default",
]

RESP_MODES = [
    "tool_choice_required_reject",
    "tool_choice_none_reject",
    "tool_choice_invalid",
    "tool_specified_thinking_on",
    "tool_specified_thinking_off_reject",
    "tool_choice_auto",
    "tool_choice_default",
]

LABELS = {
    "tool_force_any": "强制工具调用及参数结构（tool_choice=any）",
    "tool_result_roundtrip": "工具结果回传与最终回答（tool_result + none）",
    "tool_choice_none": "禁止工具调用对照（tool_choice=none）",
    "tool_choice_invalid": "非法工具选择参数（400 拒绝）",
    "tool_specified_thinking_on": "指定函数选择 + 思考开启（单工具 400 拒绝）",
    "tool_specified_thinking_off": "指定函数选择 + 思考关闭（单工具 200 且关闭思考）",
    "tool_choice_required_reject": "tool_choice=required 拒绝对照（官号不支持 400）",
    "tool_choice_none_reject": "tool_choice=none 拒绝对照（官号不支持 400）",
    "tool_specified_thinking_off_reject": "指定函数选择 + thinking.type=disabled（单工具官号拒绝 400）",
    "tool_choice_auto": "自动选择工具（tool_choice=auto）",
    "tool_choice_default": "缺省工具选择（省略 tool_choice）",
}

NEGATIVE_MODES = {
    "messages": {"tool_choice_invalid", "tool_specified_thinking_on"},
    "responses": {
        "tool_choice_required_reject",
        "tool_choice_none_reject",
        "tool_choice_invalid",
        "tool_specified_thinking_on",
        "tool_specified_thinking_off_reject",
    },
}

DEFAULT_PROMPTS = {
    "force_call": "必须调用 {tool_name}，key 为 {key_value}。收到工具结果后只回复 receipt 的值。",
    "no_tool": "只回复 OK，不要调用任何工具。",
    "invalid_choice": "只回复 OK。",
    "specified_tool": "请查询 key={key_value} 的回执，按工具选择参数响应。",
    "auto_choice": "请按需要自行决定是否调用工具；可以直接回复 OK，也可以查询 key={key_value}。",
    "instructions": "请简洁回答。",
}


def modes_for(protocol, cfg=None, nkey=None):
    base = list(MSG_MODES if protocol == "messages" else RESP_MODES)
    if cfg and nkey:
        ncfg = cfg.get("_nodes_cfg", {}).get(nkey) if isinstance(cfg.get("_nodes_cfg"), dict) else None
        if isinstance(ncfg, dict) and isinstance(ncfg.get("modes"), list) and ncfg["modes"]:
            valid = set(base)
            custom = [m for m in ncfg["modes"] if m in valid]
            if custom:
                return custom
    return base


def ordered_modes(protocol, modes):
    allowed = MSG_MODES if protocol == "messages" else RESP_MODES
    requested = list(modes)
    if set(requested) - set(allowed):
        raise ValueError(f"协议 {protocol} 不支持所选工具选择边界用例：{sorted(set(requested) - set(allowed))}")
    if protocol == "messages" and "tool_result_roundtrip" in requested and "tool_force_any" not in requested:
        requested.insert(0, "tool_force_any")
    return [m for m in allowed if m in requested]


def _node_cfg(pcc, cfg, nkey):
    return pcc._node_cfg(cfg, nkey) if nkey else {}


def _node_rules(pcc, cfg, nkey):
    return pcc._node_rules(cfg, nkey) if nkey else {}


def vendor_applicable(pcc, cfg, nkey=None):
    """Return (allowed: bool, reason: str | None) according to node applicable_vendors rule."""
    ncfg = _node_cfg(pcc, cfg, nkey)
    rules = _node_rules(pcc, cfg, nkey)
    node_mode = str(ncfg.get("mode") or rules.get("mode") or "enforce").strip().lower()
    if node_mode == "off":
        return False, f"节点 {nkey or 'tool_boundary'} 在配置中设为 mode: off，已跳过"
    raw_vendors = rules.get("applicable_vendors")
    if raw_vendors is None:
        raw_vendors = ["kimi"]
    if isinstance(raw_vendors, str):
        raw_vendors = [raw_vendors]
    allowed_set = {str(v).strip().lower() for v in raw_vendors if str(v).strip()}
    if not allowed_set or "*" in allowed_set or "all" in allowed_set:
        return True, None
    family = pcc.PROFILES.vendor_family(cfg)
    if family in allowed_set:
        return True, None
    return False, (
        f"当前通道厂商为 {family}，该工具选择边界矩阵默认仅适用 {sorted(allowed_set)} 官方契约，已自动跳过"
        "（如需对其他厂商强制执行，请在 config/protocol_thinking_config.yaml 的 applicable_vendors 中添加对应厂商或设为 ['*']）"
    )


def _tool_params(pcc, cfg, nkey):
    rules = _node_rules(pcc, cfg, nkey)
    tool_name = str(rules.get("tool_name") or DEFAULT_TOOL_NAME)
    key_value = str(rules.get("tool_key_value") or DEFAULT_KEY_VALUE)
    invalid_type = str(rules.get("invalid_choice_type") or DEFAULT_INVALID_CHOICE_TYPE)
    return tool_name, key_value, invalid_type


def _prompt_text(pcc, cfg, nkey, key, tool_name, key_value):
    prompts = _node_cfg(pcc, cfg, nkey).get("prompts") or {}
    tmpl = str(prompts.get(key) or DEFAULT_PROMPTS[key])
    return tmpl.format(tool_name=tool_name, key_value=key_value)


def _tool_def(protocol, tool_name, key_value):
    schema = {
        "type": "object",
        "properties": {"key": {"type": "string", "enum": [key_value]}},
        "required": ["key"],
        "additionalProperties": False,
    }
    desc = "查询指定 key 的回执。最终仅原样回复工具结果中的 receipt，不添加其他文字。"
    if protocol == "messages":
        return {
            "name": tool_name,
            "description": desc,
            "input_schema": schema,
        }
    return {
        "type": "function",
        "name": tool_name,
        "description": desc,
        "parameters": schema,
        "strict": True,
    }


def expected_statuses_for(pcc, cfg, protocol, mode, nkey=None):
    rules = _node_rules(pcc, cfg, nkey)
    rule_key_map = {
        "tool_force_any": "expected_force_any_status",
        "tool_result_roundtrip": "expected_roundtrip_status",
        "tool_choice_none": "expected_none_status",
        "tool_choice_invalid": "expected_invalid_status",
        "tool_specified_thinking_on": "expected_specified_thinking_on_status",
        "tool_specified_thinking_off": "expected_specified_thinking_off_status",
        "tool_choice_required_reject": "expected_required_status",
        "tool_choice_none_reject": "expected_none_status",
        "tool_specified_thinking_off_reject": "expected_specified_thinking_off_status",
        "tool_choice_auto": "expected_auto_status",
        "tool_choice_default": "expected_default_status",
    }
    default_list = [400] if mode in NEGATIVE_MODES[protocol] else [200]
    rk = rule_key_map.get(mode)
    raw = rules.get(rk) if rk else None
    if isinstance(raw, int):
        return [raw]
    if isinstance(raw, list) and raw:
        return [int(x) for x in raw]
    return default_list


def _is_negative_mode(pcc, cfg, protocol, mode, nkey=None):
    statuses = expected_statuses_for(pcc, cfg, protocol, mode, nkey=nkey)
    return all(400 <= int(st) < 500 for st in statuses)


def _thinking_tokens_from_usage(usage):
    if not isinstance(usage, dict):
        return None
    for path in (
        ("output_tokens_details", "thinking_tokens"),
        ("output_tokens_details", "reasoning_tokens"),
        ("completion_tokens_details", "reasoning_tokens"),
        ("thinking_tokens",),
        ("reasoning_tokens",),
    ):
        cur = usage
        for key in path:
            cur = cur.get(key) if isinstance(cur, dict) else None
        if isinstance(cur, (int, float)) and not isinstance(cur, bool):
            return int(cur)
    return None


def _parse_error_body(pcc, raw):
    try:
        obj = pcc._load_json(raw)
    except Exception:  # noqa: BLE001
        return None, "响应体不是完整、合法的 JSON"
    if not isinstance(obj, dict):
        return None, "响应体不是 JSON 对象"
    err = obj.get("error")
    if not isinstance(err, dict):
        return err, "响应缺少结构化 error 对象"
    if not isinstance(err.get("message"), str) or not err["message"].strip():
        return err, "error.message 必须为非空字符串"
    return err, None


def _runtime_failure(record, error_object=None):
    code = record.get("http_status")
    if record.get("error_kind") or record.get("error"):
        return True
    if code is None or code in (401, 403, 404, 408, 429) or (isinstance(code, int) and code >= 500):
        return True
    if isinstance(error_object, dict):
        return error_object.get("type") in {
            "authentication_error",
            "permission_error",
            "rate_limit_error",
            "server_error",
            "overloaded_error",
        }
    return False


def _clean_payload(body, protocol, *, keep_tool_choice, keep_thinking):
    # Prevent inherited channel extra_body from leaking foreign tool_choice / thinking / cache keys
    for key in ("cache_control", "prompt_cache_options", "response_format", "stream_options"):
        body.pop(key, None)
    if not keep_tool_choice:
        body.pop("tool_choice", None)
    if not keep_thinking:
        body.pop("thinking", None)
    if protocol == "messages":
        for key in ("max_output_tokens", "max_completion_tokens", "input", "instructions", "store"):
            body.pop(key, None)
    else:
        for key in ("max_tokens", "max_completion_tokens", "messages", "system"):
            body.pop(key, None)
    return body


def request_body(pcc, cfg, protocol, mode, *, nkey=None, turn1_state=None, receipt=None, dry_run=False):
    ncfg = _node_cfg(pcc, cfg, nkey)
    tool_name, key_value, invalid_type = _tool_params(pcc, cfg, nkey)
    budget = int(ncfg.get("max_output_tokens") or cfg.get("_ext_budget") or cfg.get("ext_max_output_tokens") or 4096)
    tool_obj = _tool_def(protocol, tool_name, key_value)
    keep_tool_choice = mode != "tool_choice_default"
    keep_thinking = mode in ("tool_specified_thinking_on", "tool_specified_thinking_off", "tool_specified_thinking_off_reject")

    if protocol == "messages":
        payload = {
            "model": cfg["model_id"],
            "max_tokens": budget,
            "stream": False,
            "tools": [tool_obj],
        }
        if mode == "tool_force_any":
            payload["messages"] = [{"role": "user", "content": _prompt_text(pcc, cfg, nkey, "force_call", tool_name, key_value)}]
            payload["tool_choice"] = {"type": "any"}
        elif mode == "tool_result_roundtrip":
            user_prompt = _prompt_text(pcc, cfg, nkey, "force_call", tool_name, key_value)
            receipt_val = receipt or f"LCM-RECEIPT-{uuid.uuid4().hex[:24].upper()}"
            if dry_run and not turn1_state:
                asst_content = "<待取得第 1 轮实际 assistant content（含 thinking 与 tool_use 块）>"
                tool_use_id = "<待取得第 1 轮 tool_use_id>"
            else:
                asst_content = copy.deepcopy(turn1_state["assistant_content"])
                tool_use_id = turn1_state["tool_use_id"]
            payload["messages"] = [
                {"role": "user", "content": user_prompt},
                {"role": "assistant", "content": asst_content},
                {
                    "role": "user",
                    "content": [{
                        "type": "tool_result",
                        "tool_use_id": tool_use_id,
                        "content": json.dumps({"receipt": receipt_val}, ensure_ascii=False),
                    }],
                },
            ]
            payload["tool_choice"] = {"type": "none"}
        elif mode == "tool_choice_none":
            payload["messages"] = [{"role": "user", "content": _prompt_text(pcc, cfg, nkey, "no_tool", tool_name, key_value)}]
            payload["tool_choice"] = {"type": "none"}
        elif mode == "tool_choice_invalid":
            payload["messages"] = [{"role": "user", "content": _prompt_text(pcc, cfg, nkey, "invalid_choice", tool_name, key_value)}]
            payload["tool_choice"] = {"type": invalid_type}
        elif mode == "tool_specified_thinking_on":
            payload["messages"] = [{"role": "user", "content": _prompt_text(pcc, cfg, nkey, "specified_tool", tool_name, key_value)}]
            payload["tool_choice"] = {"type": "tool", "name": tool_name}
            payload["thinking"] = {"type": "enabled"}
        elif mode == "tool_specified_thinking_off":
            payload["messages"] = [{"role": "user", "content": _prompt_text(pcc, cfg, nkey, "specified_tool", tool_name, key_value)}]
            payload["tool_choice"] = {"type": "tool", "name": tool_name}
            payload["thinking"] = {"type": "disabled"}
        elif mode == "tool_choice_auto":
            payload["messages"] = [{"role": "user", "content": _prompt_text(pcc, cfg, nkey, "auto_choice", tool_name, key_value)}]
            payload["tool_choice"] = {"type": "auto"}
        elif mode == "tool_choice_default":
            payload["messages"] = [{"role": "user", "content": _prompt_text(pcc, cfg, nkey, "auto_choice", tool_name, key_value)}]
        else:
            raise ValueError(f"未知 Messages 工具边界用例：{mode}")
    else:
        instructions = _prompt_text(pcc, cfg, nkey, "instructions", tool_name, key_value)
        payload = {
            "model": cfg["model_id"],
            "max_output_tokens": budget,
            "stream": False,
            "store": False,
            "instructions": instructions,
            "tools": [tool_obj],
        }
        if mode == "tool_choice_required_reject":
            payload["input"] = [{"role": "user", "content": _prompt_text(pcc, cfg, nkey, "force_call", tool_name, key_value)}]
            payload["tool_choice"] = "required"
        elif mode == "tool_choice_none_reject":
            payload["input"] = [{"role": "user", "content": _prompt_text(pcc, cfg, nkey, "no_tool", tool_name, key_value)}]
            payload["tool_choice"] = "none"
        elif mode == "tool_choice_invalid":
            payload["input"] = [{"role": "user", "content": _prompt_text(pcc, cfg, nkey, "invalid_choice", tool_name, key_value)}]
            payload["tool_choice"] = {"type": invalid_type}
        elif mode == "tool_specified_thinking_on":
            payload["input"] = [{"role": "user", "content": _prompt_text(pcc, cfg, nkey, "specified_tool", tool_name, key_value)}]
            payload["tool_choice"] = {"type": "function", "name": tool_name}
            payload["thinking"] = {"type": "enabled"}
        elif mode == "tool_specified_thinking_off_reject":
            payload["input"] = [{"role": "user", "content": _prompt_text(pcc, cfg, nkey, "specified_tool", tool_name, key_value)}]
            payload["tool_choice"] = {"type": "function", "name": tool_name}
            payload["thinking"] = {"type": "disabled"}
        elif mode == "tool_choice_auto":
            payload["input"] = [{"role": "user", "content": _prompt_text(pcc, cfg, nkey, "auto_choice", tool_name, key_value)}]
            payload["tool_choice"] = "auto"
        elif mode == "tool_choice_default":
            payload["input"] = [{"role": "user", "content": _prompt_text(pcc, cfg, nkey, "auto_choice", tool_name, key_value)}]
        else:
            raise ValueError(f"未知 Responses 工具边界用例：{mode}")

    body = pcc.PC.prepare_payload(cfg, protocol, payload)
    return _clean_payload(body, protocol, keep_tool_choice=keep_tool_choice, keep_thinking=keep_thinking)


def _check(name, ok, detail, reason=None, status=None):
    item = {"name": name, "ok": ok, "detail": detail, "reason": reason}
    if status:
        item["evidence_status"] = status
    return item


def _extract_turn1_msg_state(pcc, raw_body, tool_name):
    try:
        obj = pcc._load_json(raw_body)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("content"), list):
        return None
    blocks = obj["content"]
    for blk in blocks:
        if (
            isinstance(blk, dict)
            and blk.get("type") == "tool_use"
            and blk.get("name") == tool_name
            and isinstance(blk.get("id"), str)
            and blk["id"].strip()
        ):
            return {"assistant_content": copy.deepcopy(blocks), "tool_use_id": blk["id"]}
    return None


def _validate_tool_call(analysis, protocol, tool_name, key_value):
    tcs = analysis.get("tool_calls") or []
    matched = [t for t in tcs if t.get("name") == tool_name]
    brief = [{k: t.get(k) for k in ("id", "name", "raw_args")} for t in tcs]
    if not matched:
        return False, None, f"未调用 {tool_name}；实测 tool_calls={json.dumps(brief, ensure_ascii=False)[:300]}"
    tc = matched[0]
    cid = tc.get("id")
    if not isinstance(cid, str) or not cid.strip():
        return False, tc, f"工具调用缺少非空 {'id' if protocol == 'messages' else 'call_id'}：{brief[:1]}"
    inp = tc.get("input")
    if not isinstance(inp, dict) or inp != {"key": key_value}:
        return False, tc, f"工具参数不符：期望 {{'key': {key_value!r}}}，实测 {inp!r}（原文={str(tc.get('raw_args'))[:200]}）"
    return True, tc, f"调用 {tool_name}，id={cid!r}，参数={json.dumps(inp, ensure_ascii=False)}"


def evaluate(pcc, cfg, protocol, record, *, nkey=None, receipt=None):
    rules = _node_rules(pcc, cfg, nkey)
    mode = record["mode"]
    code = record.get("http_status")
    tool_name, key_value, _ = _tool_params(pcc, cfg, nkey)
    expected_list = expected_statuses_for(pcc, cfg, protocol, mode, nkey=nkey)
    is_neg = _is_negative_mode(pcc, cfg, protocol, mode, nkey=nkey)
    error_body_mode = str(rules.get("error_body_check_mode") or "enforce").strip().lower()
    req_thinking_off = bool(rules.get("require_thinking_disabled_on_specified_off", True))
    receipt_match_mode = str(rules.get("receipt_match_mode") or "contains").strip().lower()
    if cfg.get("profile") == "strict" and rules.get("receipt_match_mode") is None:
        receipt_match_mode = "exact"

    error_object, error_shape = _parse_error_body(pcc, record.get("response_body") or "") if (code not in (200,)) else (None, None)
    runtime = _runtime_failure(record, error_object)
    checks = []
    if runtime:
        detail = record.get("error") or f"HTTP {code}：运行/接入错误，不能据此判断工具选择边界能力"
        checks.append(_check("请求执行完成", False, detail, "tool_boundary_operational_error", "ERROR"))
        return checks, True, detail

    status_ok = code in expected_list
    exp_txt = f"HTTP {expected_list[0]}" if len(expected_list) == 1 else f"HTTP {expected_list}"
    if is_neg:
        fail_reason = "tool_boundary_negative_accepted" if code == 200 else "tool_boundary_http_status_mismatch"
        checks.append(_check(
            f"HTTP 状态符合预期（{exp_txt} 拒绝）",
            status_ok,
            f"期望 {exp_txt}；实际 HTTP {code}" + ("（官号应拒绝，通道却放行返回 200）" if code == 200 else ""),
            fail_reason,
        ))
        if status_ok and error_body_mode != "off":
            eb_ok = (error_shape is None) if error_body_mode == "enforce" else (True if error_shape is None else None)
            checks.append(_check(
                "结构化错误响应",
                eb_ok,
                error_shape or f"error.message 已返回：{str((error_object or {}).get('message', ''))[:160]}",
                "tool_boundary_error_body_invalid",
            ))
        elif code == 200:
            a = pcc.analyze(protocol, False, record.get("response_body") or "")
            record.update(analysis=a, text=a["text"], usage=a["usage"], stop_reason=a["stop_reason"], protocol_error=a["error"])
        failures = [c["detail"] for c in checks if c["ok"] is False]
        return checks, False, "；".join(failures) or None

    # Positive (expected 200) modes
    checks.append(_check(
        f"HTTP 状态符合预期（{exp_txt}）",
        status_ok,
        f"期望 {exp_txt}；实际 HTTP {code}" + (f"｜响应：{(record.get('response_body') or '')[:240]}" if not status_ok else ""),
        "tool_boundary_http_status_mismatch",
    ))
    if not status_ok:
        failures = [c["detail"] for c in checks if c["ok"] is False]
        return checks, False, "；".join(failures) or None

    a = pcc.analyze(protocol, False, record.get("response_body") or "")
    record.update(analysis=a, text=a["text"], usage=a["usage"], stop_reason=a["stop_reason"], protocol_error=a["error"])
    checks.append(_check(
        "响应结构符合协议规范",
        bool(a.get("structure_ok")),
        a.get("error") or ("块/输出项顺序：" + json.dumps(a.get("block_order"), ensure_ascii=False)),
        "invalid_structure",
    ))

    if mode in ("tool_force_any", "tool_specified_thinking_off"):
        tc_ok, _, tc_detail = _validate_tool_call(a, protocol, tool_name, key_value)
        checks.append(_check(f"调用 {tool_name} 且参数结构为 {{key: {key_value}}}", tc_ok, tc_detail, "tool_call_contract_mismatch"))
        sr = a.get("stop_reason")
        exp_sr = "tool_use" if protocol == "messages" else "completed"
        checks.append(_check(f"stop_reason = {exp_sr}", sr == exp_sr, f"stop_reason={sr!r}", "wrong_stop_reason"))
        if mode == "tool_specified_thinking_off" and req_thinking_off:
            block_order = a.get("block_order") or []
            has_tb = a.get("thinking_blocks", 0) > 0 or any(b in ("thinking", "redacted_thinking") for b in block_order)
            tt = _thinking_tokens_from_usage(a.get("usage"))
            tt_ok = tt is None or tt == 0
            closed_ok = (not has_tb) and tt_ok
            checks.append(_check(
                "thinking=disabled 时思考已关闭",
                closed_ok,
                f"thinking_blocks={a.get('thinking_blocks', 0)}，block_order={block_order}，thinking_tokens={'未上报' if tt is None else tt}",
                "thinking_not_disabled",
            ))
    elif mode == "tool_result_roundtrip":
        tcs = a.get("tool_calls") or []
        checks.append(_check("tool_choice=none 不再触发工具调用", len(tcs) == 0, f"tool_calls={len(tcs)}", "unexpected_tool_call"))
        sr = a.get("stop_reason")
        checks.append(_check("stop_reason = end_turn", sr == "end_turn", f"stop_reason={sr!r}", "wrong_stop_reason"))
        txt = (a.get("text") or "").strip()
        exp_r = str(receipt or "")
        if receipt_match_mode == "exact":
            r_ok = bool(exp_r) and txt == exp_r
        else:
            r_ok = bool(exp_r) and exp_r in txt
        checks.append(_check(
            f"最终回答返回回执（{receipt_match_mode}）",
            r_ok,
            f"期望 {exp_r!r}；实测正文={txt[:180]!r}",
            "tool_result_receipt_mismatch",
        ))
    elif mode == "tool_choice_none":
        tcs = a.get("tool_calls") or []
        checks.append(_check("禁止工具调用（无 tool_use）", len(tcs) == 0, f"tool_calls={len(tcs)}", "unexpected_tool_call"))
        sr = a.get("stop_reason")
        checks.append(_check("stop_reason = end_turn", sr == "end_turn", f"stop_reason={sr!r}", "wrong_stop_reason"))
        txt = (a.get("text") or "").strip()
        checks.append(_check("正文非空", bool(txt), f"正文={txt[:120]!r}", "empty_text"))
    elif mode in ("tool_choice_auto", "tool_choice_default"):
        tcs = a.get("tool_calls") or []
        txt = (a.get("text") or "").strip()
        sr = a.get("stop_reason")
        if tcs:
            tc_ok, _, tc_detail = _validate_tool_call(a, protocol, tool_name, key_value)
            exp_sr = "tool_use" if protocol == "messages" else "completed"
            sr_ok = sr == exp_sr
            checks.append(_check(
                "合法工具调用响应（auto/缺省）",
                tc_ok and sr_ok,
                f"{tc_detail}；stop_reason={sr!r}",
                "tool_call_contract_mismatch",
            ))
        else:
            exp_sr = "end_turn" if protocol == "messages" else "completed"
            sr_ok = sr == exp_sr
            checks.append(_check(
                "合法直接文本响应（auto/缺省）",
                bool(txt) and sr_ok,
                f"正文={txt[:120]!r}；stop_reason={sr!r}",
                "empty_text" if not txt else "wrong_stop_reason",
            ))

    failures = [c["detail"] for c in checks if c["ok"] is False]
    return checks, False, "；".join(failures) or None


def run(pcc, nkey, cfg, modes, dry_run=False):
    node = pcc.ALL_NODES[nkey]
    protocol = node["protocol"]
    modes = ordered_modes(protocol, modes)
    url = pcc.endpoint(cfg, protocol)
    records, logs = [], []
    started_at, started = pcc.now_iso(), time.perf_counter()
    cfg["_active_node"] = (nkey, records, logs, started_at, started)

    allowed, deny_reason = vendor_applicable(pcc, cfg, nkey)
    tool_name, _, _ = _tool_params(pcc, cfg, nkey)
    turn1_state = None
    receipt = f"LCM-RECEIPT-{uuid.uuid4().hex[:24].upper()}"
    sent_count = 0

    for mode in modes:
        session_key = f"{nkey}-{mode}"
        req_hdrs = pcc.headers(cfg, protocol, session_id=session_key, req_id=session_key)
        exp_list = expected_statuses_for(pcc, cfg, protocol, mode, nkey=nkey)
        exp_disp = exp_list[0] if len(exp_list) == 1 else exp_list
        is_neg = _is_negative_mode(pcc, cfg, protocol, mode, nkey=nkey)

        record = {
            "seq": len(records) + 1,
            "case": pcc.case_key(node, mode),
            "mode": mode,
            "round": 1,
            "stream": False,
            "status": "prepared",
            "sent": False,
            "method": "POST",
            "url": url,
            "request_headers": pcc.masked_headers(req_hdrs, cfg["api_key"]),
            "request_body": None,
            "http_status": None,
            "latency_ms": None,
            "ttfb_ms": None,
            "ttft_ms": None,
            "request_id": "",
            "response_headers": {},
            "response_body": "",
            "text": "",
            "usage": {},
            "stop_reason": None,
            "tokens": pcc.token_metrics(protocol, {}),
            "error": None,
            "protocol_error": None,
            "analysis": None,
            "tool_boundary": True,
            "tool_boundary_negative": is_neg,
            "expected_http_status": exp_disp,
            "tool_boundary_runtime_error": False,
            "tool_boundary_checks": [],
        }
        records.append(record)
        unavailable = (cfg.get("_protocol_unavailable") or {}).get(protocol)
        if not allowed:
            record.update(status="skipped", error=deny_reason)
        elif unavailable:
            record.update(status="blocked", error=unavailable)
        elif mode == "tool_result_roundtrip" and not dry_run and not turn1_state:
            record.update(
                status="blocked",
                error="前置强制工具调用（tool_force_any）未返回有效 tool_use 及 id，无法构造 tool_result 回传，未发送",
            )
        if record["status"] != "prepared":
            print(f"    [{record['case']}] {pcc.request_verdict(record)}（{record['error']}）", flush=True)
            if not dry_run:
                pcc._save_request(cfg, nkey, record)
            continue

        body = request_body(
            pcc, cfg, protocol, mode, nkey=nkey,
            turn1_state=turn1_state, receipt=receipt, dry_run=dry_run,
        )
        record["request_body"] = body

        if dry_run:
            print(f"\n  --- [{node['id']} / {record['case']}] POST {url}；期望 HTTP {exp_disp}")
            print("  headers:", json.dumps(record["request_headers"], ensure_ascii=False))
            print("  body:", json.dumps(body, ensure_ascii=False))
            continue

        if sent_count and cfg["interval_s"]:
            time.sleep(cfg["interval_s"])
        sent_count += 1
        pcc._send_request(cfg, nkey, record, req_hdrs, copy.deepcopy(body))
        checks, runtime, error = evaluate(
            pcc, cfg, protocol, record, nkey=nkey,
            receipt=receipt if mode == "tool_result_roundtrip" else None,
        )
        record.update(
            tool_boundary_checks=checks,
            tool_boundary_runtime_error=runtime,
            error=error,
            status="passed" if (not error and not runtime) else "failed",
        )
        record["tokens"] = pcc.token_metrics(protocol, record["usage"], cfg)
        if protocol == "messages" and mode == "tool_force_any" and record.get("http_status") == 200:
            turn1_state = _extract_turn1_msg_state(pcc, record.get("response_body") or "", tool_name)
        logs.append(
            f"{LABELS.get(mode, mode)}：期望 HTTP {exp_disp}，实际 {record['http_status']}；{pcc.request_verdict(record)}"
            + (f"；{error}" if error else "")
        )
        print("    " + logs[-1], flush=True)
        pcc._save_request(cfg, nkey, record)

    if dry_run:
        return None
    return pcc.finish_evidence(
        judge(pcc, node, nkey, cfg, modes, records, logs, url, started_at, time.perf_counter() - started),
        cfg,
    )


def judge(pcc, node, nkey, cfg, modes, records, logs, url, started_at, elapsed):
    protocol = node["protocol"]
    ncfg = _node_cfg(pcc, cfg, nkey)
    nrules = _node_rules(pcc, cfg, nkey)
    node_mode = str(ncfg.get("mode") or nrules.get("mode") or "enforce").strip().lower()
    modes = ordered_modes(protocol, modes)
    cases = []

    for mode in modes:
        rows = [r for r in records if r["mode"] == mode]
        checks = []
        if rows and all(r["status"] == "skipped" for r in rows):
            state, ok = "SKIP", None
            checks.append(_check("适用厂商契约", None, rows[0].get("error") or "未满足运行前置，已跳过"))
        elif rows and all(r["status"] == "blocked" for r in rows):
            state, ok = "BLOCKED", False
            checks.append(_check("前置依赖", None, rows[0].get("error") or "前置未通过，未发送", status="BLOCKED"))
        else:
            for r in rows:
                r["tool_boundary"] = True
                if r.get("tool_boundary_checks"):
                    checks.extend(copy.deepcopy(r["tool_boundary_checks"]))
                else:
                    checks.append(_check("请求完成", False, r.get("error") or "请求未完成", "request_failed"))
            if node_mode == "info":
                for c in checks:
                    if c.get("ok") is False and c.get("evidence_status") != "ERROR":
                        c["ok"] = None
                        c["evidence_status"] = "INFO"
                        c["detail"] = str(c.get("detail") or "") + "（配置为 info 仅观察）"
            operational = any(
                r.get("tool_boundary_runtime_error")
                or r.get("status") == "interrupted"
                or r.get("error_kind") in ("runtime_error", "interrupted")
                for r in rows
            )
            ok = bool(rows) and all(c["ok"] is not False for c in checks)
            state = "ERROR" if operational else ("PASS" if ok else "FAIL")
        for c in checks:
            c["detail"] = pcc.redact(str(c.get("detail") or ""), cfg["api_key"])
        reasons = sorted({c["reason"] for c in checks if c["ok"] is False and c.get("reason")})
        label = LABELS.get(mode, mode)
        name = f"{node['title']} · {label}"
        summ = f"{label}：{state}" + (f"；{', '.join(reasons)}" if reasons else "")
        cases.append({
            "key": pcc.case_key(node, mode),
            "mode": mode,
            "name": name,
            "ok": ok,
            "evidence_status": state,
            "summary": summ,
            "checks": checks,
            "metrics": None,
            "reasons": reasons,
        })

    counted = [c for c in cases if c["ok"] is not None]
    state = pcc.EV.aggregate(pcc.EV.status(c) for c in cases) if cases else "BLOCKED"
    ok = all(c["ok"] for c in counted) if counted else (None if cases else False)
    failed_labels = [LABELS.get(c["mode"], c["mode"]) for c in counted if not c["ok"]]
    if ok is None:
        conclusion = "当前通道厂商不在工具选择边界适用范围，已跳过"
    elif ok:
        conclusion = f"全部 {len(counted)} 项 {protocol} 工具选择边界检查均通过（含正/负向与思考交互矩阵）"
    else:
        conclusion = f"{len(failed_labels)}/{len(counted)} 项工具选择边界检查未通过：" + "、".join(failed_labels)
    logs.append(conclusion)

    params = pcc.parameters(cfg, node, nkey=nkey)
    params.update({
        "effective_generation_budget": int(ncfg.get("max_output_tokens") or cfg.get("_ext_budget") or cfg.get("ext_max_output_tokens") or 4096),
        "applicable_vendors": nrules.get("applicable_vendors", ["kimi"]),
        "strict_tool_selectors": True,
    })
    return {
        "node": nkey,
        "id": node["id"],
        "title": node["title"],
        "icon": node["icon"],
        "protocol": protocol,
        "url": url,
        "report_status_source": "Kimi 官方工具选择边界契约",
        "report_status": node.get("report_status", "新增"),
        "ok": ok,
        "evidence_status": state,
        "summary": {
            "ok": ok,
            "protocol": "/v1/" + protocol,
            "stream": False,
            "strict_tool_selectors": True,
            "checks_passed": sum(1 for c in counted if c["ok"]),
            "total_checks": len(counted),
            "conclusion": conclusion,
            "cases": {c["key"]: c["ok"] for c in cases},
        },
        "cases": cases,
        "records": records,
        "logs": logs,
        "started_at": started_at,
        "ended_at": pcc.now_iso(),
        "elapsed_s": elapsed,
        "pass_n": sum(1 for c in cases if c["ok"]),
        "total_n": len(counted),
        "parameters": params,
    }
