#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified configuration loader for Category 3: Model Capability & Vendor Compatibility/Perf Tests.
模型专项能力与厂商兼容性能综合核验统一配置加载器（config/model_capability_config.yaml）。

All seven entries under Category 3 share a single bilingual-commented YAML file:
  <project_root>/config/model_capability_config.yaml

Sections:
  - kimi_k3             : Kimi K3 专项能力测试
  - kimi_k3_1           : Kimi K3.1 专项能力测试
  - glm_5_3             : GLM-5.3 专项能力测试
  - glm_5_3_flash       : GLM-5.3-Flash 专项能力测试（含原生图像与视频多模态）
  - deepseek_v4_pro     : DeepSeek V4 Pro 专项能力测试
  - deepseek_v4_1_flash : DeepSeek V4.1 Flash 专项能力测试（含原生图像多模态）
  - vendor_compat_perf  : 厂商兼容与性能综合核验（连通/兼容/TTFT/TPOT/缓存 · 适配 Kimi/GLM/DeepSeek/通用）

Legacy per-suite config.yaml files remain supported when explicitly passed via `-c / --config`.
"""
from __future__ import annotations

import copy
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from _report_paths import project_root

UNIFIED_CONFIG_FILENAME = "model_capability_config.yaml"
UNIFIED_CONFIG_REL = os.path.join("config", UNIFIED_CONFIG_FILENAME)
UNIFIED_SECTIONS = (
    "kimi_k3",
    "kimi_k3_1",
    "glm_5_3",
    "glm_5_3_flash",
    "deepseek_v4_pro",
    "deepseek_v4_1_flash",
    "mimo_v2_6_pro",
    "mimo_official",
    "vendor_compat_perf",
)

VARIANT_TO_SECTION: Dict[str, str] = {
    "kimi-k3": "kimi_k3",
    "kimi_k3": "kimi_k3",
    "k3": "kimi_k3",
    "kimi-k3.1": "kimi_k3_1",
    "kimi-k3.1-pro": "kimi_k3_1",
    "kimi-k3.1-pro-highspeed": "kimi_k3_1",
    "kimi-k3.1-highspeed": "kimi_k3_1",
    "kimi_k3_1": "kimi_k3_1",
    "kimi_k3_1_highspeed": "kimi_k3_1",
    "k3.1": "kimi_k3_1",
    "glm-5.3": "glm_5_3",
    "glm_5_3": "glm_5_3",
    "glm5.3": "glm_5_3",
    "glm-5.3-flash": "glm_5_3_flash",
    "glm_5_3_flash": "glm_5_3_flash",
    "glm5.3-flash": "glm_5_3_flash",
    "deepseek-v4-pro": "deepseek_v4_pro",
    "deepseek_v4_pro": "deepseek_v4_pro",
    "v4-pro": "deepseek_v4_pro",
    "deepseek-v4.1-flash": "deepseek_v4_1_flash",
    "deepseek_v4_1_flash": "deepseek_v4_1_flash",
    "deepseek-flash": "deepseek_v4_1_flash",
    "v4.1-flash": "deepseek_v4_1_flash",
    "mimo-v2.6-pro": "mimo_v2_6_pro",
    "mimo_v2_6_pro": "mimo_v2_6_pro",
    "mimo-v2.6-pro-ultraspeed": "mimo_v2_6_pro",
    "mimo_v2_6_pro_ultraspeed": "mimo_v2_6_pro",
    "mimo-v2.6-flash": "mimo_v2_6_pro",
    "mimo-v2.6": "mimo_v2_6_pro",
    "mimo": "mimo_v2_6_pro",
    "mimo_official": "mimo_official",
    "mimo-official": "mimo_official",
    "vendor_compat_perf": "vendor_compat_perf",
    "kvb": "vendor_compat_perf",
}

SECTION_DISPLAY: Dict[str, str] = {
    "kimi_k3": "Kimi K3 专项能力测试",
    "kimi_k3_1": "Kimi K3.1 专项能力测试",
    "glm_5_3": "GLM-5.3 专项能力测试",
    "glm_5_3_flash": "GLM-5.3-Flash 专项能力测试",
    "deepseek_v4_pro": "DeepSeek V4 Pro 专项能力测试",
    "deepseek_v4_1_flash": "DeepSeek V4.1 Flash 专项能力测试",
    "mimo_v2_6_pro": "MiMo-V2.6-Pro 专项能力测试",
    "mimo_official": "MiMo 官方测试用例",
    "vendor_compat_perf": "厂商兼容与性能综合核验（连通/兼容/TTFT/TPOT/缓存）",
}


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
    """Return <project_root>/config/model_capability_config.yaml."""
    root = project_root(script_file or __file__)
    return str(root / "config" / UNIFIED_CONFIG_FILENAME)


def resolve_default_config(script_file: str, legacy_fallback: str) -> str:
    """Prefer the unified config in config/, falling back to legacy suite config.yaml if absent."""
    unified = default_unified_config_path(script_file)
    if os.path.isfile(unified):
        return unified
    return legacy_fallback


def is_unified_doc(raw: Any) -> bool:
    """Return True if parsed YAML is the unified model_capability_config.yaml format."""
    if not isinstance(raw, dict):
        return False
    return any(isinstance(raw.get(section), dict) for section in UNIFIED_SECTIONS)


def normalize_section(name: str) -> str:
    key = str(name or "").strip().lower()
    if key in VARIANT_TO_SECTION:
        return VARIANT_TO_SECTION[key]
    raise ValueError(f"未知模型专项配置段 / Unknown capability section: {name!r}")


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

    Returns (raw_doc, section_doc, is_unified).
    Global defaults in `raw['global']` are merged under `section_doc['execution']`.
    """
    sec_key = normalize_section(section)
    raw = load_yaml_file(path)
    if is_unified_doc(raw):
        sec = raw.get(sec_key)
        if sec is None:
            sec = {}
        if not isinstance(sec, dict):
            raise ValueError(f"配置段 {sec_key} 必须是映射 / Section {sec_key!r} must be a mapping")
        merged = copy.deepcopy(sec)
        glob = raw.get("global")
        if isinstance(glob, dict):
            ex = merged.get("execution") if isinstance(merged.get("execution"), dict) else {}
            merged["execution"] = deep_merge(glob, ex)
            if isinstance(glob.get("multimodal_assets"), dict):
                merged.setdefault("multimodal_assets", {})
                merged["multimodal_assets"] = deep_merge(glob["multimodal_assets"], merged["multimodal_assets"])
        return raw, merged, True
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


