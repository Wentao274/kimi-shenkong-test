"""Native Kimi cache nodes, sharing PCC's cache contracts without its CLI.

Only the current Kimi configuration is used.  Cache cases contain their complete
write/read records and are included in the ordinary Kimi report and verdict.
"""
from __future__ import annotations

import copy
import html
import json
import math
from pathlib import Path
import sys


NODE_KEYS = ["chat_cache_ttl", "chat_cache_ttl_stream", "chat_cache_ttl_validation"]
TTL_NOTE = "本用例仅验证写入与短时回读，未验证真实 5 分钟/1 小时存活与过期。"
PREFIX_DESCRIPTION = "<每档在首次写入前生成独立随机长前缀，写入与回读完全相同>"
_PCC = None


def _pcc():
    """Import the shared implementation; never load its configuration file."""
    global _PCC
    if _PCC is None:
        directory = str(Path(__file__).resolve().parents[1] / "protocol_cache_bench")
        added = directory not in sys.path
        if added:
            sys.path.insert(0, directory)
        try:
            from protocol_cache_bench import pcc
            _PCC = pcc
        finally:
            if added:
                sys.path.remove(directory)
    return _PCC


def _positive(value, name, *, integer=False, allow_zero=False):
    valid_type = type(value) is int if integer else type(value) in (int, float)
    if (not valid_type or not math.isfinite(value)
            or (value < 0 if allow_zero else value <= 0)):
        raise ValueError(name + (" 必须为非负整数" if integer and allow_zero else
                                 " 必须为正整数" if integer else " 必须为有效正数"))


def _ttl_values(cfg):
    values = cfg.get("cache_ttl_values", ["5m", "1h"])
    if (not isinstance(values, list) or not values
            or any(value not in ("5m", "1h") for value in values)
            or len(set(values)) != len(values)):
        raise ValueError("cache_ttl_values 必须是不重复的 5m / 1h 列表")
    return list(values)


def configure(cfg):
    """Build a private shared-engine config from the active Kimi config only."""
    pcc = _pcc()
    result = copy.deepcopy(pcc.DEFAULTS)
    # Internal runner/baseline/progress objects must never leak into the shared
    # executor or reset its transport/stop state with an unrelated suite's state.
    result.update(copy.deepcopy({key: value for key, value in cfg.items()
                                 if not str(key).startswith("_")}))
    result.update(cache_provider="kimi", request_timeout_s=cfg.get("request_timeout_s", 300),
                  verify_tls=cfg.get("verify_ssl", cfg.get("verify_tls", True)),
                  cache_ttl_values=_ttl_values(cfg),
                  cache_ttl_require_headers=cfg.get("cache_ttl_require_headers", True),
                  cache_validation_require_field_name=cfg.get("cache_validation_require_field_name", False))
    result["_channel_key"] = cfg.get("_channel_key", "")
    if not isinstance(cfg.get("model_id"), str) or not cfg["model_id"].strip():
        raise ValueError("缓存节点缺少当前 Kimi model_id")
    for name in ("prefix_chars", "max_response_bytes", "cache_ttl_max_output_tokens",
                 "cache_validation_max_output_tokens"):
        _positive(result[name], name, integer=True)
    if result["prefix_chars"] < 100:
        raise ValueError("prefix_chars 必须是大于等于 100 的整数")
    _positive(result["request_timeout_s"], "request_timeout_s")
    _positive(result["max_consecutive_errors"], "max_consecutive_errors", integer=True, allow_zero=True)
    _positive(result["slow_request_s"], "slow_request_s")
    delay = result["cache_ttl_read_delay_s"]
    if type(delay) not in (int, float) or not math.isfinite(delay) or not 0 <= delay <= 60:
        raise ValueError("cache_ttl_read_delay_s 必须为 0 到 60 秒；本探针不验证真实保留期")
    for name in ("trust_env", "verify_tls", "cache_ttl_require_headers", "cache_validation_require_field_name"):
        if type(result[name]) is not bool:
            raise ValueError(name + " 必须是 true 或 false")
    if result.get("runtime_request_timeout_s") is not None:
        _positive(result["runtime_request_timeout_s"], "runtime_request_timeout_s")
    overrides = result.get("timeout_overrides") or {}
    if not isinstance(overrides, dict):
        raise ValueError("timeout_overrides 必须是映射")
    for key, value in overrides.items():
        _positive(value, "timeout_overrides." + str(key))
    result["timeout_overrides"] = dict(overrides)
    # Resolve the exact current endpoint/auth/protocol override, without touching
    # channels.yaml or protocol_cache_bench/config.yaml.
    pcc.PC.resolve_protocol(result, "chat")
    return result


def validate_config(cfg):
    """Preflight cache settings before the parent starts any model requests."""
    configure(cfg)


