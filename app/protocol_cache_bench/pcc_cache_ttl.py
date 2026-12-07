"""Cache TTL write/read contract probes; no network access outside pcc's transport.

These immediate write/read probes check reported cache behavior, not elapsed TTL.
All request parameters, header names, and judgment rules are configurable via
config/protocol_thinking_config.yaml (cache_ttl section).
"""
from __future__ import annotations

import copy
import hashlib
import json
import time


REFERENCES = {
    "chat": "https://platform.kimi.com/docs/api/chat",
    "messages": "https://platform.kimi.com/docs/api/messages",
    "responses": "https://platform.kimi.com/docs/api/responses",
}
HEADER_NAMES = {ttl: f"msh-usage-cache-write-tokens-{ttl}" for ttl in ("5m", "1h")}


def _node_def(pcc, nkey):
    mapping = getattr(pcc, "ALL_NODES", None) or pcc.NODES
    return mapping[nkey]


def _node_cfg(cfg, nkey):
    if not nkey:
        return {}
    nodes_map = cfg.get("_nodes_cfg")
    if isinstance(nodes_map, dict) and isinstance(nodes_map.get(nkey), dict):
        return nodes_map[nkey]
    return {}


def _node_rules(cfg, nkey):
    rules = _node_cfg(cfg, nkey).get("rules")
    return rules if isinstance(rules, dict) else {}


def _protocol_controls(cfg):
    ctrls = cfg.get("_protocol_controls")
    return ctrls if isinstance(ctrls, dict) else {}


def _header_names(cfg):
    custom = _protocol_controls(cfg).get("header_names")
    if isinstance(custom, dict) and custom:
        return {str(k): str(v).lower() for k, v in custom.items()}
    return dict(HEADER_NAMES)


def _vendor_allowed(pcc, cfg):
    """Evaluate optional vendor restriction; unified cache_ttl opens all channels by default."""
    if cfg.get("enforce_vendor_restriction") is False:
        return True, ""
    if cfg.get("enforce_vendor_restriction") is True:
        allowed = [str(v).strip().lower() for v in (cfg.get("allowed_vendors") or []) if str(v).strip()]
        if not allowed:
            return True, ""
        family = str(pcc.PROFILES.vendor_family(cfg) or "").lower()
        provider = str(cfg.get("cache_provider") or "").lower()
        if family in allowed or provider in allowed:
            return True, ""
        return False, f"配置已开启厂商限制（allowed_vendors={allowed}），当前通道厂商为 {family or provider or 'unknown'}"
    # Legacy fallback when called directly with raw legacy cfg dict without unified config
    if cfg.get("cache_provider", "generic") != "kimi":
        return False, "cache_provider 未声明为 kimi；专有 TTL 契约不适用于通用模型"
    return True, ""


def resolve_vendor_profile(pcc, cfg):
    """Resolve active vendor adaptation profile from unified config's cache_ttl.vendor_profiles.

    Returns (vendor_key, profile_dict). Legacy callers without _ttl_vendor_profiles
    get ('kimi', {}) so existing explicit-TTL behavior stays 100% backward compatible.
    """
    profiles = cfg.get("_ttl_vendor_profiles") if isinstance(cfg, dict) else None
    if not isinstance(profiles, dict) or not profiles:
        return "kimi", {}
    chosen = str(cfg.get("ttl_vendor_profile") or "auto").strip().lower()
    if chosen == "auto":
        chosen = pcc.PROFILES.vendor_family(cfg)
    if chosen not in profiles:
        chosen = "generic" if "generic" in profiles else next(iter(profiles))
    entry = profiles.get(chosen)
    return chosen, (copy.deepcopy(entry) if isinstance(entry, dict) else {})


def _norm_mode(value):
    if value is False:
        return "off"
    if isinstance(value, str) and value.strip():
        return value.strip().lower()
    return None


def _effective_headers_mode(cfg, rules, vprof=None):
    if cfg.get("_cli_require_headers") is True:
        return "enforce"
    if cfg.get("_cli_allow_missing_headers") is True:
        return "info"
    if isinstance(vprof, dict):
        vmode = _norm_mode(vprof.get("headers_check_mode"))
        if vmode == "off" or vprof.get("cache_mode") == "implicit_retention":
            return "off"
    mode = _norm_mode(rules.get("headers_check_mode"))
    if mode:
        return mode
    if isinstance(vprof, dict):
        vmode = _norm_mode(vprof.get("headers_check_mode"))
        if vmode:
            return vmode
    default_mode = _norm_mode(cfg.get("default_headers_check_mode"))
    if default_mode == "off":
        return "off"
    if cfg.get("cache_ttl_require_headers") is True:
        return "enforce"
    if default_mode:
        return default_mode
    return "info"


def _effective_thinking_tokens_mode(cfg, rules, vprof=None):
    """Resolve Messages usage.output_tokens_details.thinking_tokens check mode: enforce | info | off."""
    mode = _norm_mode(rules.get("thinking_tokens_mode"))
    if mode:
        return mode
    if isinstance(vprof, dict):
        vmode = _norm_mode(vprof.get("thinking_tokens_mode"))
        if vmode:
            return vmode
    default_mode = _norm_mode(cfg.get("default_thinking_tokens_mode"))
    if default_mode:
        return default_mode
    return "off"