def detect_variant_from_channel(family: str, channel_meta: Optional[Dict[str, Any]]) -> str:
    """Best-effort variant resolution for a family when --variant is omitted."""
    ch = channel_meta or {}
    text = " ".join(
        str(ch.get(k) or "")
        for k in ("baseline_model", "profile_model", "model_id", "_channel_key")
    ).lower()
    if family == "kimi":
        if re.search(r"k3[._-]?1", text):
            return "kimi-k3.1"
        return "kimi-k3"
    if family == "glm":
        if "flash" in text:
            return "glm-5.3-flash"
        return "glm-5.3"
    if family == "deepseek":
        if re.search(r"v4[._-]?pro|v4pro", text):
            return "deepseek-v4-pro"
        return "deepseek-v4.1-flash"
    if family == "mimo":
        if "ultraspeed" in text:
            return "mimo-v2.6-pro-ultraspeed"
        if "flash" in text:
            return "mimo-v2.6-flash"
        return "mimo-v2.6-pro"
    return "generic"


def resolve_kvb_vendor_profile(
    sec_or_path: Any,
    channel_meta: Optional[Dict[str, Any]] = None,
    vendor_override: Optional[str] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Resolve the active vendor/model profile for vendor_compat_perf (KVB).

    Priority: explicit vendor_override > execution.vendor_profile (if not auto)
    > exact/pattern match on channel baseline_model / profile_model / model_id / vendor_profile / family > generic.
    """
    if isinstance(sec_or_path, str):
        try:
            _, sec, unified = load_section(sec_or_path, "vendor_compat_perf")
            if not unified:
                return "kimi_k3", {}
        except Exception:  # noqa: BLE001
            return "kimi_k3", {}
    elif isinstance(sec_or_path, dict):
        sec = sec_or_path
    else:
        return "kimi_k3", {}

    profiles = sec.get("vendor_profiles")
    if not isinstance(profiles, dict) or not profiles:
        return "generic", {}

    ex = sec.get("execution") if isinstance(sec.get("execution"), dict) else {}
    raw_choice = str(vendor_override or ex.get("vendor_profile") or "auto").strip().lower()
    alias_map = {
        "kimi-k3": "kimi_k3", "kimi_k3": "kimi_k3", "k3": "kimi_k3",
        "kimi-k3.1": "kimi_k3_1", "kimi-k3.1-pro": "kimi_k3_1", "kimi_k3_1": "kimi_k3_1", "k3.1": "kimi_k3_1",
        "kimi-k3.1-pro-highspeed": "kimi_k3_1_highspeed", "kimi-k3.1-highspeed": "kimi_k3_1_highspeed",
        "kimi_k3_1_highspeed": "kimi_k3_1_highspeed", "k3.1-pro-highspeed": "kimi_k3_1_highspeed",
        "k3.1-highspeed": "kimi_k3_1_highspeed",
        "kimi": "kimi_k3_1",
        "glm-5.3": "glm_5_3", "glm_5_3": "glm_5_3", "glm": "glm_5_3",
        "glm-5.3-flash": "glm_5_3_flash", "glm_5_3_flash": "glm_5_3_flash",
        "deepseek-v4-pro": "deepseek_v4_pro", "deepseek_v4_pro": "deepseek_v4_pro",
        "deepseek-v4.1-flash": "deepseek_v4_1_flash", "deepseek_v4_1_flash": "deepseek_v4_1_flash",
        "deepseek-flash": "deepseek_v4_1_flash", "deepseek": "deepseek_v4_1_flash",
        "mimo-v2.6-pro": "mimo_v2_6_pro", "mimo_v2_6_pro": "mimo_v2_6_pro", "mimo": "mimo_v2_6_pro",
        "mimo-v2.6-flash": "mimo_v2_6_pro", "mimo-v2.6": "mimo_v2_6_pro",
        "mimo-v2.6-pro-ultraspeed": "mimo_v2_6_pro_ultraspeed",
        "mimo_v2_6_pro_ultraspeed": "mimo_v2_6_pro_ultraspeed",
        "generic": "generic",
    }

    if raw_choice and raw_choice != "auto":
        chosen = alias_map.get(raw_choice, raw_choice)
        if chosen in profiles:
            return chosen, copy.deepcopy(profiles[chosen])

    ch = channel_meta or {}
    model_str = " ".join(
        str(ch.get(k) or "")
        for k in ("baseline_model", "profile_model", "model_id")
    ).lower()
    vendor_hint = " ".join(
        str(ch.get(k) or "")
        for k in ("vendor_profile", "family", "channel_name", "_channel_key")
    ).lower()
    combined = f"{model_str} {vendor_hint}"

    # 1. Explicit model-level match first (most specific)
    if re.search(r"(?:kimi[._-]?)?k3[._-]?1(?:[._-]?pro)?[._-]?highspeed", model_str):
        chosen = "kimi_k3_1_highspeed"
    elif re.search(r"kimi[._-]?k3[._-]?1|k3[._-]?1", model_str):
        chosen = "kimi_k3_1"
    elif re.search(r"kimi[._-]?k3|moonshot.*k3", model_str):
        chosen = "kimi_k3"
    elif re.search(r"glm[._-]?5[._-]?3[._-]?flash", model_str):
        chosen = "glm_5_3_flash"
    elif re.search(r"glm[._-]?5[._-]?3", model_str):
        chosen = "glm_5_3"
    elif re.search(r"deepseek[._-]?v4[._-]?pro|v4[._-]?pro", model_str):
        chosen = "deepseek_v4_pro"
    elif re.search(r"deepseek[._-]?(?:v4[._-]?1[._-]?flash|flash)", model_str):
        chosen = "deepseek_v4_1_flash"
    elif re.search(r"mimo[._-]?v?2[._-]?6[._-]?pro[._-]?ultraspeed", model_str):
        chosen = "mimo_v2_6_pro_ultraspeed"
    elif re.search(r"mimo[._-]?v?2[._-]?6", model_str):
        chosen = "mimo_v2_6_pro"
    # 2. Family / vendor-level fallback
    elif "kimi" in combined or "moonshot" in combined:
        if "3.1" in combined and "highspeed" in combined:
            chosen = "kimi_k3_1_highspeed"
        else:
            chosen = "kimi_k3_1" if "3.1" in combined else "kimi_k3"
    elif "glm" in combined or "zhipu" in combined or "bigmodel" in combined:
        chosen = "glm_5_3_flash" if "flash" in combined else "glm_5_3"
    elif "deepseek" in combined:
        chosen = "deepseek_v4_pro" if "pro" in combined else "deepseek_v4_1_flash"
    elif "mimo" in combined or "xiaomi" in combined:
        chosen = "mimo_v2_6_pro_ultraspeed" if "ultraspeed" in combined else "mimo_v2_6_pro"
    else:
        chosen = "generic"

    if chosen not in profiles:
        chosen = "generic" if "generic" in profiles else next(iter(profiles))
    return chosen, copy.deepcopy(profiles[chosen])


def list_section_nodes(path: str, section: str) -> List[Dict[str, Any]]:
    """Return ordered node descriptors from unified config for launcher node-picker display."""
    _, sec, unified = load_section(path, section)
    if not unified:
        return []
    if section == "vendor_compat_perf":
        sec_titles = {
            "probe": "一、渠道连通性与路由探测",
            "compat": "二、功能兼容性（10 项，按厂商规范适配）",
            "ttft": "三、TTFT 首 Token 延迟（分档冷缓存并发）",
            "tpot": "四、TPOT 每 Token 输出时延（复用三的样本）",
            "cache": "五、前缀缓存命中率与短时 TTL",
        }
        ex = sec.get("execution") or {}
        enabled = set(ex.get("enabled_sections") or list(sec_titles.keys()))
        return [
            {
                "key": key,
                "title": title,
                "detail": "" if key in enabled else "[配置默认关闭 / disabled in config]",
                "optional": key not in enabled,
            }
            for key, title in sec_titles.items()
        ]
    nodes_cfg = sec.get("nodes") if isinstance(sec.get("nodes"), dict) else {}
    ex = sec.get("execution") if isinstance(sec.get("execution"), dict) else {}
    enabled_list = ex.get("enabled_nodes") or list(nodes_cfg.keys())
    enabled_set = set(enabled_list)
    out: List[Dict[str, Any]] = []
    # Preserve order in enabled_nodes first, then any extra defined nodes
    ordered_keys = list(dict.fromkeys(list(enabled_list) + list(nodes_cfg.keys())))
    for k in ordered_keys:
        nc = nodes_cfg.get(k) if isinstance(nodes_cfg.get(k), dict) else {}
        if not nc:
            continue
        title = str(nc.get("title") or k)
        detail = str(nc.get("summary_hint") or "")
        is_opt = (k not in enabled_set) or (nc.get("enabled") is False)
        if is_opt and not detail:
            detail = "[配置默认关闭]"
        out.append({"key": k, "title": title, "detail": detail, "optional": is_opt})
    return out


def suite_summary_lines(path: str, section: str, channel_meta: Optional[Dict[str, Any]] = None) -> List[str]:
    """Format concise, read-only Chinese summary lines for launcher menu display."""
    lines: List[str] = []
    try:
        sec_key = normalize_section(section)
        _, sec, unified = load_section(path, sec_key)
    except Exception as exc:  # noqa: BLE001
        return [f"规则配置     : {path}（读取提示：{exc}）"]

    lines.append(f"规则配置     : {path}" + (f" [{sec_key}]" if unified else "（旧版配置）"))
    ex = sec.get("execution") if unified else (sec.get("defaults") or {})
    if not isinstance(ex, dict):
        ex = {}

    if sec_key == "vendor_compat_perf":
        vkey, vprof = resolve_kvb_vendor_profile(sec, channel_meta)
        run_mode = ex.get("run_mode", "full")
        timeout = ex.get("timeout_s", 900)
        rpm = ex.get("rpm_limit", 0)
        secs = ex.get("enabled_sections") or ["probe", "compat", "ttft", "tpot", "cache"]
        items = ex.get("compat_items") or list(range(1, 11))
        tiers = ex.get("ttft_tiers") or ["16k", "64k", "100k", "150k"]
        lines.append(
            f"厂商规范档位 : {vprof.get('label', vkey)} [{vkey}]（自动适配 Kimi / GLM / DeepSeek / MiMo / 通用）"
        )
        if vprof.get("summary"):
            lines.append(f"契约要点     : {vprof['summary']}")
        lines.append(
            f"运行参数     : 模式={run_mode} | 启用模块={','.join(str(x) for x in secs)} | 兼容子项={len(items)}项 | "
            f"TTFT档位={','.join(str(t) for t in tiers)}"
        )
        lines.append(
            f"限流与判定   : 超时={timeout}s | RPM限速={'不限' if not rpm else rpm} | 判定口径=厂商规范+配置阈值独立判定"
        )
        return lines

    strict_mode = bool(ex.get("strict_mode", False))
    timeout = ex.get("request_timeout_s", 300)
    on_fail = ex.get("on_failure", "continue")
    enabled_nodes = ex.get("enabled_nodes") or []
    nodes_cfg = sec.get("nodes") if isinstance(sec.get("nodes"), dict) else {}
    active_count = sum(
        1 for k in (enabled_nodes or list(nodes_cfg.keys()))
        if not isinstance(nodes_cfg.get(k), dict) or nodes_cfg[k].get("enabled", True) is not False
    )
    variant_meta = sec.get("variant_info") if isinstance(sec.get("variant_info"), dict) else {}
    if variant_meta.get("scope"):
        lines.append(f"模型规范范围 : {variant_meta['scope']}")
    lines.append(
        f"执行参数     : 严格判定={'开启' if strict_mode else '常规'} | 单请求超时={timeout}s | "
        f"失败策略={on_fail} | 默认启用节点={active_count} 个 | 判定口径=规范+配置阈值独立判定"
    )
    return lines