def nodes(cfg):
    """Stable case descriptors; the executor owns random prefixes and phases."""
    values = _ttl_values(cfg)
    result = {}
    for key, stream in ((NODE_KEYS[0], False), (NODE_KEYS[1], True)):
        steps = []
        for ttl in values:
            body = {"messages": [{"role": "system", "content": PREFIX_DESCRIPTION},
                                  {"role": "user", "content": "请根据前面的资料，仅回复：缓存写入回读测试。"}],
                    "stream": stream,
                    "max_completion_tokens": cfg.get("cache_ttl_max_output_tokens", 2048),
                    "prompt_cache_options": {"mode": "implicit", "ttl": ttl}}
            if stream:
                body["stream_options"] = {"include_usage": True}
            steps.append({"key": "chat_ttl_" + ttl + ("_stream" if stream else ""),
                          "name": ttl + " 写入与回读", "cache_mode": "ttl_" + ttl,
                          "request_count": 2, "request": body,
                          "assertions": [{"type": "kimi_cache_contract", "ttl": ttl,
                                          "require_headers": cfg.get("cache_ttl_require_headers", True)}],
                          "description": TTL_NOTE})
        result[key] = {"title": "Chat " + ("流式 " if stream else "") + "TTL 写入与回读",
                       "icon": "🧪", "report_case": "kimi/" + key,
                       "cache_node": True, "steps": steps}
    steps = []
    for mode, name in (("cache_control_valid", "合法缓存参数对照"),
                       ("invalid_cache_mode", "非法缓存模式 ephemeral"),
                       ("invalid_cache_ttl", "非法 TTL 30M")):
        control = {"mode": "implicit", "ttl": "5m"}
        if mode == "invalid_cache_mode":
            control["mode"] = "ephemeral"
        elif mode == "invalid_cache_ttl":
            control["ttl"] = "30M"
        steps.append({"key": "chat_" + mode, "name": name, "cache_mode": mode,
                      "request_count": 1,
                      "request": {"messages": [{"role": "user", "content": "只回复 OK。"}],
                                  "stream": False,
                                  "max_completion_tokens": cfg.get("cache_validation_max_output_tokens", 256),
                                  "prompt_cache_options": control},
                      "assertions": [{"type": "kimi_cache_contract", "mode": mode,
                                      "require_field_name": cfg.get("cache_validation_require_field_name", False)}],
                      "description": "负例仅在合法参数对照通过后发送；预期 HTTP 400 与结构化错误，缺少字段定位默认记 WARN。"})
        if mode != "cache_control_valid":
            steps[-1]["depends_on"] = [0]
    result[NODE_KEYS[2]] = {"title": "Chat 缓存非法参数校验", "icon": "🚫",
                            "report_case": "kimi/" + NODE_KEYS[2],
                            "cache_node": True, "steps": steps}
    # The stable descriptors use the same payload builders as execution. Only
    # the isolated random prefix is replaced, so inherited body settings and
    # probe-owned parameter cleanup are represented in baseline fingerprints.
    pcc = _pcc()
    descriptor_cfg = dict(cfg, model_id=cfg.get("model_id") or "<所选模型>")
    for key, node in result.items():
        for step in node["steps"]:
            if key == NODE_KEYS[2]:
                step["request"] = pcc.pcc_cache_validation.request_body(pcc, descriptor_cfg, "chat", step["cache_mode"])
            else:
                step["request"] = pcc.pcc_cache_ttl.request_body(
                    pcc, descriptor_cfg, "chat", step["cache_mode"].removeprefix("ttl_"),
                    key == NODE_KEYS[1], PREFIX_DESCRIPTION)
    return result


def _check(check):
    state = check.get("evidence_status")
    if state not in ("PASS", "FAIL", "ERROR", "BLOCKED", "INFO", "NC", "WARN"):
        state = "PASS" if check.get("ok") is True else "FAIL" if check.get("ok") is False else "INFO"
    detail = str(check.get("name") or "检查") + "：" + str(check.get("detail") or "")
    if check.get("reason"):
        detail += " [" + str(check["reason"]) + "]"
    return {"verdict": state, "detail": detail}


