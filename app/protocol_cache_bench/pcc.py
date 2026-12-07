#!/usr/bin/env python3
"""协议兼容与缓存测试（protocol_cache_bench）。

由用户原有工具 protocol_compat_cache 重做，请求与判定保持一致，依据流水线报告 #7111。
基础与扩展节点（--nodes 短键；另有 11 个可选缓存节点，--list 查看）：
  msg_compat   🔶 Messages 协议兼容   protocol_messages_compat    2 个请求
  msg_cache    🟠 Messages 缓存       protocol_messages_cache    20 个请求
  resp_compat  🟢 Responses 协议兼容  protocol_responses_compat   2 个请求
  resp_cache   🟩 Responses 缓存      protocol_responses_cache   20 个请求
  msg_ext      🧩 Messages 扩展兼容   （新增，严格模式/extended_compat 时默认包含）  工具调用/多轮/思考
  resp_ext     🧩 Responses 扩展兼容  （新增，同上）
协议与缓存判定保留；--strict 增加检查，超时独立配置。运行中保存进度，参见 README。

Mac 免安装依赖运行：
  uv run --with httpx --with pyyaml python pcc.py -c config.yaml --channel wenming7_glm5.3
"""
from __future__ import annotations
import sys as _ev_sys
from pathlib import Path as _EvPath
_ev_sys.path.insert(0,str(_EvPath(__file__).resolve().parent.parent))
import _suite_evidence as SE
import _response_evidence as EV
import _protocol_config as PC
import _protocol_thinking_config as PTC
from _report_paths import report_root, register_report

import argparse
import copy
import datetime
import html
import hashlib
import json
import math
import os
import re
import sys
import time
import uuid
from contextlib import nullcontext
if __package__:
    from .pcc_runtime import RunProgress, timing_summary
    from .pcc_transport import Transport
    from .pcc_diagnostics import request_diagnostics, cache_diagnostics
    from .pcc_protocol_checks import (COMPAT_TEXT, MEMORY_TEXT, THINKING_SKIPPED, compat_content_check,
                                      exact_text_check, glm53_thinking_probe, is_glm53, is_mimo_v26, observable_thinking,
                                      cache_thresholds_required, documented_thinking_probe)
    from .pcc_cache_evidence import cache_evidence
    from . import pcc_cache_ttl, pcc_cache_validation, pcc_chat, pcc_tool_boundary
    from . import pcc_profiles as PROFILES
    from .pcc_official_comparison import attach_official_comparison, comparison_md, comparison_html
else:  # Direct invocation: python pcc.py
    from pcc_runtime import RunProgress, timing_summary
    from pcc_transport import Transport
    from pcc_diagnostics import request_diagnostics, cache_diagnostics
    from pcc_protocol_checks import (COMPAT_TEXT, MEMORY_TEXT, THINKING_SKIPPED, compat_content_check,
                                     exact_text_check, glm53_thinking_probe, is_glm53, is_mimo_v26, observable_thinking,
                                     cache_thresholds_required, documented_thinking_probe)
    from pcc_cache_evidence import cache_evidence
    import pcc_cache_ttl
    import pcc_cache_validation
    import pcc_chat
    import pcc_tool_boundary
    import pcc_profiles as PROFILES
    from pcc_official_comparison import attach_official_comparison, comparison_md, comparison_html
from urllib.parse import urlsplit, urlunsplit

VERSION = "2.7.0"
HERE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------------------
# 一、节点与用例清单（协议兼容与缓存测试：10 个节点；9 个 TTL 节点已剥离至 cache_ttl.py）
# ---------------------------------------------------------------------------
NODES = {
    "msg_compat": {"id": "protocol_messages_compat", "protocol": "messages", "kind": "compat", "icon": "🔶",
                   "title": "Messages 协议兼容", "report_status": "passed"},
    "msg_cache": {"id": "protocol_messages_cache", "protocol": "messages", "kind": "cache", "icon": "🟠",
                  "title": "Messages 缓存", "report_status": "passed（固定前缀 99.39% / 多轮 99.32%）"},
    "resp_compat": {"id": "protocol_responses_compat", "protocol": "responses", "kind": "compat", "icon": "🟢",
                    "title": "Responses 协议兼容", "report_status": "passed"},
    "resp_cache": {"id": "protocol_responses_cache", "protocol": "responses", "kind": "cache", "icon": "🟩",
                   "title": "Responses 缓存", "report_status": "failed（固定前缀 88.37% / 多轮 88.20%）"},
    # 新增（P5）：扩展兼容。旧工具/原报告 #7111 没有这两个节点
    "msg_ext": {"id": "protocol_messages_ext_compat", "protocol": "messages", "kind": "ext", "icon": "🧩",
                "title": "Messages 扩展兼容", "report_status": "新增（原报告无）", "extended": True},
    "resp_ext": {"id": "protocol_responses_ext_compat", "protocol": "responses", "kind": "ext", "icon": "🧩",
                 "title": "Responses 扩展兼容", "report_status": "新增（原报告无）", "extended": True},
    "msg_cache_stream": {"id": "protocol_messages_cache_stream", "protocol": "messages", "kind": "cache", "stream": True,
                         "icon": "🌊", "title": "Messages 流式缓存", "report_status": "新增（历史报告无）", "optional": True},
    "resp_cache_stream": {"id": "protocol_responses_cache_stream", "protocol": "responses", "kind": "cache", "stream": True,
                          "icon": "🌊", "title": "Responses 流式缓存", "report_status": "新增（历史报告无）", "optional": True},
    "msg_tool_boundary": {"id": "protocol_kimi_messages_tools", "protocol": "messages", "kind": "tool_boundary", "stream": False,
                          "icon": "🔧", "title": "Messages 工具选择边界", "report_status": "新增（Kimi 工具选择边界矩阵）", "optional": True},
    "resp_tool_boundary": {"id": "protocol_kimi_responses_tools", "protocol": "responses", "kind": "tool_boundary", "stream": False,
                           "icon": "🔧", "title": "Responses 工具选择边界", "report_status": "新增（Kimi 工具选择边界矩阵）", "optional": True},
}
# 剥离至【2. 缓存TTL测试】（cache_ttl.py）的 9 个节点，保留共享定义供 cache_ttl / kimi_cache 引擎复用
TTL_NODES = {
    "msg_cache_ttl": {"id": "protocol_messages_cache_ttl", "protocol": "messages", "kind": "cache_ttl", "stream": False,
                      "icon": "🧪", "title": "Messages TTL 写入与回读", "report_status": "独立 TTL 套件", "optional": True},
    "msg_cache_ttl_stream": {"id": "protocol_messages_cache_ttl_stream", "protocol": "messages", "kind": "cache_ttl", "stream": True,
                             "icon": "🧪", "title": "Messages 流式 TTL 写入与回读", "report_status": "独立 TTL 套件", "optional": True},
    "resp_cache_ttl": {"id": "protocol_responses_cache_ttl", "protocol": "responses", "kind": "cache_ttl", "stream": False,
                       "icon": "🧪", "title": "Responses TTL 写入与回读", "report_status": "独立 TTL 套件", "optional": True},
    "resp_cache_ttl_stream": {"id": "protocol_responses_cache_ttl_stream", "protocol": "responses", "kind": "cache_ttl", "stream": True,
                              "icon": "🧪", "title": "Responses 流式 TTL 写入与回读", "report_status": "独立 TTL 套件", "optional": True},
    "chat_cache_ttl": {"id": "protocol_chat_cache_ttl", "protocol": "chat", "kind": "cache_ttl", "stream": False,
                       "icon": "🧪", "title": "Chat TTL 写入与回读", "report_status": "独立 TTL 套件", "optional": True},
    "chat_cache_ttl_stream": {"id": "protocol_chat_cache_ttl_stream", "protocol": "chat", "kind": "cache_ttl", "stream": True,
                              "icon": "🧪", "title": "Chat 流式 TTL 写入与回读", "report_status": "独立 TTL 套件", "optional": True},
    "msg_cache_ttl_validation": {"id": "protocol_messages_cache_ttl_validation", "protocol": "messages",
                                 "kind": "cache_validation", "stream": False, "icon": "🚫",
                                 "title": "Messages 缓存非法参数校验", "report_status": "独立 TTL 套件", "optional": True},
    "resp_cache_ttl_validation": {"id": "protocol_responses_cache_ttl_validation", "protocol": "responses",
                                  "kind": "cache_validation", "stream": False, "icon": "🚫",
                                  "title": "Responses 缓存非法参数校验", "report_status": "独立 TTL 套件", "optional": True},
    "chat_cache_ttl_validation": {"id": "protocol_chat_cache_ttl_validation", "protocol": "chat",
                                  "kind": "cache_validation", "stream": False, "icon": "🚫",
                                  "title": "Chat 缓存非法参数校验", "report_status": "独立 TTL 套件", "optional": True},
}
ALL_NODES = {**NODES, **TTL_NODES}
NODE_KEYS = list(NODES)
TTL_NODE_KEYS = list(TTL_NODES)
BASE_NODE_KEYS = [k for k in NODE_KEYS if not NODES[k].get("extended") and not NODES[k].get("optional")]
EXT_MODES = ["tool_call", "tool_call_stream", "multi_turn_chat", "thinking", "thinking_stream"]
MODE_LABEL = {"non_stream": "非流式", "stream": "流式", "fixed_prefix": "固定前缀", "multi_turn": "多轮上下文",
              "tool_call": "工具调用", "tool_call_stream": "工具调用（流式）", "multi_turn_chat": "多轮对话（2 轮）",
              "thinking": "思考/推理", "thinking_stream": "思考/推理（流式）",
              "ttl_5m": "5 分钟 TTL 写入与回读", "ttl_1h": "1 小时 TTL 写入与回读",
              "ttl_implicit": "隐式前缀缓存冷写与短时回读",
              "cache_control_valid": "合法缓存参数对照（5m）", "cache_control_valid_1h": "合法缓存参数对照（1h）",
              "invalid_cache_type": "非法缓存类型",
              "invalid_cache_mode": "非法缓存模式", "invalid_cache_ttl": "非法 TTL",
              **pcc_tool_boundary.LABELS}
PROTO_SHORT = {"messages": "msg", "responses": "resp", "chat": "chat"}


def _node_cfg(cfg, nkey):
    return PTC.node_config(cfg, nkey) if nkey else {}


def _node_rules(cfg, nkey):
    return PTC.node_rules(cfg, nkey) if nkey else {}


def node_modes(node, cfg, nkey=None):
    ncfg = _node_cfg(cfg, nkey)
    if node["kind"] == "tool_boundary":
        return pcc_tool_boundary.modes_for(node["protocol"], cfg, nkey)
    if node["kind"] == "cache_validation":
        invalid_first = "invalid_cache_type" if node["protocol"] == "messages" else "invalid_cache_mode"
        if bool(_node_rules(cfg, nkey).get("include_1h_control", False)):
            return ["cache_control_valid", invalid_first, "cache_control_valid_1h", "invalid_cache_ttl"]
        return ["cache_control_valid", invalid_first, "invalid_cache_ttl"]
    if node["kind"] == "cache_ttl":
        if ncfg.get("ttl_values"):
            ttls = ncfg["ttl_values"]
        elif isinstance(cfg.get("_ttl_vendor_profiles"), dict) and cfg["_ttl_vendor_profiles"]:
            _, vprof = pcc_cache_ttl.resolve_vendor_profile(sys.modules[__name__], cfg)
            ttls = vprof.get("ttl_values") or cfg.get("cache_ttl_values", ["5m", "1h"])
        else:
            ttls = cfg.get("cache_ttl_values", ["5m", "1h"])
        return ["ttl_" + ttl for ttl in ttls]
    if node["kind"] == "ext":
        custom = ncfg.get("modes")
        return list(custom) if isinstance(custom, list) and custom else list(EXT_MODES)
    if node["kind"] == "cache":
        custom = ncfg.get("cache_modes")
        return list(custom) if isinstance(custom, list) and custom else list(cfg["cache_modes"])
    custom = ncfg.get("modes")
    return list(custom) if isinstance(custom, list) and custom else ["non_stream", "stream"]


def case_key(node, mode):
    return f"{PROTO_SHORT[node['protocol']]}_{mode}" + ("_stream" if node.get("stream") else "")


ALL_CASE_KEYS = [f"{p}_{m}" for p in ("msg", "resp") for m in ("non_stream", "stream", "fixed_prefix", "multi_turn")] + \
    [f"{p}_{m}" for p in ("msg", "resp") for m in EXT_MODES] + \
    [f"{p}_{m}_stream" for p in ("msg", "resp") for m in ("fixed_prefix", "multi_turn")] + \
    [f"msg_{m}" for m in pcc_tool_boundary.MSG_MODES] + \
    [f"resp_{m}" for m in pcc_tool_boundary.RESP_MODES]
TTL_CASE_KEYS = [f"{p}_ttl_{ttl}{suffix}" for p in ("msg", "resp", "chat") for ttl in ("5m", "1h", "implicit") for suffix in ("", "_stream")] + \
    ["msg_cache_control_valid", "msg_cache_control_valid_1h", "msg_invalid_cache_type", "msg_invalid_cache_ttl",
     "resp_cache_control_valid", "resp_cache_control_valid_1h", "resp_invalid_cache_mode", "resp_invalid_cache_ttl",
     "chat_cache_control_valid", "chat_cache_control_valid_1h", "chat_invalid_cache_mode", "chat_invalid_cache_ttl"]

HIST_LABEL = "原报告#7111历史值（非本次结果、非官方基线）"
# 原报告 #7111 第 19–22 行公布的参数（BASELINE），改动会在报告中列为“偏离”
BASELINE = {"max_output_tokens": 2048, "request_timeout_s": 120, "attempts": 10, "cache_hit_threshold": 0.9,
            "cache_modes": ["fixed_prefix", "multi_turn"], "interval_s": 0.2, "prefix_chars": 12000,
            "auth_mode": "auto"}
DEFAULTS = dict(BASELINE, base_url="", api_key="", api_key_env="", channel_name="", model_id="glm-5.3-an",
                operator="本地执行人", anthropic_version="2023-06-01", messages_system_cache_control=True,
                report_body_limit_chars=8192, max_response_bytes=16777216, messages_path="", responses_path="",
                trust_env=False, verify_tls=True, protocols={}, extra_headers={}, messages_input_tokens_semantics="uncached", vendor_profile=None, family=None, profile_model=None, type=None, extra_body={})
# ---- 新增规则（v2.1+）：全部可配置；默认值 = 旧口径，strict 一键切到严格预设 ----
DEFAULTS.update(profile="default", min_round_hit_rate=None, missing_cache_as_zero=False, timeout_overrides={},
                extended_compat=False, supports_thinking=False, ext_tool_choice="auto",
                ext_max_output_tokens=4096,
                max_consecutive_errors=3, progress_interval_s=10, slow_request_s=15, runtime_request_timeout_s=None,
                cache_provider="auto", cache_stream_enabled=False, cache_ttl_enabled=False,
                cache_warmup_rounds={},
                cache_ttl_values=["5m", "1h"], cache_ttl_read_delay_s=1,
                cache_ttl_max_output_tokens=2048, cache_ttl_require_headers=False,
                cache_validation_enabled=False, cache_validation_max_output_tokens=256,
                cache_validation_require_field_name=False,
                default_headers_check_mode=None, default_field_name_check_mode=None,
                default_thinking_tokens_mode=None,
                enforce_vendor_restriction=None, allowed_vendors=[],
                ttl_vendor_profile="auto",
                ext_messages_thinking={"type": "enabled", "budget_tokens": 1024},
                ext_responses_reasoning={"effort": "medium", "summary": "auto"})
# 从 config/channels.yaml 公共层透传的通用元数据字段，不视为 pcc 未知键
SHARED_CHANNEL_PASSTHROUGH = frozenset({
    "baseline_model", "verify_ssl", "thinking_off_body", "thinking_on_body",
    "max_context_tokens", "tags", "limits", "usage_input_semantics",
    "capabilities", "verified_contract", "chat_path", "api_path", "_alias_of",
})
# (配置键, 旧口径默认值, 严格预设, 规则编号, 名称, 依据)
RULES = [
    ("min_round_hit_rate", None, 0.70, "P1", "单轮命中率下限",
     "只看 9 轮平均会掩盖个别轮次掉到 0 的情况；要求每个测量轮都不低于下限"),
    ("missing_cache_as_zero", False, False, "P2", "缺缓存字段单列（旧zero-fill设置已弃用）",
     "缺字段单独记为 cache_field_missing（区别于低命中）；不补零，不把缺失或空样本判为达标"),
    ("request_timeout_s", 120, 120, "P3", "单请求总时限（秒，独立配置）",
     "严格模式不再隐式延长等待；按配置或 --request-timeout 控制。超时记录为运行错误，不推断模型能力不兼容"),
    ("auth_mode", "auto", "x-api-key", "P4", "鉴权头",
     "auto 默认 Messages 使用 x-api-key + anthropic-version，Responses 使用 Bearer；中央 protocols 可分别覆盖，每个协议只发送一种鉴权"),
    ("extended_compat", False, True, "P5", "扩展兼容用例",
     "只回复一句话测不出客户端常用能力；新增工具调用、2 轮多轮对话、思考/推理块（需 supports_thinking: true）的结构校验"),
]
RULE_KEYS = [r[0] for r in RULES]
ALIASES = {"url": "base_url", "key": "api_key", "key_env": "api_key_env", "modelid": "model_id", "model": "model_id"}


# ---------------------------------------------------------------------------
# 二、配置
# ---------------------------------------------------------------------------
class ConfigError(ValueError):
    pass


def _normalize(d, where):
    d = dict(d or {})
    for alias, name in ALIASES.items():
        if alias in d:
            v = d.pop(alias)
            if name in d and d[name] != v:
                raise ConfigError(f"{where}: {alias} 与 {name} 冲突")
            d[name] = v
    return d


# ---- 公共通道：合并上级目录的 channels.yaml（见 ../_shared_channels.py；找不到时只用本 config.yaml，行为同改造前）----
SHARED_SUITE_ID = "protocol_cache"


def _merge_shared_channels(raw, cfg_path, suite_id=None):
    mod = sys.modules.get("_shared_channels")
    if mod is None:
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "_shared_channels.py")
        if not os.path.isfile(p):
            return raw
        import importlib.util
        spec = importlib.util.spec_from_file_location("_shared_channels", p)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["_shared_channels"] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            sys.modules.pop("_shared_channels", None)
            raise
    return mod.merge_into(raw, suite_id or SHARED_SUITE_ID, cfg_path, __file__)


def _extract_unified_execution(sec, section):
    """Map unified protocol_thinking_config.yaml section into pcc execution defaults & metadata."""
    ex = copy.deepcopy(sec.get("execution") or {})
    if not isinstance(ex, dict):
        raise ConfigError(f"{section}.execution 必须是映射")
    strict_overrides = ex.pop("strict_overrides", None) or {}
    if not isinstance(strict_overrides, dict):
        raise ConfigError(f"{section}.execution.strict_overrides 必须是映射")
    official_comparison = ex.pop("official_comparison", None)
    if official_comparison is None:
        official_comparison = {"enabled": True}
    elif not isinstance(official_comparison, dict):
        raise ConfigError(f"{section}.execution.official_comparison 必须是映射")
    enabled_nodes = ex.pop("enabled_nodes", None)
    if enabled_nodes is not None and not isinstance(enabled_nodes, list):
        raise ConfigError(f"{section}.execution.enabled_nodes 必须是节点键列表")
    nodes_cfg = sec.get("nodes") or {}
    if not isinstance(nodes_cfg, dict):
        raise ConfigError(f"{section}.nodes 必须是映射")
    meta = {
        "_unified_config": True,
        "_unified_section": section,
        "_nodes_cfg": copy.deepcopy(nodes_cfg),
        "_enabled_nodes": list(enabled_nodes) if enabled_nodes is not None else None,
        "_official_comparison": copy.deepcopy(official_comparison),
        "_strict_enforce_cache_thresholds": strict_overrides.pop("enforce_cache_thresholds", True),
    }
    if section == "cache_ttl":
        # Map concise cache_ttl.execution names to internal pcc keys
        key_map = {
            "ttl_values": "cache_ttl_values",
            "read_delay_s": "cache_ttl_read_delay_s",
            "max_output_tokens": "cache_ttl_max_output_tokens",
            "validation_max_output_tokens": "cache_validation_max_output_tokens",
        }
        for src_k, dst_k in key_map.items():
            if src_k in ex:
                ex[dst_k] = ex.pop(src_k)
        if "vendor_profile" in ex:
            ex["ttl_vendor_profile"] = ex.pop("vendor_profile")
        if "default_headers_check_mode" in ex:
            ex["cache_ttl_require_headers"] = str(ex["default_headers_check_mode"]).strip().lower() == "enforce"
        if "default_field_name_check_mode" in ex:
            ex["cache_validation_require_field_name"] = str(ex["default_field_name_check_mode"]).strip().lower() == "enforce"
        meta["_protocol_controls"] = copy.deepcopy(sec.get("protocol_controls") or {})
        meta["_lifetime_cfg"] = copy.deepcopy(sec.get("lifetime") or {})
        meta["_ttl_vendor_profiles"] = copy.deepcopy(sec.get("vendor_profiles") or {})
        meta["_unified_ttl"] = True
    else:
        # Sync top-level cache_hit_threshold from msg_cache/resp_cache rule when not explicitly in execution
        if "cache_hit_threshold" not in ex:
            for candidate in ("msg_cache", "resp_cache", "msg_cache_stream", "resp_cache_stream"):
                r = (nodes_cfg.get(candidate) or {}).get("rules") or {}
                if "cache_hit_threshold" in r and r["cache_hit_threshold"] is not None:
                    ex["cache_hit_threshold"] = r["cache_hit_threshold"]
                    break
    if "supports_thinking" in ex and ex["supports_thinking"] is None:
        ex.pop("supports_thinking")
    return ex, strict_overrides, meta


