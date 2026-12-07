"""Observed GLM-5.3 comparisons, independent of protocol/cache verdicts.

The portable reference is adjacent to this module. Reference generation shares
the same safe request/usage extraction used for current-channel observations.
No credentials, endpoint URLs, prompt text, or full response bodies are stored.
"""
from __future__ import annotations

import copy
import hashlib
import html
import json
import re
from collections import Counter
from pathlib import Path

if __package__:
    from . import pcc_profiles as PROFILES
    from .pcc_protocol_checks import is_glm53
else:
    import pcc_profiles as PROFILES
    from pcc_protocol_checks import is_glm53


REFERENCE_PATH = Path(__file__).with_name("glm53_official_reference.json")
OBSERVATION_NOTE = "仅比较已记录的官方与本通道观测，不新增通过/失败条件，不改变原用例判定。"
ACCOUNTING_NOTE = "Messages 按官方 input+cache_read 解读隐式缓存总输入；缺 creation 保留缺失。无同请求冷暖对照时，不推定通道实际计量或收费。"


def _eligible(cfg):
    try:
        return is_glm53(cfg) and PROFILES.vendor_family(cfg) == "glm" and PROFILES.resolve_cache_provider(cfg) == "glm"
    except (TypeError, ValueError):
        return False


def _safe_excerpt(text):
    if not isinstance(text, str) or not text or len(text) > 160:
        return None
    if re.search(r"(?i)\b(?:sk-|bearer\s|authorization|api[-_ ]?key|access[-_ ]?token)|https?://", text):
        return None
    return text


def _json_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _safe_usage(usage):
    if not isinstance(usage, dict):
        return {}
    keys = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens",
            "prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens", "total_tokens")
    output = {key: usage[key] for key in keys if type(usage.get(key)) is int and usage[key] >= 0}
    for key in ("input_tokens_details", "prompt_tokens_details", "output_tokens_details", "completion_tokens_details"):
        details = usage.get(key)
        if isinstance(details, dict):
            output[key] = {name: details[name] for name in ("cached_tokens", "cache_write_tokens", "thinking_tokens", "reasoning_tokens")
                           if type(details.get(name)) is int and details[name] >= 0}
    return output


def request_contract(record, protocol):
    """Public comparison fields only; never persist the original request body."""
    body = record.get("request_body")
    if not isinstance(body, dict):
        return copy.deepcopy(record.get("request_contract") or {})
    controls = {}
    def walk(value, path="$"):
        if isinstance(value, dict):
            for key, item in value.items():
                child = path + "." + key
                if key in ("cache_control", "prompt_cache_options") and isinstance(item, dict):
                    controls[child] = {name: item[name] for name in ("type", "mode", "ttl")
                                       if isinstance(item.get(name), str) and len(item[name]) <= 32}
                elif key == "prompt_cache_breakpoint":
                    controls[child] = bool(item)
                elif key not in ("input_schema", "parameters"):
                    walk(item, child)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, path + f"[{index}]")
    walk(body)
    prefix = body.get("system") if protocol == "messages" else body.get("instructions")
    if isinstance(prefix, str):
        chars = len(prefix)
    elif isinstance(prefix, list):
        chars = sum(len(block.get("text", "")) for block in prefix
                    if isinstance(block, dict) and isinstance(block.get("text"), str))
    else:
        chars = 0
    result = {"stream": bool(record.get("stream", body.get("stream", False))),
              "max_output_tokens": body.get("max_tokens", body.get("max_output_tokens", body.get("max_completion_tokens"))),
              "prefix_chars": chars, "tool_count": len(body.get("tools") or []),
              "cache_controls": controls, "request_sha256": _json_hash(body)}
    for key, allowed in (("thinking", ("type", "budget_tokens")), ("reasoning", ("effort", "summary"))):
        if isinstance(body.get(key), dict):
            result[key] = {name: body[key][name] for name in allowed
                           if type(body[key].get(name)) in (str, int, bool)}
    if "prompt_cache_key" in body:
        result["prompt_cache_key_present"] = True
    return result