def run(kimi_module, nkey, cfg, case_filter):
    """Execute one native node using the shared engine, returning Kimi shape."""
    if nkey not in NODE_KEYS:
        raise ValueError("未知 Kimi 缓存节点")
    node = nodes(cfg)[nkey]
    selected = [step for step in node["steps"] if not case_filter or step["key"] in case_filter]
    if not selected:
        return None
    pcc = _pcc()
    effective = configure(cfg)
    modes = [step["cache_mode"] for step in selected]
    engine = pcc.pcc_cache_validation if nkey == NODE_KEYS[2] else pcc.pcc_cache_ttl
    if nkey == NODE_KEYS[2]:
        modes = engine.ordered_modes("chat", modes)
    if cfg.get("_dry_run"):
        return engine.run(pcc, nkey, effective, modes, dry_run=True)
    with pcc.Transport(effective) as transport:
        effective["_transport"] = transport
        raw = engine.run(pcc, nkey, effective, modes)
    # Shared engine redacts all records. Redact again after conversion so future
    # custom observations cannot accidentally introduce a raw credential.
    steps = []
    for case in raw["cases"]:
        state = case.get("evidence_status") or ("PASS" if case.get("ok") else "FAIL")
        if state == "SKIP":
            state = "BLOCKED"
        records = [copy.deepcopy(record) for record in raw["records"] if record["case"] == case["key"]]
        steps.append({"key": case["key"], "name": case["name"], "verdict": state,
                      "start": raw.get("started_at"), "summary": case["summary"],
                      "checks": [_check(check) for check in case["checks"]],
                      "request": None, "response": None,
                      "cache_records": records, "cache_metrics": copy.deepcopy(case.get("metrics")),
                      "cache_mode": case["mode"],
                      "request_count": 1 if nkey == NODE_KEYS[2] else 2,
                      "log": "\n".join(raw.get("logs") or [])})
        if nkey != NODE_KEYS[2]:
            steps[-1]["ttl_lifetime_verified"] = False
    state = raw.get("evidence_status") or kimi_module.EV.aggregate(step["verdict"] for step in steps)
    if state == "SKIP":
        state = "BLOCKED"
    first_error = next((step for step in steps if step["verdict"] in ("FAIL", "ERROR", "BLOCKED", "NC")), None)
    result = {"node": nkey, "title": node["title"], "icon": node["icon"],
              "report_case": node["report_case"], "report_status": None, "cache_node": True,
              "ok": state == "PASS", "status": state, "steps": steps,
              "comparable": cfg.get("_expect_profile") is not None,
              "expect_profile": cfg.get("_expect_profile_key"),
              "checks_passed": f"{sum(step['verdict'] == 'PASS' for step in steps)}/{len(steps)}",
              "informational_count": sum(step["verdict"] == "INFO" for step in steps),
              "error": first_error["summary"] if first_error else "",
              "elapsed_s": raw["elapsed_s"],
              "timeout_s": max((pcc.timeout_for(effective, nkey, case["key"]) for case in raw["cases"]),
                               default=effective["request_timeout_s"]),
              "summary": raw["summary"], "cache_parameters": raw["parameters"],
              "request_counts": raw["request_counts"], "url": raw["url"]}
    return pcc.PC.redact(result, pcc.PC.secrets_of(effective))


def _evidence(record):
    return {key: record.get(key) for key in
            ("sent", "evidence_status", "http_status", "expected_http_status", "latency_ms", "ttft_ms",
             "request_id", "timeout_s", "usage", "tokens", "ttl_evidence", "validation_evidence",
             "stop_reason", "generation_budget_exhausted", "response_body_truncated", "error", "error_kind")}


def _phase_label(record):
    if record.get("ttl_evidence"):
        return "写入" if record.get("round") == 1 else "回读"
    return "合法对照" if record.get("mode") == "cache_control_valid" else "非法参数"


def _label(record):
    return f"请求 #{record.get('seq')} · {_phase_label(record)} · HTTP {record.get('http_status')}"


def _pev():
    app_dir = str(Path(__file__).resolve().parents[1])
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    import _pcc_evidence_view as PEV
    return PEV


def _cache_view(record, idx):
    PEV = _pev()
    rec = dict(record)
    rec["cache_evidence"] = _evidence(record)
    seq = record.get("seq")
    seq_num = int(seq) if isinstance(seq, int) else idx
    return PEV.build_request_view(
        rec,
        seq=seq_num,
        label=_phase_label(record),
        verdict_override=record.get("evidence_status"),
        is_cache_case=True,
    )


def render_md(step):
    """Full evidence in the parent's Markdown report, including both TTL phases."""
    PEV = _pev()
    lines = []
    if step.get("ttl_lifetime_verified") is False or (step.get("cache_metrics") or {}).get("ttl_lifetime_verified") is False:
        lines.extend(["- " + TTL_NOTE, ""])
    for idx, record in enumerate(step.get("cache_records") or [], 1):
        lines.extend(PEV.render_request_md(_cache_view(record, idx)))
    return lines


def render_html(step):
    PEV = _pev()
    parts = []
    if step.get("ttl_lifetime_verified") is False or (step.get("cache_metrics") or {}).get("ttl_lifetime_verified") is False:
        parts.append('<p class="summary">' + html.escape(TTL_NOTE) + "</p>")
    step_key = str(step.get("key") or "cache")
    for idx, record in enumerate(step.get("cache_records") or [], 1):
        view = _cache_view(record, idx)
        parts.append(PEV.render_request_html(f"req-{step_key}-{view['seq']}", view))
    return "".join(parts)