def _without_breakpoints(value):
    if isinstance(value, dict):
        return {k: _without_breakpoints(v) for k, v in value.items()
                if k not in ("cache_control", "prompt_cache_breakpoint")}
    if isinstance(value, list):
        return [_without_breakpoints(v) for v in value]
    return value


def request_body(pcc, cfg, protocol, ttl, stream, prefix, nkey=None):
    ncfg = _node_cfg(cfg, nkey)
    _, vprof = resolve_vendor_profile(pcc, cfg)
    inject_ctrl = bool(vprof.get("inject_cache_control", True)) and ttl != "implicit"
    budget = ncfg.get("max_output_tokens") or cfg.get("cache_ttl_max_output_tokens", 2048)
    ctrls = _protocol_controls(cfg)
    user = ctrls.get("ttl_user_prompt") or "请根据前面的资料，仅回复：缓存写入回读测试。"
    if protocol == "chat":
        budget_key = "max_completion_tokens" if inject_ctrl else "max_tokens"
        body = {"model": cfg["model_id"], budget_key: budget, "stream": stream,
                "messages": [{"role": "system", "content": prefix}, {"role": "user", "content": user}]}
    elif protocol == "messages":
        body = {"model": cfg["model_id"], "max_tokens": budget, "stream": stream,
                "system": prefix, "messages": [{"role": "user", "content": user}]}
    else:
        body = {"model": cfg["model_id"], "max_output_tokens": budget, "stream": stream,
                "store": False, "instructions": prefix, "input": [{"role": "user", "content": user}]}
    # Inherited body defaults must not accidentally add Claude content breakpoints
    # or a second vendor's cache-control field to a TTL contract probe.
    body = _without_breakpoints(pcc.PC.prepare_payload(cfg, protocol, body))
    body.pop("prompt_cache_options", None)
    if protocol == "chat":
        # This probe owns its output budget and stream accounting request.
        body.pop("max_tokens", None)
        body.pop("max_output_tokens", None)
        body.pop("max_completion_tokens", None)
        body["max_completion_tokens" if inject_ctrl else "max_tokens"] = budget
        if stream:
            body["stream_options"] = {"include_usage": True}
        else:
            body.pop("stream_options", None)
    if inject_ctrl:
        pctrl = ctrls.get(protocol) if isinstance(ctrls.get(protocol), dict) else {}
        if protocol == "messages":
            field = pctrl.get("control_field") or "cache_control"
            control = copy.deepcopy(pctrl.get("valid_control") or {"type": "ephemeral"})
            control["ttl"] = ttl
            body[field] = control
        else:
            field = pctrl.get("control_field") or "prompt_cache_options"
            control = copy.deepcopy(pctrl.get("valid_control") or {"mode": "implicit"})
            control["ttl"] = ttl
            body[field] = control
    return body


def _at(obj, *path):
    for part in path:
        if not isinstance(obj, dict) or part not in obj:
            return None
        obj = obj[part]
    return obj


def _count(value):
    return type(value) is int and value >= 0


def analyze_cache_response(pcc, protocol, stream, body):
    """Keep valid budget terminals and their metrics separate from malformed data.

    The shared parser now validates Responses incomplete terminals directly;
    neither status nor SSE events are rewritten to pretend generation completed.
    """
    analysis = pcc.analyze(protocol, stream, body)
    if protocol == "chat":
        return analysis, bool(analysis["structure_ok"] and analysis["stop_reason"] == "length")
    if protocol == "messages":
        return analysis, bool(analysis["structure_ok"] and analysis["stop_reason"] == "max_tokens")
    limited = bool(analysis["structure_ok"] and analysis.get("generation_budget_exhausted"))
    if limited:
        analysis["budget_terminal_validated"] = True
    elif analysis["structure_ok"] and analysis["stop_reason"] == "incomplete":
        # Cache contracts only accept an incomplete terminal caused by the
        # caller's output budget. Other incomplete outcomes must not pass.
        reason = (analysis.get("incomplete_details") or {}).get("reason") or "原因未提供"
        analysis["error"] = "Responses 生成未完成：" + str(reason)
    return analysis, limited


def _applied_options(pcc, record, field_name="prompt_cache_options"):
    try:
        if not record.get("stream"):
            return _at(json.loads(record.get("response_body") or "null"), field_name)
        options = None
        for event, data in pcc._sse_events(record.get("response_body") or ""):
            if data == "[DONE]":
                continue
            obj = json.loads(data)
            terminals = {"response.completed"}
            if record.get("generation_budget_exhausted"):
                terminals.add("response.incomplete")
            if isinstance(obj, dict) and (obj.get("type") or event) in terminals:
                options = _at(obj, "response", field_name)
        return options
    except (ValueError, TypeError, RecursionError):
        return None


