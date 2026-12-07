#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""所有套件共用的通道加载器（标准库 + pyyaml）。

唯一通道清单为项目根 channels.yaml，所有启用通道在每个套件中可见。
旧 suites/exclude 不再筛选；旧 aliases 只增加 CLI 别名，不替换规范 ID。
中央 protocols.chat/messages/responses 统一协议接入；旧 overrides 保留测试特例。
中央同名通道优先，避免旧本地配置使修改失效；兼容未迁移的独立配置。
运行 channel_manager.py --apply 可备份并将本地通道迁入中央文件。
阈值/轮数/样本量仍由套件 config.yaml 管理，运行必须手动指定通道。
BENCH_CHANNELS_FILE 可指定独立通道文件；none 用于隔离的本地自测。
CLI 仅输出脱敏信息：python _shared_channels.py [suite]
"""
from __future__ import annotations

import copy
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

CHANNELS_FILE_NAME = "channels.yaml"
CONFIG_DIR_NAME = "config"
ENV_FILE = "BENCH_CHANNELS_FILE"

# 套件 id（channels.yaml 里 suites / exclude / overrides / aliases 用的名字）及可接受的别名
SUITES: Dict[str, Dict[str, Any]] = {
    "admission":      {"folder": "admission_bench",          "title": "标准准入测试",       "aka": ["admit"]},
    "apv":            {"folder": "agent_provider_verifier_bench", "title": "Agent 工具调用验证 APV", "aka": ["agent_provider_verifier", "agent_vendor_verifier"]},
    "deepseek":       {"folder": "deepseek_bench",           "title": "DeepSeek V4 专项",  "aka": ["deepseek_v4_pro", "deepseek_v4_1_flash"]},
    "eai":            {"folder": "endpoint_accuracy_bench",  "title": "端点准确率指数 EAI", "aka": ["endpoint_accuracy", "aa_eai"]},
    "glm":            {"folder": "glm_bench",                "title": "GLM-5.3 专项",      "aka": ["glm_5_3", "glm_5_3_flash"]},
    "gpqa":           {"folder": "gpqa_bench",               "title": "GPQA 科学推理",      "aka": ["gpqa_diamond"]},
    "kimi":           {"folder": "kimi_bench",               "title": "Kimi K3/K3.1 专项", "aka": ["kimi_k3", "kimi_k3_1"]},
    "mimo":           {"folder": "mimo_bench",               "title": "MiMo-V2.6-Pro 专项", "aka": ["mimo_v2_6_pro", "mimo_v2_6"]},
    "mimo_official":  {"folder": "mimo_bench",               "title": "MiMo 官方测试用例",  "aka": ["mimo-official"],
                       "inherit": "mimo",
                       "inherit_fields": ["channel_name", "extra_headers", "verify_ssl", "chat_path", "request_timeout_s"]},
    "kvv":            {"folder": "kimi_vendor_verifier_bench", "title": "Kimi 厂商验证 KVV", "aka": ["kimi_vendor_verifier", "kimi_kvv"]},
    "long_context":   {"folder": "long_context_cache_bench", "title": "长上下文与缓存",     "aka": ["lcc", "long_context_cache"]},
    "protocol_cache": {"folder": "protocol_cache_bench",     "title": "协议兼容与缓存",     "aka": ["pcc"]},
    "cache_ttl":      {"folder": "protocol_cache_bench",     "title": "缓存TTL测试",        "aka": ["ttl", "cache_ttl_lifetime"],
                       "inherit": "protocol_cache",
                       "inherit_fields": ["protocols", "extra_headers", "extra_body", "auth_mode",
                                          "anthropic_version", "cache_provider", "cache_ttl_max_output_tokens",
                                          "cache_validation_max_output_tokens", "request_timeout_s",
                                          "messages_path", "responses_path"]},
    "qps":            {"folder": "qps_bench",                "title": "性能压测",           "aka": ["bench", "qps_video"]},
    # sla 保留 qps 旧连接字段的继承；所有通道仍全局可见，overrides.sla 优先。
    "sla":            {"folder": "latency_sla_bench",        "title": "分档延迟 SLA",       "aka": ["latency_sla"],
                       "inherit": "qps",
                       "inherit_fields": ["base_url", "api_path", "extra_headers", "extra_body", "thinking_off_body",
                                          "thinking_on_body", "verify_ssl", "expected_status", "test.thinking"]},
    # cca（高并发与前缀缓存验收）继承 qps 连接字段；所有通道仍全局可见，overrides.cca 优先。
    "cca":            {"folder": "concurrency_cache_bench",  "title": "高并发与缓存验收",    "aka": ["concurrency_cache", "perf_accept", "customer_perf"],
                       "inherit": "qps",
                       "inherit_fields": ["base_url", "api_path", "extra_headers", "extra_body", "thinking_off_body",
                                          "thinking_on_body", "verify_ssl", "expected_status", "test.thinking"]},
    "thinking_param": {"folder": "thinking_param_bench",     "title": "协议思考与参数",     "aka": ["tpb"]},
    # kvb 保留 kimi 旧连接字段的继承，不继承旧测试 extra_body/thinking，以免干扰兼容探针。
    "kvb":            {"folder": "kimi_k3_vendor_baseline_bench", "title": "厂商兼容与性能综合核验",
                       "aka": ["vendor_compat_perf", "kimi_k3_vendor_baseline", "kimi_baseline"],
                       "inherit": "kimi",
                       "inherit_fields": ["channel_name", "extra_headers", "verify_ssl"]},
}

# 公共层（所有套件通用）字段；其余字段请写到 overrides.<套件> 下
CORE_FIELDS = ("channel_name", "base_url", "api_key", "model_id", "baseline_model", "protocols",
               "extra_headers", "extra_body", "verify_ssl", "request_timeout_s",
               "family", "vendor_profile", "thinking_off_body", "thinking_on_body",
               "max_context_tokens", "supports_thinking", "type", "tags", "limits",
               "usage_input_semantics", "capabilities", "verified_contract", "profile_model")
META_FIELDS = ("suites", "exclude", "aliases", "overrides", "enabled", "note", "api_key_env")

# base_url 规范方式：
#   root ：base_url + 路径字段（默认 /v1/...）。base_url 以 /v1 结尾时去掉 /v1；以 /v3 等结尾（如火山 /api/v3）时，
#          把未显式设置的路径字段的 /v1 前缀去掉（.../api/v3 + /chat/completions）。
#   v1   ：长上下文套件、KVV：base_url 不以 /v数字 结尾时补 /v1（它对带路径的 base_url 不会自动补 /v1）。
#   asis ：套件自己能处理带/不带 /v1（协议缓存、协议思考），原样传入。
SUITE_RULES: Dict[str, Dict[str, Any]] = {
    "admission":      {"base": "root", "paths": {"api_path": "/v1/chat/completions"}},
    "qps":            {"base": "root", "paths": {"api_path": "/v1/chat/completions"}},
    "sla":            {"base": "root", "paths": {"api_path": "/v1/chat/completions"}},
    "cca":            {"base": "root", "paths": {"api_path": "/v1/chat/completions"}},
    "kvb":            {"base": "root", "paths": {"api_path": "/v1/chat/completions"}},
    "deepseek":       {"base": "root", "paths": {"chat_path": "/v1/chat/completions"}},
    "kimi":           {"base": "root", "paths": {"chat_path": "/v1/chat/completions"}},
    "mimo":           {"base": "root", "paths": {"chat_path": "/v1/chat/completions"}},
    "mimo_official":  {"base": "root", "paths": {"chat_path": "/v1/chat/completions"}},
    "glm":            {"base": "root", "paths": {"chat_path": "/v1/chat/completions",
                                                 "responses_path": "/v1/responses",
                                                 "messages_path": "/v1/messages"}},
    "gpqa":           {"base": "root", "paths": {"chat_path": "/v1/chat/completions"}},
    "apv":            {"base": "root", "paths": {"chat_path": "/v1/chat/completions"}},
    "eai":            {"base": "root", "paths": {"chat_path": "/v1/chat/completions"}},
    "long_context":   {"base": "v1",   "paths": {}},
    "kvv":            {"base": "v1",   "paths": {}},
    "protocol_cache": {"base": "asis", "paths": {}},
    "cache_ttl":      {"base": "asis", "paths": {}},
    "thinking_param": {"base": "asis", "paths": {}},
}

_VN = re.compile(r"/v\d+$")
_warned: set = set()
_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}

# 最近一次 merge_into 的结果说明（启动器用来显示“来源”）
LAST_INFO: Dict[str, Any] = {"file": None, "sources": {}, "shared_keys": {}}


def _warn(msg: str) -> None:
    if msg in _warned:
        return
    _warned.add(msg)
    try:
        print(f"[channels.yaml] {msg}", file=sys.stderr)
    except Exception:
        pass


def canon_suite(name: Any) -> Optional[str]:
    s = str(name or "").strip().lower()
    if not s:
        return None
    for sid, info in SUITES.items():
        if s == sid or s == info["folder"] or s in info["aka"]:
            return sid
    return None


def _suite_set(v: Any, where: str) -> Optional[set]:
    if v is None:
        return None
    if isinstance(v, str):
        v = [x for x in re.split(r"[,\s，]+", v) if x]
    if not isinstance(v, (list, tuple)):
        _warn(f"{where} 应为列表，例如 [admission, qps]，已忽略")
        return None
    out = set()
    for x in v:
        c = canon_suite(x)
        if c:
            out.add(c)
        else:
            _warn(f"{where} 里的 {x!r} 不是已知套件 id（可用：{', '.join(SUITES)}），已忽略")
    return out


def _suite_map(v: Any, where: str) -> Dict[str, Any]:
    if v is None:
        return {}
    if not isinstance(v, dict):
        _warn(f"{where} 应为映射（套件id: ...），已忽略")
        return {}
    out: Dict[str, Any] = {}
    for k, val in v.items():
        c = canon_suite(k)
        if c:
            out[c] = val
        else:
            _warn(f"{where} 里的 {k!r} 不是已知套件 id（可用：{', '.join(SUITES)}），已忽略")
    return out


def deep_merge(a: Dict[str, Any], b: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(a or {})
    for k, v in (b or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _pick(d: Any, fields: List[str]) -> Dict[str, Any]:
    """从映射 d 里按字段名挑出子集，支持点号路径（如 test.thinking）。"""
    out: Dict[str, Any] = {}
    if not isinstance(d, dict):
        return out
    for f in fields or []:
        parts = str(f).split(".")
        cur: Any = d
        for p in parts:
            if not isinstance(cur, dict) or p not in cur:
                cur = None
                break
            cur = cur[p]
        if cur is None:
            continue
        tgt = out
        for p in parts[:-1]:
            tgt = tgt.setdefault(p, {})
        tgt[parts[-1]] = copy.deepcopy(cur)
    return out


# ---------------------------------------------------------------------------
# 查找与读取
# ---------------------------------------------------------------------------
def _walk_up(start: Optional[str], levels: int = 4) -> Optional[str]:
    if not start:
        return None
    d = os.path.abspath(start)
    if os.path.isfile(d):
        d = os.path.dirname(d)
    for _ in range(levels):
        for candidate in (
            os.path.join(d, CONFIG_DIR_NAME, CHANNELS_FILE_NAME),
            os.path.join(d, CHANNELS_FILE_NAME),
        ):
            if os.path.isfile(candidate):
                return candidate
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def find_channels_file(config_path: Optional[str] = None, script_path: Optional[str] = None) -> Optional[str]:
    env = os.environ.get(ENV_FILE)
    if env is not None and env.strip():
        e = env.strip()
        if e.lower() in ("none", "off", "0", "false", "no"):
            return None
        e = os.path.abspath(os.path.expanduser(e))
        if not os.path.isfile(e):
            raise SystemExit(f"[channels.yaml] 环境变量 {ENV_FILE} 指向的文件不存在：{e}")
        return e
    return _walk_up(config_path) or _walk_up(script_path) or _walk_up(os.path.dirname(os.path.abspath(__file__)), 2)


def load_channels_file(path: str) -> Dict[str, Any]:
    """读取 channels.yaml（按修改时间缓存）。格式错误时直接报错退出，避免悄悄丢通道。"""
    path = os.path.abspath(path)
    mt = os.path.getmtime(path)
    hit = _cache.get(path)
    if hit and hit[0] == mt:
        return hit[1]
    try:
        import yaml  # type: ignore
    except ImportError:
        raise SystemExit("[channels.yaml] 需要 pyyaml 才能读取公共通道文件：pip install pyyaml（或用 uv run --with pyyaml）")
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            doc = yaml.safe_load(f) or {}
    except Exception as e:  # noqa: BLE001
        raise SystemExit(f"[channels.yaml] 解析失败（{path}）：{type(e).__name__}: {e}")
    if not isinstance(doc, dict):
        raise SystemExit(f"[channels.yaml] 顶层应为键值对，且包含 channels:（{path}）")
    chans = doc.get("channels")
    if chans is None:
        chans = {}
    if not isinstance(chans, dict):
        raise SystemExit(f"[channels.yaml] channels: 下应为“通道键: 通道配置”的映射（{path}）")
    doc["channels"] = chans
    _cache[path] = (mt, doc)
    return doc


# ---------------------------------------------------------------------------
# 规范化与合并
# ---------------------------------------------------------------------------
def _normalize_base(sid: str, ch: Dict[str, Any], ov: Dict[str, Any], suite_defaults: Dict[str, Any]) -> Dict[str, Any]:
    """按套件拼接习惯规范 base_url（overrides 里写了 base_url 时不调用）。"""
    rule = SUITE_RULES.get(sid) or {"base": "asis", "paths": {}}
    base = ch.get("base_url")
    if not isinstance(base, str) or not base.strip():
        return ch
    b = base.strip().rstrip("/")
    try:
        from urllib.parse import urlsplit
        path = urlsplit(b).path
    except Exception:  # noqa: BLE001
        path = ""
    if rule["base"] == "root":
        fields = rule["paths"]
        if any(f in ov for f in fields):
            return ch                                    # 已显式写了路径，完全按所写
        eff = {f: str((suite_defaults or {}).get(f) or d) for f, d in fields.items()}
        if b.endswith("/v1") and all(v.startswith("/v1/") for v in eff.values()):
            ch["base_url"] = b[:-3]                      # .../v1 + /v1/chat/completions 会重复，去掉 base 的 /v1
        elif _VN.search(path) and not b.endswith("/v1"):
            for f, v in eff.items():                     # 如火山 .../api/v3：路径去掉 /v1 前缀
                if v.startswith("/v1/"):
                    ch[f] = v[3:]
    elif rule["base"] == "v1":
        if "endpoint" in ov or b.endswith("/chat/completions"):
            return ch
        if not _VN.search(path):
            ch["base_url"] = b + "/v1"
    return ch


def suite_channels(doc: Dict[str, Any], sid: str, suite_defaults: Optional[Dict[str, Any]] = None
                   ) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
    """返回 (该套件可见的公共通道 {套件内通道名: 配置}, {套件内通道名: channels.yaml 里的键})。"""
    out: Dict[str, Dict[str, Any]] = {}
    origin: Dict[str, str] = {}
    for key, ch in (doc.get("channels") or {}).items():
        key = str(key)
        if not isinstance(ch, dict):
            _warn(f"通道 {key} 的内容不是映射，已忽略")
            continue
        if ch.get("enabled") is False:
            continue
        where = f"channels.{key}"
        aliases = _suite_map(ch.get("aliases"), where + ".aliases")
        overrides = _suite_map(ch.get("overrides"), where + ".overrides")
        parent = (SUITES.get(sid) or {}).get("inherit")
        # Visibility is global. Legacy suites/exclude only remain readable for
        # migration; neither may silently hide a configured channel anymore.
        for k in ch:
            if k not in CORE_FIELDS and k not in META_FIELDS:
                _warn(f"{where}.{k} 不是公共字段（公共字段只有 {', '.join(CORE_FIELDS)}），已忽略；"
                      f"套件专属字段请写在 overrides.<套件id> 下")
        d = {k: copy.deepcopy(ch[k]) for k in CORE_FIELDS if k in ch}
        if not d.get("api_key") and ch.get("api_key_env"):
            d["api_key"] = os.environ.get(str(ch["api_key_env"]), "")
        if isinstance(d.get("api_key"), str):
            d["api_key"] = d["api_key"].strip()
        ov = overrides.get(sid) or {}
        if not isinstance(ov, dict):
            _warn(f"{where}.overrides.{sid} 应为映射，已忽略")
            ov = {}
        if parent:
            ov = deep_merge(_pick(overrides.get(parent), SUITES[sid].get("inherit_fields") or []), ov)
        if "base_url" not in ov:
            d = _normalize_base(sid, d, ov, suite_defaults or {})
        d = deep_merge(d, ov)
        d = _apply_protocol_connection(d, sid)
        out[key] = d
        origin[key] = key
    # Canonical IDs are identical in every suite. Old CLI names remain aliases,
    # never replacements, and cannot shadow a canonical channel.
    for key, ch in (doc.get("channels") or {}).items():
        key = str(key)
        if key not in out or not isinstance(ch, dict):
            continue
        aliases = _suite_map(ch.get("aliases"), f"channels.{key}.aliases")
        parent = (SUITES.get(sid) or {}).get("inherit")
        alias = aliases.get(sid) or (aliases.get(parent) if parent else None)
        if alias and str(alias) != key and str(alias) not in out:
            out[str(alias)] = dict(out[key], _alias_of=key)
            origin[str(alias)] = key
    return out, origin


def _apply_protocol_connection(ch: Dict[str, Any], sid: str) -> Dict[str, Any]:
    """Adapt one protocol endpoint to existing runner path conventions.

    Protocol-aware multi-protocol runners consume ``protocols`` directly. A
    single Chat endpoint can thus be configured once for every Chat runner.
    """
    from urllib.parse import urlsplit, urlunsplit
    protocols = ch.get("protocols") or {}
    chat = protocols.get("chat") or {}
    if not isinstance(chat, dict) or not chat or sid in ("glm", "protocol_cache", "cache_ttl"):
        return ch
    from _protocol_config import resolve_protocol
    url = resolve_protocol(ch, "chat")["url"]
    p = urlsplit(str(url))
    if p.scheme not in ("http", "https") or not p.netloc or p.username or p.password or p.query or p.fragment:
        raise SystemExit("[channels.yaml] protocols.chat.url 必须是无查询/片段的完整 HTTP(S) 接口地址")
    out = copy.deepcopy(ch)
    if sid in ("kvv", "long_context"):
        if not p.path.endswith("/chat/completions"):
            raise SystemExit(f"[channels.yaml] {sid} 需要以 /chat/completions 结尾的 Chat endpoint")
        out["base_url"] = str(url)[:-len("/chat/completions")]
        out["endpoint"] = "/chat/completions"
    else:
        out["base_url"] = urlunsplit((p.scheme, p.netloc, "", "", ""))
        out["chat_path"] = p.path
        out["api_path"] = p.path
    return out


def merge_into(raw: Any, suite_id: str, config_path: Optional[str] = None, script_path: Optional[str] = None) -> Any:
    """把公共通道合并进套件 config.yaml 的解析结果 raw（返回新的 raw，不改动传入对象）。"""
    sid = canon_suite(suite_id) or suite_id
    LAST_INFO.update({"file": None, "sources": {}, "shared_keys": {}})
    if not isinstance(raw, dict):
        return raw
    path = find_channels_file(config_path, script_path)
    local = raw.get("channels") if isinstance(raw.get("channels"), dict) else {}
    if not path:
        LAST_INFO["sources"] = {str(k): "local" for k in local}
        return raw
    doc = load_channels_file(path)
    shared, origin = suite_channels(doc, sid, raw.get("defaults") if isinstance(raw.get("defaults"), dict) else {})
    merged: Dict[str, Any] = {}
    sources: Dict[str, str] = {}
    for k, v in shared.items():
        merged[k] = v
        sources[k] = "shared"
    for k, v in local.items():
        # Legacy standalone/mock configs remain supported. Real channels in
        # the central file always win, so editing that file updates all suites.
        if k in shared:
            continue
        sources[str(k)] = "local_override" if k in merged else "local"
        merged[k] = v
    new = dict(raw)
    new["channels"] = merged
    LAST_INFO.update({"file": path, "sources": sources,
                      "shared_keys": {k: origin[k] for k in shared if sources.get(k) == "shared"}})
    return new


SOURCE_LABEL = {"shared": "公共", "local": "本套件", "local_override": "本套件(覆盖公共)"}


# ---------------------------------------------------------------------------
# 命令行：查看各套件实际可用的通道（不显示密钥）
# ---------------------------------------------------------------------------
def _mask(k: Any) -> str:
    k = str(k or "")
    if not k:
        return "（空）"
    return k[:4] + "***" + k[-4:] if len(k) > 8 else "***"


def _cli(argv: List[str]) -> int:
    root = os.path.dirname(os.path.abspath(__file__))
    want = [canon_suite(a) for a in argv] or list(SUITES)
    if None in want:
        print("用法：python _shared_channels.py [套件id ...]，套件id：" + ", ".join(SUITES))
        return 2
    try:
        import yaml  # type: ignore
    except ImportError:
        print("需要 pyyaml：pip install pyyaml")
        return 2
    first = True
    for sid in want:
        folder = SUITES[sid]["folder"]
        cfg = os.path.join(root, folder, "config.yaml")
        raw: Dict[str, Any] = {}
        if os.path.isfile(cfg):
            with open(cfg, "r", encoding="utf-8-sig") as f:
                raw = yaml.safe_load(f) or {}
        merged = merge_into(raw, sid, cfg if os.path.isfile(cfg) else os.path.join(root, folder, "x"))
        if first:
            print(f"公共通道文件：{LAST_INFO['file'] or '（未找到 channels.yaml，仅本套件通道）'}")
            first = False
        chans = (merged or {}).get("channels") or {}
        print(f"\n== {sid}（{folder}）共 {len(chans)} 个通道，default_channel（仅记录，运行时不再自动使用）{raw.get('default_channel') or '-'}")
        for k, ch in chans.items():
            ch = ch or {}
            src = SOURCE_LABEL.get(LAST_INFO["sources"].get(str(k), "local"), "")
            sk = LAST_INFO["shared_keys"].get(str(k))
            alias = f"（channels.yaml 键：{sk}）" if sk and sk != k else ""
            print(f"  [{src}] {k}{alias} | {ch.get('channel_name') or '-'} | {ch.get('model_id') or '-'} | "
                  f"{ch.get('base_url') or '-'} | key {_mask(ch.get('api_key'))}")
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