def load_config(path, channel, need_key=True, strict=False, cache_provider=None, section="protocol_cache"):
    import yaml
    path = os.path.abspath(os.path.expanduser(path))
    with open(path, "r", encoding="utf-8-sig") as f:
        raw_file = yaml.safe_load(f) or {}
    is_unified = PTC.is_unified_doc(raw_file)
    unified_meta = {}
    unified_strict = {}
    if is_unified:
        sec = raw_file.get(section) or {}
        if not isinstance(sec, dict):
            raise ConfigError(f"配置文件缺少或损坏段：{section}")
        u_exec, unified_strict, unified_meta = _extract_unified_execution(sec, section)
        merge_base = {"defaults": u_exec, "channels": raw_file.get("channels") or {}}
        raw = _merge_shared_channels(merge_base, path, suite_id=section)
    else:
        raw = _merge_shared_channels(raw_file, path, suite_id=section)
    channels = raw.get("channels") or {}
    ch = channel
    if not ch:
        raise ConfigError("未指定通道：必须用 --channel 手动选择一个通道（不再自动使用 default_channel）。可选: " + str(list(channels)))
    if ch not in channels:
        raise ConfigError(f"找不到通道 {ch!r}，可选: {list(channels)}")
    cfg = copy.deepcopy(DEFAULTS)
    d_def = _normalize(raw.get("defaults"), "defaults")
    d_ch = _normalize(channels[ch], f"channels.{ch}")
    # Preserve shared channel passthrough metadata without failing unknown-key check
    channel_passthrough = {}
    for pk in list(d_ch):
        if pk in SHARED_CHANNEL_PASSTHROUGH:
            channel_passthrough[pk] = d_ch.pop(pk)
    if "verify_ssl" in channel_passthrough and "verify_tls" not in d_ch:
        d_ch["verify_tls"] = bool(channel_passthrough["verify_ssl"])
    strict_over = copy.deepcopy(unified_strict)
    for where, d in (("defaults", d_def), (f"channels.{ch}", d_ch)):
        so = d.pop("strict", None) or {}
        if not isinstance(so, dict):
            raise ConfigError(f"{where}.strict 必须是映射（严格模式下的覆盖值）")
        strict_over.update(_normalize(so, where + ".strict"))
    if d_def.get("supports_thinking") is None and "supports_thinking" in d_def:
        d_def.pop("supports_thinking")
    if d_ch.get("supports_thinking") is None and "supports_thinking" in d_ch:
        d_ch.pop("supports_thinking")
    cfg.update(d_def)
    cfg.update(d_ch)
    unknown = (set(cfg) | set(strict_over)) - set(DEFAULTS)
    if unknown:
        raise ConfigError("无法识别的配置项：" + ", ".join(sorted(unknown)))
    profile = "strict" if strict else (d_ch.get("profile") or d_def.get("profile") or raw.get("profile") or "default")
    if profile not in ("default", "strict"):
        raise ConfigError("profile 只支持 default / strict")
    sources = {}
    for key, old, strict_value, *_ in RULES:
        sources[key] = "旧口径默认" if cfg[key] == old else "配置文件"
        if profile == "strict" and cfg[key] == old:
            cfg[key] = copy.deepcopy(strict_value)
            sources[key] = "严格预设" if strict_value != old else "严格预设（同旧口径）"
    if profile == "strict":
        for k, v in strict_over.items():
            cfg[k] = v
            sources[k] = "strict 覆盖"
    sources_for_thinking = [d_ch, d_def]
    if profile == "strict":
        sources_for_thinking.insert(0, strict_over)
    configured_thinking = any("supports_thinking" in s for s in sources_for_thinking)
    if not configured_thinking:
        cfg["supports_thinking"] = is_glm53(cfg) or is_mimo_v26(cfg)
    cfg["_thinking_source"] = (
        "配置文件" if configured_thinking
        else ("GLM-5.3 模型默认" if is_glm53(cfg)
              else ("MiMo V2.6 模型默认" if is_mimo_v26(cfg) else "默认"))
    )
    if is_unified and "ext_max_output_tokens" in d_def:
        cfg["_ext_budget"] = cfg["ext_max_output_tokens"]
    else:
        cfg["_ext_budget"] = cfg["max_output_tokens"] if "max_output_tokens" in d_def or "max_output_tokens" in d_ch or "max_output_tokens" in strict_over else 4096
    cfg["profile"] = profile
    cfg["_rule_sources"] = sources
    cfg["_strict_overrides"] = sorted(strict_over)
    cfg.update(unified_meta)
    cfg["_channel_passthrough"] = channel_passthrough
    for name in ("base_url", "api_key", "api_key_env", "channel_name", "model_id", "operator", "anthropic_version",
                 "messages_path", "responses_path"):
        if cfg[name] is None:
            cfg[name] = ""
        if not isinstance(cfg[name], str):
            raise ConfigError(f"{name} 必须是字符串")
        if any(ord(c) < 32 for c in cfg[name]):
            raise ConfigError(f"{name} 不能含换行或控制字符")
        cfg[name] = cfg[name].strip()
    if not cfg["model_id"]:
        raise ConfigError("model_id 不能为空")
    for name, lower in (("max_output_tokens", 1), ("ext_max_output_tokens", 1), ("attempts", 2), ("prefix_chars", 100),
                        ("report_body_limit_chars", 1), ("max_response_bytes", 1)):
        if type(cfg[name]) is not int or cfg[name] < lower:
            raise ConfigError(f"{name} 必须是大于等于 {lower} 的整数")
    for name, inclusive in (("request_timeout_s", False), ("interval_s", True), ("cache_hit_threshold", True)):
        n = cfg[name]
        if type(n) not in (int, float) or not math.isfinite(n) or (n < 0 if inclusive else n <= 0):
            raise ConfigError(f"{name} 数值无效")
    if cfg["cache_hit_threshold"] > 1:
        raise ConfigError("cache_hit_threshold 必须在 0 到 1 之间")
    if cfg["auth_mode"] not in ("auto", "bearer", "x-api-key", "none"):
        raise ConfigError("auth_mode 只支持 auto / bearer / x-api-key / none")
    modes = cfg["cache_modes"]
    if (not isinstance(modes, list) or not modes or len(set(modes)) != len(modes)
            or any(m not in ("fixed_prefix", "multi_turn") for m in modes)):
        raise ConfigError("cache_modes 必须是不重复的 fixed_prefix / multi_turn 列表")
    for name in ("messages_system_cache_control", "trust_env", "verify_tls", "missing_cache_as_zero",
                 "extended_compat", "supports_thinking", "cache_stream_enabled", "cache_ttl_enabled",
                 "cache_ttl_require_headers", "cache_validation_enabled", "cache_validation_require_field_name"):
        if type(cfg[name]) is not bool:
            raise ConfigError(f"{name} 必须是 true 或 false")
    if cfg.get("enforce_vendor_restriction") is not None and type(cfg["enforce_vendor_restriction"]) is not bool:
        raise ConfigError("enforce_vendor_restriction 必须是 true、false 或空")
    if not isinstance(cfg.get("allowed_vendors"), list):
        raise ConfigError("allowed_vendors 必须是列表")
    if cfg.get("default_headers_check_mode") is not None and str(cfg["default_headers_check_mode"]).lower() not in ("enforce", "info", "off"):
        raise ConfigError("default_headers_check_mode 只支持 enforce / info / off")
    if cfg.get("default_field_name_check_mode") is not None and str(cfg["default_field_name_check_mode"]).lower() not in ("warn", "enforce", "info", "off"):
        raise ConfigError("default_field_name_check_mode 只支持 warn / enforce / info / off")
    if cfg.get("default_thinking_tokens_mode") is not None and str(cfg["default_thinking_tokens_mode"]).lower() not in ("enforce", "info", "off"):
        raise ConfigError("default_thinking_tokens_mode 只支持 enforce / info / off")
    try:
        PROFILES.apply_cache_profile(cfg, cache_provider)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    warmups = cfg["cache_warmup_rounds"]
    if (not isinstance(warmups, dict) or set(warmups) - {"fixed_prefix", "multi_turn"}
            or any(type(value) is not int or value < 1 for value in warmups.values())):
        raise ConfigError("cache_warmup_rounds 必须是 fixed_prefix / multi_turn 到正整数的映射")
    ttls = cfg["cache_ttl_values"]
    if not isinstance(ttls, list) or not ttls or any(v not in ("5m", "1h", "implicit") for v in ttls) or len(set(ttls)) != len(ttls):
        raise ConfigError("cache_ttl_values 必须是不重复的 5m / 1h / implicit 列表")
    delay = cfg["cache_ttl_read_delay_s"]
    if type(delay) not in (int, float) or not math.isfinite(delay) or not 0 <= delay <= 60:
        raise ConfigError("cache_ttl_read_delay_s 必须为 0 到 60 秒；本探针验证短时回读，不验证真实保留期")
    if type(cfg["cache_ttl_max_output_tokens"]) is not int or cfg["cache_ttl_max_output_tokens"] < 1:
        raise ConfigError("cache_ttl_max_output_tokens 必须为正整数")
    if type(cfg["cache_validation_max_output_tokens"]) is not int or cfg["cache_validation_max_output_tokens"] < 1:
        raise ConfigError("cache_validation_max_output_tokens 必须是正整数")
    mr = cfg["min_round_hit_rate"]
    if mr is not None and (type(mr) not in (int, float) or not math.isfinite(mr) or not 0 <= mr <= 1):
        raise ConfigError("min_round_hit_rate 必须为空（不启用）或 0 到 1 之间的数")
    ov = cfg["timeout_overrides"] or {}
    if not isinstance(ov, dict):
        raise ConfigError("timeout_overrides 必须是映射，例如 {responses: 300, msg_cache: 200, resp_fixed_prefix: 400}")
    allowed = {"messages", "responses", "chat"} | set(ALL_NODES) | set(ALL_CASE_KEYS) | set(TTL_CASE_KEYS)
    for k, v in ov.items():
        if k not in allowed:
            raise ConfigError(f"timeout_overrides 的键 {k!r} 无效，可用：messages / responses / chat / 节点短键 / 用例键")
        if type(v) not in (int, float) or not math.isfinite(v) or v <= 0:
            raise ConfigError(f"timeout_overrides.{k} 必须是正数（秒）")
    cfg["timeout_overrides"] = dict(ov)
    if type(cfg["max_consecutive_errors"]) is not int or cfg["max_consecutive_errors"] < 0:
        raise ConfigError("max_consecutive_errors 必须是大于等于 0 的整数；0 关闭连续错误停止策略")
    for name in ("progress_interval_s", "slow_request_s"):
        value = cfg[name]
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ConfigError(name + " 必须为正数（秒）")
    value = cfg["runtime_request_timeout_s"]
    if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value <= 0):
        raise ConfigError("runtime_request_timeout_s 必须为空或正数（秒）")
    if cfg["ext_tool_choice"] not in ("auto", "force"):
        raise ConfigError("ext_tool_choice 只支持 auto / force")
    for name in ("ext_messages_thinking", "ext_responses_reasoning"):
        if not isinstance(cfg[name], dict):
            raise ConfigError(f"{name} 必须是映射")
    endpoint(cfg, "messages")  # 校验 URL
    if cfg["api_key_env"]:
        cfg["api_key"] = os.environ.get(cfg["api_key_env"], "").strip()
    if need_key and cfg["auth_mode"] != "none" and not cfg["api_key"]:
        raise ConfigError(f"通道 {ch} 的 api_key 为空，请在 config/channels.yaml 中填写（无需 Bearer 前缀）")
    if need_key and "REPLACE" in cfg["api_key"].upper():
        raise ConfigError(f"通道 {ch} 的 api_key 还是占位符，请填写真实密钥")
    host = urlsplit(cfg["base_url"]).hostname or ""
    if need_key and (host.endswith("example.com") or "REPLACE" in host.upper()):
        raise ConfigError(f"通道 {ch} 的 base_url 还是示例地址，请改为实际接口地址")
    cfg["_channel_key"] = ch
    cfg["_config_path"] = path
    return cfg


def endpoint(cfg, protocol):
    try:
        return PC.resolve_protocol(cfg, protocol)["url"]
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc


def mask(k):
    if not k:
        return ""
    if len(k) <= 8:
        return k[:2] + "***"
    return k[:4] + "***" + k[-4:]


def redact(value, key):
    """把真实 Key 在任意位置替换为脱敏值（报告/日志/jsonl 统一走这里）。"""
    if not key:
        return value
    m = mask(key)
    if isinstance(value, dict):
        return {k: redact(v, key) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, key) for v in value]
    if isinstance(value, str):
        return value.replace(key, m)
    return value



def _report_base(channel_name, model_id, suite, ts, nodes=None, cases=None, all_nodes=None, all_cases=None):
    """报告目录/文件名：通道名称_模型id_用例名称[-部分节点(..)/用例(..)]_时间日期。"""
    def clean(s, n=60):
        s = re.sub(r'[\\/:*?"<>|\s]+', "_", str(s or "")).strip("_.")
        return s[:n] or "x"
    def pick(arg):
        if not arg:
            return []
        if isinstance(arg, str):
            arg = arg.split(",")
        return [str(x).strip() for x in arg if str(x).strip()]
    def fmt(xs):
        return "(" + ("+".join(xs) if len(xs) <= 3 else "+".join(xs[:3]) + f"等{len(xs)}个") + ")"
    scope = []
    ns = pick(nodes)
    if ns and [x.lower() for x in ns] != ["all"] and not (all_nodes and set(ns) >= set(map(str, all_nodes))):
        scope.append("节点" + fmt(ns))
    cs = pick(cases)
    if cs and not (all_cases and set(cs) >= set(map(str, all_cases))):
        scope.append("用例" + fmt(cs))
    tag = suite + ("-部分" + "-".join(scope) if scope else "")
    return f"{clean(channel_name)}_{clean(model_id)}_{clean(tag, 120)}_{ts}"

def safe_name(s):
    s = (s or "").strip()
    s = re.sub(r"[^\w\u4e00-\u9fff\-.]+", "_", s, flags=re.U)
    return s.strip("_.")[:80] or "x"


# ---------------------------------------------------------------------------
# 三、请求构造（与原工具 core.headers / prefix / request_body 逐字节一致）
# ---------------------------------------------------------------------------
def _run_id_of(cfg):
    rid = cfg.get("_run_id") if isinstance(cfg, dict) else None
    if not rid:
        rid = f"pcc-{uuid.uuid4().hex[:10]}"
        if isinstance(cfg, dict):
            cfg["_run_id"] = rid
    return str(rid)


def render_header_templates(hdrs, *, run_id=None, session_id=None, req_id=None):
    """Expand {run_id}/{session_id}/{req_id} placeholders in extra_headers (e.g. x-session-id)."""
    if not isinstance(hdrs, dict):
        return {}
    rid = str(run_id or "")
    sid = str(session_id or rid)
    qid = str(req_id or sid)
    out = {}
    for k, v in hdrs.items():
        if isinstance(v, str) and ("{run_id}" in v or "{session_id}" in v or "{req_id}" in v):
            v = v.replace("{run_id}", rid).replace("{session_id}", sid).replace("{req_id}", qid)
        out[k] = v
    return out


def headers(cfg, protocol, *, session_id=None, req_id=None, run_id=None):
    base = PC.resolve_protocol(cfg, protocol)["headers"]
    if not any(isinstance(v, str) and ("{run_id}" in v or "{session_id}" in v or "{req_id}" in v)
               for v in base.values()):
        return base
    rid = run_id or _run_id_of(cfg)
    sid = session_id or (cfg.get("_session_id") if isinstance(cfg, dict) else None) or rid
    qid = req_id or (cfg.get("_req_id") if isinstance(cfg, dict) else None) or sid
    return render_header_templates(base, run_id=rid, session_id=sid, req_id=qid)


def masked_headers(h, key):
    return PC.redact(h, [key] if key else [])