def evidence(pcc, protocol, record, ttl, prefix_sha256=None, cfg=None):
    usage = record.get("usage") or {}
    headers = {str(k).lower(): v for k, v in (record.get("response_headers") or {}).items()}
    header_names = _header_names(cfg or {})
    pctrl = (_protocol_controls(cfg or {}).get(protocol) or {}) if cfg else {}
    resp_field = pctrl.get("control_field") or "prompt_cache_options"
    vkey, vprof = resolve_vendor_profile(pcc, cfg or {})
    cache_mode = vprof.get("cache_mode") or ("implicit_retention" if ttl == "implicit" else "explicit_ttl")
    if protocol == "messages":
        writes = _at(usage, "cache_creation_input_tokens")
        read = _at(usage, "cache_read_input_tokens")
        split = {t: _at(usage, "cache_creation", f"ephemeral_{t}_input_tokens") for t in ("5m", "1h")}
        raw_input = _at(usage, "input_tokens")
        raw_output = _at(usage, "output_tokens")
        thinking_tokens = _at(usage, "output_tokens_details", "thinking_tokens")
    else:
        details = "prompt_tokens_details" if protocol == "chat" else "input_tokens_details"
        writes = _at(usage, details, "cache_write_tokens")
        read = _at(usage, details, "cached_tokens")
        if protocol == "chat" and read is None:
            # DeepSeek native Chat API exposes prompt_cache_hit_tokens
            read = _at(usage, "prompt_cache_hit_tokens")
        split = None
        raw_input = _at(usage, "prompt_tokens" if protocol == "chat" else "input_tokens")
        raw_output = _at(usage, "completion_tokens" if protocol == "chat" else "output_tokens")
        thinking_tokens = None
    tm = pcc.token_metrics(protocol, usage, cfg) if isinstance(usage, dict) and usage else {}
    total_input = tm.get("total_input_tokens")
    if not _count(total_input):
        if protocol == "messages" and _count(raw_input):
            total_input = raw_input + (read if _count(read) else 0) + (writes if _count(writes) else 0)
        else:
            total_input = raw_input
    provider_label = (cfg or {}).get("cache_provider") or vkey or "kimi"
    return {"provider": provider_label, "vendor_profile": vkey, "cache_mode": cache_mode,
            "requested_ttl": ttl,
            "phase": "write" if record.get("round") == 1 else "read",
            "prefix_sha256": prefix_sha256 or (record.get("ttl_evidence") or {}).get("prefix_sha256"),
            "input_tokens": raw_input,
            "total_input_tokens": total_input,
            "output_tokens": raw_output,
            "thinking_tokens": thinking_tokens,
            "cache_write_tokens": writes,
            "cache_read_tokens": read, "cache_write_by_ttl": split,
            "applied_options": _applied_options(pcc, record, resp_field) if protocol == "responses" else None,
            "header_values": {t: headers.get(name) for t, name in header_names.items()},
            "headers_present": {t: name in headers for t, name in header_names.items()},
            "ttl_lifetime_verified": False}


def _check(name, ok, detail, reason=None):
    return {"name": name, "ok": ok, "detail": detail, "reason": reason}


def _apply_mode(ok_bool, mode):
    mode = str(mode or "enforce").lower()
    if mode == "off":
        return None, False
    if mode == "info":
        return (True if ok_bool else None), True
    return ok_bool, True


