"""Read-only explanations of raw evidence; never substitutes for suite verdicts."""
from __future__ import annotations

import hashlib
import json
import copy
from collections import Counter


DIAGNOSTIC_NOTE = "仅展示原始响应中的观测证据，不代表协议通过，不改变用例判定。"
CACHE_NOTE = (
    "口径敏感性分析不自动选择语义、不改变判定；Messages input_tokens 是否包含缓存读取/写入，"
    "须由供应商确认。缓存写入不计入缓存命中分子。预热轮次按本次生效配置排除，不计入命中率。"
)


def _json(raw):
    def pairs(items):
        obj = {}
        for key, value in items:
            if key in obj:
                raise ValueError("duplicate JSON key")
            obj[key] = value
        return obj

    def invalid_constant(value):
        raise ValueError("invalid JSON constant")

    value = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid_constant)
    pending = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        if depth > 64:
            raise ValueError("JSON nesting too deep for diagnostics")
        if isinstance(item, dict):
            pending.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)
    return value


def _events(body):
    """SSE data lines may be folded across lines; LF, CRLF and CR are accepted."""
    event, data = "", []
    for line in body.replace("\r\n", "\n").replace("\r", "\n").split("\n") + [""]:
        if not line:
            if data:
                yield event, "\n".join(data)
            event, data = "", []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if field == "event":
            event = value
        elif field == "data":
            data.append(value)