def _request(record, protocol):
    usage = record.get("usage") or {}
    source = "parsed_usage"
    if not usage:
        events = (record.get("cache_evidence") or {}).get("response_accounting") or []
        observed = [event.get("usage") for event in events if isinstance(event, dict) and isinstance(event.get("usage"), dict)]
        if observed:
            usage, source = observed[-1], "raw_accounting_observation_protocol_not_accepted"
    result = {key: record.get(key) for key in ("round", "stream", "status", "sent", "http_status", "protocol_error", "error_kind")}
    result.update(usage=_safe_usage(usage), usage_source=source, request_contract=request_contract(record, protocol))
    response_observable = record.get("http_status") == 200 and not record.get("error_kind")
    text = (record.get("text") or "") if response_observable else ""
    text_source = "parsed_application_text"
    if not text and response_observable and protocol == "messages" and record.get("stream"):
        parts = []
        for line in str(record.get("response_body") or "").splitlines():
            if not line.startswith("data:"):
                continue
            try:
                event = json.loads(line[5:].strip())
            except (ValueError, TypeError):
                continue
            delta = event.get("delta") if isinstance(event, dict) else None
            if (isinstance(event, dict) and event.get("type") == "content_block_delta" and isinstance(delta, dict)
                    and delta.get("type") == "text_delta" and isinstance(delta.get("text"), str)):
                parts.append(delta["text"])
        text = "".join(parts)
        text_source = "raw_text_delta_only_protocol_not_accepted"
    excerpt = _safe_excerpt(text)
    if excerpt:
        result.update(application_text_excerpt=excerpt, application_text_source=text_source)
    return result


def _case(case, records, protocol):
    metrics = case.get("metrics") or {}
    return {"key": case.get("key"), "mode": case.get("mode"),
            "evidence_status": case.get("evidence_status") or ("PASS" if case.get("ok") is True else "FAIL" if case.get("ok") is False else "NC"),
            "metrics": {key: copy.deepcopy(metrics[key]) for key in
                        ("raw_rate", "expected_measured_requests", "valid_measured_requests", "excluded_warmup_rounds",
                         "cached_tokens_sum", "input_tokens_sum", "thresholds_enforced") if key in metrics},
            "checks": [{"name": ck.get("name"), "ok": ck.get("ok"), "reason": ck.get("reason")}
                       for ck in case.get("checks", [])],
            "requests": [_request(record, protocol) for record in records if record.get("case") == case.get("key")]}


def _parameters(node, cfg):
    source = node.get("parameters") or cfg
    result = {key: copy.deepcopy(source[key]) for key in
              ("attempts", "cache_hit_threshold", "cache_provider", "prefix_chars", "max_output_tokens",
               "effective_cache_warmup_rounds", "supports_thinking", "cache_thresholds_enforced") if key in source}
    protocol = node.get("protocol")
    effective = source.get("effective_protocol") or (cfg.get("protocols") or {}).get(protocol) or {}
    result["usage_input_semantics"] = effective.get("usage_input_semantics", cfg.get("messages_input_tokens_semantics", "uncached")) if protocol == "messages" else "total"
    return result


def build_official_reference(results, cfg, *, reference_id, captured_at, cold_warm_records=(), provenance=None):
    """Extract a portable safe reference from parsed nodes and original probe rows."""
    if not _eligible(cfg):
        raise ValueError("官方对照只支持确切 GLM-5.3 型号及 glm 厂商契约")
    probe = []
    for row in cold_warm_records:
        probe.append({"round": row.get("round"), "phase": "cold" if row.get("round") == 1 else "warm",
                      "http_status": row.get("http_status", row.get("status")),
                      "request_sha256": row.get("body_sha256", row.get("request_sha256")),
                      "usage": _safe_usage(row.get("usage"))})
    hashes = [row["request_sha256"] for row in probe]
    return {"schema_version": 1, "family": "glm", "model_version": "glm-5.3",
            "reference_id": str(reference_id), "captured_at": str(captured_at),
            "provenance": {key: str(value) for key, value in (provenance or {}).items() if key in ("provider", "source")},
            "cold_warm_probe": {"source": "official_usage_20261118_194246.jsonl",
                                "same_request": bool(len(probe) > 1 and all(hashes) and len(set(hashes)) == 1
                                                     and all(row["http_status"] == 200 for row in probe)), "records": probe},
            "nodes": [{"node": node["node"], "protocol": node["protocol"], "parameters": _parameters(node, cfg),
                       "cases": [_case(case, node.get("records") or [], node["protocol"]) for case in node.get("cases", [])]}
                      for node in results if node.get("protocol") in ("messages", "responses", "chat")]}