def _metric_checks(protocol, ev, cfg, *, rules=None, baseline_write=None, baseline_read=None, baseline_input=None, vprof=None):
    rules = rules or {}
    vprof = vprof if isinstance(vprof, dict) else {}
    is_implicit = (
        ev.get("cache_mode") == "implicit_retention"
        or ev.get("requested_ttl") == "implicit"
        or vprof.get("require_write_tokens") is False
    )
    phase = "写入" if ev["phase"] == "write" else "回读"
    checks = []
    usage_mode = str(rules.get("usage_fields_mode") or "enforce").lower()
    if usage_mode != "off":
        if is_implicit:
            if protocol == "chat":
                fields = {"prompt_tokens": ev["input_tokens"], "completion_tokens": ev["output_tokens"],
                          "cached_tokens/prompt_cache_hit_tokens": ev["cache_read_tokens"]}
            elif protocol == "messages":
                fields = {"input_tokens": ev["input_tokens"], "output_tokens": ev["output_tokens"]}
                # 小米 MiMo 官方 Messages 在首轮冷写（0 命中）时省略 cache_read_input_tokens；回读轮仍强制校验该字段
                if not (ev.get("vendor_profile") == "mimo" and ev["phase"] == "write" and ev["cache_read_tokens"] is None):
                    fields["cache_read_input_tokens"] = ev["cache_read_tokens"]
            else:
                fields = {"input_tokens": ev["input_tokens"], "output_tokens": ev["output_tokens"],
                          "input_tokens_details.cached_tokens": ev["cache_read_tokens"]}
        else:
            fields = {"input_tokens": ev["input_tokens"], "output_tokens": ev["output_tokens"],
                      "cache_write_tokens": ev["cache_write_tokens"],
                      "cache_read_tokens": ev["cache_read_tokens"]}
            if protocol == "chat":
                fields = {"prompt_tokens": ev["input_tokens"], "completion_tokens": ev["output_tokens"],
                          "prompt_tokens_details.cache_write_tokens": ev["cache_write_tokens"],
                          "prompt_tokens_details.cached_tokens": ev["cache_read_tokens"]}
            if protocol == "messages":
                fields.update({f"cache_creation.ephemeral_{ttl}_input_tokens": value
                               for ttl, value in (ev.get("cache_write_by_ttl") or {}).items()})
        for path, value in fields.items():
            reason = "ttl_usage_field_missing" if value is None else "ttl_usage_invalid"
            ok_val, emit = _apply_mode(_count(value), usage_mode)
            if emit:
                checks.append(_check(f"{phase} usage.{path} 为非负整数", ok_val,
                                     f"实际={value!r}；缺失不按 0 处理", reason))
    if protocol == "messages":
        tk_mode = _effective_thinking_tokens_mode(cfg, rules, vprof)
        if tk_mode != "off":
            tk_val = ev.get("thinking_tokens")
            tk_reason = "ttl_thinking_tokens_missing" if tk_val is None else "ttl_thinking_tokens_invalid"
            ok_tk, emit_tk = _apply_mode(_count(tk_val), tk_mode)
            if emit_tk:
                checks.append(_check(
                    f"{phase} usage.output_tokens_details.thinking_tokens 为非负整数",
                    ok_tk,
                    f"实际={tk_val!r}；默认思考模型要求返回该字段（允许合法值 0，缺失不按 0 处理）",
                    tk_reason,
                ))
            out_tok = ev.get("output_tokens")
            if _count(tk_val) and _count(out_tok):
                ok_le, emit_le = _apply_mode(tk_val <= out_tok, tk_mode)
                if emit_le:
                    checks.append(_check(
                        f"{phase} thinking_tokens <= output_tokens",
                        ok_le,
                        f"thinking_tokens={tk_val} <= output_tokens={out_tok}",
                        "ttl_thinking_tokens_exceeds_output",
                    ))
    writes, reads, incoming = (ev[k] for k in ("cache_write_tokens", "cache_read_tokens", "input_tokens"))
    total_in = ev.get("total_input_tokens")
    write_mode = str(rules.get("write_check_mode") or "enforce").lower()
    min_write = int(rules.get("min_write_tokens", 1))
    if write_mode != "off" and ev["phase"] == "write":
        if is_implicit:
            ok_val, emit = _apply_mode(_count(total_in) and total_in > 0, write_mode)
            if emit:
                checks.append(_check("首轮干净前缀冷写建立基线（隐式缓存）", ok_val,
                                     f"total_input_tokens={total_in}，冷写 cache_read_tokens={reads}（隐式缓存不要求返回 cache_write_tokens）",
                                     "ttl_no_cache_write"))
        elif _count(writes):
            ok_val, emit = _apply_mode(writes >= min_write, write_mode)
            if emit:
                checks.append(_check("首轮实际写入缓存", ok_val,
                                     f"cache_write_tokens={writes}（要求 >= {min_write}）", "ttl_no_cache_write"))
    read_mode = str(rules.get("read_check_mode") or "enforce").lower()
    min_read = int(rules.get("min_read_tokens", 1))
    if read_mode != "off" and ev["phase"] == "read" and _count(reads):
        ok_val, emit = _apply_mode(reads >= min_read, read_mode)
        if emit:
            checks.append(_check("同一请求回读命中缓存", ok_val,
                                 f"cache_read_tokens={reads}（要求 >= {min_read}）", "ttl_no_cache_read"))
        if is_implicit:
            min_ratio = max(
                float(rules.get("implicit_min_read_ratio", 0.0) or 0.0),
                float(vprof.get("implicit_read_min_ratio", 0.0) or 0.0),
            )
            denom = baseline_input if (_count(baseline_input) and baseline_input > 0) else total_in
            if min_ratio > 0 and _count(denom) and denom > 0:
                ratio = reads / denom
                ok_ratio, emit_r = _apply_mode(ratio >= min_ratio, read_mode)
                if emit_r:
                    checks.append(_check(f"隐式缓存回读命中率 >= {min_ratio:.0%}", ok_ratio,
                                         f"read={reads} / total_input={denom} = {ratio:.1%}（阈值 {min_ratio:.0%}）",
                                         "ttl_read_ratio_low"))
        else:
            min_ratio = float(rules.get("min_read_ratio", 0.0) or 0.0)
            if min_ratio > 0 and _count(baseline_write) and baseline_write > 0:
                ratio = reads / baseline_write
                ok_ratio, emit_r = _apply_mode(ratio >= min_ratio, read_mode)
                if emit_r:
                    checks.append(_check(f"回读命中比例 >= {min_ratio:.0%}", ok_ratio,
                                         f"read={reads} / write={baseline_write} = {ratio:.1%}（阈值 {min_ratio:.0%}）",
                                         "ttl_read_ratio_low"))
            if (
                rules.get("warn_customer_strict_read_eq_write", True)
                and _count(baseline_write) and baseline_write > 0
                and reads >= baseline_write and reads != baseline_write
            ):
                if _count(baseline_read) and baseline_read > 0 and reads == baseline_read + baseline_write:
                    warn_detail = (
                        f"缓存实际全量命中（回读 {reads} = 首轮已命中 {baseline_read} + 首轮写入 {baseline_write}）；"
                        f"但因首轮存在默认前缀命中（{baseline_read} tokens）导致回读不等于写入，"
                        "在客户侧严格等值校验（read == write）中会被误判失败，请提前关注"
                    )
                else:
                    warn_detail = (
                        f"回读命中 {reads} >= 首轮写入 {baseline_write}（首轮已命中={baseline_read}），缓存命中达标；"
                        "但回读与写入数值不等，在客户侧严格等值校验（read == write）中可能触发失败，请提前关注"
                    )
                checks.append({
                    **_check("客户严格等值规则兼容性预警", None, warn_detail, "customer_strict_read_write_mismatch_warn"),
                    "evidence_status": "WARN",
                })
    if protocol == "messages" and not is_implicit:
        split_mode = str(rules.get("ttl_bucket_split_mode") or "enforce").lower()
        split = ev.get("cache_write_by_ttl") or {}
        if split_mode != "off" and _count(writes) and split and all(_count(v) for v in split.values()):
            ok_sum, emit_s = _apply_mode(sum(split.values()) == writes, split_mode)
            if emit_s:
                checks.append(_check(f"{phase} TTL 写入明细之和等于写入总量", ok_sum,
                                     f"5m={split.get('5m')}；1h={split.get('1h')}；总写入={writes}", "ttl_write_sum_mismatch"))
            other = "1h" if ev["requested_ttl"] == "5m" else "5m"
            if other in split:
                ok_other, emit_o = _apply_mode(split[other] == 0, split_mode)
                if emit_o:
                    checks.append(_check(f"{phase} 未写入其他 TTL 档", ok_other,
                                         f"请求 {ev['requested_ttl']}，其他档 {other}={split[other]}", "ttl_wrong_write_bucket"))
    elif protocol != "messages":
        bound_mode = str(rules.get("token_sum_bound_mode") or "enforce").lower()
        if is_implicit:
            if bound_mode != "off" and all(_count(v) for v in (incoming, reads)):
                ok_b, emit_b = _apply_mode(reads <= incoming, bound_mode)
                if emit_b:
                    checks.append(_check(f"{phase} 缓存读取量不超过总输入", ok_b,
                                         f"read={reads} <= input={incoming}", "ttl_token_sum_invalid"))
        else:
            if bound_mode != "off" and all(_count(v) for v in (incoming, writes, reads)):
                ok_b, emit_b = _apply_mode(writes + reads <= incoming, bound_mode)
                if emit_b:
                    checks.append(_check(f"{phase} 缓存读写总量不超过总输入", ok_b,
                                         f"read={reads} + write={writes} <= input={incoming}", "ttl_token_sum_invalid"))
    if protocol == "responses" and not is_implicit and vprof.get("check_applied_options_echo", True):
        echo_mode = str(rules.get("applied_options_echo_mode") or "enforce").lower()
        if echo_mode != "off":
            pctrl = _protocol_controls(cfg).get("responses") or {}
            expected_mode = (pctrl.get("valid_control") or {}).get("mode", "implicit")
            options = ev["applied_options"]
            matched = (isinstance(options, dict)
                       and options.get("mode") == expected_mode
                       and options.get("ttl") == ev["requested_ttl"])
            ok_e, emit_e = _apply_mode(matched, echo_mode)
            if emit_e:
                checks.append(_check(f"{phase} 服务端回显实际 TTL", ok_e,
                                     f"期望 mode={expected_mode}, ttl={ev['requested_ttl']}；实际={options!r}", "ttl_options_mismatch"))
    # Msh-* is supplemental vendor evidence controlled by headers_check_mode (enforce | info | off).
    headers_mode = _effective_headers_mode(cfg, rules, vprof)
    if headers_mode != "off":
        parsed_headers = {}
        header_keys = list((ev.get("header_values") or HEADER_NAMES).keys())
        for ttl in header_keys:
            raw = ev["header_values"].get(ttl)
            if not (ev.get("headers_present") or {}).get(ttl):
                required = headers_mode == "enforce"
                checks.append(_check(f"{phase} Msh 缓存写入头 {ttl}", False if required else None,
                                     "未返回；" + ("配置要求返回" if required else "读写仍由 usage 判定，实际 TTL 档位证据不完整" if protocol == "chat" else "仅补充证据，不影响判定"),
                                     "ttl_header_missing" if required else None))
                continue
            value = int(raw) if isinstance(raw, str) and raw.isascii() and raw.isdecimal() else raw
            good = _count(value)
            checks.append(_check(f"{phase} Msh 缓存写入头 {ttl} 合法", good,
                                 f"实际={raw!r}", "ttl_header_invalid"))
            if not good:
                continue
            parsed_headers[ttl] = value
            other = ttl != ev["requested_ttl"]
            expected = (ev["cache_write_by_ttl"].get(ttl) if protocol == "messages" and isinstance(ev.get("cache_write_by_ttl"), dict)
                        else (0 if other else writes))
            if _count(expected):
                checks.append(_check(f"{phase} Msh {ttl} 与响应体一致", value == expected,
                                     f"header={value}；body={expected}", "ttl_header_body_mismatch"))
        if len(parsed_headers) == len(header_keys) and len(header_keys) >= 2 and _count(writes):
            checks.append(_check(f"{phase} Msh 写入头合计等于写入总量", sum(parsed_headers.values()) == writes,
                                 f"headers={parsed_headers}；body={writes}", "ttl_header_sum_mismatch"))
    return checks


