#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified configuration loader for Category 2: Protocol Compatibility, Cache TTL & Thinking Parameters.
协议兼容、缓存 TTL 与思考参数统一配置加载器（config/protocol_thinking_config.yaml）。

All three suites under Category 2 share a single bilingual-commented YAML file:
  <project_root>/config/protocol_thinking_config.yaml

Legacy per-suite config.yaml files remain supported for backward compatibility
when explicitly passed via `-c / --config`.
"""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from _report_paths import project_root

UNIFIED_CONFIG_FILENAME = "protocol_thinking_config.yaml"
UNIFIED_CONFIG_REL = os.path.join("config", UNIFIED_CONFIG_FILENAME)
UNIFIED_SECTIONS = ("protocol_cache", "cache_ttl", "thinking_param")


def deep_merge(base: Any, override: Any) -> Any:
    """Recursively merge dict override into a deep copy of base."""
    if not isinstance(base, dict) or not isinstance(override, dict):
        return copy.deepcopy(override if override is not None else base)
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def default_unified_config_path(script_file: Optional[str] = None) -> str:
    """Return <project_root>/config/protocol_thinking_config.yaml."""
    root = project_root(script_file or __file__)
    return str(root / "config" / UNIFIED_CONFIG_FILENAME)


def resolve_default_config(script_file: str, legacy_fallback: str) -> str:
    """Prefer the unified config in config/, falling back to legacy suite config.yaml if absent."""
    unified = default_unified_config_path(script_file)
    if os.path.isfile(unified):
        return unified
    return legacy_fallback


def is_unified_doc(raw: Any) -> bool:
    """Return True if parsed YAML is the unified protocol_thinking_config.yaml format."""
    if not isinstance(raw, dict):
        return False
    return any(isinstance(raw.get(section), dict) for section in UNIFIED_SECTIONS)


def load_yaml_file(path: str) -> Dict[str, Any]:
    """Load YAML file safely with utf-8-sig support."""
    import yaml  # type: ignore

    abs_path = os.path.abspath(os.path.expanduser(path))
    with open(abs_path, "r", encoding="utf-8-sig") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise ValueError(f"配置文件顶层必须是键值对映射 / Top-level config must be a mapping: {abs_path}")
    return data


def load_section(path: str, section: str) -> Tuple[Dict[str, Any], Dict[str, Any], bool]:
    """Load a suite section from unified config or return raw legacy config.

    Returns:
        (raw_doc, section_doc, is_unified)
        When is_unified is True, section_doc is raw_doc.get(section) or {}.
        When is_unified is False, section_doc is raw_doc itself.
    """
    if section not in UNIFIED_SECTIONS:
        raise ValueError(f"未知配置段 / Unknown unified section: {section!r}")
    raw = load_yaml_file(path)
    if is_unified_doc(raw):
        sec = raw.get(section)
        if sec is None:
            sec = {}
        if not isinstance(sec, dict):
            raise ValueError(f"配置段 {section} 必须是映射 / Section {section!r} must be a mapping")
        return raw, sec, True
    return raw, raw, False


def node_config(cfg: Dict[str, Any], node_key: str) -> Dict[str, Any]:
    """Fetch per-node configuration dict safely."""
    nodes_map = cfg.get("_nodes_cfg")
    if isinstance(nodes_map, dict):
        entry = nodes_map.get(node_key)
        if isinstance(entry, dict):
            return entry
    return {}


def node_rules(cfg: Dict[str, Any], node_key: str) -> Dict[str, Any]:
    """Fetch per-node rules dict safely."""
    entry = node_config(cfg, node_key)
    rules = entry.get("rules")
    return rules if isinstance(rules, dict) else {}


def resolve_cache_ttl_vendor_profile(
    sec_or_path: Any,
    channel_meta: Optional[Dict[str, Any]] = None,
    vendor_override: Optional[str] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Resolve the active cache_ttl vendor adaptation profile for a channel.

    Returns (vendor_key, profile_dict). When vendor_profiles are not configured,
    returns ('kimi', {}) for backward compatibility.
    """
    if isinstance(sec_or_path, str):
        try:
            _, sec, unified = load_section(sec_or_path, "cache_ttl")
            if not unified:
                return "kimi", {}
        except Exception:  # noqa: BLE001
            return "kimi", {}
    elif isinstance(sec_or_path, dict):
        sec = sec_or_path
    else:
        return "kimi", {}

    profiles = sec.get("vendor_profiles")
    if not isinstance(profiles, dict) or not profiles:
        return "kimi", {}
    ex = sec.get("execution") if isinstance(sec.get("execution"), dict) else {}
    chosen = vendor_override or ex.get("vendor_profile") or "auto"
    chosen = str(chosen).strip().lower()
    if chosen == "auto":
        try:
            from protocol_cache_bench import pcc_profiles
            chosen = pcc_profiles.vendor_family(channel_meta or {})
        except Exception:  # noqa: BLE001
            chosen = "generic"
    if chosen not in profiles:
        chosen = "generic" if "generic" in profiles else next(iter(profiles))
    entry = profiles.get(chosen)
    return chosen, (copy.deepcopy(entry) if isinstance(entry, dict) else {})