def request_diagnostics(protocol, record):
    """Extract Messages SSE observations even if a header-level field is absent.

    This is deliberately a diagnostic pass, not a second protocol validator.
    A complete extraction does not clear any protocol error in the original run.
    """
    out = {"diagnostic_only": True, "affects_verdict": False, "note": DIAGNOSTIC_NOTE,
           "applicable": False, "issues": [], "extraction_complete": False,
           "observed": {"text": "", "tool_calls": [], "stop_reason": None,
                        "message_start": False, "message_stop": False, "events": {}, "usage": {}},
           "reasoning_note": "仅记录供应商返回的 reasoning_tokens/thinking_tokens 原值，不据此推断耗时原因；supports_thinking=false 只跳过显式思考用例，不等于关闭模型默认思考。"}
    if not isinstance(record, dict) or protocol not in ("messages", "responses"):
        return out
    out["applicable"] = True
    observed, blocks = out["observed"], {}

    def merge_usage(usage):
        if isinstance(usage, dict):
            for key, value in usage.items():
                try:
                    safe_value = _json(json.dumps(value, allow_nan=False))
                except (ValueError, TypeError, RecursionError):
                    out["issues"].append({"code": "usage_value_unreadable", "field": "usage." + str(key),
                                          "detail": "该用量字段无法安全复制，原值保留在原始响应中；未填充替代计数"})
                    continue
                if key == "output_tokens_details" and isinstance(value, dict):
                    old = observed["usage"].get(key)
                    observed["usage"][key] = {**(old if isinstance(old, dict) else {}), **safe_value}
                else:
                    observed["usage"][key] = safe_value
        details = observed["usage"].get("output_tokens_details")
        details = details if isinstance(details, dict) else {}
        observed["reasoning_token_fields"] = {
            key: copy.deepcopy(details[key]) for key in ("reasoning_tokens", "thinking_tokens") if key in details
        }

    merge_usage(record.get("usage"))
    if record.get("stream") is not True:
        try:
            raw_obj = _json(record.get("response_body", ""))
            if isinstance(raw_obj, dict):
                merge_usage(raw_obj.get("usage"))
        except (ValueError, TypeError, RecursionError):
            pass
        return out
    if protocol != "messages":
        return out

    def issue(code, field, detail):
        out["issues"].append({"code": code, "field": field, "detail": detail})

    body = record.get("response_body")
    if not isinstance(body, str) or not body.strip():
        issue("empty_response", "response_body", "未取得可读取的原始 SSE 响应")
        return out
    interrupted = bool(record.get("error_kind") == "interrupted" or record.get("response_body_truncated"))
    extraction_bad = False
    for event, raw in _events(body):
        try:
            obj = _json(raw)
        except (ValueError, TypeError, RecursionError):
            issue("invalid_event_json", "data", "事件数据无法安全解析为有效、无歧义的 JSON")
            extraction_bad = True
            continue
        if not isinstance(obj, dict):
            issue("invalid_event_data", "data", "事件数据不是 JSON 对象")
            extraction_bad = True
            continue
        kind = obj.get("type") or event
        if not isinstance(kind, str) or not kind:
            issue("missing_event_type", "data.type", "无法识别事件类型")
            extraction_bad = True
            continue
        if event and obj.get("type") and event != obj["type"]:
            issue("event_type_mismatch", "data.type", "SSE event 与 data.type 不一致")
            extraction_bad = True
        observed["events"][kind] = observed["events"].get(kind, 0) + 1
        if kind == "message_start":
            if observed["message_start"]:
                issue("duplicate_message_start", "message_start", "重复的起始事件")
                extraction_bad = True
            observed["message_start"] = True
            message = obj.get("message")
            if not isinstance(message, dict):
                issue("invalid_start_message", "message_start.message", "起始消息不是对象")
                extraction_bad = True
            elif "content" not in message:
                issue("message_start_content_missing", "message_start.message.content",
                      "起始消息缺少 content；官方 Messages SSE 格式应包含空数组 content: []")
            elif not isinstance(message["content"], list):
                issue("message_start_content_not_array", "message_start.message.content",
                      "起始消息 content 不是数组")
            if isinstance(message, dict):
                merge_usage(message.get("usage"))
            continue
        if kind == "message_stop":
            observed["message_stop"] = True
            continue
        if kind == "message_delta":
            delta = obj.get("delta")
            if isinstance(delta, dict) and isinstance(delta.get("stop_reason"), str):
                observed["stop_reason"] = delta["stop_reason"]
            merge_usage(obj.get("usage"))
            continue
        if kind not in {"content_block_start", "content_block_delta", "content_block_stop"}:
            if kind == "error":
                issue("server_error_event", "error", "原始流包含服务端 error 事件")
                extraction_bad = True
            continue
        idx = obj.get("index")
        if type(idx) is not int or idx < 0:
            issue("invalid_block_index", "index", "内容块索引不是非负整数")
            extraction_bad = True
            continue
        if kind == "content_block_start":
            block = obj.get("content_block")
            if idx in blocks or not isinstance(block, dict):
                issue("invalid_block_start", "content_block_start", "内容块重复开始或不是对象")
                extraction_bad = True
                continue
            blocks[idx] = {"block": block, "text": block.get("text", ""),
                           "args": [], "stopped": False, "bad": False}
            continue
        state = blocks.get(idx)
        if state is None or state["stopped"]:
            issue("invalid_block_sequence", "content_block", "内容块尚未开始或已结束")
            extraction_bad = True
            continue
        if kind == "content_block_stop":
            state["stopped"] = True
            continue
        delta = obj.get("delta")
        if not isinstance(delta, dict):
            state["bad"] = extraction_bad = True
            continue
        typ = state["block"].get("type")
        if delta.get("type") == "text_delta":
            if typ == "text" and isinstance(delta.get("text"), str) and isinstance(state["text"], str):
                state["text"] += delta["text"]
            else:
                state["bad"] = extraction_bad = True
        elif delta.get("type") == "input_json_delta":
            if typ == "tool_use" and isinstance(delta.get("partial_json"), str):
                state["args"].append(delta["partial_json"])
            else:
                state["bad"] = extraction_bad = True
    for idx in sorted(blocks):
        state, block = blocks[idx], blocks[idx]["block"]
        if not state["stopped"] or state["bad"]:
            extraction_bad = True
        if block.get("type") == "text" and isinstance(state["text"], str):
            observed["text"] += state["text"]
        if block.get("type") != "tool_use":
            continue
        raw_args = "".join(state["args"])
        try:
            args = _json(raw_args or "{}") if state["args"] else block.get("input")
        except (ValueError, TypeError, RecursionError):
            args = None
        if not isinstance(args, dict):
            args = None
            extraction_bad = True
            issue("tool_arguments_invalid", f"content[{idx}].input", "观测到工具块，但参数无法还原为 JSON 对象")
        observed["tool_calls"].append({
            "index": idx, "name": block.get("name") if isinstance(block.get("name"), str) else None,
            "id": block.get("id") if isinstance(block.get("id"), str) else None,
            "input": args, "block_stopped": state["stopped"],
            "arguments_complete": bool(state["stopped"] and not state["bad"] and args is not None),
        })
    out["extraction_complete"] = bool(observed["message_start"] and observed["message_stop"]
                                      and not extraction_bad and not interrupted)
    return out