def run(pcc, nkey, cfg, modes, dry_run=False):
    node = _node_def(pcc, nkey)
    ncfg = _node_cfg(cfg, nkey)
    nrules = _node_rules(cfg, nkey)
    protocol, stream = node["protocol"], bool(node.get("stream"))
    url, hdrs = pcc.endpoint(cfg, protocol), pcc.headers(cfg, protocol)
    records, logs = [], []
    started_at, started = pcc.now_iso(), time.perf_counter()
    cfg["_active_node"] = (nkey, records, logs, started_at, started)
    allowed, deny_reason = _vendor_allowed(pcc, cfg)
    expected_statuses = nrules.get("expected_http_status") or [200]
    prefix_chars = ncfg.get("prefix_chars") or cfg["prefix_chars"]
    read_delay_s = ncfg["read_delay_s"] if ncfg.get("read_delay_s") is not None else cfg.get("cache_ttl_read_delay_s", 1)
    on_budget = str(nrules.get("on_budget_exhausted") or "ERROR").upper()
    for mode in modes:
        ttl = mode.removeprefix("ttl_")
        session_key = f"{nkey}-{mode}"
        common = pcc.prefix(prefix_chars)
        digest = hashlib.sha256(common.encode("utf-8")).hexdigest()
        body = request_body(pcc, cfg, protocol, ttl, stream, common, nkey=nkey)
        blocked = None
        for number in (1, 2):
            req_hdrs = pcc.headers(cfg, protocol, session_id=session_key, req_id=f"{session_key}-r{number}")
            r = {"seq": len(records) + 1, "case": pcc.case_key(node, mode), "mode": mode, "round": number,
                 "stream": stream, "status": "prepared", "sent": False, "method": "POST", "url": url,
                 "request_headers": pcc.masked_headers(req_hdrs, cfg["api_key"]), "request_body": copy.deepcopy(body),
                 "http_status": None, "latency_ms": None, "ttfb_ms": None, "ttft_ms": None, "request_id": "",
                 "response_headers": {}, "response_body": "", "text": "", "usage": {}, "stop_reason": None,
                 "tokens": pcc.token_metrics(protocol, {}), "error": None, "protocol_error": None, "analysis": None}
            r["ttl_evidence"] = evidence(pcc, protocol, r, ttl, digest, cfg=cfg)
            records.append(r)
            if not allowed:
                r.update(status="skipped", request_body=None, error=deny_reason)
            elif blocked or (cfg.get("_protocol_unavailable") or {}).get(protocol):
                r.update(status="blocked", request_body=None,
                         error=(cfg.get("_protocol_unavailable") or {}).get(protocol) or blocked)
            if r["status"] != "prepared":
                print(f"    [{r['case']} #{number}] {pcc.request_verdict(r)}（{r['error']}）", flush=True)
                if not dry_run:
                    pcc._save_request(cfg, nkey, r)
                continue
            if dry_run:
                shown = copy.deepcopy(body)
                prefix_note = f"<随机隔离前缀 {len(common)} 字；sha256={digest}>"
                if protocol == "chat":
                    shown["messages"][0]["content"] = prefix_note
                else:
                    shown["system" if protocol == "messages" else "instructions"] = prefix_note
                print(f"\n  --- [{node['id']} / {r['case']} {r['ttl_evidence']['phase']}] POST {url}")
                print("  headers:", json.dumps(r["request_headers"], ensure_ascii=False))
                print("  body:", json.dumps(shown, ensure_ascii=False))
                continue
            if number == 2 and read_delay_s:
                time.sleep(read_delay_s)
            pcc._send_request(cfg, nkey, r, req_hdrs, copy.deepcopy(body))
            analysis, budget_limited = analyze_cache_response(pcc, protocol, stream, r["response_body"])
            status_ok = r["http_status"] in expected_statuses
            budget_limited = budget_limited and status_ok and not r.get("error")
            error = (r.get("error") or (f"期望 HTTP {expected_statuses}，实际 {r['http_status']}" if not status_ok else None)
                     or analysis["error"])
            if budget_limited:
                r["generation_budget_exhausted"] = True
                if on_budget == "ERROR":
                    error = "生成输出预算耗尽；缓存计量保留并继续回读，整体记为运行 ERROR"
                    r["error_kind"] = "generation_budget_exhausted"
                elif on_budget == "WARN":
                    error = None
                else:
                    error = None
            r.update(text=analysis["text"], usage=analysis["usage"], stop_reason=analysis["stop_reason"],
                     protocol_error=analysis["error"], analysis=analysis, error=error,
                     status="failed" if error else "passed")
            metric_usage = copy.deepcopy(r["usage"])
            if protocol == "responses" and not isinstance(metric_usage.get("input_tokens_details"), dict):
                metric_usage["input_tokens_details"] = {}
            r["tokens"] = pcc.token_metrics(protocol, metric_usage, cfg)
            r["tokens"]["raw_usage"] = copy.deepcopy(r["usage"])
            r["ttl_evidence"] = evidence(pcc, protocol, r, ttl, digest, cfg=cfg)
            if protocol == "responses":
                value = r["ttl_evidence"]["cache_write_tokens"]
                r["tokens"]["cache_creation_tokens"] = value if _count(value) else None
            if number == 1 and not budget_limited and (r["status"] != "passed" or pcc._operational(r)):
                blocked = "写入请求未成功完成协议响应，回读前置条件不可用，未发送"
            logs.append(f"{r['case']} {r['ttl_evidence']['phase']}: HTTP {r['http_status']} {pcc.request_verdict(r)}")
            print(f"    [{r['case']} #{number}] {pcc.request_verdict(r)} HTTP {r['http_status']} "
                  f"write={r['ttl_evidence']['cache_write_tokens']} read={r['ttl_evidence']['cache_read_tokens']}", flush=True)
            pcc._save_request(cfg, nkey, r)
    if dry_run:
        return None
    return pcc.finish_evidence(judge(pcc, node, nkey, cfg, modes, records, logs, url, started_at,
                                     time.perf_counter() - started), cfg)