def _usage_values(requests, protocol):
    values = []
    for request in requests:
        usage = request.get("usage") or {}
        incoming = usage.get("prompt_tokens") if protocol == "chat" else usage.get("input_tokens")
        if protocol == "messages":
            read = usage.get("cache_read_input_tokens")
            write = usage.get("cache_creation_input_tokens")
        else:
            details = usage.get("prompt_tokens_details" if protocol == "chat" else "input_tokens_details") or {}
            read = details.get("cached_tokens", usage.get("prompt_cache_hit_tokens"))
            write = details.get("cache_write_tokens")
        if incoming is not None or read is not None:
            values.append({"round": request.get("round"), "input": incoming, "read": read, "write": write})
    return values


def _overview(case, parameters, protocol):
    requests = case.get("requests") or []
    sent = [request for request in requests if request.get("sent") is not False]
    http = dict(sorted(Counter(str(request.get("http_status")) for request in sent).items()))
    structural = [request.get("protocol_error") for request in sent if request.get("protocol_error")]
    checked = [request for request in sent if request.get("http_status") == 200 and not request.get("error_kind")]
    failed_checks = sorted({check.get("reason") or check.get("name") or "unknown" for check in case.get("checks", [])
                            if check.get("ok") is False})
    contracts = [{key: value for key, value in (request.get("request_contract") or {}).items() if key != "request_sha256"}
                 for request in sent]
    return {"status": case.get("evidence_status", "NC"), "http_statuses": http, "sent_requests": len(sent),
            "structure_checked_requests": len(checked), "protocol_errors": sorted(set(structural)),
            "failed_checks": failed_checks, "usage_input_semantics": parameters.get("usage_input_semantics"),
            "usage_observations": _usage_values(sent, protocol), "cache_rate": (case.get("metrics") or {}).get("raw_rate"),
            "cache_measured_requests": (case.get("metrics") or {}).get("valid_measured_requests"),
            "internal_threshold": parameters.get("cache_hit_threshold"),
            "thresholds_enforced": (case.get("metrics") or {}).get("thresholds_enforced", parameters.get("cache_thresholds_enforced", True)),
            "application_text_samples": list(dict.fromkeys(request.get("application_text_excerpt") for request in sent
                                                            if request.get("application_text_excerpt")))[:2],
            "raw_text_observation": any(request.get("application_text_source") == "raw_text_delta_only_protocol_not_accepted"
                                        for request in sent),
            "request_contracts": list({json.dumps(value, sort_keys=True): value for value in contracts}.values())}


def _accounting_observation(case, protocol, probe):
    if protocol != "messages" or "cache" not in (case.get("key") or "") and case.get("mode") not in ("fixed_prefix", "multi_turn"):
        return []
    notes = []
    records = probe.get("records") or []
    if probe.get("same_request") and len(records) >= 2:
        first, last = records[0].get("usage", {}), records[-1].get("usage", {})
        notes.append(f"官方同请求冷暖实测：input {first.get('input_tokens')}→{last.get('input_tokens')}，cache_read {first.get('cache_read_input_tokens')}→{last.get('cache_read_input_tokens')}；input 为未缓存部分。")
    by_hash = {}
    for request in case.get("requests") or []:
        digest = (request.get("request_contract") or {}).get("request_sha256")
        if digest and request.get("http_status") == 200:
            by_hash.setdefault(digest, []).append(request)
    direct = False
    for requests in by_hash.values():
        if len(requests) < 2:
            continue
        cold = next((r for r in requests if (r.get("usage") or {}).get("cache_read_input_tokens") == 0), None)
        warm = next((r for r in requests if (r.get("usage") or {}).get("cache_read_input_tokens", 0) > 0), None)
        if cold and warm:
            direct = True
            ci, wi = cold["usage"].get("input_tokens"), warm["usage"].get("input_tokens")
            if ci == wi:
                notes.append("本通道同请求冷暖对照中 input 未随缓存命中下降，与官方观测不同；疑似包含缓存的口径差异，不能据此认定实际收费。")
            else:
                notes.append(f"本通道同请求冷暖 input {ci}→{wi}；仅报告该对照的计数字段变化。")
            break
    if not direct:
        notes.append("本用例请求尾部或历史逐轮变化，没有本通道同请求冷暖对照；仅按官方公式列计数与命中率，不认定 input 实际含缓存或收费差异。")
    return notes