def _integer(value):
    return type(value) is int and value >= 0


def _counts(protocol, record, implicit_cache=None):
    if record.get("status") != "passed" or record.get("http_status") != 200 or record.get("sent") is False:
        return None, "request_not_successful"
    if record.get("error") or record.get("protocol_error") or record.get("response_body_truncated"):
        return None, "request_incomplete_or_invalid"
    usage = record.get("usage")
    if not isinstance(usage, dict):
        return None, "usage_missing"
    incoming = usage.get("input_tokens")
    if protocol == "messages":
        cached = usage.get("cache_read_input_tokens")
        if cached is None and record.get("cache_zero_omitted"):
            cached = 0
        written = usage.get("cache_creation_input_tokens", 0 if implicit_cache is None else None)
        if "cache_creation_input_tokens" in usage and written is None:
            return None, "cache_fields_missing_or_invalid"
    else:
        details = usage.get("input_tokens_details")
        cached = details.get("cached_tokens") if isinstance(details, dict) else None
        written = 0
    if not all(_integer(v) for v in (incoming, cached)) or (written is not None and not _integer(written)):
        return None, "cache_fields_missing_or_invalid"
    return (incoming, cached, written), None


def _prefix_hash(protocol, record):
    body = record.get("request_body")
    if not isinstance(body, dict):
        return None
    value = body.get("system" if protocol == "messages" else "instructions")
    if isinstance(value, str):
        parts = [value]
    elif protocol == "messages" and isinstance(value, list) and value and all(
        isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
        for block in value
    ):
        parts = [block["text"] for block in value]
    else:
        return None
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def cache_diagnostics(protocol, records, modes, configured_semantics, expected_rounds=10, warmup_rounds=None, implicit_cache=None):
    """Sensitivity estimates require every configured measurement round.

    The legacy default is one warmup plus nine measured rounds. A caller explicitly
    choosing another sample count must pass it; completeness is never inferred
    from however many rows happened to survive an interrupted run.
    """
    out = {"diagnostic_only": True, "affects_verdict": False, "note": CACHE_NOTE,
           "configured_semantics": configured_semantics if isinstance(configured_semantics, str) else None,
           "warmup_round": 1, "expected_rounds": expected_rounds, "modes": {}}
    if protocol not in {"messages", "responses"} or type(expected_rounds) is not int or expected_rounds < 2:
        out["error"] = "unsupported_protocol_or_invalid_sample_count"
        return out
    rows_all = [r for r in records if isinstance(r, dict)] if isinstance(records, (list, tuple)) else []
    warmups = warmup_rounds or {}
    if not isinstance(warmups, dict):
        out["error"] = "invalid_warmup_configuration"
        return out
    out["warmup_rounds"] = {}
    semantics = ("uncached", "total") if protocol == "messages" else ("total",)
    for mode in modes if isinstance(modes, (list, tuple)) else []:
        if not isinstance(mode, str):
            continue
        warmup = warmups.get(mode, 1)
        if type(warmup) is not int or not 1 <= warmup < expected_rounds:
            out["error"] = "invalid_warmup_configuration"
            return out
        out["warmup_rounds"][mode] = warmup
        if warmup != 1:
            out["warmup_round"] = None
        expected = list(range(warmup + 1, expected_rounds + 1))
        rows = [r for r in rows_all if r.get("mode") == mode]
        measured = [r for r in rows if type(r.get("round")) is not int or r["round"] not in range(1, warmup + 1)]
        round_counts = Counter(r["round"] for r in measured if type(r.get("round")) is int)
        duplicate = sorted(n for n, count in round_counts.items() if count > 1)
        missing = [n for n in expected if n not in round_counts]
        unexpected = sorted(n for n in round_counts if n not in expected)
        malformed_round_count = sum(type(r.get("round")) is not int for r in measured)
        estimates, zero_rounds = {}, []
        for semantic in semantics:
            valid, invalid = [], []
            for r in measured:
                n = r.get("round")
                if type(n) is not int or n not in expected or round_counts[n] != 1:
                    continue
                values, reason = _counts(protocol, r, implicit_cache)
                if values is not None:
                    incoming, cached, written = values
                    if written is None and semantic == "uncached" and not implicit_cache:
                        invalid.append({"round": n, "reason": "cache_creation_missing_without_implicit_contract"})
                        continue
                    denominator = incoming + cached + (written or 0) if semantic == "uncached" else incoming
                    if denominator <= 0 or cached + (written or 0) > denominator:
                        reason = "cache_counts_exceed_total_or_empty_input"
                    else:
                        valid.append((n, cached, written, denominator))
                        if cached == 0:
                            zero_rounds.append(n)
                if reason:
                    invalid.append({"round": n, "reason": reason})
            complete = (len(valid) == len(expected) and not missing and not duplicate
                        and not unexpected and not malformed_round_count)
            numerator = sum(row[1] for row in valid) if complete else None
            denominator = sum(row[3] for row in valid) if complete else None
            estimates[semantic] = {
                "formula": "cache_read / (input + cache_read + cache_written)" if semantic == "uncached" else "cache_read / input",
                "rate": numerator / denominator if complete else None,
                "cache_read_tokens_sum": numerator,
                "cache_written_tokens_sum": (sum(row[2] for row in valid)
                                             if complete and all(row[2] is not None for row in valid) else None),
                "input_denominator_sum": denominator,
                "coverage": {"complete": complete, "expected_measured_requests": len(expected),
                             "observed_measured_requests": len(measured), "valid_measured_requests": len(valid),
                             "missing_rounds": missing, "duplicate_rounds": duplicate,
                             "unexpected_rounds": unexpected, "malformed_round_count": malformed_round_count,
                             "invalid_rounds": invalid},
            }
        sent_rows = [r for r in rows if r.get("sent") is not False]
        hashes = [_prefix_hash(protocol, r) for r in sent_rows]
        unique_hashes = sorted({h for h in hashes if h is not None})
        prefix_complete = bool(hashes) and all(h is not None for h in hashes)
        out["modes"][mode] = {
            "estimates": estimates, "zero_cache_rounds": sorted(set(zero_rounds)),
            "excluded_warmup_rounds": list(range(1, warmup + 1)),
            "warmup_observed": all(any(type(r.get("round")) is int and r["round"] == n for r in rows)
                                   for n in range(1, warmup + 1)),
            "prefix": {"hash_scheme": "sha256(canonical JSON array of exact prefix text blocks)",
                       "hashes": unique_hashes, "observed_requests": len(sent_rows),
                       "available_prefixes": sum(h is not None for h in hashes),
                       "stable": len(unique_hashes) == 1 if prefix_complete else None},
        }
    return out