def judge(pcc, node, nkey, cfg, modes, records, logs, url, started_at, elapsed):
    ncfg = _node_cfg(cfg, nkey)
    nrules = _node_rules(cfg, nkey)
    vkey, vprof = resolve_vendor_profile(pcc, cfg)
    is_implicit = vprof.get("cache_mode") == "implicit_retention"
    on_budget = str(nrules.get("on_budget_exhausted") or "ERROR").upper()
    cases = []
    for mode in modes:
        rows = [r for r in records if r["mode"] == mode]
        ttl_tag = mode.removeprefix("ttl_")
        name = (f"{node['title']} · 隐式前缀冷写与回读" if ttl_tag == "implicit"
                else f"{node['title']} · {ttl_tag} 写入与回读")
        checks, metrics, state, ok = [], [], None, False
        if rows and all(r["status"] == "skipped" for r in rows):
            state, ok = "SKIP", None
            checks.append(_check("适用能力", None, rows[0].get("error") or "未满足运行前置，未发送请求"))
        elif rows and all(r["status"] == "blocked" for r in rows):
            state = "BLOCKED"
            checks.append({**_check("前置接入", None, "协议接入不可用，未发送请求"), "evidence_status": "BLOCKED"})
        else:
            checks.append(_check("写入与回读请求齐全", sorted(r["round"] for r in rows) == [1, 2],
                                 f"实际轮次={[r['round'] for r in rows]}", "ttl_requests_incomplete"))
            baseline_write = None
            baseline_read = None
            baseline_input = None
            for r in rows:
                phase = "写入" if r["round"] == 1 else "回读"
                budget = bool(r.get("generation_budget_exhausted"))
                checks.append(_check(f"{phase} 请求及协议结构完整", budget or (r["status"] == "passed" and not pcc._operational(r)),
                                     "合法输出预算终态；协议结构通过，生成未完成" if budget else r.get("error") or f"HTTP {r.get('http_status')}", "request_failed"))
                if budget:
                    if on_budget == "ERROR":
                        checks.append({**_check(f"{phase} 生成输出预算", False,
                                                "输出预算耗尽；保留缓存指标并继续回读，不据此认定缓存不兼容",
                                                "generation_budget_exhausted"), "evidence_status": "ERROR"})
                    elif on_budget == "WARN":
                        checks.append({**_check(f"{phase} 生成输出预算", None,
                                                "输出预算耗尽（按配置记 WARN）；保留缓存指标继续判定",
                                                "generation_budget_exhausted"), "evidence_status": "WARN"})
                ev = evidence(pcc, node["protocol"], r, ttl_tag, cfg=cfg)
                if r["round"] == 1:
                    if _count(ev.get("cache_write_tokens")):
                        baseline_write = ev["cache_write_tokens"]
                    if _count(ev.get("cache_read_tokens")):
                        baseline_read = ev["cache_read_tokens"]
                    if _count(ev.get("total_input_tokens")):
                        baseline_input = ev["total_input_tokens"]
                metrics.append(ev)
                r["ttl_evidence"] = ev
                if budget or (r["status"] == "passed" and not pcc._operational(r)):
                    checks.extend(_metric_checks(node["protocol"], ev, cfg, rules=nrules,
                                                 baseline_write=baseline_write, baseline_read=baseline_read,
                                                 baseline_input=baseline_input, vprof=vprof))
            ok = bool(rows) and all(c["ok"] is not False for c in checks)
            budget_err = on_budget == "ERROR" and any(r.get("generation_budget_exhausted") for r in rows if r["status"] not in ("blocked", "skipped"))
            op_err = any(pcc._operational(r) for r in rows if r["status"] not in ("blocked", "skipped"))
            state = "ERROR" if (budget_err or op_err) else "PASS" if ok else "FAIL"
        reasons = sorted({c["reason"] for c in checks if c["ok"] is False and c.get("reason")})
        warnings = [c for c in checks if c.get("evidence_status") == "WARN"]
        case_summary = name + "：" + state + ("；" + ", ".join(reasons) if reasons else "")
        if warnings:
            case_summary += f"（含 {len(warnings)} 项 WARN 预警，不影响主判定）"
        cases.append({"key": pcc.case_key(node, mode), "mode": mode, "name": name, "ok": ok,
                      "evidence_status": state, "summary": case_summary, "warning_count": len(warnings),
                      "checks": checks, "metrics": {"observations": metrics, "ttl_lifetime_verified": False}, "reasons": reasons})
    counted = [case for case in cases if case["ok"] is not None]
    ok = all(c["ok"] for c in counted) if counted else None
    state = pcc.EV.aggregate(pcc.EV.status(c) for c in cases)
    if is_implicit:
        conclusion = (f"隐式缓存冷写与即时回读检查通过（适配档位：{vprof.get('label', vkey)}）" if ok
                      else "未满足运行前置，已跳过" if ok is None
                      else f"隐式缓存冷写或即时回读检查未通过（适配档位：{vprof.get('label', vkey)}）")
    else:
        conclusion = ("缓存 TTL 参数、写入与即时回读检查通过" if ok else "未满足运行前置，已跳过" if ok is None else "缓存 TTL 参数、写入或回读检查未通过")
    if on_budget == "ERROR" and any(r.get("generation_budget_exhausted") for r in records):
        conclusion = "生成输出预算不足（ERROR）；已保留缓存计量并继续回读，缓存检查项单独列示，不能据此认定缓存不兼容"
    if not is_implicit and node["protocol"] == "chat" and any(not all((r.get("ttl_evidence") or {}).get("headers_present", {}).values()) for r in records if r.get("status") == "passed"):
        conclusion += "；部分响应缺少 TTL 分档头，读写可核验但实际 TTL 档位证据不完整"
    customer_eq_warns = sum(
        1 for c in cases for ck in (c.get("checks") or [])
        if ck.get("reason") == "customer_strict_read_write_mismatch_warn"
    )
    if customer_eq_warns:
        conclusion += f"；含 {customer_eq_warns} 项客户严格等值规则兼容性预警（首轮已命中默认前缀导致回读 > 写入，不影响本套件 PASS）"
    conclusion += "；本用例未等待真实缓存过期，真实留存请使用「真实 TTL 存活与过期验证」" if is_implicit else "；本用例未等待 TTL 到期，未验证真实 5 分钟/1 小时存活与过期"
    logs.append(conclusion)
    params = pcc.parameters(cfg, node)
    params.update({
        "cache_provider": cfg.get("cache_provider"),
        "ttl_vendor_profile": vkey,
        "ttl_vendor_label": vprof.get("label", vkey),
        "cache_mode": vprof.get("cache_mode", "explicit_ttl"),
        "cache_ttl_values": ncfg.get("ttl_values") or vprof.get("ttl_values") or cfg.get("cache_ttl_values"),
        "cache_ttl_read_delay_s": ncfg["read_delay_s"] if ncfg.get("read_delay_s") is not None else cfg.get("cache_ttl_read_delay_s"),
        "cache_ttl_max_output_tokens": ncfg.get("max_output_tokens") or cfg.get("cache_ttl_max_output_tokens"),
        "headers_check_mode": _effective_headers_mode(cfg, nrules, vprof),
        "rules": copy.deepcopy(nrules),
    })
    params["official_reference"] = REFERENCES[node["protocol"]]
    warning_total = sum(c.get("warning_count", 0) for c in cases)
    return {"node": nkey, "id": node["id"], "title": node["title"], "icon": node["icon"],
            "protocol": node["protocol"], "url": url, "report_status_source": pcc.HIST_LABEL,
            "report_status": node["report_status"], "ok": ok, "evidence_status": state,
            "summary": {"ok": ok, "conclusion": conclusion, "ttl_lifetime_verified": False,
                        "vendor_profile": vkey, "cache_mode": vprof.get("cache_mode", "explicit_ttl"),
                        "warning_count": warning_total,
                        "cases": {c["key"]: c["ok"] for c in cases}}, "cases": cases, "records": records,
            "logs": logs, "started_at": started_at, "ended_at": pcc.now_iso(), "elapsed_s": elapsed,
            "pass_n": sum(bool(c["ok"]) for c in cases), "total_n": len(counted), "parameters": params}