def _detect_tpb_vendor_label(sec: Dict[str, Any], channel_meta: Optional[Dict[str, Any]]) -> str:
    """Resolve concise thinking_param vendor profile label for launcher display."""
    ex = sec.get("execution") if isinstance(sec.get("execution"), dict) else {}
    profiles = sec.get("profiles") if isinstance(sec.get("profiles"), dict) else {}
    ch = channel_meta or {}
    vp = str(ch.get("vendor_profile") or ex.get("vendor_profile") or "auto").strip().lower()
    if vp == "auto":
        model_id = str(ch.get("profile_model") or ch.get("model_id") or "").lower()
        for kw, key in (
            ("deepseek", "deepseek"), ("glm", "glm"), ("kimi", "kimi"), ("moonshot", "kimi"),
            ("qwen", "qwen"), ("qwq", "qwen"), ("minimax", "minimax"), ("mimo", "mimo"),
        ):
            if kw in model_id:
                vp = key
                break
        else:
            vp = "generic"
    prof = profiles.get(vp) if isinstance(profiles.get(vp), dict) else {}
    name = prof.get("name") or vp
    return f"{name}（{vp}）"


def suite_summary_lines(path: str, section: str, channel_meta: Optional[Dict[str, Any]] = None) -> list[str]:
    """Format concise, read-only Chinese summary lines for launcher menu display."""
    lines: list[str] = []
    try:
        _, sec, unified = load_section(path, section)
    except Exception as exc:  # noqa: BLE001
        return [f"规则配置     : {path}（读取提示：{exc}）"]
    lines.append(f"规则配置     : {path}" + (f" [{section}]" if unified else "（旧版配置）"))
    ex = sec.get("execution") if unified else (sec.get("defaults") or {})
    if not isinstance(ex, dict):
        ex = {}
    if section == "protocol_cache":
        profile = ex.get("profile", "default")
        timeout = ex.get("request_timeout_s", 120)
        attempts = ex.get("attempts", 10)
        max_err = ex.get("max_consecutive_errors", 3)
        enabled = ex.get("enabled_nodes") or []
        node_cnt = len(enabled) or 10
        if channel_meta:
            try:
                from protocol_cache_bench import pcc_profiles
                fam = pcc_profiles.vendor_family(channel_meta)
                fam_cn = {"glm": "智谱 GLM（原生隐式缓存）", "deepseek": "DeepSeek（原生磁盘缓存）",
                          "mimo": "小米 MiMo（原生自动前缀缓存）",
                          "kimi": "Kimi（顶层 cache_control/prompt_cache_options + 工具选择边界）"}.get(fam, "通用模型（标准协议）")
                scope_note = "全部 10 节点适用（含 Messages/Responses 工具选择边界）" if fam == "kimi" else "基础/缓存/扩展 8 节点适用（工具选择边界 2 节点按厂商自动 SKIP）"
                lines.append(f"当前通道适配 : {fam_cn} · {scope_note}")
            except Exception:  # noqa: BLE001
                pass
        lines.append(
            f"执行参数     : 口径={profile} | 单请求超时={timeout}s | 缓存总轮数={attempts} | "
            f"连续错误熔断={max_err} | 默认节点={node_cnt} 个"
        )
    elif section == "cache_ttl":
        timeout = ex.get("request_timeout_s", 120)
        delay = ex.get("read_delay_s", 1)
        restrict = ex.get("enforce_vendor_restriction", False)
        lt = sec.get("lifetime") if isinstance(sec.get("lifetime"), dict) else {}
        lt_protos = lt.get("protocols") or ["chat", "messages"]
        lt_stream = lt.get("stream_mode", "both")
        lt_conc = lt.get("concurrency", 4)
        vkey, vprof = resolve_cache_ttl_vendor_profile(sec, channel_meta)
        cmode = vprof.get("cache_mode", "explicit_ttl")
        if vprof:
            lines.append(f"当前通道适配 : {vprof.get('label', vkey)} [模式: {cmode}]")
            if vprof.get("note"):
                lines.append(f"适配说明     : {vprof['note']}")
        if cmode == "implicit_retention":
            ratio = float(vprof.get("implicit_read_min_ratio", 0.5))
            offsets = vprof.get("retention_probe_offsets_s") or [60, 180, 300]
            offset_txt = "/".join(f"{int(s)//60}m" if int(s) % 60 == 0 else f"{s}s" for s in offsets)
            min_surv = int(vprof.get("retention_min_survive_offset_s", 60))
            lines.append(
                f"短时探针     : 隐式干净前缀（6 写读节点，后 3 显式非法校验自动 SKIP）| 最低命中={ratio:.0%} | 回读间隔={delay}s | 超时={timeout}s"
            )
            lines.append(
                f"真实留存实测 : 协议={','.join(str(x) for x in lt_protos)} | 观测梯度={offset_txt} | 最低存活门槛={min_surv}s | 传输={lt_stream} | 并发={lt_conc}"
            )
        else:
            ttls = vprof.get("ttl_values") or ex.get("ttl_values") or ["5m", "1h"]
            hdr_mode = vprof.get("headers_check_mode") or ex.get("default_headers_check_mode", "info")
            chat_hdr = (((sec.get("nodes") or {}).get("chat_cache_ttl") or {}).get("rules") or {}).get("headers_check_mode")
            hdr_display = f"{hdr_mode}(Chat={chat_hdr})" if (chat_hdr and str(chat_hdr).lower() != str(hdr_mode).lower()) else hdr_mode
            fld_mode = ex.get("default_field_name_check_mode", "enforce")
            tk_mode = vprof.get("thinking_tokens_mode") or ex.get("default_thinking_tokens_mode") or "off"
            lt_ttls = lt.get("ttls") or ["5m", "1h"]
            lt_hdr = ((lt.get("rules") or {}).get("headers_check_mode") if isinstance(lt.get("rules"), dict) else None) or "enforce"
            lines.append(
                f"短时探针     : 显式 TTL={','.join(str(x) for x in ttls)}（全部 9 节点）| 回读间隔={delay}s | 超时={timeout}s | "
                f"Msh头={hdr_display} | 字段定位={fld_mode} | Messages thinking_tokens={tk_mode} | 厂商限制={'开' if restrict else '关'}"
            )
            lines.append(
                f"真实时效模式 : 协议={','.join(str(x) for x in lt_protos)} | TTL={','.join(str(x) for x in lt_ttls)} | "
                f"传输={lt_stream} | 并发={lt_conc} | Msh头={lt_hdr}"
            )
    elif section == "thinking_param":
        timeout = ex.get("request_timeout_s", 120)
        max_tok = ex.get("max_tokens", 4096)
        strict_u = ex.get("strict_uncertain", False)
        vp = ex.get("vendor_profile", "auto")
        unsup = ex.get("unsupported_param_mode", "skip")
        pmode = ex.get("profile_match_mode", "verified_then_series")
        if channel_meta:
            lines.append(f"当前通道适配 : {_detect_tpb_vendor_label(sec, channel_meta)}（已内置 DeepSeek / GLM / Kimi / Qwen / MiniMax / MiMo / 通用）")
        lines.append(
            f"执行参数     : 超时={timeout}s | max_tokens={max_tok} | 厂商规范={vp}({pmode}) | "
            f"不适用参数={unsup} | 严格警告={strict_u} | 判定方式=厂商官方规范独立判定"
        )
    return lines
