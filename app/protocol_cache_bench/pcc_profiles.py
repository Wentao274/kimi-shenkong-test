"""Cache contract selection, shared by the CLI and launcher; no I/O or credentials.

The model family identifies which vendor contract is applicable. An explicit
channel profile outranks the public model alias. Unknown families stay generic;
they may still opt into a documented vendor contract explicitly.
"""
from __future__ import annotations

import re


PROVIDERS = ("auto", "generic", "glm", "deepseek", "kimi", "mimo")
KIMI_NODE_KINDS = {"cache_ttl", "cache_validation"}


def _family(value):
    name = str(value or "").strip().lower()
    aliases = {"zhipu": "glm", "zhipuai": "glm", "z.ai": "glm", "zai": "glm",
               "bigmodel": "glm", "moonshot": "kimi", "moonshotai": "kimi",
               "xiaomi": "mimo", "xiaomimimo": "mimo"}
    if name in aliases:
        return aliases[name]
    for token, family in (("deepseek", "deepseek"), ("glm", "glm"),
                          ("kimi", "kimi"), ("moonshot", "kimi"),
                          ("mimo", "mimo")):
        if re.search(r"(?:^|[/_.:-])" + token + r"(?=$|[/_.:-]|\d)", name):
            return family
    return None


def family_source(cfg):
    # Explicit channel metadata is authoritative even for an unrecognised
    # vendor. Never silently override it using a model alias or channel name.
    for key in ("vendor_profile", "family", "profile_model"):
        value = cfg.get(key)
        if value not in (None, ""):
            if not isinstance(value, str):
                raise ValueError(key + " 必须是字符串")
            if value.strip():
                return _family(value) or "generic", key
    # Legacy type usually means API/mock, so only recognised vendor values count.
    legacy = _family(cfg.get("type"))
    if legacy:
        return legacy, "type"
    return _family(cfg.get("model_id") or cfg.get("model")) or "generic", "model_id"


def vendor_family(cfg):
    return family_source(cfg)[0]


def resolve_cache_provider(cfg, requested=None):
    provider = requested if requested is not None else cfg.get("cache_provider", "auto")
    if provider not in PROVIDERS:
        raise ValueError("cache_provider 只支持 auto / generic / glm / deepseek / kimi / mimo")
    family, _ = family_source(cfg)
    if provider == "auto":
        return family
    if provider != "generic" and family != "generic" and provider != family:
        raise ValueError(f"模型厂商配置为 {family}，不能套用 {provider} 缓存契约；请使用 auto、{family} 或 generic")
    return provider


def apply_cache_profile(cfg, requested=None):
    family, source = family_source(cfg)
    cfg["cache_provider"] = resolve_cache_provider(cfg, requested)
    cfg["_cache_family"] = family
    cfg["_cache_profile_source"] = source
    return cfg["cache_provider"]


def kimi_contract_enabled(cfg):
    return resolve_cache_provider(cfg) == "kimi"


def node_applicable(node, cfg):
    return node.get("kind") not in KIMI_NODE_KINDS or kimi_contract_enabled(cfg)


def lifetime_cache_provider(cfg, requested=None):
    """The dedicated lifetime probe requires a confirmed Kimi contract.

    A recognised Kimi model keeps its existing dedicated-probe behaviour even
    when the general PCC suite is configured generic. Unknown aliases must opt
    in explicitly; known GLM/DeepSeek channels cannot opt into Kimi accidentally.
    """
    family = vendor_family(cfg)
    if family in ("glm", "deepseek", "mimo"):
        raise ValueError(f"{family} 通道不适用 Kimi TTL 真实时效专项；未发送请求")
    provider = resolve_cache_provider(cfg, requested)
    if provider == "kimi" or (family == "kimi" and requested in (None, "auto")):
        return "kimi"
    raise ValueError("未确认该通道适用 Kimi TTL 契约；请依据厂商官方说明配置 cache_provider: kimi，或显式传 --cache-provider kimi")