def attach_official_comparison(result, cfg, reference=None):
    """Attach observations only. All existing verdict/check fields stay unchanged."""
    result.pop("official_comparison", None)
    if not _eligible(cfg):
        return result
    accounting = (ACCOUNTING_NOTE if result.get("protocol") == "messages"
                  and any(case.get("mode") in ("fixed_prefix", "multi_turn") for case in result.get("cases", [])) else "")
    note = {"observational_only": True, "affects_verdict": False, "model_version": "glm-5.3",
            "note": OBSERVATION_NOTE, "accounting_note": accounting, "rows": []}
    if reference is None:
        try:
            reference = json.loads(REFERENCE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            note.update(status="reference_unavailable", detail="未找到可读取的官方实测对照，未套用其他型号或推定官方结果。")
            result["official_comparison"] = note
            return result
    if not isinstance(reference, dict) or reference.get("schema_version") != 1 or reference.get("family") != "glm" or reference.get("model_version") != "glm-5.3":
        note.update(status="reference_not_applicable", detail="官方对照的版本或契约不匹配，未作比较。")
        result["official_comparison"] = note
        return result
    official_node = next((node for node in reference.get("nodes", []) if node.get("node") == result.get("node")
                          and node.get("protocol") == result.get("protocol")), None)
    note.update(reference_id=reference.get("reference_id"), captured_at=reference.get("captured_at"),
                reference_sha256=_json_hash(reference), reference_file=REFERENCE_PATH.name,
                status="compared" if official_node else "not_measured")
    if not official_node:
        note["detail"] = "官方基线没有此节点的实测项，不作能力外推。"
        result["official_comparison"] = note
        return result
    protocol = result["protocol"]
    params = _parameters(result, cfg)
    for case in result.get("cases", []):
        official_case = next((item for item in official_node.get("cases", []) if item.get("key") == case.get("key")), None)
        current_case = _case(case, result.get("records") or [], protocol)
        current = _overview(current_case, params, protocol)
        if not official_case or not any(r.get("sent") is not False for r in official_case.get("requests", [])):
            note["rows"].append({"case": case.get("key"), "official": None, "current": current,
                                 "comparison_basis": "not_measured", "differences": ["官方无此用例实测请求，未作比较。"]})
            continue
        official = _overview(official_case, official_node.get("parameters") or {}, protocol)
        if current["sent_requests"] == 0:
            note["rows"].append({"case": case.get("key"), "official": official, "current": current,
                                 "comparison_basis": "current_not_executed",
                                 "differences": ["本通道该用例未发送（配置跳过或前置阻塞）；保留官方实测供参考，不作本通道兼容性结论。"]})
            continue
        differences = []
        for key, label in (("http_statuses", "HTTP 分布"), ("protocol_errors", "协议结构"),
                           ("failed_checks", "用例检查"), ("usage_input_semantics", "缓存计数解释口径")):
            if official[key] != current[key]:
                differences.append(label + "与官方记录不同。")
        if current["protocol_errors"]:
            differences.append("本通道具体结构错误：" + "；".join(current["protocol_errors"]))
        if current["application_text_samples"] != official["application_text_samples"]:
            differences.append("应用正文观测不同：官方=" + repr(official["application_text_samples"])
                               + "；本通道=" + repr(current["application_text_samples"]) + "。")
        if current["raw_text_observation"]:
            differences.append("本通道正文片段从原始 SSE 的 text_delta 单独提取，仅作排查线索；未提取 thinking_delta，也未将不合规协议改判通过。")
        conditions_match = official["request_contracts"] == current["request_contracts"]
        if not conditions_match:
            changed = sorted({key for contract in official["request_contracts"] + current["request_contracts"] for key in contract
                              if {json.dumps(item.get(key), sort_keys=True) for item in official["request_contracts"]}
                              != {json.dumps(item.get(key), sort_keys=True) for item in current["request_contracts"]}})
            differences.append("请求条件不同（" + ", ".join(changed) + "），结果仅并列观察。")
        if official["cache_rate"] is not None and current["cache_rate"] is not None:
            delta = (current["cache_rate"] - official["cache_rate"]) * 100
            basis = "内部强制验收门槛" if current["thresholds_enforced"] else "内部参考目标，仅说明差异"
            target = f"{current['internal_threshold']:.0%}" if type(current['internal_threshold']) in (int, float) else "未设置"
            differences.append(f"命中率相差 {delta:+.2f} 个百分点；{target} 为{basis}，官方样本不是额外门槛。")
        elif official["cache_rate"] is not None or current["cache_rate"] is not None:
            differences.append("一侧没有完整、可用的缓存测量，不能计算命中率差值。")
        if not differences:
            differences.append("上述 HTTP、结构、检查和口径指标未见差异；这不等于全部行为完全相同。")
        differences += _accounting_observation(current_case, protocol, reference.get("cold_warm_probe") or {})
        note["rows"].append({"case": case.get("key"), "official": official, "current": current,
                             "comparison_basis": "same_case_comparable_conditions" if conditions_match else "same_case_different_conditions",
                             "differences": differences})
    result["official_comparison"] = note
    return result


def _describe(value):
    if value is None:
        return "未实测"
    http = "、".join(f"{code}×{count}" for code, count in value["http_statuses"].items()) or "未发送"
    parts = [f"用例 {value['status']}；HTTP {http}",
             "结构：" + ("；".join(value["protocol_errors"]) if value["protocol_errors"] else
                        "本地解析未报结构错误" if value["structure_checked_requests"] else "未取得可检查响应")]
    if value["failed_checks"]:
        parts.append("未通过检查：" + ", ".join(value["failed_checks"]))
    if value["application_text_samples"]:
        parts.append(("原始 SSE 正文线索=" if value["raw_text_observation"] else "正文片段=") + repr(value["application_text_samples"]))
    if value["cache_rate"] is not None:
        basis = "强制验收" if value["thresholds_enforced"] else "仅参考"
        target = f"{value['internal_threshold']:.0%}" if type(value['internal_threshold']) in (int, float) else "未设置"
        parts.append(f"缓存 {value['cache_rate']:.2%}（{value['cache_measured_requests']} 测量轮，内部目标 {target}，{basis}）")
    usage = value["usage_observations"]
    if usage:
        first, last = usage[0], usage[-1]
        parts.append(f"usage input {first['input']}→{last['input']}，read {first['read']}→{last['read']}；解释口径 {value['usage_input_semantics']}")
    return "；".join(parts)


def comparison_md(node):
    value = node.get("official_comparison")
    if not value:
        return []
    escape = lambda text: str(text).replace("|", "\\|").replace("\n", " ")
    lines = ["**官方实测对比（仅观测）**", "", value["note"],
             f"对照标识：{value.get('reference_id', '无')}；采集时间：{value.get('captured_at', '无')}。", ""]
    if value.get("detail"):
        lines += [value["detail"], ""]
    if value.get("rows"):
        lines += ["| 用例 | 官方实测 | 本通道实测 | 差异与限制 |", "|---|---|---|---|"]
        lines += ["| " + " | ".join(escape(item) for item in
                   (row["case"], _describe(row["official"]), _describe(row["current"]), " ".join(row["differences"]))) + " |"
                  for row in value["rows"]]
        lines += [""]
        if value["accounting_note"]:
            lines += [value["accounting_note"], ""]
    return lines


def comparison_html(node):
    value = node.get("official_comparison")
    if not value:
        return ""
    esc = lambda text: html.escape(str(text))
    output = '<div class="official-comparison" style="overflow-x:auto"><h3>官方实测对比（仅观测）</h3><p>' + esc(value["note"]) + '</p>'
    output += '<p>对照标识：' + esc(value.get("reference_id", "无")) + '；采集时间：' + esc(value.get("captured_at", "无")) + '。</p>'
    if value.get("detail"):
        output += '<p>' + esc(value["detail"]) + '</p>'
    if value.get("rows"):
        output += '<table style="table-layout:fixed;min-width:760px;overflow-wrap:anywhere"><colgroup><col style="width:14%"><col style="width:25%"><col style="width:25%"><col style="width:36%"></colgroup><tr><th>用例</th><th>官方实测</th><th>本通道实测</th><th>差异与限制</th></tr>'
        for row in value["rows"]:
            output += '<tr>' + ''.join('<td>' + esc(item) + '</td>' for item in
                       (row["case"], _describe(row["official"]), _describe(row["current"]), ' '.join(row["differences"]))) + '</tr>'
        output += '</table>'
        if value["accounting_note"]:
            output += '<p>' + esc(value["accounting_note"]) + '</p>'
    return output + '</div>'
