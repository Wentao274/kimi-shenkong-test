"""Shared transport configuration. No model calls and no credential persistence.

Central channels use protocols.chat/messages/responses. Legacy suite path fields
remain fallbacks, but central protocol settings take precedence.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

PROTOCOLS = {"chat": "/v1/chat/completions", "messages": "/v1/messages", "responses": "/v1/responses"}
SENSITIVE = re.compile(r"^(authorization|proxy-authorization|x-api-key|api[-_]?key|.*secret.*|.*access[-_]?token.*|cookie|set-cookie)$", re.I)
HEADER_SECRET = re.compile(r"key|token|auth|secret|cookie", re.I)


def mask(value):
    value = str(value or "")
    return value[:4] + "***" + value[-4:] if len(value) > 8 else "***"


def secrets_of(cfg):
    values = [cfg.get("api_key")]
    for settings in [cfg] + list((cfg.get("protocols") or {}).values()):
        if not isinstance(settings, dict):
            continue
        values += [settings.get("api_key"), os.environ.get(settings.get("api_key_env") or "")]
        values += [v for k, v in (settings.get("extra_headers") or {}).items() if HEADER_SECRET.search(k)]
    return [str(v) for v in values if v]


def redact(value, secrets=()):
    if isinstance(value, dict):
        return {k: (mask(v) if SENSITIVE.match(str(k)) else redact(v, secrets)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, secrets) for v in value]
    if isinstance(value, str):
        for secret in sorted(set(secrets), key=len, reverse=True):
            value = value.replace(secret, mask(secret))
        value = re.sub(r"(?i)(Bearer\s+)[^\s\"'<>]+", r"\1***", value)
    return value


def _url(base, path):
    if str(path or "").startswith(("https://", "http://")):
        result = path
    else:
        base = str(base or "").rstrip("/")
        p = urlsplit(base)
        suffix = str(path or "")
        # Avoid /v1/v1 and preserve provider-specific version roots (/api/paas/v4).
        if re.search(r"/v\d+$", p.path) and suffix.startswith("/v1/"):
            suffix = suffix[3:]
        result = base + "/" + suffix.lstrip("/")
    p = urlsplit(result)
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password or p.query or p.fragment:
        raise ValueError("协议 URL 必须为不含凭证/查询参数/片段的完整 HTTP(S) 地址")
    p.port
    return urlunsplit((p.scheme, p.netloc, p.path, "", ""))


def resolve_protocol(cfg, protocol):
    if protocol not in PROTOCOLS:
        raise ValueError("未知协议：" + str(protocol))
    settings = (cfg.get("protocols") or {}).get(protocol) or {}
    if not isinstance(settings, dict):
        raise ValueError("protocols." + protocol + " 必须为对象")
    base = settings.get("base_url", cfg.get("base_url"))
    legacy_path = cfg.get(protocol + "_path") or (cfg.get("api_path") if protocol == "chat" else None)
    if legacy_path == "auto":
        legacy_path = None
    path = settings.get("path", legacy_path or PROTOCOLS[protocol])
    if path == "auto":
        path = PROTOCOLS[protocol]
    if settings.get("url"):
        url = _url("", settings["url"])
    elif cfg.get(protocol + "_url") and not any(k in settings for k in ("base_url", "path")):
        # Legacy complete endpoint overrides retain their host/path. Explicit
        # central endpoint fields take precedence; auth-only settings do not.
        url = _url("", cfg[protocol + "_url"])
    else:
        # Existing full endpoint URLs are accepted without appending a second path.
        if not settings.get("path") and not cfg.get(protocol + "_path") and str(base).rstrip("/").endswith(PROTOCOLS[protocol].split("/v1", 1)[-1]):
            url = _url("", base)
        else:
            url = _url(base, path)
    mode = settings.get("auth_mode", cfg.get("auth_mode") or cfg.get("auth_header") or "auto")
    if mode == "auto":
        mode = "x-api-key" if protocol == "messages" else "bearer"
    if mode not in ("x-api-key", "api-key", "bearer", "none"):
        raise ValueError("auth_mode 只支持 auto / x-api-key / api-key / bearer / none；不隐式发送双鉴权")
    # Legacy messages-only x-api-key settings do not affect Chat/Responses.
    if "auth_mode" not in settings and protocol != "messages" and mode == "x-api-key":
        mode = "bearer"
    key = settings.get("api_key") or os.environ.get(settings.get("api_key_env") or "") or cfg.get("api_key") or os.environ.get(cfg.get("api_key_env") or "") or ""
    key = str(key).strip()
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    for source in (cfg.get("extra_headers") or {}, settings.get("extra_headers") or {}):
        headers.update(copy.deepcopy(source))
    # Authentication is protocol-owned, never inherited as an accidental second mode.
    headers = {k: v for k, v in headers.items() if k.lower() not in ("authorization", "x-api-key", "api-key", "anthropic-version")}
    if mode == "bearer":
        headers["Authorization"] = "Bearer " + key
    elif mode in ("x-api-key", "api-key"):
        headers[mode] = key
    version = settings.get("version", settings.get("anthropic_version", cfg.get("anthropic_version", "2023-06-01"))) if protocol == "messages" else None
    if version:
        headers["anthropic-version"] = str(version)
    semantics = settings.get("usage_input_semantics", cfg.get("messages_input_tokens_semantics", "uncached")) if protocol == "messages" else "total"
    if semantics not in ("uncached", "total"):
        raise ValueError("usage_input_semantics 只支持 uncached / total，禁止自动猜测")
    return {"url": url, "headers": headers, "auth_mode": mode, "version": version,
            "usage_input_semantics": semantics, "source": settings.get("source") or ("central protocols." + protocol if settings else "legacy/default transport"),
            "usage_source": settings.get("usage_source") or ("Anthropic documented uncached input" if semantics == "uncached" else "explicit channel mapping" if protocol == "messages" else "OpenAI total input")}


def public_config(cfg, protocol):
    return redact(resolve_protocol(cfg, protocol), secrets_of(cfg))


def prepare_payload(cfg, protocol, payload):
    """Explicit probe parameters win over inherited transport defaults."""
    settings = (cfg.get("protocols") or {}).get(protocol) or {}
    result = copy.deepcopy(cfg.get("extra_body") or {})
    result.update(copy.deepcopy(settings.get("extra_body") or {}))
    budget_fields = ("max_tokens", "max_completion_tokens", "max_output_tokens")
    if any(name in payload for name in budget_fields):
        for name in budget_fields:
            result.pop(name, None)
    result.update(copy.deepcopy(payload))
    return result


def evidence_metadata(cfg, script_file):
    """Fingerprint the redacted effective configuration, never the secret value."""
    public = redact({k: v for k, v in cfg.items() if not k.startswith("_")}, secrets_of(cfg))
    files = [Path(script_file), Path(__file__)]
    return {
        "model_id": cfg.get("model_id"),
        "judgement_revision": "protocol-evidence-20261116-v1",
        "configuration_sha256": hashlib.sha256(json.dumps(public, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest(),
        "code_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
        "effective_protocols": {name: public_config(cfg, name) for name in PROTOCOLS},
        "basis": "protocol contracts / explicit thresholds / sourced version expectations; official-run comparison is optional",
    }


def cache_metrics(protocol, usage, input_semantics="uncached", implicit_cache=None):
    """Preserve missing measurements as None; raw usage is always retained."""
    usage = usage if isinstance(usage, dict) else {}
    valid = lambda n: type(n) is int and n >= 0
    incoming, output = usage.get("input_tokens"), usage.get("output_tokens")
    details = usage.get("input_tokens_details")
    details = details if isinstance(details, dict) else {}
    cached = usage.get("cache_read_input_tokens") if protocol == "messages" else details.get("cached_tokens")
    # The default preserves callers outside PCC. PCC opts in explicitly to
    # distinguishing omitted write counters from measured zeroes.
    created = usage.get("cache_creation_input_tokens", 0 if implicit_cache is None else None) if protocol == "messages" and usage else None
    # An omitted write counter is not a measured zero. For a confirmed native
    # implicit-cache contract it is not part of input accounting; preserve the
    # missing counter while still allowing input + cache read as the denominator.
    creation_optional = protocol == "messages" and implicit_cache is True and "cache_creation_input_tokens" not in usage
    accounted_creation = 0 if creation_optional else created
    if protocol == "messages" and input_semantics == "uncached":
        total = sum((incoming, cached, accounted_creation)) if all(valid(n) for n in (incoming, cached, accounted_creation)) else None
    elif input_semantics == "total" or protocol != "messages":
        total = incoming
    else:
        raise ValueError("未知缓存 input 语义")
    result = {"input_tokens": incoming if valid(incoming) else None, "output_tokens": output if valid(output) else None,
            "cache_read_tokens": cached if valid(cached) else None, "cache_creation_tokens": created if valid(created) else None,
            "total_input_tokens": total if valid(total) else None, "input_semantics": input_semantics if protocol == "messages" else "total",
            "raw_usage": copy.deepcopy(usage)}
    if implicit_cache is not None:
        result["cache_creation_optional"] = creation_optional
    return result