def prefix(chars, test_id=None):
    identity = test_id or uuid.uuid4().hex
    head = f"这是用于验证提示词缓存的稳定公共前缀。本次测试标识：{identity}。请完整保留并理解以下编号内容："
    unit = "缓存协议校验-0123456789；"
    return (head + unit * ((chars - len(head)) // len(unit) + 1))[:chars]


def native_cache_family(cfg):
    """Apply native accounting only to an explicitly resolved native contract."""
    provider = PROFILES.resolve_cache_provider(cfg)
    return provider if provider in ("glm", "deepseek", "mimo") else None


def native_cache_payload(cfg, payload):
    """Automatic-cache APIs do not receive inherited foreign cache controls."""
    if not native_cache_family(cfg):
        return payload
    control_keys = {"cache_control", "prompt_cache_options", "prompt_cache_breakpoint"}
    def clean(value):
        if isinstance(value, dict):
            return {key: copy.deepcopy(item) if key in ("input_schema", "parameters") else clean(item)
                    for key, item in value.items() if key not in control_keys}
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value
    return clean(payload)


def validate_native_cache_overrides(cfg, protocol):
    """Reject explicit foreign controls instead of silently deleting user data."""
    if not native_cache_family(cfg):
        return
    for source, overrides in (("extra_body", cfg.get("extra_body") or {}),
                              ("protocols." + protocol + ".extra_body",
                               ((cfg.get("protocols") or {}).get(protocol) or {}).get("extra_body") or {})):
        if native_cache_payload(cfg, overrides) != overrides:
            raise ConfigError(f"{source} 含不适用于 {native_cache_family(cfg)} 原生隐式缓存的 cache_control / prompt_cache_options / prompt_cache_breakpoint；请移除或选择有据可查的通道专用契约")


def effective_attempts(cfg, nkey=None):
    if cfg.get("_cli_attempts") is not None:
        return cfg["_cli_attempts"]
    ncfg = _node_cfg(cfg, nkey)
    if ncfg.get("attempts") is not None:
        return int(ncfg["attempts"])
    return int(cfg["attempts"])


def effective_prefix_chars(cfg, nkey=None):
    ncfg = _node_cfg(cfg, nkey)
    if ncfg.get("prefix_chars") is not None:
        return int(ncfg["prefix_chars"])
    return int(cfg["prefix_chars"])


def effective_max_output_tokens(cfg, nkey=None, *, is_ext=False):
    ncfg = _node_cfg(cfg, nkey)
    if ncfg.get("max_output_tokens") is not None:
        return int(ncfg["max_output_tokens"])
    return int(cfg.get("_ext_budget", cfg["max_output_tokens"]) if is_ext else cfg["max_output_tokens"])


def effective_cache_threshold(cfg, nkey=None):
    rules = _node_rules(cfg, nkey)
    if rules.get("cache_hit_threshold") is not None:
        return float(rules["cache_hit_threshold"])
    return float(cfg["cache_hit_threshold"])


def effective_threshold_mode(cfg, nkey=None):
    rules = _node_rules(cfg, nkey)
    mode = str(rules.get("threshold_mode") or "auto").strip().lower()
    if mode == "auto":
        if cfg.get("profile") == "strict" and cfg.get("_strict_enforce_cache_thresholds", True):
            return "enforce"
        return "enforce" if cache_thresholds_required(cfg) else "info"
    return mode


def effective_min_round_hit_rate(cfg, nkey=None):
    rules = _node_rules(cfg, nkey)
    if rules.get("min_round_hit_rate") is not None:
        return float(rules["min_round_hit_rate"])
    return cfg.get("min_round_hit_rate")


def effective_min_round_hit_mode(cfg, nkey=None):
    rules = _node_rules(cfg, nkey)
    mode = str(rules.get("min_round_hit_mode") or "auto").strip().lower()
    if mode == "auto":
        return effective_threshold_mode(cfg, nkey)
    return mode


def effective_ext_thinking_enabled(cfg, nkey=None):
    rules = _node_rules(cfg, nkey)
    t_rules = rules.get("thinking") if isinstance(rules.get("thinking"), dict) else {}
    t_mode = str(t_rules.get("mode") or "auto").strip().lower()
    if t_mode == "off":
        return False
    if t_mode in ("enforce", "info"):
        return True
    return bool(cfg.get("supports_thinking"))


def cache_warmup_rounds(cfg, mode, nkey=None):
    """Attempts includes warmup; keep at least one independent measurement."""
    ncfg = _node_cfg(cfg, nkey)
    node_warmups = ncfg.get("warmup_rounds") if isinstance(ncfg.get("warmup_rounds"), dict) else {}
    overrides = cfg.get("cache_warmup_rounds") or {}
    fam = native_cache_family(cfg)
    if mode == "fixed_prefix" and fam == "deepseek":
        default = 2
    elif mode == "fixed_prefix" and fam == "mimo":
        # 小米 MiMo 官方 fixed_prefix 前 4 轮存在固定多副本预热穿透（#3/#4 稳定 0%），第 5 轮起稳态 99.3%
        default = 4
    else:
        default = 1
    count = node_warmups.get(mode, overrides.get(mode, default))
    attempts = effective_attempts(cfg, nkey)
    if type(count) is not int or count < 1 or count >= attempts:
        raise ConfigError(f"{mode} 缓存预热需 {count} 轮，attempts({attempts}) 必须大于预热轮数，至少保留 1 个测量轮")
    return count


def request_body(cfg, protocol, mode, round_no=1, common_prefix=None, history=None, nkey=None):
    is_compat = mode in ("stream", "non_stream")
    ncfg = _node_cfg(cfg, nkey)
    max_tok = effective_max_output_tokens(cfg, nkey, is_ext=False)
    if is_compat:
        p_prefix = ncfg.get("prompt_prefix") if isinstance(ncfg.get("prompt_prefix"), str) else "只回复："
        exp_text = ncfg.get("expected_text") if isinstance(ncfg.get("expected_text"), str) else COMPAT_TEXT
        content = p_prefix + exp_text
    else:
        label = "固定前缀" if mode == "fixed_prefix" else "多轮上下文"
        content = f"{label}缓存测试第 {round_no} 轮，只回复数字 {round_no}。"
    messages = copy.deepcopy(history or []) if mode == "multi_turn" else []
    if protocol == "messages" and mode == "multi_turn" and messages and cfg.get("cache_provider") != "kimi":
        # 仅最近一条历史 assistant 加缓存断点，较早的 assistant 保持字符串（原报告第 845/885 行可见）
        messages[-1]["content"] = [{"type": "text", "text": messages[-1]["content"], "cache_control": {"type": "ephemeral"}}]
    messages.append({"role": "user", "content": content})
    if protocol == "messages":
        result = {"model": cfg["model_id"], "max_tokens": max_tok, "stream": mode == "stream",
                  "messages": messages}
        if not is_compat:
            block = {"type": "text", "text": common_prefix}
            if cfg["messages_system_cache_control"] and cfg.get("cache_provider") != "kimi":
                block["cache_control"] = {"type": "ephemeral"}
            result["system"] = [block]
            if cfg.get("cache_provider") == "kimi":
                result["cache_control"] = {"type": "ephemeral", "ttl": "5m"}
        return native_cache_payload(cfg, result) if not is_compat else result
    instructions = (ncfg.get("instructions") or "请简洁回答。") if is_compat else common_prefix
    result = {"model": cfg["model_id"], "max_output_tokens": max_tok, "stream": mode == "stream",
              "store": False, "instructions": instructions, "input": messages}
    if not is_compat and cfg.get("cache_provider") == "kimi":
        result["prompt_cache_options"] = {"mode": "implicit", "ttl": "5m"}
    return native_cache_payload(cfg, result) if not is_compat else result


def timeout_for(cfg, nkey, ckey):
    """CLI 本轮时限 > 用例覆盖 > 节点覆盖 > 节点 timeout_s > 协议覆盖 > request_timeout_s。"""
    if cfg.get("runtime_request_timeout_s") is not None:
        return cfg["runtime_request_timeout_s"]
    ov = cfg.get("timeout_overrides") or {}
    if ckey in ov:
        return ov[ckey]
    if nkey in ov:
        return ov[nkey]
    ncfg = _node_cfg(cfg, nkey)
    if ncfg.get("timeout_s") is not None:
        return float(ncfg["timeout_s"])
    proto = ALL_NODES[nkey]["protocol"]
    if proto in ov:
        return ov[proto]
    return cfg["request_timeout_s"]


EXT_TOOL_NAME = "get_weather"
EXT_TOOL_DESC = "查询指定城市的当前天气"
EXT_TOOL_SCHEMA = {"type": "object", "properties": {"city": {"type": "string", "description": "城市名称，例如：北京"}},
                   "required": ["city"]}
EXT_CODE = "4721"
EXT_PROMPTS = {"tool_call": "请调用 get_weather 工具查询北京现在的天气，不要直接回答。",
               "multi_turn_chat_1": f"请记住暗号：{MEMORY_TEXT}。只回复：已记住",
               "multi_turn_chat_2": "我刚才让你记住的暗号是什么？只回复暗号。",
               "thinking": "请先思考再回答：17 乘以 23 等于多少？最后只给出数字。"}


def ext_body(cfg, protocol, mode, turn=1, history=None, nkey=None):
    """P5 扩展兼容请求体（Anthropic Messages / OpenAI Responses 官方字段）。"""
    stream = mode.endswith("_stream")
    base = mode[:-len("_stream")] if stream else mode
    ncfg = _node_cfg(cfg, nkey)
    nrules = _node_rules(cfg, nkey)
    custom_prompts = ncfg.get("prompts") if isinstance(ncfg.get("prompts"), dict) else {}
    tool_rules = nrules.get("tool_call") if isinstance(nrules.get("tool_call"), dict) else {}
    tool_name = tool_rules.get("expected_tool_name") or EXT_TOOL_NAME
    if base == "multi_turn_chat":
        pkey = "multi_turn_chat_%d" % turn
        prompt_text = custom_prompts.get(pkey) or EXT_PROMPTS[pkey]
        msgs = copy.deepcopy(history or []) + [{"role": "user", "content": prompt_text}]
    else:
        prompt_text = custom_prompts.get(base) or EXT_PROMPTS[base]
        msgs = [{"role": "user", "content": prompt_text}]
    force = cfg["ext_tool_choice"] == "force"
    probe = documented_thinking_probe(cfg, protocol) if base == "thinking" else None
    budget = effective_max_output_tokens(cfg, nkey, is_ext=True)
    if protocol == "messages":
        body = {"model": cfg["model_id"], "max_tokens": budget, "stream": stream, "messages": msgs}
        if base == "tool_call":
            body["tools"] = [{"name": tool_name, "description": EXT_TOOL_DESC, "input_schema": copy.deepcopy(EXT_TOOL_SCHEMA)}]
            body["tool_choice"] = {"type": "tool", "name": tool_name} if force else {"type": "auto"}
        if base == "thinking":
            body.update(copy.deepcopy(probe["request_fields"]) if probe else
                        {"thinking": copy.deepcopy(cfg["ext_messages_thinking"])})
        return body
    body = {"model": cfg["model_id"], "max_output_tokens": budget, "stream": stream, "store": False,
            "input": msgs}
    if base == "tool_call":
        body["tools"] = [{"type": "function", "name": tool_name, "description": EXT_TOOL_DESC,
                          "parameters": copy.deepcopy(EXT_TOOL_SCHEMA)}]
        body["tool_choice"] = {"type": "function", "name": tool_name} if force else "auto"
    if base == "thinking":
        body.update(copy.deepcopy(probe["request_fields"]) if probe
                    else {"reasoning": copy.deepcopy(cfg["ext_responses_reasoning"])})
    return body


def encode_body(body):
    # 与原工具 transport.post_json 相同的序列化方式
    return json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")


# ---------------------------------------------------------------------------
# 四、传输（httpx；单请求总时限、不重定向、不重试、默认不读代理环境变量）
# ---------------------------------------------------------------------------
SAFE_RESPONSE_HEADERS = {"content-type", "content-length", "content-encoding", "date", "request-id", "x-request-id",
                         "anthropic-request-id", "openai-request-id", "retry-after", "x-tokenwoo-request-id"}
TEXT_MARKERS = (b'"text_delta"', b"response.output_text.delta")


def post(cfg, url, hdrs, payload, timeout_s, max_bytes):
    """Use one connection pool per run; standalone callers retain the same API."""
    transport = cfg.get("_transport")
    if transport is not None:
        result = transport.post(url, hdrs, payload, timeout_s, max_bytes)
    else:
        with Transport(cfg) as transport:
            result = transport.post(url, hdrs, payload, timeout_s, max_bytes)
    return PC.redact(result, PC.secrets_of(cfg))


def _save_request(cfg, nkey, record):
    record["cache_evidence"] = cache_evidence(record)
    record["evidence_status"] = request_verdict(record)
    if record.get("response_body") and not record.get("cache_validation") and not record.get("tool_boundary_negative"):
        record["diagnostics"] = request_diagnostics(ALL_NODES[nkey]["protocol"], record)
    progress = cfg.get("_progress")
    if progress is not None:
        progress.record(nkey, record)


def _send_request(cfg, nkey, record, hdrs, body):
    record["timeout_s"] = timeout_for(cfg, nkey, record["case"])
    record["sent"] = True
    progress = cfg.get("_progress")
    start = time.monotonic()
    try:
        with progress.waiting(nkey, record) if progress is not None else nullcontext():
            record.update(post(cfg, record["url"], hdrs, encode_body(body), record["timeout_s"], cfg["max_response_bytes"]))
    except KeyboardInterrupt:
        transport = cfg.get("_transport")
        if transport is not None and getattr(transport, "last_result", None):
            record.update(transport.last_result)
        record.update(status="interrupted", error="用户中断当前请求，未完成测量", error_kind="interrupted",
                      latency_ms=(time.monotonic() - start) * 1000)
        _save_request(cfg, nkey, record)
        raise
    protocol = ALL_NODES[nkey]["protocol"]
    code = record.get("http_status")
    if code in (401, 403, 404):
        cfg.setdefault("_protocol_unavailable", {})[protocol] = f"HTTP {code}：协议路径/鉴权未通过"
    # Count infrastructure failures only, before protocol parsing. A malformed
    # successful response is evidence to evaluate, not a reason to stop sampling.
    infra_error = (code == 429 or (isinstance(code, int) and code >= 500)
                   or record.get("error_kind") in ("timeout", "network", "incomplete_response")
                   or (code is None and bool(record.get("error"))))
    counts = cfg.setdefault("_consecutive_errors", {})
    counts[protocol] = counts.get(protocol, 0) + 1 if infra_error else 0
    limit = cfg.get("max_consecutive_errors", 3)
    if limit and counts[protocol] >= limit:
        reason = f"{protocol} 连续 {counts[protocol]} 次网络/超时/限流/服务错误，达到停止阈值 {limit}；后续请求未发送"
        cfg.setdefault("_protocol_unavailable", {})[protocol] = reason
        print("    " + reason, flush=True)


# ---------------------------------------------------------------------------
# 五、响应解析（移植自原工具 transport.parse_response，判定规则不变）
# ---------------------------------------------------------------------------
class _ParseError(ValueError):
    pass


def _load_json(body):
    def reject_constant(value):
        raise ValueError("non-finite JSON constant")

    def finite_float(value):
        parsed = float(value)
        if not math.isfinite(parsed):
            raise ValueError("JSON number overflow")
        return parsed
    try:
        return json.loads(body, parse_constant=reject_constant, parse_float=finite_float)
    except (ValueError, OverflowError, RecursionError) as exc:
        raise _ParseError("响应包含无效 JSON 或超出可处理范围的数值") from exc


def _object(value, label):
    if not isinstance(value, dict):
        raise _ParseError(label + " 必须是 JSON 对象")
    return value


def _merge_usage(target, incoming):
    if incoming is None:
        return
    _object(incoming, "usage")
    for key, value in incoming.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge_usage(target[key], value)
        else:
            target[key] = value


def _content_text(content, kind):
    if not isinstance(content, list):
        raise _ParseError("content 必须是数组")
    texts = []
    for block in content:
        _object(block, "content 项")
        if block.get("type") == kind:
            if not isinstance(block.get("text"), str):
                raise _ParseError("正文 text 必须是字符串")
            texts.append(block["text"])
    return "".join(texts)


def _response_text(response):
    output = response.get("output")
    if not isinstance(output, list):
        raise _ParseError("Responses output 必须是数组")
    texts = []
    for item in output:
        _object(item, "output 项")
        if item.get("type") == "message":
            if item.get("role") != "assistant":
                raise _ParseError("Responses message.role 必须是 assistant")
            texts.append(_content_text(item.get("content"), "output_text"))
    return "".join(texts)


def _sse_events(body):
    data, event = [], ""
    for line in body.replace("\r\n", "\n").replace("\r", "\n").split("\n") + [""]:
        if not line:
            if data:
                yield event, "\n".join(data)
            elif event:
                raise _ParseError("SSE 事件缺少 data")
            data, event = [], ""
            continue
        if line.startswith(":"):
            continue
        field, separator, value = line.partition(":")
        if separator and value.startswith(" "):
            value = value[1:]
        if field == "data":
            data.append(value)
        elif field == "event":
            event = value


# Responses 事件规范名；无前缀别名仅用于提取内容，仍记为协议不合规。
# 依据：OpenAI 官方 Python SDK ResponseStreamEvent 联合类型（openai-python main@141a89aa7fbb，
# src/openai/types/responses/response_stream_event.py 及各事件模块的 type 字面量），共 58 个 response.* 事件。
# 仅收录有官方依据的名称；拼错/未知的事件仍记为协议不合规。
_RESP_OFFICIAL_EVENT_NAMES = frozenset({
    "response.audio.delta",
    "response.audio.done",
    "response.audio.transcript.delta",
    "response.audio.transcript.done",
    "response.code_interpreter_call.completed",
    "response.code_interpreter_call.in_progress",
    "response.code_interpreter_call.interpreting",
    "response.code_interpreter_call_code.delta",
    "response.code_interpreter_call_code.done",
    "response.compaction.compacting",
    "response.completed",
    "response.content_part.added",
    "response.content_part.done",
    "response.created",
    "response.custom_tool_call_input.delta",
    "response.custom_tool_call_input.done",
    "response.failed",
    "response.file_search_call.completed",
    "response.file_search_call.in_progress",
    "response.file_search_call.searching",
    "response.function_call_arguments.delta",
    "response.function_call_arguments.done",
    "response.image_generation_call.completed",
    "response.image_generation_call.generating",
    "response.image_generation_call.in_progress",
    "response.image_generation_call.partial_image",
    "response.in_progress",
    "response.incomplete",
    "response.mcp_call.completed",
    "response.mcp_call.failed",
    "response.mcp_call.in_progress",
    "response.mcp_call_arguments.delta",
    "response.mcp_call_arguments.done",
    "response.mcp_list_tools.completed",
    "response.mcp_list_tools.failed",
    "response.mcp_list_tools.in_progress",
    "response.output_item.added",
    "response.output_item.done",
    "response.output_text.annotation.added",
    "response.output_text.delta",
    "response.output_text.done",
    "response.queued",
    "response.reasoning_summary_part.added",
    "response.reasoning_summary_part.done",
    "response.reasoning_summary_text.delta",
    "response.reasoning_summary_text.done",
    "response.reasoning_text.delta",
    "response.reasoning_text.done",
    "response.refusal.delta",
    "response.refusal.done",
    "response.shell_call_command.added",
    "response.shell_call_command.delta",
    "response.shell_call_command.done",
    "response.shell_call_output_content.delta",
    "response.shell_call_output_content.done",
    "response.web_search_call.completed",
    "response.web_search_call.in_progress",
    "response.web_search_call.searching",
})
# "response.error" 非官方事件名，仅为兼容旧实现保留（出现时另行按错误/未完成事件判不合规）。
_RESP_EVENT_NAMES = set(_RESP_OFFICIAL_EVENT_NAMES) | {"response.error"}
_RESP_EVENT_ALIASES = {name[len("response."):]: name for name in _RESP_EVENT_NAMES}


def _responses_event_kind(event, obj, errors):
    """解析 Responses SSE 的规范事件名。不合规处写入 errors，不中断提取。"""
    typ = obj.get("type")
    if event and typ and event != typ:
        errors.append("SSE event 与 data.type 不一致")
    kind = typ or event
    if not isinstance(kind, str) or not kind:
        errors.append("SSE 事件缺少 type")
        return None
    if kind in _RESP_EVENT_NAMES:
        return kind
    if kind in _RESP_EVENT_ALIASES:
        errors.append("未知 Responses SSE 事件：" + kind)
        return _RESP_EVENT_ALIASES[kind]
    errors.append("未知 Responses SSE 事件：" + kind)
    return None


def parse_response(protocol, stream, body):
    # Basic and extended checks share one strict structural parser. Only the
    # basic text objective additionally requires final text.
    analysis = analyze(protocol, stream, body)
    error = analysis["error"]
    if not error and analysis["stop_reason"] == "incomplete":
        error = "Responses 生成未完成：" + str((analysis.get("incomplete_details") or {}).get("reason") or "原因未提供")
    if not error and not analysis["text"].strip():
        error = "响应正文为空"
    return {"ok": not error, "text": analysis["text"], "usage": analysis["usage"],
            "error": error, "protocol_error": analysis["error"], "stop_reason": analysis["stop_reason"],
            "incomplete_details": analysis["incomplete_details"],
            "generation_complete": analysis["generation_complete"],
            "generation_budget_exhausted": analysis["generation_budget_exhausted"]}


def _parse_stream(protocol, body, result):
    analysis = analyze(protocol, True, body)
    result.update(text=analysis["text"], usage=analysis["usage"], stop_reason=analysis["stop_reason"])
    if analysis["error"]:
        raise _ParseError(analysis["error"])


# ---------------------------------------------------------------------------
# 五-B、扩展兼容结构解析（P5，新增；依据 Anthropic Messages streaming 文档与 OpenAI Responses streaming events 文档）
#   Messages：message_start → content_block_start/delta/stop（text_delta / thinking_delta / signature_delta /
#             input_json_delta）→ message_delta(stop_reason) → message_stop；未知事件按规范忽略
#   Responses：response.created → response.output_item.added → response.function_call_arguments.delta/done /
#             response.output_text.delta / response.reasoning_summary_text.delta … → response.output_item.done → response.completed
# ---------------------------------------------------------------------------
def _new_analysis():
    return {"structure_ok": False, "error": None, "text": "", "thinking": "", "thinking_blocks": 0, "signature": False,
            "reasoning_items": 0, "reasoning_tokens": None, "tool_calls": [], "stop_reason": None, "usage": {},
            "block_order": [], "events": {}, "stream_args_consistent": None, "ignored_events": [],
            "output_extracted": False, "protocol_errors": [], "incomplete_details": None,
            "generation_complete": None, "generation_budget_exhausted": False}


def _parse_args(raw):
    try:
        v = _load_json(raw) if isinstance(raw, str) else None
    except _ParseError:
        return None
    return v if isinstance(v, dict) else None


def _msg_block(block, a):
    t = block.get("type")
    a["block_order"].append(t)
    if t == "text":
        if not isinstance(block.get("text"), str):
            raise _ParseError("text 块的 text 必须是字符串")
        a["text"] += block["text"]
    elif t == "thinking":
        a["thinking_blocks"] += 1
        th = block.get("thinking")
        if th is not None and not isinstance(th, str):
            raise _ParseError("thinking 块的 thinking 必须是字符串")
        a["thinking"] += th or ""
        a["signature"] = a["signature"] or bool(block.get("signature"))
    elif t == "redacted_thinking":
        a["thinking_blocks"] += 1
        a["signature"] = a["signature"] or bool(block.get("data"))
    elif t == "tool_use":
        inp = block.get("input")
        a["tool_calls"].append({"id": block.get("id"), "name": block.get("name"),
                                "input": inp if isinstance(inp, dict) else None,
                                "raw_args": block.get("_raw_json", json.dumps(inp, ensure_ascii=False))})


def _an_msg_obj(obj, a):
    if obj.get("type") != "message" or obj.get("role") != "assistant":
        raise _ParseError("Messages 响应缺少 type=message / role=assistant")
    content = obj.get("content")
    if not isinstance(content, list):
        raise _ParseError("content 必须是数组")
    for b in content:
        _msg_block(_object(b, "content 项"), a)
    if not isinstance(obj.get("stop_reason"), str) or not obj["stop_reason"]:
        raise _ParseError("Messages 响应缺少 stop_reason")
    a["stop_reason"] = obj["stop_reason"]
    _merge_usage(a["usage"], obj.get("usage"))


def _an_msg_stream(body, a):
    started = completed = False
    stop_reason = None
    blocks = {}
    for event, raw in _sse_events(body):
        if raw == "[DONE]":
            if not completed:
                raise _ParseError("SSE 只有 [DONE]，缺少 message_stop")
            continue
        obj = _object(_load_json(raw), "SSE data")
        kind = obj.get("type") or event
        if not isinstance(kind, str) or not kind:
            raise _ParseError("SSE 事件缺少 type")
        if event and obj.get("type") and event != obj["type"]:
            raise _ParseError("SSE event 与 data.type 不一致")
        if kind == "error" or obj.get("error") is not None:
            raise _ParseError("SSE 返回 error 事件")
        if kind == "ping":
            continue
        a["events"][kind] = a["events"].get(kind, 0) + 1
        if completed:
            raise _ParseError("message_stop 之后仍有事件")
        if kind == "message_start":
            if started:
                raise _ParseError("重复的 message_start")
            m = _object(obj.get("message"), "message_start.message")
            if m.get("type") != "message" or m.get("role") != "assistant":
                raise _ParseError("message_start 缺少合法 assistant message")
            # message_start carries a Message object, including content: [].
            if not isinstance(m.get("content"), list):
                raise _ParseError("message_start.message.content 必须是数组")
            for block in m["content"]:
                _msg_block(_object(block, "message_start.content 项"), a)
            _merge_usage(a["usage"], m.get("usage"))
            started = True
        elif not started:
            raise _ParseError("Messages SSE 缺少 message_start")
        elif kind == "content_block_start":
            idx = obj.get("index")
            if type(idx) is not int or idx in blocks:
                raise _ParseError("content_block_start.index 缺失或重复")
            blk = _object(obj.get("content_block"), "content_block")
            blocks[idx] = {"block": copy.deepcopy(blk), "json": "", "has_json": False, "stopped": False,
                           "text": blk.get("text") or "", "thinking": blk.get("thinking") or "",
                           "sig": bool(blk.get("signature"))}
        elif kind == "content_block_delta":
            idx = obj.get("index")
            if idx not in blocks or blocks[idx]["stopped"]:
                raise _ParseError("content_block_delta 的 index 未开始或已结束")
            st = blocks[idx]
            bt = st["block"].get("type")
            d = _object(obj.get("delta"), "delta")
            dt = d.get("type")
            if dt == "text_delta":
                if bt != "text" or not isinstance(d.get("text"), str):
                    raise _ParseError("text_delta 只能出现在 text 块且 text 为字符串")
                st["text"] += d["text"]
            elif dt == "thinking_delta":
                if bt != "thinking" or not isinstance(d.get("thinking"), str):
                    raise _ParseError("thinking_delta 只能出现在 thinking 块")
                st["thinking"] += d["thinking"]
            elif dt == "signature_delta":
                st["sig"] = True
            elif dt == "input_json_delta":
                if bt != "tool_use" or not isinstance(d.get("partial_json"), str):
                    raise _ParseError("input_json_delta 只能出现在 tool_use 块且 partial_json 为字符串")
                st["json"] += d["partial_json"]
                st["has_json"] = True
            else:
                a["ignored_events"].append("delta:" + str(dt))
        elif kind == "content_block_stop":
            idx = obj.get("index")
            if idx not in blocks or blocks[idx]["stopped"]:
                raise _ParseError("content_block_stop 的 index 未开始或重复结束")
            blocks[idx]["stopped"] = True
        elif kind == "message_delta":
            d = _object(obj.get("delta"), "message_delta.delta")
            stop_reason = d.get("stop_reason") or stop_reason
            _merge_usage(a["usage"], obj.get("usage"))
        elif kind == "message_stop":
            if not isinstance(stop_reason, str) or not stop_reason:
                raise _ParseError("Messages SSE 缺少 stop_reason")
            completed = True
        else:
            a["ignored_events"].append(kind)   # 规范要求客户端容忍未知事件
    if not started or not completed:
        raise _ParseError("SSE 未正常终止，缺少 message_stop")
    for idx in sorted(blocks):
        st = blocks[idx]
        if not st["stopped"]:
            raise _ParseError(f"content_block {idx} 没有 content_block_stop")
        blk = dict(st["block"])
        t = blk.get("type")
        if t == "text":
            blk["text"] = st["text"]
        elif t == "thinking":
            blk["thinking"] = st["thinking"]
            blk["signature"] = "present" if st["sig"] else blk.get("signature")
        elif t == "tool_use" and st["has_json"]:
            blk["_raw_json"] = st["json"]
            blk["input"] = _parse_args(st["json"] or "{}")
        _msg_block(blk, a)
    a["stop_reason"] = stop_reason


def _resp_item(item, a):
    t = item.get("type")
    a["block_order"].append(t)
    if t == "message":
        if item.get("role") != "assistant":
            raise _ParseError("Responses message.role 必须是 assistant")
        a["text"] += _content_text(item.get("content"), "output_text")
    elif t == "reasoning":
        a["reasoning_items"] += 1
        for part in (item.get("summary") or []) + (item.get("content") or []):
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                a["thinking"] += part["text"]
    elif t == "function_call":
        args = item.get("arguments")
        a["tool_calls"].append({"id": item.get("call_id"), "item_id": item.get("id"), "name": item.get("name"),
                                "input": _parse_args(args), "raw_args": args})


def _an_resp_obj(obj, a):
    a["stop_reason"] = obj.get("status")
    _merge_usage(a["usage"], obj.get("usage"))
    output = obj.get("output")
    if not isinstance(output, list):
        raise _ParseError("Responses output 必须是数组")
    for it in output:
        _resp_item(_object(it, "output 项"), a)
    a["output_extracted"] = True
    _resp_terminal(obj, a)


def _resp_terminal(obj, a, event=None):
    """Validate response shape independently from generation completion.

    A documented incomplete terminal is a valid response, not malformed JSON or
    SSE. Consumers still decide whether its partial output meets their objective.
    """
    status = obj.get("status")
    a["stop_reason"] = status
    a["generation_complete"] = status == "completed"
    if obj.get("error") is not None:
        raise _ParseError("Responses 响应包含服务端错误")
    if not isinstance(obj.get("output"), list):
        raise _ParseError("Responses output 必须是数组")
    if event and status != event.removeprefix("response."):
        raise _ParseError(event + " 的 status 不是 " + event.removeprefix("response."))
    if status == "incomplete":
        details = obj.get("incomplete_details")
        if details is not None and not isinstance(details, dict):
            raise _ParseError("Responses incomplete_details 必须是对象或 null")
        reason = (details or {}).get("reason")
        if reason is not None and (not isinstance(reason, str) or not reason.strip()):
            raise _ParseError("Responses incomplete_details.reason 必须是非空字符串或 null")
        a["incomplete_details"] = copy.deepcopy(details)
        a["generation_budget_exhausted"] = reason == "max_output_tokens"
    elif status != "completed":
        raise _ParseError("Responses 响应 status 不是 completed")



def _finish_resp_stream_extract(a, items, args_delta, final, text_delta, reason_delta, completed, errors):
    output = None
    if isinstance(final, dict) and isinstance(final.get("output"), list) and final.get("output"):
        output = final["output"]
    elif items:
        output = [items[k] for k in sorted(items)]
    if output is not None:
        try:
            for it in output:
                _resp_item(_object(it, "output 项"), a)
            a["output_extracted"] = True
        except _ParseError as exc:
            errors.append(str(exc))
    if not a["text"]:
        a["text"] = "".join(text_delta.values())
    if not a["thinking"]:
        a["thinking"] = reason_delta
    if not a["reasoning_items"]:
        a["reasoning_items"] = sum(1 for it in items.values() if isinstance(it, dict) and it.get("type") == "reasoning")
    results = []
    deltas = list(args_delta.values())
    for i, tc in enumerate(a["tool_calls"]):
        d = args_delta.get(tc.get("item_id") or "")
        if d is None and len(deltas) == len(a["tool_calls"]):
            d = deltas[i]
        if d is not None:
            results.append(_parse_args(d) is not None and _parse_args(d) == tc["input"])
    a["stream_args_consistent"] = all(results) if results else None
    if a.get("stop_reason") is None:
        a["stop_reason"] = (final.get("status") if isinstance(final, dict) else None) or (
            "completed" if completed else None)
    a["protocol_errors"] = list(errors)


def _an_resp_stream(body, a):
    started = completed = False
    items, args_delta, final = {}, {}, None
    text_delta, reason_delta = {}, ""
    errors = []
    for event, raw in _sse_events(body):
        raw_kind = event or ""
        if raw == "[DONE]":
            if not completed:
                errors.append("SSE 只有 [DONE]，缺少 response.completed")
            continue
        try:
            obj = _object(_load_json(raw), "SSE data")
        except _ParseError as exc:
            errors.append(str(exc))
            continue
        kind = _responses_event_kind(event, obj, errors)
        raw_kind = (obj.get("type") or event or raw_kind)
        if raw_kind:
            a["events"][raw_kind] = a["events"].get(raw_kind, 0) + 1
        elif kind:
            a["events"][kind] = a["events"].get(kind, 0) + 1
        if kind == "ping":
            continue
        if completed:
            errors.append("Responses 终止事件之后仍有事件")
            continue
        if kind in {"error", "response.failed", "response.error"} or obj.get("error") is not None:
            errors.append("SSE 返回错误或未完成事件：" + (kind or raw_kind or "error"))
            response = obj.get("response") if isinstance(obj.get("response"), dict) else None
            if response is not None:
                final = final or response
                a["stop_reason"] = response.get("status") or a.get("stop_reason")
                _merge_usage(a["usage"], response.get("usage"))
            continue
        if kind == "response.created":
            if started:
                errors.append("重复的 response.created")
                continue
            try:
                _object(obj.get("response"), "response.created.response")
            except _ParseError as exc:
                errors.append(str(exc))
                continue
            started = True
        elif not started:
            if kind is None:
                continue
            errors.append("Responses SSE 缺少 response.created")
            continue
        elif kind in ("response.output_item.added", "response.output_item.done"):
            try:
                oi = obj.get("output_index")
                items[oi if type(oi) is int else len(items)] = copy.deepcopy(_object(obj.get("item"), kind + ".item"))
            except _ParseError as exc:
                errors.append(str(exc))
        elif kind == "response.function_call_arguments.delta":
            if not isinstance(obj.get("delta"), str):
                errors.append("function_call_arguments.delta.delta 必须是字符串")
                continue
            k = obj.get("item_id") or "#" + str(obj.get("output_index"))
            args_delta[k] = args_delta.get(k, "") + obj["delta"]
        elif kind == "response.function_call_arguments.done":
            if not isinstance(obj.get("arguments"), str):
                errors.append("function_call_arguments.done.arguments 必须是字符串")
        elif kind == "response.output_text.delta":
            if not isinstance(obj.get("delta"), str):
                errors.append("output_text.delta 必须是字符串")
                continue
            k = (str(obj.get("output_index", 0)), str(obj.get("content_index", 0)))
            text_delta[k] = text_delta.get(k, "") + obj["delta"]
        elif kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
            if isinstance(obj.get("delta"), str):
                reason_delta += obj["delta"]
        elif kind in ("response.completed", "response.incomplete"):
            try:
                final = _object(obj.get("response"), kind + ".response")
            except _ParseError as exc:
                errors.append(str(exc))
                continue
            _merge_usage(a["usage"], final.get("usage"))
            a["stop_reason"] = final.get("status")
            completed = True
            try:
                _resp_terminal(final, a, kind)
            except _ParseError as exc:
                errors.append(str(exc))
        elif kind is None or not kind.startswith("response."):
            continue
    if not started or not completed:
        errors.append("SSE 未正常终止，缺少 response.completed 或 response.incomplete")
    _finish_resp_stream_extract(a, items, args_delta, final, text_delta, reason_delta, completed, errors)
    if errors:
        raise _ParseError(errors[0])


def analyze(protocol, stream, body):
    a = _new_analysis()
    try:
        if not isinstance(body, str) or not body.strip():
            raise _ParseError("响应体为空")
        if stream:
            if protocol == "chat":
                pcc_chat.parse_stream(sys.modules[__name__], body, a)
            else:
                (_an_msg_stream if protocol == "messages" else _an_resp_stream)(body, a)
        else:
            obj = _object(_load_json(body), "响应")
            if obj.get("error") is not None or obj.get("type") == "error":
                raise _ParseError("响应包含服务端错误")
            if protocol == "chat":
                pcc_chat.parse_object(sys.modules[__name__], obj, a)
            else:
                (_an_msg_obj if protocol == "messages" else _an_resp_obj)(obj, a)
        a["structure_ok"] = True
    except (json.JSONDecodeError, UnicodeError):
        a["error"] = "响应包含无效 JSON"
    except _ParseError as exc:
        a["error"] = str(exc)
    det = a["usage"].get("completion_tokens_details" if protocol == "chat" else "output_tokens_details")
    if isinstance(det, dict) and type(det.get("reasoning_tokens")) is int:
        a["reasoning_tokens"] = det["reasoning_tokens"]
    return a


# ---------------------------------------------------------------------------
# 六、Token 与缓存率（移植自原工具 core.token_metrics / cache_summary，公式不变）
# ---------------------------------------------------------------------------
def token_metrics(protocol, usage, cfg=None):
    semantics = PC.resolve_protocol(cfg, protocol)["usage_input_semantics"] if cfg else "uncached"
    if protocol == "chat":
        raw = usage if isinstance(usage, dict) else {}
        details = raw.get("prompt_tokens_details")
        normalized_details = copy.deepcopy(details) if isinstance(details, dict) else {}
        conflict = None
        if cfg and native_cache_family(cfg) == "deepseek" and "prompt_cache_hit_tokens" in raw:
            hit = raw["prompt_cache_hit_tokens"]
            if "cached_tokens" in normalized_details and normalized_details["cached_tokens"] != hit:
                conflict = "DeepSeek prompt_cache_hit_tokens 与 prompt_tokens_details.cached_tokens 不一致"
            normalized_details["cached_tokens"] = hit if not conflict else None
            miss = raw.get("prompt_cache_miss_tokens")
            incoming = raw.get("prompt_tokens")
            if miss is not None and (type(hit) is not int or type(miss) is not int or hit < 0 or miss < 0
                                     or incoming != hit + miss):
                conflict = "DeepSeek prompt_tokens 不等于有效的 cache_hit + cache_miss"
                normalized_details["cached_tokens"] = None
        normalized = {"input_tokens": raw.get("prompt_tokens"), "output_tokens": raw.get("completion_tokens"),
                      "input_tokens_details": normalized_details}
        metrics = PC.cache_metrics("responses", normalized, "total")
        value = details.get("cache_write_tokens") if isinstance(details, dict) else None
        metrics["cache_creation_tokens"] = value if type(value) is int and value >= 0 else None
        metrics["raw_usage"] = copy.deepcopy(raw)
        if conflict:
            metrics["cache_metric_error"] = conflict
        return metrics
    metrics = PC.cache_metrics(protocol, usage, semantics, implicit_cache=True if cfg and native_cache_family(cfg) else None)
    if protocol == "responses":
        details = usage.get("input_tokens_details") if isinstance(usage, dict) else None
        value = details.get("cache_write_tokens") if isinstance(details, dict) else None
        metrics["cache_creation_tokens"] = value if type(value) is int and value >= 0 else None
    return metrics


def normalize_mimo_omitted_cache_zero(cfg, protocol, records, modes):
    """小米 MiMo 官方 Messages 接口在 0 命中时省略 cache_read_input_tokens（omitempty）。

    仅当 native_cache_family(cfg) == 'mimo'、protocol == 'messages' 且同模式内已实测至少 1 轮
    cache_read_input_tokens > 0 时，将本模式内缺该字段且 input_tokens > 0 的成功轮次按 0 命中计，
    并记 cache_zero_omitted=True；若整轮用例完全没有返回过正值缓存命中，保持 cache_field_missing 严格判失败。
    """
    if protocol != "messages" or native_cache_family(cfg) != "mimo":
        return
    for mode in modes:
        rows = [r for r in records if r.get("mode") == mode]
        has_positive_read = any(
            r.get("status") == "passed"
            and type((r.get("usage") or {}).get("cache_read_input_tokens")) is int
            and r["usage"]["cache_read_input_tokens"] > 0
            for r in rows
        )
        if not has_positive_read:
            continue
        for r in rows:
            if r.get("status") != "passed":
                continue
            usage = r.get("usage") if isinstance(r.get("usage"), dict) else {}
            if not cache_field_missing("messages", usage):
                continue
            incoming = usage.get("input_tokens")
            if type(incoming) is not int or incoming <= 0:
                continue
            r["cache_field_missing"] = False
            r["cache_zero_omitted"] = True
            r["cache_mapping_note"] = "小米 MiMo Messages 0 命中省略 cache_read_input_tokens（同用例已实测正值命中，按 0 计）"
            tokens = r.get("tokens") if isinstance(r.get("tokens"), dict) else token_metrics("messages", usage, cfg)
            created = tokens.get("cache_creation_tokens")
            tokens["input_tokens"] = incoming
            tokens["cache_read_tokens"] = 0
            tokens["total_input_tokens"] = incoming + (created if type(created) is int and created >= 0 else 0)
            r["tokens"] = tokens


def cache_summary(cfg, protocol, records, modes, nkey=None):
    normalize_mimo_omitted_cache_zero(cfg, protocol, records, modes)
    target = effective_cache_threshold(cfg, nkey)
    t_mode = effective_threshold_mode(cfg, nkey)
    thresholds_required = t_mode == "enforce"
    attempts = effective_attempts(cfg, nkey)
    nrules = _node_rules(cfg, nkey)
    require_all_rounds = bool(nrules.get("require_all_rounds_passed", True))
    result = {"attempts_per_mode": attempts, "protocol": "/v1/" + protocol, "target": target,
              "target_source": ("internal_acceptance_threshold_not_provider_guarantee" if thresholds_required
                                else "internal_reference_target_not_provider_guarantee"),
              "thresholds_enforced": thresholds_required, "threshold_mode": t_mode}
    rates, all_metrics, all_passed, coverage, conclusions = [], bool(modes and records), bool(modes and records), {}, []
    for mode in modes:
        rows = [r for r in records if r["mode"] == mode]
        warmup = cache_warmup_rounds(cfg, mode, nkey)
        measured = [r for r in rows if r["round"] > warmup]
        valid = [r for r in measured if r["status"] == "passed"
                 and r["tokens"]["cache_read_tokens"] is not None
                 and r["tokens"]["total_input_tokens"] is not None
                 and 0 <= r["tokens"]["cache_read_tokens"] <= r["tokens"]["total_input_tokens"]
                 and r["tokens"]["total_input_tokens"] > 0]
        available = sorted(r["round"] for r in valid) == list(range(warmup + 1, attempts + 1)) and len(measured) == attempts - warmup
        requests_ok = (sorted(r["round"] for r in rows) == list(range(1, attempts + 1)) and all(r["status"] == "passed" for r in rows)) if require_all_rounds else bool(valid)
        denominator = sum(r["tokens"]["total_input_tokens"] for r in valid)
        numerator = sum(r["tokens"]["cache_read_tokens"] for r in valid)
        raw_rate = numerator / denominator if (available or (not require_all_rounds and valid)) and denominator else None
        rate = round(raw_rate, 4) if raw_rate is not None else None
        target_met = raw_rate >= target if raw_rate is not None else None
        metrics_ok = available if require_all_rounds else bool(valid)
        passed = bool(requests_ok and metrics_ok and raw_rate is not None and (target_met or not thresholds_required))
        result[f"{mode}_cache_hit_rate"] = rate
        result[f"{mode}_target_met"] = target_met
        result[f"{mode}_ok"] = passed
        coverage[mode] = {"excluded_warmup_round": 1 if warmup == 1 else None,
                          "excluded_warmup_rounds": list(range(1, warmup + 1)),
                          "warmup_rounds": warmup, "expected_measured_requests": attempts - warmup,
                          "valid_measured_requests": len(valid), "cached_tokens_sum": numerator if valid else None,
                          "cache_creation_tokens_sum": ((sum(r["tokens"].get("cache_creation_tokens") or 0 for r in valid) if protocol == "messages" else None)
                                                        if not native_cache_family(cfg) else
                                                        (sum(r["tokens"]["cache_creation_tokens"] for r in valid)
                                                        if protocol == "messages" and valid
                                                        and all(type(r["tokens"].get("cache_creation_tokens")) is int for r in valid) else None)),
                          "input_tokens_sum": denominator if valid else None, "raw_rate": raw_rate, "requests_ok": requests_ok,
                          "target_met": target_met, "thresholds_enforced": thresholds_required,
                          "zero_cache_rounds": [r["round"] for r in valid if r["tokens"]["cache_read_tokens"] == 0],
                          "invalid_rounds": sorted(set(r["round"] for r in measured) - set(r["round"] for r in valid))}
        rates.append(rate)
        all_metrics = all_metrics and metrics_ok
        all_passed = all_passed and passed
        conclusions.append(MODE_LABEL[mode] + (f" {raw_rate:.1%}" if raw_rate is not None else " 指标不足"))
    result.update(cache_hit_rate=min(rates) if all_metrics and rates else None, cache_metrics_available=all_metrics,
                  requests_ok=(len(records) == len(modes) * attempts and all(r["status"] == "passed" for r in records)) if require_all_rounds else all_metrics,
                  ok=all_passed,
                  conclusion=("、".join(conclusions) + "，均达标" if all_passed
                              else "缓存未全部达标：" + "、".join(conclusions) + f"，目标 {target:.0%}"),
                  metric_details=coverage)
    if not thresholds_required:
        target_states = "、".join(MODE_LABEL[mode] + ("达标" if coverage[mode]["target_met"] is True else
                                "未达标" if coverage[mode]["target_met"] is False else "不可评估") for mode in modes)
        result["conclusion"] = (("缓存请求与指标完整性通过：" if all_passed else "缓存请求或指标完整性未通过：")
                                + "、".join(conclusions) + f"；内部目标 {target:.0%}：{target_states}"
                                + "（仅作对照，不影响判定；不代表厂商保证或通道故障）")
    return result


def cache_field_missing(protocol, usage):
    """P2：响应成功但完全没给缓存字段（区别于给了 0 = 未命中）。"""
    if not isinstance(usage, dict) or not usage:
        return True
    if protocol == "messages":
        return usage.get("cache_read_input_tokens") is None
    det = usage.get("input_tokens_details")
    return not isinstance(det, dict) or det.get("cached_tokens") is None


def zero_fill_tokens(protocol, usage):
    """Legacy compatibility entry: missing values remain unknown, never measured zero."""
    return token_metrics(protocol, usage)


def round_details(records, mode, warmup_rounds=1):
    out = []
    for r in [x for x in records if x["mode"] == mode]:
        t = r["tokens"]
        c, tot = t["cache_read_tokens"], t["total_input_tokens"]
        valid = r["status"] == "passed" and c is not None and tot is not None and 0 <= c <= tot and tot > 0
        if r["status"] == "blocked":
            reason = "blocked"
        elif r["status"] != "passed":
            reason = "request_failed"
        elif r.get("cache_field_missing") and not r.get("cache_zero_filled"):
            reason = "cache_field_missing"
        elif not valid:
            reason = "invalid_cache_count"
        else:
            reason = None
        out.append({"round": r["round"], "warmup": r["round"] <= warmup_rounds, "rate": (c / tot) if valid else None,
                    "cached": c, "total": tot, "reason": reason, "field_missing": bool(r.get("cache_field_missing")),
                    "zero_filled": bool(r.get("cache_zero_filled")),
                    "zero_omitted": bool(r.get("cache_zero_omitted"))})
    return out


def _rate_s(x):
    if x["rate"] is not None:
        tag = "（MiMo 0命中省略字段）" if x.get("zero_omitted") else ("（缺字段按0）" if x["zero_filled"] else "")
        return f"#{x['round']} {x['rate']:.1%}" + tag
    return f"#{x['round']} —（{x['reason']}）"


def cache_rule_checks(cfg, records, mode, md, nkey=None):
    """P1 单轮下限、P2 缺字段：作为独立检查项。ok=None 表示未启用/仅提示，不影响判定。"""
    nrules = _node_rules(cfg, nkey)
    warmup = cache_warmup_rounds(cfg, mode, nkey)
    rd = round_details(records, mode, warmup)
    md["round_rates"] = rd
    label = MODE_LABEL[mode]
    out = []
    missing_mode = str(nrules.get("cache_field_missing_mode") or "enforce").strip().lower()
    if missing_mode != "off":
        missing = [x["round"] for x in rd if x["field_missing"]]
        missing_measured = [x for x in missing if x > warmup]
        omitted_zero = [x["round"] for x in rd if x.get("zero_omitted")]
        evaluable = [x for x in rd if not x["warmup"] and x["reason"] not in ("request_failed", "blocked")]
        if not evaluable:
            out.append({"name": label + "缓存字段返回（P2）", "rule": "P2", "reason": "not_evaluated", "ok": None,
                        "evidence_status": "NC", "detail": "不可评估：没有成功的测量轮次；请求错误/blocked 单独统计，不算缓存字段通过"})
        else:
            p2_ok = (not missing_measured) if missing_mode == "enforce" else (True if not missing_measured else None)
            ok_detail = (
                f"每轮缓存字段合规（第 {omitted_zero} 轮为小米 MiMo Messages 0 命中省略 cache_read_input_tokens，同用例已实测正值命中，已按 0 计）"
                if omitted_zero else "每轮都返回了缓存字段"
            )
            out.append({"name": label + "缓存字段返回（P2）", "rule": "P2", "reason": "cache_field_missing",
                        "ok": p2_ok,
                        "detail": (f"cache_field_missing：第 {missing} 轮响应成功但没有返回缓存字段"
                                   f"（Messages 看 cache_read_input_tokens，Responses 看 input_tokens_details.cached_tokens）；"
                                   f"这不是低命中，是字段缺失；按旧口径记为指标不足"
                                   + ("（仅预热轮缺失，不计入）" if not missing_measured else "")
                                   + ("（配置为 info 仅观察）" if missing_mode == "info" and missing_measured else ""))
                        if missing else ok_detail})
    floor = effective_min_round_hit_rate(cfg, nkey)
    floor_mode = effective_min_round_hit_mode(cfg, nkey)
    floor_enforced = floor_mode == "enforce"
    measured = [x for x in rd if not x["warmup"]]
    rates = "，".join(_rate_s(x) for x in measured) or "无"
    if floor_mode == "off":
        pass
    elif floor is None:
        out.append({"name": label + "单轮命中率下限（P1）", "rule": "P1", "reason": "round_hit_below_floor", "ok": None,
                    "detail": "未启用（min_round_hit_rate 为空）；各轮命中率：" + rates})
    else:
        ev = [x for x in measured if x["rate"] is not None]
        low = [x for x in ev if x["rate"] < floor]
        head = (f"round_hit_below_floor：{'、'.join(_rate_s(x) for x in low)} 低于下限 {floor:.0%}；" if low else
                "无可评估轮次（失败原因见其它检查项，本项不重复判失败）；" if not ev else f"全部 {len(ev)} 个可评估测量轮 ≥ {floor:.0%}；")
        out.append({"name": label + f"单轮命中率下限 ≥{floor:.0%}（P1）", "rule": "P1", "reason": "round_hit_below_floor",
                    "ok": (not low) if ev and floor_enforced else None,
                    "target_met": (not low) if ev else None, "thresholds_enforced": floor_enforced,
                    "detail": head + "各轮命中率：" + rates
                              + ("；仅作内部目标对照，不影响判定" if not floor_enforced else "")})
    return out


# ---------------------------------------------------------------------------
# 七、执行（串行、不重试；多轮前轮失败则后续轮次 blocked 不发送）
# ---------------------------------------------------------------------------
def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")


def _short(v, n=600):
    if isinstance(v, str) and len(v) > n:
        return v[:300] + f" …[省略 {len(v) - 400} 字符]… " + v[-100:]
    if isinstance(v, dict):
        return {k: _short(x, n) for k, x in v.items()}
    if isinstance(v, list):
        return [_short(x, n) for x in v]
    return v


def _user_content(protocol, body):
    return body["messages" if protocol == "messages" else "input"][-1]["content"]


def _compat_exact_mode(cfg, nkey):
    mode = str(_node_rules(cfg, nkey).get("exact_text_match_mode") or "auto").strip().lower()
    if mode == "auto":
        return "enforce" if is_glm53(cfg) else "off"
    return mode


def _compat_expected_text(cfg, nkey):
    val = _node_cfg(cfg, nkey).get("expected_text")
    return val if isinstance(val, str) and val else COMPAT_TEXT


def _compat_content_check_for(cfg, nkey, record):
    expected_statuses = _node_rules(cfg, nkey).get("expected_http_status") or [200]
    reliable = (record.get("http_status") in expected_statuses and not record.get("protocol_error")
                and not record.get("error_kind") and not record.get("response_body_truncated"))
    return exact_text_check(record.get("text"), _compat_expected_text(cfg, nkey), reliable)


def run_node(nkey, cfg, modes, dry_run=False):
    node = ALL_NODES[nkey]
    if node["kind"] == "tool_boundary":
        return pcc_tool_boundary.run(sys.modules[__name__], nkey, cfg, modes, dry_run)
    if node["kind"] == "cache_validation":
        return pcc_cache_validation.run(sys.modules[__name__], nkey, cfg, modes, dry_run)
    if node["kind"] == "cache_ttl":
        return pcc_cache_ttl.run(sys.modules[__name__], nkey, cfg, modes, dry_run)
    if node["kind"] == "ext":
        return run_ext_node(nkey, cfg, modes, dry_run)
    protocol = node["protocol"]
    url = endpoint(cfg, protocol)
    hdrs = headers(cfg, protocol)
    key = cfg["api_key"]
    t0 = time.perf_counter()
    started_at = now_iso()
    records, logs = [], []
    cfg["_active_node"] = (nkey, records, logs, started_at, t0)
    nrules = _node_rules(cfg, nkey)
    expected_statuses = nrules.get("expected_http_status") or [200]
    require_non_empty = bool(nrules.get("require_non_empty_text", True))
    exact_mode = _compat_exact_mode(cfg, nkey) if node["kind"] == "compat" else "off"
    for mode in modes:
        history, blocked = [], False
        session_key = f"{nkey}-{mode}"
        if node["kind"] == "cache":
            cache_warmup_rounds(cfg, mode, nkey)
            validate_native_cache_overrides(cfg, protocol)
        common = prefix(effective_prefix_chars(cfg, nkey)) if node["kind"] == "cache" else None
        rounds = effective_attempts(cfg, nkey) if node["kind"] == "cache" else 1
        for round_no in range(1, rounds + 1):
            req_hdrs = headers(cfg, protocol, session_id=session_key, req_id=f"{session_key}-r{round_no}")
            body = PC.prepare_payload(cfg, protocol, request_body(cfg, protocol, mode, round_no, common, history, nkey=nkey))
            if node["kind"] == "cache":
                body = native_cache_payload(cfg, body)
            if node.get("stream"):
                body["stream"] = True
            r = {"seq": len(records) + 1, "case": case_key(node, mode), "mode": mode, "round": round_no,
                 "stream": bool(node.get("stream") or mode == "stream"), "status": "prepared", "sent": False, "method": "POST", "url": url,
                 "request_headers": masked_headers(req_hdrs, key), "request_body": body,
                 "http_status": None, "latency_ms": None, "ttfb_ms": None, "ttft_ms": None, "request_id": "",
                 "response_headers": {}, "response_body": "", "text": "", "usage": {}, "stop_reason": None,
                 "tokens": token_metrics(protocol, {}), "error": None, "protocol_error": None}
            records.append(r)
            unavailable = (cfg.get("_protocol_unavailable") or {}).get(protocol)
            if blocked or unavailable:
                r.update(status="blocked", request_body=None,
                         error=(unavailable or "前一轮没有可用的真实回答，无法构造后续多轮请求，未发送"))
                logs.append(f"{mode} 第 {round_no} 轮: 未发送（blocked）")
                print(f"    [{r['case']} #{round_no}] BLOCKED（上游接入或前置轮失败，未发送）", flush=True)
                _save_request(cfg, nkey, r)
                continue
            if dry_run:
                print(f"\n  --- [{node['id']} / {r['case']} 第 {round_no} 轮] POST {url}")
                print("  headers:", json.dumps(r["request_headers"], ensure_ascii=False))
                print("  body:", json.dumps(_short(body), ensure_ascii=False)[:1500])
                if mode == "multi_turn":
                    history.extend([{"role": "user", "content": _user_content(protocol, body)},
                                    {"role": "assistant", "content": f"<待取得实际第 {round_no} 轮回答>"}])
                continue
            if round_no > 1 and cfg["interval_s"]:
                time.sleep(cfg["interval_s"])
            _send_request(cfg, nkey, r, req_hdrs, body)
            parsed = parse_response(protocol, r["stream"], r["response_body"])
            if node["kind"] == "compat" and not require_non_empty and parsed["error"] == "响应正文为空":
                parsed["error"] = None
                parsed["ok"] = True
            r.update(text=parsed["text"], usage=parsed["usage"], stop_reason=parsed["stop_reason"],
                     protocol_error=parsed["error"])
            r["tokens"] = token_metrics(protocol, r["usage"], cfg)
            content_error = None
            if node["kind"] == "compat" and exact_mode in ("enforce", "info"):
                r["content_validation"] = _compat_content_check_for(cfg, nkey, r)
                if exact_mode == "enforce" and r["content_validation"]["ok"] is False:
                    content_error = "正文不符合只回复要求：" + r["content_validation"]["detail"]
            status_err = f"期望 HTTP {expected_statuses}，实际 {r['http_status']}" if r["http_status"] not in expected_statuses else None
            error = r["error"] or status_err or parsed["error"] or content_error
            r["error"] = error
            r["status"] = "passed" if (not error and parsed["ok"]) else "failed"
            if node["kind"] == "cache" and r["status"] == "passed" and cache_field_missing(protocol, r["usage"]):
                r["cache_field_missing"] = True
                if cfg["missing_cache_as_zero"]:
                    r["cache_mapping_note"] = "missing_cache_as_zero 已弃用：缺失指标保留 null，不冒充实测零命中"
                logs.append(f"请求 {r['seq']:04} 响应成功但缺少缓存字段（cache_field_missing）"
                            + ("，保留 null，计为指标不足"))
            if mode == "multi_turn" and r["status"] != "passed":
                blocked = True
            if protocol == "messages" and r["usage"].get("cache_creation_input_tokens", 0):
                logs.append(f"请求 {r['seq']:04} 返回 cache_creation_input_tokens；缓存写入计入总输入分母，只有 cache_read_input_tokens 计入命中分子。")
            logs.append(f"{mode} 第 {round_no} 轮: HTTP {r['http_status']}, {r['status']}" + (f"；{error}" if error else ""))
            tk = r["tokens"]
            print(f"    [{r['case']} #{round_no}] {request_verdict(r)} HTTP {r['http_status']} "
                  f"{r['latency_ms']:.0f}ms in={tk['input_tokens']} cache={tk['cache_read_tokens']}"
                  + (f" | {redact(error, key)[:120]}" if error else ""), flush=True)
            _save_request(cfg, nkey, r)
            if mode == "multi_turn" and not blocked:
                history.extend([{"role": "user", "content": _user_content(protocol, body)},
                                {"role": "assistant", "content": r["text"]}])
    if dry_run:
        return None
    return judge(node, nkey, cfg, modes, records, logs, url, started_at, time.perf_counter() - t0)


def judge(node, nkey, cfg, modes, records, logs, url, started_at, elapsed):
    protocol = node["protocol"]
    key = cfg["api_key"]
    nrules = _node_rules(cfg, nkey)
    exact_mode = _compat_exact_mode(cfg, nkey) if node["kind"] == "compat" else "off"
    if node["kind"] == "cache":
        summary = cache_summary(cfg, protocol, records, modes, nkey=nkey)
        ok = summary["ok"]
    else:
        states = {m: any(x["mode"] == m and x["status"] == "passed"
                         and (exact_mode != "enforce" or _compat_content_check_for(cfg, nkey, x)["ok"] is True)
                         for x in records) for m in modes}
        ok = all(states.values())
        summary = dict(states, ok=ok, protocol="/v1/" + protocol,
                       conclusion=("所测流式/非流式结构与目标正文通过" if len(modes) == 2 else "所选模式结构与目标正文通过") if ok
                       else "流式或非流式未通过本地兼容检查")
        if ok and exact_mode != "enforce":
            summary["conclusion"] = "流式和非流式均兼容" if len(modes) == 2 else "所选模式兼容"
    logs.append(summary["conclusion"])
    cases = []
    node_target = effective_cache_threshold(cfg, nkey)
    node_attempts = effective_attempts(cfg, nkey)
    t_mode = effective_threshold_mode(cfg, nkey)
    for mode in modes:
        rows = [x for x in records if x["mode"] == mode]
        checks = []
        for x in rows:
            name = MODE_LABEL[mode] + (f"第 {x['round']} 轮" if node["kind"] == "cache" else "")
            detail = x["error"] or f"HTTP {x['http_status']}"
            if x["status"] == "failed" and x["response_body"] and x["http_status"] not in (None, 200):
                detail += "｜响应：" + x["response_body"][:300]
            checks.append({"name": name, "ok": x["status"] == "passed", "detail": redact(detail, key)})
        if node["kind"] == "cache":
            md = summary["metric_details"][mode]
            for ck in checks:
                ck["reason"] = None if ck["ok"] else "request_failed"
            checks.append({"name": MODE_LABEL[mode] + "缓存指标完整", "reason": "metrics_incomplete",
                           "ok": md["valid_measured_requests"] == md["expected_measured_requests"],
                           "detail": f"预热第 {md['excluded_warmup_rounds']} 轮不参与统计；有效测量 {md['valid_measured_requests']}/{md['expected_measured_requests']} 轮"
                                     + (f"；无效轮次 {md['invalid_rounds']}" if md["invalid_rounds"] else "")})
            raw_rate = md["raw_rate"]
            if t_mode != "off":
                if raw_rate is None:
                    checks.append({"name": MODE_LABEL[mode] + "缓存目标达标", "ok": None, "reason": "mean_hit_below_target",
                                   "detail": f"未舍入比率=None，指标不足，无法判定是否低于门槛 {node_target}；"
                                             f"命中 {md['cached_tokens_sum']} / 分母 {md['input_tokens_sum']}；"
                                             "不把字段缺失或指标不足记为实测低命中率（见缓存指标完整 / 缓存字段返回）"})
                else:
                    checks.append({"name": MODE_LABEL[mode] + ("缓存目标达标" if summary["thresholds_enforced"] else "缓存内部目标对照"),
                                   "ok": md["target_met"] if summary["thresholds_enforced"] else None,
                                   "reason": "mean_hit_below_target",
                                   "target_met": md["target_met"], "thresholds_enforced": summary["thresholds_enforced"],
                                   "detail": f"未舍入比率={raw_rate!r}；内部验收门槛={node_target}（非厂商保证）；"
                                             f"命中 {md['cached_tokens_sum']} / 分母 {md['input_tokens_sum']}；"
                                             + ("达标" if md["target_met"] else "未达标") + "；"
                                             + ("门槛参与验收；请求全部成功且指标完整才可通过" if summary["thresholds_enforced"]
                                                else "仅作内部目标对照，不影响判定；协议、usage 与样本完整性仍须通过")})
            cok = summary[f"{mode}_ok"]
            new_checks = cache_rule_checks(cfg, records, mode, md, nkey=nkey)
            checks += new_checks
            cok = bool(cok and all(ck["ok"] is not False for ck in new_checks))
            csum = (f"{MODE_LABEL[mode]} {node_attempts} 轮；缓存率(第{md['warmup_rounds'] + 1}–{node_attempts}轮)="
                    + (f"{md['raw_rate']:.2%}" if md["raw_rate"] is not None else "指标不足")
                    + f"（内部目标 {node_target:.0%}；"
                    + ("达标" if md["target_met"] is True else "未达标" if md["target_met"] is False else "不可评估")
                    + ("，硬性验收" if summary["thresholds_enforced"] else "，仅对照")
                    + f"）；成功 {sum(x['status'] == 'passed' for x in rows)}/{len(rows)}")
        else:
            x = rows[0]
            content_check = None
            if exact_mode in ("enforce", "info"):
                content_check = _compat_content_check_for(cfg, nkey, x)
                if exact_mode == "info" and content_check["ok"] is False:
                    content_check["ok"] = None
                    content_check["detail"] += "（配置为 info 仅观察）"
                checks.append(content_check)
            cok = x["status"] == "passed" and (exact_mode != "enforce" or (content_check is not None and content_check["ok"] is True))
            md = None
            failure = x["error"] or ((content_check["detail"] if content_check["ok"] is False else "正文未可靠验证")
                                     if content_check and exact_mode == "enforce" else "")
            csum = f"{MODE_LABEL[mode]}：HTTP {x['http_status']}，" + ("通过" if cok else f"未通过：{redact(failure, key)}")
        reasons = sorted({ck["reason"] for ck in checks if ck.get("ok") is False and ck.get("reason")})
        if reasons and node["kind"] == "cache":
            csum += "；失败原因：" + ", ".join(reasons)
        cases.append({"key": case_key(node, mode), "mode": mode, "name": f"{node['title']} · {MODE_LABEL[mode]}",
                      "ok": bool(cok), "summary": csum, "checks": checks, "metrics": md, "reasons": reasons})
    if node["kind"] == "cache":
        new_fail = sorted({ck["reason"] for c in cases for ck in c["checks"] if ck.get("rule") and ck.get("ok") is False})
        ok = all(c["ok"] for c in cases)
        summary["ok"] = ok
        if new_fail:
            summary["conclusion"] = summary["conclusion"].replace("，均达标", "，均值达标") + "；附加检查未通过：" + ", ".join(new_fail)
            logs.append("附加检查未通过：" + ", ".join(new_fail))
    result = {"node": nkey, "id": node["id"], "title": node["title"], "icon": node["icon"], "protocol": protocol,
            "url": url, "report_status_source": HIST_LABEL, "report_status": node["report_status"], "ok": bool(ok), "summary": summary,
            "cases": cases, "records": records, "logs": logs, "started_at": started_at, "ended_at": now_iso(),
            "elapsed_s": elapsed, "pass_n": sum(c["ok"] for c in cases), "total_n": len(cases),
            "parameters": parameters(cfg, node, nkey=nkey)}
    # Fixed cache/compatibility contracts stay binary; operational failures are ERROR, never NC.
    for case in cases:
        rows=[x for x in records if x['mode']==case['mode']]
        operational=any(_operational(x) for x in rows if x.get('status') != 'blocked')
        case['evidence_status']='BLOCKED' if rows and all(x.get('status')=='blocked' for x in rows) else 'ERROR' if operational else 'PASS' if case['ok'] else 'FAIL'
        if operational:
            for check in case['checks']:
                if check.get('ok') is False and check.get('reason') in (None,'request_failed'):check['evidence_status']='ERROR'
    result['evidence_status']=EV.aggregate(EV.status(c) for c in cases)
    return finish_evidence(result, cfg)



def _operational(record):
    if record.get("cache_validation") or record.get("tool_boundary"):
        # An expected 400 is successful negative evidence, not an outage.
        if record.get("status") in ("skipped", "prepared", "blocked"):
            return False
        return bool(record.get("validation_runtime_error") or record.get("tool_boundary_runtime_error")
                    or record.get("error_kind")
                    or record.get("status") == "interrupted"
                    or record.get("http_status") in (None, 401, 403, 404, 408, 429)
                    or (isinstance(record.get("http_status"), int) and record["http_status"] >= 500))
    return (record.get("status") == "interrupted" or record.get("error_kind") in ("interrupted", "runtime_error", "generation_budget_exhausted")
            or SE.pcc_operational(record))


def request_verdict(record):
    if record.get("status") == "blocked": return "BLOCKED"
    if record.get("status") == "skipped": return "SKIP"
    if record.get("status") == "prepared": return "INFO"
    if _operational(record): return "ERROR"
    return "PASS" if record.get("status") == "passed" else "FAIL"


def finish_evidence(result, cfg):
    records = result.get("records") or []
    result["request_counts"] = {
        "sent": sum(bool(r.get("sent")) for r in records),
        "blocked": sum(r.get("status") == "blocked" for r in records),
        "skipped": sum(r.get("status") == "skipped" for r in records),
    }
    for r in records:
        r.setdefault("sent", r.get("status") in ("passed", "failed"))
        r["cache_evidence"] = cache_evidence(r)
        r["evidence_status"] = request_verdict(r)
        r["effective_protocol"] = PC.public_config(cfg, result["protocol"]) if cfg.get("base_url") or cfg.get("protocols") else {"url": result.get("url"), "source": "offline evidence"}
        if r.get("response_body") and "diagnostics" not in r and not r.get("cache_validation") and not r.get("tool_boundary_negative"):
            r["diagnostics"] = request_diagnostics(result["protocol"], r)
    if result.get("summary", {}).get("metric_details"):
        semantics = (PC.resolve_protocol(cfg, result["protocol"])["usage_input_semantics"]
                     if cfg.get("base_url") or cfg.get("protocols") else cfg.get("messages_input_tokens_semantics", "uncached"))
        nkey = result.get("node")
        result["cache_diagnostics"] = cache_diagnostics(result["protocol"], records,
                                                        list(result["summary"]["metric_details"]), semantics,
                                                        effective_attempts(cfg, nkey),
                                                        warmup_rounds={mode: cache_warmup_rounds(cfg, mode, nkey)
                                                                       for mode in result["summary"]["metric_details"]},
                                                        implicit_cache=True if native_cache_family(cfg) else None)
    result["timing"] = timing_summary([result], cfg.get("slow_request_s", 15))
    if (cfg.get("_official_comparison") or {}).get("enabled", True):
        attach_official_comparison(result, cfg)
    return PC.redact(result, PC.secrets_of(cfg))


def parameters(cfg, node, nkey=None):
    names = ["max_output_tokens", "request_timeout_s", "cache_provider"]
    if node["protocol"] == "messages":
        names.append("auth_mode")
    if node["kind"] == "cache":
        names += ["attempts", "cache_hit_threshold", "cache_modes", "interval_s", "prefix_chars",
                  "min_round_hit_rate", "missing_cache_as_zero", "cache_warmup_rounds"]
    if node["kind"] == "ext":
        names += ["supports_thinking", "ext_tool_choice"]
    if node["kind"] == "cache_ttl":
        names += ["cache_ttl_values", "cache_ttl_read_delay_s", "cache_ttl_max_output_tokens", "cache_ttl_require_headers", "prefix_chars"]
    if node["kind"] == "cache_validation":
        names += ["cache_validation_max_output_tokens", "cache_validation_require_field_name"]
    out = {k: cfg.get(k, DEFAULTS.get(k)) for k in sorted(names)}
    out["stream"] = bool(node.get("stream"))
    nrules = _node_rules(cfg, nkey)
    if node["kind"] == "cache":
        out["attempts"] = effective_attempts(cfg, nkey)
        out["prefix_chars"] = effective_prefix_chars(cfg, nkey)
        out["cache_hit_threshold"] = effective_cache_threshold(cfg, nkey)
        out["min_round_hit_rate"] = effective_min_round_hit_rate(cfg, nkey)
        cmodes = node_modes(node, cfg, nkey)
        out["effective_cache_warmup_rounds"] = {mode: cache_warmup_rounds(cfg, mode, nkey) for mode in cmodes}
        t_enforced = effective_threshold_mode(cfg, nkey) == "enforce"
        out["cache_thresholds_enforced"] = t_enforced
        out["cache_threshold_basis"] = ("内部验收门槛，不代表厂商保证的命中率" if t_enforced else
                                        "默认仅作内部目标对照；严格模式或规则 threshold_mode=enforce 才按门槛验收；不影响协议与指标完整性检查")
    out["effective_protocol"] = PC.public_config(cfg, node["protocol"]) if cfg.get("base_url") or cfg.get("protocols") else {"source": "offline evidence; transport not supplied"}
    if node["kind"] == "ext":
        out["effective_generation_budget"] = effective_max_output_tokens(cfg, nkey, is_ext=True)
    if nrules:
        out["node_rules"] = copy.deepcopy(nrules)
    if cfg.get("timeout_overrides"):
        out["timeout_overrides"] = cfg["timeout_overrides"]
    for name in ("runtime_request_timeout_s", "max_consecutive_errors", "slow_request_s"):
        if name in cfg:
            out[name] = cfg[name]
    return out


# ---------------------------------------------------------------------------
# 七-B、扩展兼容节点（P5）：工具调用 / 多轮对话 / 思考推理
# ---------------------------------------------------------------------------
def _ck(name, ok, detail, reason=None):
    return {"name": name, "ok": ok, "detail": detail, "reason": reason, "rule": "P5"}


def _turn_user(protocol, body):
    return body["messages" if protocol == "messages" else "input"][-1]["content"]


def _ext_sub_rules(cfg, nkey, base):
    nrules = _node_rules(cfg, nkey)
    sub = nrules.get(base)
    return sub if isinstance(sub, dict) else {}


def _ext_sub_mode(cfg, nkey, base):
    sub = _ext_sub_rules(cfg, nkey, base)
    if base == "thinking":
        m = str(sub.get("mode") or "auto").strip().lower()
        if m == "auto":
            return "enforce" if cfg.get("supports_thinking") else "off"
        return m
    return str(sub.get("mode") or "enforce").strip().lower()


def run_ext_node(nkey, cfg, modes, dry_run=False):
    node = ALL_NODES[nkey]
    protocol = node["protocol"]
    url = endpoint(cfg, protocol)
    hdrs = headers(cfg, protocol)
    key = cfg["api_key"]
    t0 = time.perf_counter()
    started_at = now_iso()
    records, logs = [], []
    cfg["_active_node"] = (nkey, records, logs, started_at, t0)
    nrules = _node_rules(cfg, nkey)
    expected_statuses = nrules.get("expected_http_status") or [200]
    sent = 0
    for mode in modes:
        ck = case_key(node, mode)
        base = mode.replace("_stream", "")
        sub_mode = _ext_sub_mode(cfg, nkey, base)
        turns = 2 if mode == "multi_turn_chat" else 1
        session_key = f"{nkey}-{mode}"
        history, blocked = [], False
        for turn in range(1, turns + 1):
            req_hdrs = headers(cfg, protocol, session_id=session_key, req_id=f"{session_key}-t{turn}")
            body = PC.prepare_payload(cfg, protocol, ext_body(cfg, protocol, mode, turn, history, nkey=nkey))
            probe = documented_thinking_probe(cfg, protocol) if mode.startswith("thinking") else None
            if probe:
                body.pop("thinking", None)
                body.pop("reasoning", None)
                body.pop("reasoning_effort", None)
                body.pop("output_config", None)
                body.update(copy.deepcopy(probe["request_fields"]))
            r = {"seq": len(records) + 1, "case": ck, "mode": mode, "round": turn, "stream": mode.endswith("_stream"),
                 "status": "prepared", "sent": False, "method": "POST", "url": url, "request_headers": masked_headers(req_hdrs, key), "request_body": body,
                 "http_status": None, "latency_ms": None, "ttfb_ms": None, "ttft_ms": None, "request_id": "",
                 "response_headers": {}, "response_body": "", "text": "", "usage": {}, "stop_reason": None,
                 "tokens": token_metrics(protocol, {}), "error": None, "protocol_error": None, "analysis": None}
            if probe:
                r["thinking_probe"] = copy.deepcopy(probe)
            records.append(r)
            if sub_mode == "off":
                skip_msg = THINKING_SKIPPED if base == "thinking" else f"{base} 规则模式为 off，已按配置跳过"
                r.update(status="skipped", request_body=None, error=skip_msg)
                logs.append(f"{ck}: 跳过（{skip_msg}）")
                print(f"    [{ck}] SKIP（{skip_msg}）", flush=True)
                if not dry_run:
                    _save_request(cfg, nkey, r)
                continue
            unavailable = (cfg.get("_protocol_unavailable") or {}).get(protocol)
            if blocked or unavailable:
                r.update(status="blocked", request_body=None, error=(unavailable or "第 1 轮失败，拿不到真实回答，第 2 轮未发送"))
                logs.append(f"{ck} 第 {turn} 轮: 未发送（blocked）")
                print(f"    [{ck} #{turn}] BLOCKED（上游接入或前置轮失败，未发送）", flush=True)
                _save_request(cfg, nkey, r)
                continue
            if dry_run:
                print(f"\n  --- [{node['id']} / {ck}" + (f" 第 {turn} 轮" if turns > 1 else "") + f"] POST {url}")
                print("  headers:", json.dumps(r["request_headers"], ensure_ascii=False))
                print("  body:", json.dumps(body, ensure_ascii=False)[:1500])
                if turns > 1:
                    history += [{"role": "user", "content": _turn_user(protocol, body)},
                                {"role": "assistant", "content": "<待取得实际第 1 轮回答>"}]
                continue
            if sent and cfg["interval_s"]:
                time.sleep(cfg["interval_s"])
            sent += 1
            _send_request(cfg, nkey, r, req_hdrs, body)
            a = analyze(protocol, r["stream"], r["response_body"])
            r.update(text=a["text"], usage=a["usage"], stop_reason=a["stop_reason"], protocol_error=a["error"], analysis=a)
            r["tokens"] = token_metrics(protocol, r["usage"], cfg)
            status_err = f"期望 HTTP {expected_statuses}，实际 {r['http_status']}" if r["http_status"] not in expected_statuses else None
            error = r["error"] or status_err or a["error"]
            r["error"] = error
            r["status"] = "passed" if not error else "failed"
            if turns > 1:
                if r["status"] != "passed" or not a["text"].strip():
                    blocked = True
                else:
                    history += [{"role": "user", "content": _turn_user(protocol, body)},
                                {"role": "assistant", "content": a["text"]}]
            logs.append(f"{ck}" + (f" 第 {turn} 轮" if turns > 1 else "") + f": HTTP {r['http_status']}, {r['status']}"
                        + (f"；{error}" if error else "") + f"；tool_calls={len(a['tool_calls'])} thinking_blocks={a['thinking_blocks']} "
                        f"reasoning_items={a['reasoning_items']} stop={a['stop_reason']}")
            print(f"    [{ck}" + (f" #{turn}" if turns > 1 else "") + f"] {request_verdict(r)} HTTP {r['http_status']} "
                  f"{r['latency_ms']:.0f}ms tools={len(a['tool_calls'])} thinking={a['thinking_blocks'] or a['reasoning_items']}"
                  + (f" | {redact(error, key)[:120]}" if error else ""), flush=True)
            _save_request(cfg, nkey, r)
    if dry_run:
        return None
    return finish_evidence(judge_ext(node, nkey, cfg, modes, records, logs, url, started_at, time.perf_counter() - t0), cfg)


def _base_checks(x, label="", expected_statuses=None):
    expected_statuses = expected_statuses or [200]
    a = x.get("analysis") or {}
    http_ok = x["http_status"] in expected_statuses and x["error"] in (None, a.get("error"))
    detail = f"HTTP {x['http_status']}"
    if x["error"] and x["error"] != a.get("error"):
        detail += "；" + x["error"]
    if x["response_body"] and x["http_status"] not in (None, *expected_statuses):
        detail += "｜响应：" + x["response_body"][:300]
    struct_detail = a.get("error") or ("事件：" + json.dumps(a.get("events"), ensure_ascii=False) if x["stream"] else
                                       "块/输出项顺序：" + json.dumps(a.get("block_order"), ensure_ascii=False))
    exp_lbl = "HTTP 200" if expected_statuses == [200] else f"HTTP {expected_statuses}"
    return [_ck(label + exp_lbl, http_ok, detail, "http_error"),
            _ck(label + "响应结构符合协议规范", bool(a.get("structure_ok")), struct_detail, "invalid_structure")]


def judge_ext(node, nkey, cfg, modes, records, logs, url, started_at, elapsed):
    protocol = node["protocol"]
    key = cfg["api_key"]
    nrules = _node_rules(cfg, nkey)
    expected_statuses = nrules.get("expected_http_status") or [200]
    cases = []
    for mode in modes:
        rows = [x for x in records if x["mode"] == mode]
        ck = case_key(node, mode)
        name = f"{node['title']} · {MODE_LABEL[mode]}"
        base = mode.replace("_stream", "")
        sub_rules = _ext_sub_rules(cfg, nkey, base)
        sub_mode = _ext_sub_mode(cfg, nkey, base)
        if rows and all(x["status"] == "blocked" for x in rows):
            cases.append({"key": ck, "mode": mode, "name": name, "ok": False, "evidence_status": "BLOCKED",
                          "summary": "协议接入失败：依赖请求未发送", "reasons": ["upstream_blocked"], "metrics": None,
                          "checks": [{"name": "依赖接入", "ok": None, "evidence_status": "BLOCKED", "detail": "上游接入失败，未测量能力"}]})
            continue
        if rows and rows[0]["status"] == "skipped":
            skip_reason = rows[0].get("error") or THINKING_SKIPPED
            cases.append({"key": ck, "mode": mode, "name": name, "ok": None, "skipped": True, "evidence_status": "SKIP",
                          "summary": skip_reason, "reasons": [], "metrics": None,
                          "checks": [_ck("用例启用状态", None, skip_reason)]})
            continue
        checks = []
        if base == "tool_call":
            x = rows[0]
            a = x.get("analysis") or {}
            checks += _base_checks(x, expected_statuses=expected_statuses)
            exp_tool = sub_rules.get("expected_tool_name") or EXT_TOOL_NAME
            exp_city = sub_rules.get("expected_city") or "北京"
            city_mode = str(sub_rules.get("city_match_mode") or "auto").strip().lower()
            exact_city = (city_mode == "exact") or (city_mode == "auto" and is_glm53(cfg))
            req_id = bool(sub_rules.get("require_tool_call_id", True))
            tcs = [t for t in a.get("tool_calls") or [] if t.get("name") == exp_tool]
            kind = "tool_use 块" if protocol == "messages" else "function_call 输出项"
            brief = [{k: t.get(k) for k in ("id", "name", "raw_args")} for t in a.get("tool_calls") or []]
            if tcs:
                tool_ok, tool_detail = True, "tool_calls=" + json.dumps(brief, ensure_ascii=False)[:300]
            elif a.get("structure_ok") or a.get("output_extracted"):
                tool_ok, tool_detail = False, "tool_calls=" + json.dumps(brief, ensure_ascii=False)[:300]
            else:
                tool_ok, tool_detail = None, "未能可靠提取工具调用，不判定为缺失；" + (
                    a.get("error") or "tool_calls=" + json.dumps(brief, ensure_ascii=False)[:300])
            checks.append(_ck(f"返回 {kind}（name={exp_tool}）", tool_ok, tool_detail, "no_tool_call"))
            if tcs:
                t = tcs[0]
                if req_id:
                    checks.append(_ck("调用 ID 非空（" + ("id" if protocol == "messages" else "call_id") + "）",
                                      isinstance(t.get("id"), str) and bool(t["id"]), f"id={t.get('id')!r}", "tool_call_id_missing"))
                inp = t.get("input")
                checks.append(_ck(f"参数是合法 JSON 对象且 city={exp_city}" if exact_city else "参数是合法 JSON 对象且含非空字符串 city",
                                  (isinstance(inp, dict) and inp.get("city") == exp_city) if exact_city else
                                  (isinstance(inp, dict) and isinstance(inp.get("city"), str) and bool(inp.get("city"))),
                                  f"参数原文={str(t.get('raw_args'))[:200]}", "tool_args_invalid"))
            if protocol == "messages":
                exp_sr = sub_rules.get("expected_stop_reason") or "tool_use"
                sr = a.get("stop_reason")
                if sr is None and not a.get("structure_ok"):
                    checks.append(_ck(f"stop_reason = {exp_sr}", None,
                                      "stop_reason=未知（结构解析未得到终止原因）", "wrong_stop_reason"))
                else:
                    checks.append(_ck(f"stop_reason = {exp_sr}", sr == exp_sr,
                                      f"stop_reason={sr!r}", "wrong_stop_reason"))
            else:
                exp_sr = sub_rules.get("expected_stop_reason") or "completed"
                sr = a.get("stop_reason")
                if sr is None and not a.get("structure_ok"):
                    checks.append(_ck(f"status = {exp_sr}", None,
                                      "status=未知（结构解析未得到终止状态）", "wrong_stop_reason"))
                else:
                    checks.append(_ck(f"status = {exp_sr}", sr == exp_sr,
                                      f"status={sr!r}", "wrong_stop_reason"))
                if x["stream"]:
                    sc_mode = str(sub_rules.get("stream_args_consistency_mode") or "enforce").strip().lower()
                    if sc_mode != "off":
                        sc = a.get("stream_args_consistent")
                        sc_ok = sc if sc_mode == "enforce" else (True if sc else None)
                        checks.append(_ck("function_call_arguments.delta 拼接 = 最终 arguments", sc_ok,
                                          "一致" if sc else ("不一致" if sc is False else "未收到参数增量事件（仅提示）"),
                                          "stream_args_mismatch"))
        elif base == "multi_turn_chat":
            exp_t1 = sub_rules.get("expected_turn1_text") or "已记住"
            t1_mode = str(sub_rules.get("turn1_exact_match_mode") or "auto").strip().lower()
            if t1_mode == "auto":
                t1_mode = "enforce" if is_glm53(cfg) else "off"
            exp_mem = sub_rules.get("expected_memory_text") or MEMORY_TEXT
            exp_code = sub_rules.get("expected_memory_code") or EXT_CODE
            t2_mode = str(sub_rules.get("turn2_match_mode") or "auto").strip().lower()
            exact_t2 = (t2_mode == "exact") or (t2_mode == "auto" and is_glm53(cfg))
            for x in rows:
                lbl = f"第 {x['round']} 轮 "
                if x["status"] == "blocked":
                    checks.append(_ck(lbl + "发送", False, x["error"], "request_failed"))
                    continue
                checks += _base_checks(x, lbl, expected_statuses=expected_statuses)
                a = x.get("analysis") or {}
                checks.append(_ck(lbl + "正文非空", bool((a.get("text") or "").strip()),
                                  f"正文：{(a.get('text') or '')[:80]!r}", "empty_text"))
                if x["round"] == 1 and t1_mode in ("enforce", "info"):
                    first_reply = exact_text_check(a.get("text"), exp_t1, bool(a.get("structure_ok")))
                    first_reply["name"] = lbl + first_reply["name"]
                    if t1_mode == "info" and first_reply["ok"] is False:
                        first_reply["ok"] = None
                        first_reply["detail"] += "（配置为 info 仅观察）"
                    checks.append(first_reply)
            if len(rows) > 1 and rows[1]["status"] != "blocked":
                t2 = (rows[1].get("analysis") or {}).get("text") or ""
                reliable = bool((rows[1].get("analysis") or {}).get("structure_ok"))
                if exact_t2:
                    checks.append(_ck(f"第 2 轮完整回答暗号 {exp_mem}（仅忽略首尾空白）",
                                      t2.strip() == exp_mem if reliable else None,
                                      f"第 2 轮正文：{t2[:120]!r}", "context_lost"))
                else:
                    checks.append(_ck(f"第 2 轮回答含第 1 轮暗号 {exp_code}（历史 assistant 已正确回传）", exp_code in t2,
                                      f"第 2 轮正文：{t2[:120]!r}", "context_lost"))
        else:
            x = rows[0]
            a = x.get("analysis") or {}
            checks += _base_checks(x, expected_statuses=expected_statuses)
            thinking_probe = documented_thinking_probe(cfg, protocol)
            on_unobs = str(sub_rules.get("on_unobservable_thinking") or "NC").strip().upper()
            if is_glm53(cfg) or (thinking_probe and thinking_probe["kind"] in ("deepseek_default_thinking_observation", "mimo_default_thinking_observation")):
                observed, counters = observable_thinking(a)
                obs_ok = True if observed else (False if on_unobs == "FAIL" else None)
                obs_label = ("GLM-5.3" if is_glm53(cfg)
                             else ("MiMo 未确认型号" if thinking_probe and thinking_probe["kind"] == "mimo_default_thinking_observation"
                                   else "DeepSeek 未确认型号"))
                observation = _ck(obs_label + " 思考证据可观察性", obs_ok,
                                  f"reasoning_items={a.get('reasoning_items')}；thinking_blocks={a.get('thinking_blocks')}；"
                                  f"正值思考计数={counters}；" + thinking_probe["scope"], "thinking_observability")
                if not observed:
                    if on_unobs == "NC":
                        observation.update(evidence_status="NC")
                        observation["detail"] += "；未观察到思考证据，不能据此判定模型不支持思考"
                    elif on_unobs == "INFO":
                        observation.update(evidence_status="INFO")
                        observation["detail"] += "；未观察到思考证据（配置为 INFO 仅记录）"
                    else:
                        observation["detail"] += "；未观察到思考证据（配置 on_unobservable_thinking=FAIL）"
                checks.append(observation)
            elif protocol == "messages":
                if bool(sub_rules.get("require_thinking_block", True)):
                    has = a.get("thinking_blocks", 0) > 0 and (bool(a.get("thinking")) or a.get("signature"))
                    checks.append(_ck("返回 thinking 块（thinking 文本或 signature）", bool(has),
                                      f"thinking_blocks={a.get('thinking_blocks')}，thinking {len(a.get('thinking') or '')} 字，"
                                      f"signature={a.get('signature')}", "no_thinking"))
                if bool(sub_rules.get("require_thinking_before_text", True)):
                    order = a.get("block_order") or []
                    ti = [i for i, t in enumerate(order) if t in ("thinking", "redacted_thinking")]
                    xi = [i for i, t in enumerate(order) if t == "text"]
                    order_ok = bool(ti and xi and ti[0] < xi[0])
                    if not order_ok and not x.get("stream") and native_cache_family(cfg) == "mimo":
                        checks.append(_ck("thinking 块位于 text 块之前（MiMo 非流式仅观察）", None,
                                          "块顺序：" + json.dumps(order, ensure_ascii=False)
                                          + '（小米 MiMo 官方非流式 Messages 适配器固定返回 ["text", "thinking"]，按 info 观察；流式仍强校验）',
                                          "thinking_order"))
                    else:
                        checks.append(_ck("thinking 块位于 text 块之前", order_ok,
                                          "块顺序：" + json.dumps(order, ensure_ascii=False), "thinking_order"))
            else:
                if bool(sub_rules.get("require_reasoning_or_tokens", True)):
                    has = a.get("reasoning_items", 0) > 0 or (a.get("reasoning_tokens") or 0) > 0
                    checks.append(_ck("返回 reasoning 输出项或 reasoning_tokens > 0", bool(has),
                                      f"reasoning_items={a.get('reasoning_items')}，reasoning_tokens={a.get('reasoning_tokens')}，"
                                      + ("推理文本" if documented_thinking_probe(cfg, protocol) else "摘要")
                                      + f" {len(a.get('thinking') or '')} 字", "no_thinking"))
            if bool(sub_rules.get("require_non_empty_text", True)):
                checks.append(_ck("正文非空", bool((a.get("text") or "").strip()), f"正文：{(a.get('text') or '')[:80]!r}", "empty_text"))
            exp_ans = str(sub_rules.get("expected_answer") or "391")
            ans_mode = str(sub_rules.get("answer_match_mode") or "auto").strip().lower()
            if ans_mode == "auto":
                ans_mode = "exact" if is_glm53(cfg) else "info"
            if ans_mode == "exact":
                checks.append(exact_text_check(a.get("text"), exp_ans, bool(a.get("structure_ok"))))
            elif ans_mode == "contains":
                has_ans = exp_ans in (a.get("text") or "")
                checks.append(_ck(f"答案包含 {exp_ans}", has_ans,
                                  f"含 {exp_ans}" if has_ans else f"未包含 {exp_ans}：{(a.get('text') or '')[:60]!r}", "content_mismatch"))
            elif ans_mode == "info":
                checks.append(_ck(f"答案含 {exp_ans}（仅提示）", None,
                                  f"含 {exp_ans}" if exp_ans in (a.get("text") or "") else f"未包含 {exp_ans}：{(a.get('text') or '')[:60]!r}"))
        if sub_mode == "info":
            for c in checks:
                if c.get("ok") is False:
                    c["ok"] = None
                    c["detail"] = str(c.get("detail") or "") + "（配置为 info 仅观察）"
        for c in checks:
            c["detail"] = redact(c["detail"], key)
        evidence_case = {"checks": checks, "ok": all(c["ok"] is not False for c in checks), "summary": ""}
        SE.pcc_case(evidence_case, rows)
        if any(c.get("reason") == "thinking_observability" and c.get("evidence_status") == "NC" for c in checks):
            evidence_case["evidence_status"] = EV.aggregate([evidence_case["evidence_status"], "NC"])
            evidence_case["ok"] = evidence_case["evidence_status"] == "PASS"
        if any(_operational(row) for row in rows if row.get("status") not in ("blocked", "skipped")):
            evidence_case.update(ok=False, evidence_status="ERROR")
        ok = evidence_case["ok"]
        reasons = sorted({c["reason"] for c in checks if c["ok"] is False and c.get("reason")})
        nc_detail = ("思考证据不可观察" if any(c.get("reason") == "thinking_observability" and c.get("evidence_status") == "NC" for c in checks)
                     else (", ".join(reasons) or "未取得完整能力证据"))
        summ = f"{MODE_LABEL[mode]}：" + ("通过" if ok else ("证据不足（NC）：" + nc_detail if evidence_case["evidence_status"] == "NC"
                                                          else "未通过，原因：" + ", ".join(reasons))) + \
            f"；HTTP {'/'.join(str(x['http_status']) for x in rows)}"
        if base == "tool_call":
            summ += "；仅验证工具调用生成与参数，工具结果回传闭环未测"
        if base == "thinking" and documented_thinking_probe(cfg, protocol):
            summ += "；" + documented_thinking_probe(cfg, protocol)["scope"]
        cases.append({"key": ck, "mode": mode, "name": name, "ok": ok, "summary": summ, "checks": checks,
                      "metrics": None, "reasons": reasons, "evidence_status": evidence_case["evidence_status"]})
    counted = [c for c in cases if c["ok"] is not None]
    ok = (all(c["ok"] for c in counted)) if counted else None
    reasons = sorted({r for c in cases for r in c.get("reasons") or []})
    skipped = len(cases) - len(counted)
    summary = {"ok": ok, "protocol": "/v1/" + protocol, "cases": {c["key"]: c["ok"] for c in cases},
               "conclusion": ("已执行的扩展用例通过" if ok else ("所选用例均未启用" if ok is None else "扩展用例未全部通过：" + (", ".join(reasons) or "证据不足")))
               + (f"（跳过 {skipped} 个用例）" if skipped else "")}
    summary["coverage_limits"] = (["工具仅验证调用生成、名称和参数；工具结果回传闭环未测"] if any(m.startswith("tool_call") for m in modes) else [])
    if "multi_turn_chat" in modes:
        summary["coverage_limits"].append("多轮对话仅覆盖两轮非流式文本；不代表流式多轮或工具回传兼容")
    if skipped:
        summary["coverage_limits"].append("部分扩展子项按配置跳过；不代表模型不支持对应能力")
    if summary["coverage_limits"]:
        summary["conclusion"] += "；" + "；".join(summary["coverage_limits"])
    logs.append(summary["conclusion"])
    return {"evidence_status": (EV.aggregate(EV.status(c) for c in counted) if counted else "SKIP"),
            "evidence_counts": EV.counts(counted), "node": nkey, "id": node["id"], "title": node["title"],
            "icon": node["icon"], "protocol": protocol, "url": url, "report_status_source": HIST_LABEL,
            "report_status": node["report_status"], "ok": ok, "summary": summary,
            "cases": cases, "records": records, "logs": logs, "started_at": started_at, "ended_at": now_iso(),
            "elapsed_s": elapsed, "pass_n": sum(1 for c in cases if c["ok"]), "total_n": len(counted),
            "parameters": parameters(cfg, node, nkey=nkey)}


def rules_table(cfg):
    src = cfg.get("_rule_sources") or {}
    out = []
    for key, old, sv, rid, title, why in RULES:
        v = cfg[key]
        if key == "min_round_hit_rate" and not cache_thresholds_required(cfg):
            title, why = "单轮命中率内部目标（仅对照）", "GLM-5.3 默认逐轮展示目标达标情况，不以低命中单独判失败；严格模式才作为硬性验收。"
        out.append({"rule": rid, "title": title, "switch": key, "value": v, "old_default": old, "strict": sv,
                    "source": src.get(key, ""), "active": (v != old) or key == "missing_cache_as_zero", "why": why})
    ov = cfg.get("timeout_overrides") or {}
    if cfg.get("runtime_request_timeout_s") is not None:
        out.append({"rule": "P3", "title": "本轮所有请求总时限（最高优先级）", "switch": "runtime_request_timeout_s",
                    "value": cfg["runtime_request_timeout_s"], "old_default": None, "strict": None,
                    "source": "本轮显式覆盖", "active": True, "why": "优先于用例/节点/协议的 timeout_overrides，不改变测试标准"})
    out.append({"rule": "P3", "title": "按协议/节点/用例单独设超时", "switch": "timeout_overrides", "value": ov,
                "old_default": {}, "strict": {}, "source": "配置文件" if ov else "旧口径默认", "active": bool(ov),
                "why": "键可为 messages / responses / 节点短键 / 用例键；优先级 用例 > 节点 > 协议 > request_timeout_s"})
    out.append({"rule": "P5", "title": "是否启用思考/推理探测", "switch": "supports_thinking",
                "value": cfg["supports_thinking"], "old_default": False, "strict": False,
                "source": cfg.get("_thinking_source", "配置文件"), "active": cfg["supports_thinking"],
                "why": "关闭时仅跳过探测，不代表模型不支持思考；GLM-5.3 按协议采用已证实参数或默认思考观察"})
    return out


def _js(v):
    return json.dumps(v, ensure_ascii=False)


def deviations(cfg):
    return [f"{k}：原报告 {json.dumps(v, ensure_ascii=False)} → 本次 {json.dumps(cfg[k], ensure_ascii=False)}"
            for k, v in BASELINE.items() if cfg[k] != v]


# ---------------------------------------------------------------------------
# 八、报告：jsonl / md / html（Key 一律脱敏）
# ---------------------------------------------------------------------------
def _meta(cfg, run_id, ts, nodes_sel, case_filter, *, tool_name="protocol_cache_bench", suite_title="协议兼容与缓存测试"):
    reproduction = PC.evidence_metadata(cfg, __file__)
    reproduction["judgement_revision"] = "pcc-" + VERSION
    for name in ("pcc_runtime.py", "pcc_transport.py", "pcc_diagnostics.py", "pcc_cache_ttl.py", "pcc_cache_evidence.py", "pcc_chat.py", "pcc_cache_validation.py",
                 "pcc_tool_boundary.py", "pcc_profiles.py", "pcc_protocol_checks.py", "pcc_official_comparison.py", "cache_ttl.py", "glm53_official_reference.json"):
        filename = os.path.join(HERE, name)
        if os.path.isfile(filename):
            with open(filename, "rb") as stream:
                reproduction["code_sha256"][name] = hashlib.sha256(stream.read()).hexdigest()
    has_messages = any(ALL_NODES[k]["protocol"] == "messages" for k in nodes_sel if k in ALL_NODES)
    has_responses = any(ALL_NODES[k]["protocol"] == "responses" for k in nodes_sel if k in ALL_NODES)
    has_chat = any(ALL_NODES[k]["protocol"] == "chat" for k in nodes_sel if k in ALL_NODES)
    return {"tool": tool_name, "suite_title": suite_title, "version": VERSION, "run_id": run_id, "ts": ts,
            "config_path": cfg.get("_config_path"),
            "channel": cfg["_channel_key"], "channel_name": cfg["channel_name"], "model_id": cfg["model_id"],
            "base_url": cfg["base_url"],
            "messages_url": endpoint(cfg, "messages") if (has_messages or tool_name == "protocol_cache_bench") else None,
            "responses_url": endpoint(cfg, "responses") if (has_responses or tool_name == "protocol_cache_bench") else None,
            "chat_url": endpoint(cfg, "chat") if has_chat else None,
            "api_key_masked": mask(cfg["api_key"]),
            "auth_mode": cfg["auth_mode"], "operator": cfg["operator"], "nodes": nodes_sel,
            "case_filter": sorted(case_filter) if case_filter else None, "deviations": deviations(cfg),
            "profile": cfg["profile"], "rules": rules_table(cfg), "strict_overrides": cfg.get("_strict_overrides") or [],
            "reproducibility": reproduction,
            "config": {k: v for k, v in cfg.items() if k != "api_key" and not k.startswith("_")}}


def write_jsonl(path, meta, results):
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps(SE.report_summary(results, include_skipped=is_glm53(meta.get("config") or meta)),ensure_ascii=False)+"\n")
        f.write(json.dumps({"type": "meta", **meta}, ensure_ascii=False) + "\n")
        for nr in results:
            f.write(json.dumps({"type": "node", **{k: v for k, v in nr.items() if k not in ("cases", "records")}},
                               ensure_ascii=False, default=str) + "\n")
            for c in nr["cases"]:
                f.write(json.dumps({"type": "case", "node": nr["node"], **c}, ensure_ascii=False, default=str) + "\n")
            for r in nr["records"]:
                f.write(json.dumps({"type": "request", "node": nr["node"], **r}, ensure_ascii=False, default=str) + "\n")


def _fmt_ms(v):
    return "—" if v is None else f"{v:.1f}"


def _clip(s, limit):
    s = s or ""
    return s, False  # legacy limit is ignored: reports preserve all captured evidence


def _body_text(r):
    if r["request_body"] is None:
        return "（未发送）"
    return json.dumps(r["request_body"], ensure_ascii=False, indent=2)


def _fence(text, lang=""):
    longest = max((len(m.group()) for m in re.finditer(r"`+", text)), default=0)
    mark = "`" * max(3, longest + 1)
    return f"{mark}{lang}\n{text}\n{mark}"


def _rates(summary):
    if "metric_details" not in summary:
        return "—"
    return " / ".join(f"{MODE_LABEL[m]} " + (f"{d['raw_rate'] * 100:.2f}%" if d["raw_rate"] is not None else "指标不足")
                      for m, d in summary["metric_details"].items())


VMARK = {True: "✅", False: "❌", None: "ℹ️"}
STATUS_CN = {"passed": "成功", "failed": "失败", "blocked": "未发送（前一轮失败）", "prepared": "未发送",
             "skipped": "未发送（未启用）", "interrupted": "中断（未完成测量）"}
PROFILE_CN = {"default": "default（旧口径，结果可与历史报告对比）", "strict": "strict（严格检查，不隐式延长超时）"}


def _rules_md(meta):
    L = [f"- 判定口径（profile）：**{PROFILE_CN.get(meta['profile'], meta['profile'])}**"
         + (f"；strict 覆盖项：{', '.join(meta['strict_overrides'])}" if meta.get("strict_overrides") else ""), "",
         "| 规则 | 名称 | 开关 | 本次值 | 旧口径默认 | 严格预设 | 来源 | 状态 |", "|---|---|---|---|---|---|---|---|"]
    for r in meta["rules"]:
        L.append(f"| {r['rule']} | {r['title']} | `{r['switch']}` | `{_js(r['value'])}` | `{_js(r['old_default'])}` | "
                 f"`{_js(r['strict'])}` | {r['source']} | {'启用' if r['active'] else '未启用'} |")
    return L


def _rules_html(meta):
    rows = "".join(f'<tr class="{"" if r["active"] else "advisory"}"><td>{_e(r["rule"])}</td><td>{_e(r["title"])}</td><td><code>{_e(r["switch"])}</code></td>'
                   f'<td><code>{_e(_js(r["value"]))}</code></td><td><code>{_e(_js(r["old_default"]))}</code></td><td><code>{_e(_js(r["strict"]))}</code></td>'
                   f'<td>{_e(r["source"])}</td><td>{"✅ 启用" if r["active"] else "— 未启用"}</td></tr>' for r in meta["rules"])
    return (f'<details{" open" if meta["profile"] == "strict" else ""}><summary>判定口径：{_e(PROFILE_CN.get(meta["profile"], meta["profile"]))}（展开查看新增规则开关）</summary>'
            '<table><tr><th>规则</th><th>名称</th><th>开关</th><th>本次值</th><th>旧口径默认</th><th>严格预设</th><th>来源</th><th>状态</th></tr>'
            + rows + '</table></details>')


def _runtime_md(meta):
    timing = meta.get("timing")
    if not timing:
        return []
    lines = ["", "## 运行状态与耗时", "",
             f"- 运行状态：**{meta.get('run_status', 'unknown')}**；实际发送 {timing['request_count']} 个请求；请求累计 {timing['request_seconds']:.2f} 秒。",
             f"- 慢请求：{timing['slow_request_count']} 个（提示阈值 {timing['slow_request_s']:g} 秒，不用于通过判定）。",
             f"- {timing['note']}"]
    if meta.get("unexecuted_nodes"):
        lines.append("- 未执行节点：" + ", ".join(meta["unexecuted_nodes"]))
    lines += ["", "| 最慢请求（最多 10 条） | 轮次 | 总耗时 s | 首响应体 s | 输出 tokens | 推理 tokens |", "|---|---|---|---|---|---|"]
    for row in timing["slow_requests"][:10]:
        reasoning = row.get("reasoning_tokens") if row.get("reasoning_tokens") is not None else row.get("thinking_tokens")
        lines.append(f"| {row['case']} | {row['round']} | {row['seconds']:.3f} | {row.get('ttfb_seconds')} | {row.get('output_tokens')} | {reasoning} |")
    lines += ["", ""]
    return lines


def _validation_overview(meta, results):
    """Keep functional rejection and diagnostic quality visible as separate axes."""
    lines = []
    rejudgement = meta.get("rejudgement")
    if rejudgement:
        lines.append(rejudgement["note"])
    rows = []
    for node in results:
        summary = node.get("summary") or {}
        dimensions = summary.get("validation_dimensions")
        if dimensions:
            rows.append((node["title"], dimensions["parameter_rejection"],
                         dimensions["error_field_location"], summary.get("warning_count", 0)))
    if rows:
        warnings = sum(row[3] for row in rows)
        lines.append(f"错误定位警告：{warnings} 项（检查项计数，不是失败节点数）。参数拒绝与错误定位分开判定；"
                     "默认缺少字段名记 WARN，不影响功能通过。仅在另有明确字段定位验收要求时启用严格检查。")
    return lines, rows


def _validation_md(meta, results):
    lines, rows = _validation_overview(meta, results)
    if not lines and not rows:
        return []
    out = ["", "## 缓存参数校验结论", ""] + ["- " + line for line in lines]
    if rows:
        out += ["", "| 节点 | 非法参数拒绝 | 错误字段定位 | 警告项 |", "|---|---|---|---|"]
        out += [f"| {name} | {functional} | {diagnostic} | {warnings} |"
                for name, functional, diagnostic, warnings in rows]
    return out + [""]


def _validation_html(meta, results):
    lines, rows = _validation_overview(meta, results)
    if not lines and not rows:
        return ""
    content = "".join(f"<p>{_e(line)}</p>" for line in lines)
    if rows:
        content += "<table><tr><th>节点</th><th>非法参数拒绝</th><th>错误字段定位</th><th>警告项</th></tr>"
        content += "".join("<tr>" + "".join(f"<td>{_e(value)}</td>" for value in row) + "</tr>" for row in rows) + "</table>"
    return '<section class="node"><h2>缓存参数校验结论</h2>' + content + '</section>'


def _runtime_html(meta):
    timing = meta.get("timing")
    if not timing:
        return ""
    rows = "".join(f"<tr><td>{_e(r['case'])}</td><td>{r['round']}</td><td>{r['seconds']:.3f}</td>"
                   f"<td>{_e(r.get('ttfb_seconds'))}</td><td>{_e(r.get('output_tokens'))}</td>"
                   f"<td>{_e(r.get('reasoning_tokens') if r.get('reasoning_tokens') is not None else r.get('thinking_tokens'))}</td></tr>"
                   for r in timing["slow_requests"][:10])
    return (f'<section class="node"><h2>运行状态与耗时</h2><p>运行状态：<strong>{_e(meta.get("run_status", "unknown"))}</strong>；'
            f'实际发送 {timing["request_count"]} 个请求，请求累计 {timing["request_seconds"]:.2f} 秒；慢请求 {timing["slow_request_count"]} 个。</p>'
            f'<p>{_e(timing["note"])} 提示阈值 {_e(timing["slow_request_s"])} 秒。</p>'
            + (f'<p>未执行节点：{_e(", ".join(meta["unexecuted_nodes"]))}</p>' if meta.get("unexecuted_nodes") else "")
            + '<table><tr><th>最慢请求（最多 10 条）</th><th>轮次</th><th>总耗时 s</th><th>首响应体 s</th><th>输出 tokens</th><th>推理 tokens</th></tr>' + rows + '</table></section>')


def _diagnostic_lines(node):
    lines = []
    if node.get("summary", {}).get("thresholds_enforced") is False:
        lines.append("缓存命中率为实测观察，内部目标仅作对照；零命中或低于目标本身不认定通道故障。与官方数据的差异另行列示，不据此推断故障原因。")
    cache = node.get("cache_diagnostics")
    if cache:
        lines.append("缓存口径诊断（仅辅助分析，不改变判定）：" + cache["note"])
        for mode, info in cache["modes"].items():
            estimates = info["estimates"]
            values = "；".join(f"假设 {key}：" + (f"{value['rate']:.2%}" if value.get("rate") is not None else "样本不足或无效")
                               for key, value in estimates.items())
            lines.append(f"{MODE_LABEL.get(mode, mode)}：配置口径 {cache['configured_semantics']}；{values}；零命中轮 {info['zero_cache_rounds']}；前缀稳定 {info['prefix']['stable']}")
    for record in node.get("records", []):
        diag = record.get("diagnostics") or {}
        if not diag.get("issues"):
            continue
        observed = diag["observed"]
        lines.append(f"{record['case']} #{record['round']}：" + "；".join(item["detail"] for item in diag["issues"]))
        lines.append("观测证据（不代表协议通过）：" + json.dumps({"text": observed["text"][:300], "tool_calls": observed["tool_calls"],
                                                                       "stop_reason": observed["stop_reason"], "message_stop": observed["message_stop"],
                                                                       "extraction_complete": diag["extraction_complete"]}, ensure_ascii=False))
    return lines


def _diagnostic_html(node):
    lines = _diagnostic_lines(node)
    return ('<div class="case"><h3>诊断说明</h3>' + "".join(f"<p>{_e(line)}</p>" for line in lines) + '</div>') if lines else ""


def write_md(path, meta, results, limit):
    counted = [r for r in results if r["ok"] is not None]
    n_fail = sum(1 for r in counted if not r["ok"])
    total = len(counted)
    suite_title = meta.get("suite_title") or "协议兼容与缓存测试"
    ep_parts = []
    if meta.get("messages_url"):
        ep_parts.append(f"Messages 接口：`{meta['messages_url']}`")
    if meta.get("responses_url"):
        ep_parts.append(f"Responses 接口：`{meta['responses_url']}`")
    if meta.get("chat_url"):
        ep_parts.append(f"Chat 接口：`{meta['chat_url']}`")
    L = [f"# {suite_title}报告", "",
         f"- 通道：`{meta['channel']}` / {meta['channel_name']}",
         f"- 模型：`{meta['model_id']}`",
         f"- {'；'.join(ep_parts) if ep_parts else '接口：未记录'}",
         f"- API Key：`{meta['api_key_masked']}`（auth_mode={meta['auth_mode']}）",
         f"- 运行 ID：`{meta['run_id']}`  时间：{meta['ts']}  执行人：{meta['operator']}  失败推进策略：配置控制连续运行错误停止",
         f"- 结论：**{EV.summary(results)}**",
         f"- 参数偏离原报告 #7111：{'；'.join(meta['deviations']) if meta['deviations'] else '无'}"] + _validation_md(meta, results) + _runtime_md(meta) + _rules_md(meta) + ["",
         "## 1. 节点总览", "",
         "| # | 节点键 | 节点（原用例 ID） | 结果 | 用例 | 本次缓存率 | 原报告#7111历史值（非本次结果、非官方基线） | 耗时 |", "|---|---|---|---|---|---|---|---|"]
    for i, r in enumerate(results, 1):
        L.append(f"| {i} | `{r['node']}` | {r['icon']} {r['title']}（`{r['id']}`） | {EV.label(r)} | "
                 f"{r['pass_n']}/{r['total_n']} | {_rates(r['summary'])} | {r['report_status']} | {r['elapsed_s']:.1f}s |")
    L += ["", "生效配置与证据版本：", "```json", json.dumps(meta.get("reproducibility") or {}, ensure_ascii=False, indent=2), "```", ""]
    L += ["", "实际发送/阻塞/跳过：`" + json.dumps({k: sum((r.get("request_counts") or {}).get(k, 0) for r in results) for k in ("sent", "blocked", "skipped")}, ensure_ascii=False) + "`", "", "## 2. 节点执行明细", ""]
    for i, r in enumerate(results, 1):
        L += [f"### 节点 {i} {r['icon']} {r['id']} — {EV.status(r)}", "",
              f"- 节点键 `{r['node']}`；接口 `{r['url']}`；开始 {r['started_at']}；结束 {r['ended_at']}",
              f"- 参数：`{json.dumps(r['parameters'], ensure_ascii=False)}`",
              f"- 结论：{r['summary'].get('conclusion')}", "",
              "<details><summary>用例自判摘要</summary>", "", _fence(json.dumps(r["summary"], ensure_ascii=False, indent=2), "json"), "", "</details>", "",
              "| 用例键 | 用例 | 结果 | 摘要 |", "|---|---|---|---|"]
        diagnostics = _diagnostic_lines(r)
        if diagnostics:
            L[-2:-2] = ["**诊断说明（不改变判定）**", ""] + ["- " + item for item in diagnostics] + [""]
        L[-2:-2] = comparison_md(r)
        for c in r["cases"]:
            L.append(f"| `{c['key']}` | {c['name']} | {EV.label(c)} | {c['summary'].replace('|', '/')} |")
        L += ["", "| 用例键 | 检查项 | 结果 | 原因码 | 详情 |", "|---|---|---|---|---|"]
        for c in r["cases"]:
            for ck in c["checks"]:
                rc = ck.get("reason") if ck.get("ok") is False or ck.get("evidence_status") == "WARN" else ""
                L.append(f"| `{c['key']}` | {ck['name']} | {EV.check_label(ck) if ck.get('evidence_status') else VMARK[ck['ok']]} | {('**`' + rc + '`**') if rc else ''} | "
                         f"{str(ck['detail']).replace('|', '/').replace(chr(10), ' ')[:400]} |")
            m = c.get("metrics") or {}
            if m.get("round_rates"):
                txt = "，".join(("预热 " if x["warmup"] else "") + _rate_s(x) for x in m["round_rates"])
                L.append(f"| `{c['key']}` | 各轮命中率 | ℹ️ |  | {txt} |")
        L += ["", f"<details><summary>执行日志（{len(r['logs'])} 行）</summary>", "", _fence("\n".join(r["logs"]), "text"), "", "</details>", "",
              "**逐请求明细**", "",
              "| # | 用例 | 轮次 | 状态 | HTTP | 延迟 ms | TTFT ms | request_id | 输入 | 输出 | 缓存读 | 缓存写 | 分母 | 错误 |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for x in r["records"]:
            t = x["tokens"]
            L.append(f"| {x['seq']:04} | `{x['case']}` | {x['round']} | {STATUS_CN.get(x['status'], x['status'])} | {x['http_status']} | "
                     f"{_fmt_ms(x['latency_ms'])} | {_fmt_ms(x['ttft_ms'])} | `{x['request_id']}` | {t['input_tokens']} | {t['output_tokens']} | "
                     f"{t['cache_read_tokens']} | {t['cache_creation_tokens']} | {t['total_input_tokens']} | {(x['error'] or '').replace('|', '/')[:160]} |")
        L.append("")
        for x in r["records"]:
            bt = _body_text(x)
            body = bt
            resp = x["response_body"]
            L += [f"<details><summary>请求 #{x['seq']:04} {x['case']} 第 {x['round']} 轮（{STATUS_CN.get(x['status'], x['status'])}，HTTP {x['http_status']}，延迟 {_fmt_ms(x['latency_ms'])} ms）</summary>", "",
                  f"- URL：`{x['url']}`；流式：{'是' if x['stream'] else '否'}；TTFB {_fmt_ms(x['ttfb_ms'])} ms；TTFT {_fmt_ms(x['ttft_ms'])} ms；request_id `{x['request_id']}`；stop_reason `{x['stop_reason']}`",
                  f"- usage：`{json.dumps(x['usage'], ensure_ascii=False)}`" + (f"；超时 {x['timeout_s']}s" if x.get("timeout_s") else "")
                  + (("；⚠ 缺缓存字段（cache_field_missing）" + ("，已按 0 计" if x.get("cache_zero_filled") else "")) if x.get("cache_field_missing") else ""),
                  "- 解析正文（完整）：", "", _fence(x["text"] or "", "text")]
            if x.get("cache_validation"):
                L.append(f"- 本请求为参数验收检查：期望 HTTP {x.get('expected_http_status')}；HTTP 400 在非法参数用例中可能表示通过，详见检查项。")
            elif x.get("tool_boundary"):
                L.append(f"- 本请求为工具选择边界检查：期望 HTTP {x.get('expected_http_status')}；负向边界返回 400 按官方拒绝契约判通过，详见检查项。")
            L += ["", "**缓存参数与计量证据（独立完整展示）**：", "",
                  _fence(json.dumps(x.get("cache_evidence") or cache_evidence(x), ensure_ascii=False, indent=2), "json"), "",
                  "**响应头（安全白名单）**：", "", _fence(json.dumps(x["response_headers"], ensure_ascii=False, indent=2), "json")]
            if x.get("analysis"):
                an = x["analysis"]
                brief = [{k: t.get(k) for k in ("id", "name", "raw_args")} for t in an["tool_calls"]]
                L.append(f"- 结构解析：tool_calls=`{_js(brief)[:300]}`；thinking_blocks={an['thinking_blocks']}；"
                         f"reasoning_items={an['reasoning_items']}；reasoning_tokens={an['reasoning_tokens']}；"
                         f"块/输出项顺序 `{_js(an['block_order'])}`" + (f"；事件 `{_js(an['events'])}`" if an["events"] else ""))
            if x["error"]:
                L.append(f"- 错误：{x['error']}")
            L += ["", "**请求头（已脱敏）**：", "", _fence(json.dumps(x["request_headers"], ensure_ascii=False, indent=2), "json"), "",
                  f"**请求体**（完整，{len(bt)} 字符）：", "", _fence(body, "json"), "",
                  f"**响应体**（{'完整展示已接收内容；响应采集不完整' if x.get('response_body_truncated') else '完整'}，{len(x['response_body'])} 字符）：", "", _fence(resp, "text"), "",
                  "</details>", ""]
    with open(path, "w", encoding="utf-8") as f:
        f.write("证据统计："+SE.report_text(results, include_skipped=is_glm53(meta.get("config") or meta))+"\n\n"+"\n".join(L))


CSS = """
:root{--ok:#16a34a;--fail:#dc2626;--card:#121a2b;--fg:#e5e7eb;--muted:#94a3b8}
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC","Noto Sans SC",sans-serif;background:linear-gradient(180deg,#0b1220,#111827);color:var(--fg)}
.wrap{max-width:1280px;margin:0 auto;padding:28px 20px 60px}
header{background:var(--card);border:1px solid #1f2a44;border-radius:16px;padding:22px 24px;margin-bottom:22px}
header h1{margin:0 0 8px;font-size:22px}
header .meta{color:var(--muted);font-size:13px;line-height:1.7}
.banner{display:inline-block;margin-top:10px;padding:6px 14px;border-radius:999px;font-weight:700;font-size:15px}
.banner.fail{background:rgba(220,38,38,.15);color:#fca5a5;border:1px solid rgba(220,38,38,.4)}
.banner.ok{background:rgba(22,163,74,.15);color:#86efac;border:1px solid rgba(22,163,74,.4)}
.flow{display:flex;flex-wrap:wrap;gap:10px;align-items:stretch;padding:6px 2px 14px;margin:6px 0 24px}
.arrow{align-self:center;color:var(--muted);font-size:18px}
.nodecard{flex:0 0 210px;display:block;text-decoration:none;color:inherit;background:var(--card);border:1px solid #1f2a44;border-radius:14px;padding:14px}
.nodecard.ok{border-color:rgba(22,163,74,.6);background:linear-gradient(180deg,rgba(22,163,74,.12),var(--card))}
.nodecard.fail{border-color:rgba(220,38,38,.7);background:linear-gradient(180deg,rgba(220,38,38,.14),var(--card))}
.nodecard .idx{color:var(--muted);font-size:11px}
.nodecard .icon{font-size:22px;margin-top:2px}
.nodecard .name{font-weight:700;margin-top:4px;font-size:14px}
.nodecard .key{color:var(--muted);font-size:10.5px;word-break:break-all}
.nodecard .badge{display:inline-block;margin-top:8px;font-size:11px;font-weight:700;padding:2px 9px;border-radius:999px}
.nodecard.ok .badge{background:rgba(22,163,74,.25);color:#86efac}
.nodecard.fail .badge{background:rgba(220,38,38,.25);color:#fca5a5}
.nodecard .sub{margin-top:6px;color:var(--muted);font-size:11px}
.node{background:var(--card);border:1px solid #1f2a44;border-radius:14px;padding:18px 20px;margin:16px 0}
.node.fail{border-color:rgba(220,38,38,.45)}.node.ok{border-color:rgba(22,163,74,.35)}
.node h2{margin:0 0 6px;font-size:18px}
.node .rc{color:var(--muted);font-size:12px;word-break:break-all}
.node .rc .hist{font-style:italic;opacity:.8}
.concl{margin:8px 0;font-size:13px}
.casecards{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:10px;margin:12px 0 16px}
.casecard{display:block;text-decoration:none;color:inherit;background:#0e1626;border:1px solid #1f2a44;border-radius:12px;padding:11px}
.casecard.ok{border-color:rgba(22,163,74,.5)}.casecard.fail{border-color:rgba(220,38,38,.6)}
.casecard .cn{font-weight:700;font-size:13px}.casecard .ck{color:var(--muted);font-size:11px;margin-top:3px}
.casecard .cs{color:#cbd5e1;font-size:11px;margin-top:4px}
.cb{display:inline-block;margin-top:6px;font-size:10px;font-weight:700;padding:2px 8px;border-radius:999px}
.casecard.ok .cb{background:rgba(22,163,74,.22);color:#86efac}.casecard.fail .cb{background:rgba(220,38,38,.22);color:#fca5a5}
.case{border-top:1px solid #1f2a44;padding:12px 0}
.case h3{margin:0 0 6px;font-size:14.5px}
.summary{color:#cbd5e1;font-size:12.5px;word-break:break-all;margin:4px 0}
table{width:100%;border-collapse:collapse;font-size:12px;margin-top:6px}
th,td{border-bottom:1px solid #1f2a44;padding:5px 7px;text-align:left;vertical-align:top}
th{color:var(--muted);font-weight:600}
tr.failed td{color:#fca5a5}tr.blocked td{color:#fbbf24}
a{color:#93c5fd}
code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
code{word-break:break-all}
pre{background:#0a0f1a;padding:12px;border-radius:8px;overflow:auto;max-height:380px;font-size:11.5px;white-space:pre-wrap;word-break:break-all}
details{margin-top:8px}summary{cursor:pointer;color:#93c5fd}
.req{border-left:3px solid #1f2a44;padding-left:10px;margin:8px 0}
.req.passed{border-left-color:rgba(22,163,74,.6)}.req.failed{border-left-color:rgba(220,38,38,.7)}.req.blocked{border-left-color:#fbbf24}
.req.skipped{border-left-color:#475569}
.nodecard.info{border-color:#475569;background:linear-gradient(180deg,rgba(148,163,184,.10),var(--card))}
.nodecard.info .badge{background:rgba(148,163,184,.25);color:#cbd5e1}.node.info{border-color:#475569}
.casecard.info{border-color:#475569}.casecard.info .cb{background:rgba(148,163,184,.22);color:#cbd5e1}
tr.advisory td{color:#94a3b8}td.rc{color:#f87171;font-weight:700}
.reason{display:inline-block;background:rgba(220,38,38,.2);color:#fca5a5;border-radius:6px;padding:0 6px;font-size:11px;margin-left:4px}
.rule{display:inline-block;background:rgba(251,191,36,.15);color:#fbbf24;border-radius:6px;padding:0 6px;font-size:10.5px;margin-left:4px}
.profile{display:inline-block;margin:10px 0 0 10px;padding:6px 12px;border-radius:999px;font-size:13px;font-weight:700}
.profile.strict{background:rgba(251,191,36,.15);color:#fbbf24;border:1px solid rgba(251,191,36,.4)}
.profile.default{background:rgba(148,163,184,.12);color:#cbd5e1;border:1px solid #475569}
"""


def _e(x):
    return html.escape("" if x is None else str(x))


def _req_html(r, x, limit):
    bt = _body_text(x)
    body = bt
    resp = x["response_body"]
    st = request_verdict(x) + " · " + STATUS_CN.get(x["status"], x["status"])
    return (f'<div class="req {x["status"]}" id="req-{_e(r["node"])}-{x["seq"]}"><details><summary>请求 #{x["seq"]:04} 第 {x["round"]} 轮 · {_e(st)} · HTTP {_e(x["http_status"])} · {_fmt_ms(x["latency_ms"])} ms</summary>'
            f'<div class="summary">POST <code>{_e(x["url"])}</code> · 流式 {"是" if x["stream"] else "否"} · TTFB {_fmt_ms(x["ttfb_ms"])} ms · TTFT {_fmt_ms(x["ttft_ms"])} ms · request_id <code>{_e(x["request_id"])}</code> · stop_reason <code>{_e(x["stop_reason"])}</code></div>'
            + (f'<div class="summary" style="color:#fca5a5">错误：{_e(x["error"])}</div>' if x["error"] else "")
            + f'<div class="summary">usage：<code>{_e(json.dumps(x["usage"], ensure_ascii=False))}</code>'
            + (f' · 超时 {_e(x["timeout_s"])}s' if x.get("timeout_s") else "")
            + (('<span class="reason">cache_field_missing' + ("，已按 0 计" if x.get("cache_zero_filled") else "") + '</span>') if x.get("cache_field_missing") else "") + '</div>'
            + (f'<div class="summary">结构解析：tool_calls <code>{_e(_js([{k: t.get(k) for k in ("id", "name", "raw_args")} for t in x["analysis"]["tool_calls"]]))}</code>'
               f' · thinking_blocks {x["analysis"]["thinking_blocks"]} · reasoning_items {x["analysis"]["reasoning_items"]} · reasoning_tokens {_e(x["analysis"]["reasoning_tokens"])}'
               f' · 顺序 <code>{_e(_js(x["analysis"]["block_order"]))}</code></div>' if x.get("analysis") else "")
            + (f'<div class="summary">参数验收检查：期望 HTTP {_e(x.get("expected_http_status"))}；非法参数返回 400 按拒绝规则判定。</div>' if x.get("cache_validation")
               else (f'<div class="summary">工具选择边界检查：期望 HTTP {_e(x.get("expected_http_status"))}；负向边界按官方拒绝契约判定。</div>' if x.get("tool_boundary") else ""))
            + f'<details><summary>缓存参数与计量证据（完整）</summary><pre>{_e(json.dumps(x.get("cache_evidence") or cache_evidence(x), ensure_ascii=False, indent=2))}</pre></details>'
            + f'<details><summary>响应头（安全白名单）</summary><pre>{_e(json.dumps(x["response_headers"], ensure_ascii=False, indent=2))}</pre></details>'
            + f'<details><summary>请求头（已脱敏）</summary><pre>{_e(json.dumps(x["request_headers"], ensure_ascii=False, indent=2))}</pre></details>'
            f'<details><summary>请求体（{len(bt)} 字符，完整）</summary><pre>{_e(body)}</pre></details>'
            f'<details><summary>解析出的正文（{len(x["text"] or "")} 字符）</summary><pre>{_e(x["text"] or "")}</pre></details>'
            f'<details><summary>响应原文（{len(x["response_body"])} 字符{"，完整展示已接收内容；响应采集不完整" if x.get("response_body_truncated") else "，完整"}）</summary><pre>{_e(resp)}</pre></details>'
            '</details></div>')


def write_html(path, meta, results, limit):
    counted = [r for r in results if r["ok"] is not None]
    n_fail = sum(1 for r in counted if not r["ok"])
    total = len(counted)
    title = EV.summary(results)
    cards, secs = [], []
    floor = next((x["value"] for x in meta["rules"] if x["switch"] == "min_round_hit_rate"), None)
    for i, r in enumerate(results, 1):
        cls = "info" if r["ok"] is None else ("ok" if r["ok"] else "fail")
        badge = EV.status(r)
        if i > 1:
            cards.append('<div class="arrow">→</div>')
        cards.append(f'<a class="nodecard {cls}" href="#node-{_e(r["node"])}"><div class="idx">节点 {i}</div>'
                     f'<div class="icon">{r["icon"]}</div><div class="name">{_e(r["title"])}</div>'
                     f'<div class="key">{_e(r["id"])}<br/>--nodes {_e(r["node"])}</div><div class="badge">{badge}</div>'
                     f'<div class="sub">用例 {r["pass_n"]}/{r["total_n"]} · 实际发送 {(r.get("request_counts") or {}).get("sent",0)} / blocked {(r.get("request_counts") or {}).get("blocked",0)} / skipped {(r.get("request_counts") or {}).get("skipped",0)} · {r["elapsed_s"]:.1f}s</div>'
                     f'<div class="sub">{_e(_rates(r["summary"]))}</div></a>')
        cc, blocks = [], []
        for c in r["cases"]:
            ccls = "info" if c["ok"] is None else ("ok" if c["ok"] else "fail")
            cc.append(f'<a class="casecard {ccls}" href="#case-{_e(c["key"])}"><div class="cn">{_e(c["name"])}</div>'
                      f'<div class="ck">--cases {_e(c["key"])}</div><div class="cs">{_e(c["summary"])}</div>'
                      f'<div class="cb">{EV.status(c)}</div></a>')
            rows = "".join(f'<tr class="{"advisory" if ck["ok"] is None else ("" if ck["ok"] else "failed")}"><td>{_e(ck["name"])}'
                           + (f'<span class="rule">新增 {_e(ck["rule"])}</span>' if ck.get("rule") else "") + f'</td><td>{EV.check_label(ck) if ck.get("evidence_status") else VMARK[ck["ok"]]}</td>'
                           f'<td class="rc">{_e(ck.get("reason") if ck["ok"] is False or ck.get("evidence_status") == "WARN" else "")}</td><td><code>{_e(str(ck["detail"])[:800])}</code></td></tr>'
                           for ck in c["checks"])
            met = ""
            m = c.get("metrics")
            if m and "excluded_warmup_round" in m:
                excluded = m.get("excluded_warmup_rounds", [m["excluded_warmup_round"]])
                met = ('<table><tr><th>排除预热轮</th><th>有效测量</th><th>命中 tokens 合计</th><th>分母 tokens 合计</th><th>缓存写入合计</th><th>未舍入缓存率</th><th>零命中轮次</th><th>无效轮次</th></tr>'
                       f'<tr><td>第 {_e(excluded)} 轮</td><td>{m["valid_measured_requests"]}/{m["expected_measured_requests"]}</td><td>{m["cached_tokens_sum"]}</td>'
                       f'<td>{m["input_tokens_sum"]}</td><td>{_e(m["cache_creation_tokens_sum"])}</td><td>{_e(m["raw_rate"])}</td><td>{_e(m["zero_cache_rounds"])}</td><td>{_e(m["invalid_rounds"])}</td></tr></table>')
                if m.get("round_rates"):
                    tds = ""
                    for x in m["round_rates"]:
                        bad = bool(x["reason"]) or (floor is not None and x["rate"] is not None and not x["warmup"] and x["rate"] < floor)
                        tds += (f'<td class="{"rc" if bad and not x["warmup"] else ""}">' + (f'{x["rate"]:.1%}' if x["rate"] is not None else "—")
                                + (f'<br/><span class="reason">{_e(x["reason"])}</span>' if x["reason"] else "")
                                + ('<br/><span class="rule">按0计</span>' if x["zero_filled"] else "") + '</td>')
                    met += ('<table><tr><th>各轮命中率</th>' + "".join(f'<th>#{x["round"]}{"（预热）" if x["warmup"] else ""}</th>' for x in m["round_rates"])
                            + f'</tr><tr><td>{"下限 %.0f%%" % (floor * 100) if floor is not None else "下限未启用"}</td>' + tds + '</tr></table>')
            if m and "observations" in m:
                observation_rows = "".join(
                    f'<tr><td>{_e(obs["requested_ttl"])}</td><td>{"写入" if obs["phase"] == "write" else "回读"}</td>'
                    f'<td>{_e(obs["cache_write_tokens"])}</td><td>{_e(obs["cache_read_tokens"])}</td>'
                    f'<td>{_e(obs["input_tokens"])}</td><td>{_e(obs.get("applied_options"))}</td></tr>'
                    for obs in m["observations"])
                met = ('<p>本用例仅验证参数、写入与短时回读；未验证真实 TTL 保留期。</p>'
                       '<table><tr><th>TTL</th><th>阶段</th><th>写入 tokens</th><th>读取 tokens</th><th>原始 input_tokens</th><th>实际选项回显</th></tr>'
                       + observation_rows + '</table>')
            reqs = [x for x in r["records"] if x["case"] == c["key"]]
            trs = ""
            for x in reqs:
                t = x["tokens"]
                trs += (f'<tr class="{x["status"]}"><td><a href="#req-{_e(r["node"])}-{x["seq"]}">{x["seq"]:04}</a></td><td>{x["round"]}</td><td>{_e(STATUS_CN.get(x["status"], x["status"]))}</td>'
                        f'<td>{_e(x["http_status"])}</td><td>{_fmt_ms(x["latency_ms"])}</td><td>{_fmt_ms(x["ttft_ms"])}</td><td><code>{_e(x["request_id"])}</code></td>'
                        f'<td>{_e(t["input_tokens"])}</td><td>{_e(t["output_tokens"])}</td><td>{_e(t["cache_read_tokens"])}</td><td>{_e(t["cache_creation_tokens"])}</td>'
                        f'<td>{_e(t["total_input_tokens"])}</td><td><code>{_e((x["text"] or "")[:60])}</code></td><td>{_e((x["error"] or "")[:160])}</td></tr>')
            req_table = ('<table><tr><th>#</th><th>轮次</th><th>状态</th><th>HTTP</th><th>延迟 ms</th><th>TTFT ms</th><th>request_id</th>'
                         '<th>输入</th><th>输出</th><th>缓存读</th><th>缓存写</th><th>分母</th><th>正文</th><th>错误</th></tr>' + trs + '</table>')
            details = "".join(_req_html(r, x, limit) for x in reqs)
            blocks.append(f'<div class="case" id="case-{_e(c["key"])}"><h3>{EV.label(c) if c.get("evidence_status") else VMARK[c["ok"]]} {_e(c["name"])} <code>({_e(c["key"])})</code></h3>'
                          f'<p class="summary">{_e(c["summary"])}</p><table><tr><th>检查项</th><th>结果</th><th>原因码</th><th>详情</th></tr>{rows}</table>{met}'
                          f'<details open><summary>逐请求明细（{len(reqs)} 个）</summary>{req_table}{details}</details></div>')
        secs.append(f'<section class="node {cls}" id="node-{_e(r["node"])}"><h2>节点 {i} {r["icon"]} {_e(r["id"])} — {"info" if r["ok"] is None else EV.status(r)}</h2>'
                    f'<div class="rc">{_e(r["title"])} · 节点键 <code>{_e(r["node"])}</code> · 接口 <code>{_e(r["url"])}</code> · 用例 {r["pass_n"]}/{r["total_n"]} · {r["elapsed_s"]:.1f}s · <span class="hist">原报告#7111历史值（非本次结果、非官方基线）：{_e(r["report_status"])}</span></div>'
                    f'<div class="concl">{EV.label(r) if r.get("evidence_status") else VMARK[r["ok"]]} {_e(r["summary"].get("conclusion"))}</div>'
                    f'<div class="rc">参数：<code>{_e(json.dumps(r["parameters"], ensure_ascii=False))}</code></div>'
                    f'<details><summary>用例自判摘要（与原报告同结构）</summary><pre>{_e(json.dumps(r["summary"], ensure_ascii=False, indent=2))}</pre></details>'
                    f'{_diagnostic_html(r)}{comparison_html(r)}<div class="casecards">{"".join(cc)}</div>{"".join(blocks)}'
                    f'<details><summary>执行日志（{len(r["logs"])} 行）</summary><pre>{_e(chr(10).join(r["logs"]))}</pre></details></section>')
    dev = "；".join(meta["deviations"]) if meta["deviations"] else "无"
    suite_title = meta.get("suite_title") or "协议兼容与缓存测试"
    tool_label = meta.get("tool") or "protocol_cache_bench"
    ep_html = " &nbsp;|&nbsp; ".join(
        part for part in (
            f"Messages：{_e(meta['messages_url'])}" if meta.get("messages_url") else "",
            f"Responses：{_e(meta['responses_url'])}" if meta.get("responses_url") else "",
            f"Chat：{_e(meta['chat_url'])}" if meta.get("chat_url") else "",
        ) if part
    )
    doc = ("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\"/>"
           f"<title>{_e(suite_title)} — {_e(title)}</title><style>{CSS}</style></head><body><div class=\"wrap\">"
           f"<header><h1>{_e(suite_title)}</h1><div class=\"meta\">"
           f"通道：{_e(meta['channel'])} / {_e(meta['channel_name'])} &nbsp;|&nbsp; 模型：{_e(meta['model_id'])} &nbsp;|&nbsp; Key：{_e(meta['api_key_masked'])}（auth_mode={_e(meta['auth_mode'])}）<br/>"
           f"{ep_html}<br/>"
           f"Run：{_e(meta['run_id'])} &nbsp;|&nbsp; 时间：{_e(meta['ts'])} &nbsp;|&nbsp; 执行人：{_e(meta['operator'])} &nbsp;|&nbsp; 失败推进策略：配置控制连续运行错误停止<br/>"
           f"参数偏离原报告 #7111：{_e(dev)}</div>"
           f'<div class="banner {"fail" if n_fail else "ok"}">{_e(title)}</div>'
           f'<div class="profile {_e(meta["profile"])}">判定口径：{_e(meta["profile"])}</div>{_rules_html(meta)}</header>'
           + _validation_html(meta, results) + _runtime_html(meta) + f'<div class="flow">{"".join(cards)}</div>' + "".join(secs) +
           f'<footer style="color:#64748b;font-size:12px;margin-top:24px">{_e(tool_label)} · 协议与缓存判定 / 连续运行错误停止策略 · 完整请求响应见同名 .jsonl；实时记录见 progress.jsonl</footer></div></body></html>')
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc.replace("</body>","<section><h2>生效配置与证据版本</h2><pre>"+html.escape(json.dumps(meta.get("reproducibility") or {},ensure_ascii=False,indent=2))+"</pre></section><section><h2>证据统计</h2><pre>"+html.escape(SE.report_text(results, include_skipped=is_glm53(meta.get("config") or meta)))+"</pre></section></body>"))


# ---------------------------------------------------------------------------
# 九、main
# ---------------------------------------------------------------------------
def print_list():
    print(f"协议兼容与缓存测试 · {len(NODES)} 个节点（--nodes 短键/原用例 ID/序号）与用例（--cases）：")
    for i, (key, node) in enumerate(NODES.items(), 1):
        label = ("每模式 attempts 轮；可选流式" if node["kind"] == "cache" else
                 "工具/多轮/推理（推理探测按配置启用）" if node["kind"] == "ext" else
                 "正/负向 tool_choice 与思考交互边界（Kimi 适用，其他厂商自动 SKIP）" if node["kind"] == "tool_boundary" else
                 "非流式+流式各 1 次")
        print(f"{i}. {key:<24} {node['icon']} {node['title']} [{node['id']}] {label}")
        for mode in node_modes(node, DEFAULTS, key):
            print(f"      - {case_key(node, mode):<28} {MODE_LABEL[mode]}")
    print("规则与参数统一由 config/protocol_thinking_config.yaml [protocol_cache] 管理。")
    print("原最后 9 个缓存 TTL 与非法参数校验节点已剥离至独立入口 cache_ttl.py（菜单：2. 缓存TTL测试）。")


def resolve_nodes(spec, cfg=None):
    cfg = cfg or {}
    if not spec:
        if cfg.get("_enabled_nodes") is not None:
            return [k for k in cfg["_enabled_nodes"] if k in NODES]
        return [k for k, n in NODES.items() if k in BASE_NODE_KEYS
                or (n.get("extended") and cfg.get("extended_compat"))
                or (n["kind"] == "cache" and n.get("stream") and cfg.get("cache_stream_enabled"))]
    out = []
    for part in [x.strip() for x in spec.split(",") if x.strip()]:
        if part == "all":
            return list(NODE_KEYS)
        if part in TTL_NODES:
            raise ConfigError(f"节点 {part!r} 已剥离至【2. 缓存TTL测试】，请改用 cache_ttl.py 运行")
        if part in NODES:
            k = part
        elif part.isdigit() and 1 <= int(part) <= len(NODE_KEYS):
            k = NODE_KEYS[int(part) - 1]
        else:
            k = next((x for x, n in NODES.items() if n["id"] == part), None)
        if not k:
            raise ConfigError(f"未知节点 {part!r}，可选: {NODE_KEYS}（或原用例 ID / 序号 1-{len(NODE_KEYS)}）")
        if k not in out:
            out.append(k)
    result = [k for k in NODE_KEYS if k in out]  # 始终按原报告顺序执行
    validate_node_contracts(cfg, result)
    return result


def validate_node_contracts(cfg, nodes):
    """Validate cache provider resolution; TTL nodes live in cache_ttl.py."""
    try:
        family = PROFILES.vendor_family(cfg)
        PROFILES.resolve_cache_provider(cfg)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    wrong = [key for key in nodes if ALL_NODES[key]["kind"] in PROFILES.KIMI_NODE_KINDS
             and family in ("glm", "deepseek") and cfg.get("enforce_vendor_restriction") is not False]
    if wrong:
        raise ConfigError(f"{family} 通道不适用受限 TTL 节点：{', '.join(wrong)}；请改用 cache_ttl.py 或调整配置")


def case_skipped(cfg, nkey, mode):
    node = ALL_NODES[nkey]
    if node["kind"] == "tool_boundary":
        allowed, _ = pcc_tool_boundary.vendor_applicable(sys.modules[__name__], cfg, nkey)
        return not allowed
    if node["kind"] == "ext":
        base = mode.replace("_stream", "")
        return _ext_sub_mode(cfg, nkey, base) == "off"
    if node["kind"] in ("cache_ttl", "cache_validation"):
        allowed, _ = pcc_cache_ttl._vendor_allowed(sys.modules[__name__], cfg)
        if not allowed:
            return True
        if node["kind"] == "cache_validation":
            _, vprof = pcc_cache_ttl.resolve_vendor_profile(sys.modules[__name__], cfg)
            if vprof.get("supports_validation") is False:
                return True
        return False
    return False


def _rounds(cfg, nkey, mode):
    node = ALL_NODES[nkey]
    if node["kind"] == "cache":
        cache_warmup_rounds(cfg, mode, nkey)
        return effective_attempts(cfg, nkey)
    return 2 if node["kind"] == "cache_ttl" or mode == "multi_turn_chat" else 1


def _partial_node(cfg, nkey, modes, reason):
    """Retain every completed request in the interrupted node, plus unmet work."""
    active = cfg.get("_active_node")
    if active is None or active[0] != nkey:
        active = (nkey, [], [], now_iso(), time.perf_counter())
    _, records, logs, started_at, started = active
    node = ALL_NODES[nkey]
    for record in records:
        if record["status"] == "prepared":
            if record.get("sent"):
                record.update(status="failed", error=reason, error_kind="runtime_error")
            else:
                record.update(status="blocked", request_body=None, error=reason)
        _save_request(cfg, nkey, record)
    existing = {(r["mode"], r["round"]) for r in records}
    for mode in modes:
        for number in range(1, _rounds(cfg, nkey, mode) + 1):
            if (mode, number) in existing:
                continue
            record = {"seq": len(records) + 1, "case": case_key(node, mode), "mode": mode, "round": number,
                      "stream": bool(node.get("stream") or mode == "stream" or mode.endswith("_stream")), "status": "blocked", "sent": False,
                      "method": "POST", "url": endpoint(cfg, node["protocol"]), "request_headers": {}, "request_body": None,
                      "http_status": None, "latency_ms": None, "ttfb_ms": None, "ttft_ms": None, "request_id": "",
                      "response_headers": {}, "response_body": "", "text": "", "usage": {}, "stop_reason": None,
                      "tokens": token_metrics(node["protocol"], {}), "error": reason, "protocol_error": None, "analysis": None}
            if node["kind"] == "cache_validation":
                record.update(cache_validation=True, expected_http_status=200 if mode in ("cache_control_valid", "cache_control_valid_1h") else 400,
                              validation_runtime_error=False)
            elif node["kind"] == "tool_boundary":
                exp_list = pcc_tool_boundary.expected_statuses_for(sys.modules[__name__], cfg, node["protocol"], mode, nkey=nkey)
                record.update(tool_boundary=True, expected_http_status=exp_list[0] if len(exp_list) == 1 else exp_list,
                              tool_boundary_runtime_error=False)
            records.append(record)
            _save_request(cfg, nkey, record)
    judge_fn = judge_ext if node["kind"] == "ext" else judge
    if node["kind"] == "tool_boundary":
        result = pcc_tool_boundary.judge(sys.modules[__name__], node, nkey, cfg, modes, records, logs, endpoint(cfg, node["protocol"]), started_at, time.perf_counter() - started)
    elif node["kind"] == "cache_validation":
        result = pcc_cache_validation.judge(sys.modules[__name__], node, nkey, cfg, modes, records, logs, endpoint(cfg, node["protocol"]), started_at, time.perf_counter() - started)
    elif node["kind"] == "cache_ttl":
        result = pcc_cache_ttl.judge(sys.modules[__name__], node, nkey, cfg, modes, records, logs, endpoint(cfg, node["protocol"]), started_at, time.perf_counter() - started)
    else:
        result = judge_fn(node, nkey, cfg, modes, records, logs, endpoint(cfg, node["protocol"]), started_at, time.perf_counter() - started)
    result.update(ok=False, evidence_status="ERROR")
    result["summary"].update(ok=False, conclusion=reason + "；已保存本节点已完成请求，未发送部分记为 BLOCKED")
    return finish_evidence(result, cfg)


def main(argv=None):
    default_cfg = PTC.resolve_default_config(__file__, os.path.join(HERE, "config.yaml"))
    ap = argparse.ArgumentParser(description=f"协议兼容与缓存测试（{len(NODES)} 节点）：串行采样、可配置判定规则与独立超时")
    ap.add_argument("-c", "--config", default=default_cfg)
    ap.add_argument("--channel", default=None, help="通道键（config/channels.yaml 的 channels 下），必填")
    ap.add_argument("--nodes", default=None, help=f"逗号分隔节点短键，默认按配置文件 enabled_nodes（全部 {len(NODES)} 节点）；可选：" + ",".join(NODE_KEYS))
    ap.add_argument("--cases", default=None, help="逗号分隔用例键（--list 查看），如 msg_stream,resp_fixed_prefix")
    ap.add_argument("--list", action="store_true", help=f"列出全部 {len(NODES)} 个节点与用例后退出（不读配置、不联网）")
    ap.add_argument("--dry-run", action="store_true", help="只打印将发送的请求（URL/脱敏请求头/请求体），不联网、不生成报告")
    ap.add_argument("--strict", action="store_true", help="临时覆盖为严格判定（也可直接在 config/protocol_thinking_config.yaml 配置 profile: strict）")
    ap.add_argument("--request-timeout", type=float, help="临时覆盖本轮所有请求的总时限（秒），优先于配置文件")
    ap.add_argument("--attempts", type=int, help="临时覆盖缓存总轮数含预热（>= 2），优先于配置文件")
    ap.add_argument("--max-consecutive-errors", type=int, help="临时覆盖每协议连续运行错误停止阈值，0 禁用")
    ap.add_argument("--cache-stream", action="store_true", help="附加 Messages/Responses 流式缓存节点（兼容旧 CLI）")
    ap.add_argument("--cache-provider", choices=PROFILES.PROVIDERS, help="临时覆盖缓存契约：默认 auto 按厂商/模型选择")
    ap.add_argument("--out-dir", default=None, help="报告根目录，默认统一 reports/Protocol Compatibility and Cache Tests_协议兼容与缓存测试/")
    ap.add_argument("--version", action="version", version=VERSION)
    args = ap.parse_args(argv)
    if args.list:
        print_list()
        return 0
    try:
        case_filter = set(x.strip() for x in args.cases.split(",") if x.strip()) if args.cases else None
        if case_filter:
            ttl_bad = case_filter & set(TTL_CASE_KEYS)
            if ttl_bad:
                raise ConfigError(f"用例 {sorted(ttl_bad)} 已剥离至【2. 缓存TTL测试】，请改用 cache_ttl.py 运行")
            bad = case_filter - set(ALL_CASE_KEYS)
            if bad:
                raise ConfigError(f"未知用例 {sorted(bad)}，可选: {ALL_CASE_KEYS}")
        cfg = load_config(args.config, args.channel, need_key=not args.dry_run, strict=args.strict,
                          cache_provider=args.cache_provider, section="protocol_cache")
        if args.request_timeout is not None:
            if not math.isfinite(args.request_timeout) or args.request_timeout <= 0:
                raise ConfigError("--request-timeout 必须为正数（秒）")
            cfg["runtime_request_timeout_s"] = args.request_timeout
        if args.attempts is not None:
            if args.attempts < 2:
                raise ConfigError("--attempts 必须至少为 2（含首轮预热）")
            cfg["attempts"] = args.attempts
            cfg["_cli_attempts"] = args.attempts
        if args.max_consecutive_errors is not None:
            if args.max_consecutive_errors < 0:
                raise ConfigError("--max-consecutive-errors 必须大于等于 0")
            cfg["max_consecutive_errors"] = args.max_consecutive_errors
        try:
            PROFILES.apply_cache_profile(cfg, args.cache_provider)
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        if args.cache_stream:
            cfg["cache_stream_enabled"] = True
        nodes = resolve_nodes(args.nodes, cfg)
        if args.nodes and args.cache_stream:
            added = {key for key, node in NODES.items() if node["kind"] == "cache" and node.get("stream")}
            nodes = [key for key in NODE_KEYS if key in set(nodes) | added]
        if case_filter and not args.nodes:
            nodes = [k for k in NODE_KEYS if any(case_key(NODES[k], m) in case_filter for m in node_modes(NODES[k], cfg, k))]
        validate_node_contracts(cfg, nodes)
        for key in nodes:
            if NODES[key]["kind"] == "cache":
                validate_native_cache_overrides(cfg, NODES[key]["protocol"])
                for mode in node_modes(NODES[key], cfg, key):
                    if not case_filter or case_key(NODES[key], mode) in case_filter:
                        cache_warmup_rounds(cfg, mode, key)
    except (ConfigError, OSError) as exc:
        print(f"配置/参数错误：{exc}", file=sys.stderr)
        return 2
    plan = []
    for n in nodes:
        modes = [m for m in node_modes(NODES[n], cfg, n) if not case_filter or case_key(NODES[n], m) in case_filter]
        if modes and NODES[n]["kind"] == "tool_boundary":
            modes = pcc_tool_boundary.ordered_modes(NODES[n]["protocol"], modes)
        if modes:
            plan.append((n, modes))
    if not plan:
        print("--nodes / --cases 过滤后没有可执行的用例", file=sys.stderr)
        return 2
    key = cfg["api_key"]
    print(f"协议兼容与缓存测试 | channel={cfg['_channel_key']} ({cfg['channel_name']}) model={cfg['model_id']} key={mask(key)}")
    print(f"配置文件: {cfg.get('_config_path')}")
    print(" | ".join(f"{protocol}: {endpoint(cfg, protocol)}" for protocol in dict.fromkeys(NODES[n]["protocol"] for n, _ in plan)))
    print(f"判定口径: {PROFILE_CN[cfg['profile']]}")
    request_total = sum(_rounds(cfg, n, mode) for n, modes in plan for mode in modes
                        if not case_skipped(cfg, n, mode))
    record_total = sum(_rounds(cfg, n, mode) for n, modes in plan for mode in modes)
    timeout_budget = sum(_rounds(cfg, n, mode) * timeout_for(cfg, n, case_key(NODES[n], mode))
                         for n, modes in plan for mode in modes
                         if not case_skipped(cfg, n, mode))
    print(f"计划 {request_total} 个串行请求；缓存默认每模式 {cfg['attempts']} 轮（含预热）。严格检查不改变超时。")
    print(f"各请求超时预算合计 {timeout_budget / 60:.1f} 分钟（非预计耗时；连续错误停止策略可能提前结束）。")
    print(f"每协议连续运行错误阈值 {cfg['max_consecutive_errors']}（0=禁用）；慢请求提示阈值 {cfg['slow_request_s']:g}s。")
    for rr in rules_table(cfg):
        if rr["active"]:
            print(f"  · {rr['rule']} {rr['title']}: {rr['switch']}={_js(rr['value'])}（{rr['source']}）")
    devs = deviations(cfg)
    if devs:
        print("参数偏离原报告 #7111：" + "；".join(devs))
    if args.dry_run:
        cfg.setdefault("_run_id", f"pcc-dryrun-{uuid.uuid4().hex[:6]}")
        for n, modes in plan:
            print(f"\n>>> [dry-run] 节点 {n} ({NODES[n]['id']}) 用例: {[case_key(NODES[n], m) for m in modes]}")
            run_node(n, cfg, modes, dry_run=True)
        total = request_total
        print(f"\n[dry-run] 共计划 {total} 个串行请求，未发送任何请求，未生成报告。")
        return 0
    ts = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y%m%d_%H%M%S")
    cfg["_run_id"] = f"pcc-{ts}"
    base = _report_base(cfg.get("channel_name") or cfg.get("_channel_key"), cfg.get("model_id"), "协议兼容与缓存测试", ts,
                        nodes=args.nodes, cases=args.cases, all_nodes=list(NODE_KEYS))
    root = str(report_root("pcc", args.out_dir, script_file=__file__))
    out_dir = os.path.join(root, base)
    k = 1
    while os.path.exists(out_dir):
        out_dir = os.path.join(root, f"{base}_{k:02}")
        k += 1
    base = os.path.basename(out_dir)
    os.makedirs(out_dir)
    print(f"输出目录: {out_dir}")
    meta = PC.redact(_meta(cfg, f"pcc-{ts}", ts, [n for n, _ in plan], case_filter), PC.secrets_of(cfg))
    progress = RunProgress(out_dir, meta, request_total, record_total, cfg,
                           lambda value: PC.redact(value, PC.secrets_of(cfg)))
    cfg["_progress"] = progress
    results, interrupted, runtime_error = [], False, False
    with Transport(cfg) as transport:
        cfg["_transport"] = transport
        for i, (n, modes) in enumerate(plan, 1):
            print(f"\n>>> 节点 {i}/{len(plan)}: {n} {NODES[n]['icon']} {NODES[n]['id']} 用例 {[case_key(NODES[n], m) for m in modes]}", flush=True)
            try:
                nr = run_node(n, cfg, modes)
            except KeyboardInterrupt:
                interrupted = True
                print("已中断；正在保存已完成请求与当前节点的部分结果。", file=sys.stderr)
                nr = _partial_node(cfg, n, modes, "用户中断，本轮测试未完成")
            except Exception as e:
                runtime_error = True
                msg = PC.redact(f"节点异常：{type(e).__name__}: {e}", PC.secrets_of(cfg))
                nr = _partial_node(cfg, n, modes, msg)
            nr = PC.redact(nr, PC.secrets_of(cfg))
            print(f"    => {EV.status(nr)} | {nr['summary'].get('conclusion')}", flush=True)
            results.append(nr)
            progress.event("node_finished", node=n, result={k: v for k, v in nr.items() if k != "records"})
            if interrupted or runtime_error:
                break
    cfg.pop("_transport", None)
    meta["run_status"] = "interrupted" if interrupted else "error" if runtime_error else "completed"
    meta["unexecuted_nodes"] = [n for n, _ in plan if n not in {r["node"] for r in results}]
    meta["planned_requests"] = request_total
    meta["timing"] = timing_summary(results, cfg["slow_request_s"])
    paths = {ext: os.path.join(out_dir, f"{base}.{ext}") for ext in ("html", "md", "jsonl")}
    limit = cfg["report_body_limit_chars"]
    write_html(paths["html"], meta, results, limit)
    write_md(paths["md"], meta, results, limit)
    write_jsonl(paths["jsonl"], meta, results)
    progress.finish(meta["run_status"], meta["timing"])
    with open(os.path.join(out_dir, "summary.json"), "w", encoding="utf-8") as stream:
        json.dump({"channel": cfg["_channel_key"], "channel_name": cfg["channel_name"], "model_id": cfg["model_id"],
                   "ts": ts, "run_status": meta["run_status"], "evidence_status": EV.aggregate(EV.status(r) for r in results),
                   "timing": meta["timing"]}, stream, ensure_ascii=False, indent=2)
    register_report("pcc", out_dir, {"model_id": cfg["model_id"], "channel": cfg["_channel_key"]}, script_file=__file__)
    counted = [r for r in results if r["ok"] is not None]
    n_fail = sum(1 for r in counted if not r["ok"])
    print(f"\n报告: {paths['html']}\n      {paths['md']}\n      {paths['jsonl']}")
    print("结论: " + EV.summary(results))
    print(f"实际发送 {meta['timing']['request_count']} 个请求，请求累计 {meta['timing']['request_seconds']:.1f}s；慢请求 {meta['timing']['slow_request_count']} 个。")
    if meta["unexecuted_nodes"]:
        print("未执行节点：" + ", ".join(meta["unexecuted_nodes"]))
    if interrupted:
        return 130
    return SE.exit_code(counted or results)


if __name__ == "__main__":
    sys.exit(main())
