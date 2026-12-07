#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""缓存 TTL 测试（cache_ttl_bench · 9 个短时写入回读/参数校验节点 + 真实时效验证入口）。

由原 protocol_cache_bench (pcc.py) 最后 9 个 TTL 节点剥离独立而成，并融合真实时效验证模式：
  1. msg_cache_ttl              🧪 Messages TTL 写入与回读（非流式）
  2. msg_cache_ttl_stream       🧪 Messages 流式 TTL 写入与回读
  3. resp_cache_ttl             🧪 Responses TTL 写入与回读（非流式）
  4. resp_cache_ttl_stream      🧪 Responses 流式 TTL 写入与回读
  5. chat_cache_ttl             🧪 Chat TTL 写入与回读（非流式）
  6. chat_cache_ttl_stream      🧪 Chat 流式 TTL 写入与回读
  7. msg_cache_ttl_validation   🚫 Messages 缓存非法参数校验
  8. resp_cache_ttl_validation  🚫 Responses 缓存非法参数校验
  9. chat_cache_ttl_validation  🚫 Chat 缓存非法参数校验

所有执行参数、协议控制字段与判定规则均由 config/protocol_thinking_config.yaml [cache_ttl] 统一管理，
默认对所有通道开放（不受厂商限制），报告输出至 reports/Cache TTL Tests_缓存TTL测试/。
"""
from __future__ import annotations

import sys as _ev_sys
from pathlib import Path as _EvPath

_ev_sys.path.insert(0, str(_EvPath(__file__).resolve().parent.parent))
import _protocol_config as PC
import _protocol_thinking_config as PTC
import _response_evidence as EV
import _suite_evidence as SE
from _report_paths import register_report, report_root

import argparse
import datetime
import json
import math
import os
import sys

if __package__:
    from . import pcc
    from . import pcc_cache_ttl
    from . import pcc_cache_validation
    from . import pcc_profiles as PROFILES
    from . import ttl_lifetime
    from .pcc_runtime import RunProgress, timing_summary
    from .pcc_transport import Transport
else:
    import pcc
    import pcc_cache_ttl
    import pcc_cache_validation
    import pcc_profiles as PROFILES
    import ttl_lifetime
    from pcc_runtime import RunProgress, timing_summary
    from pcc_transport import Transport

VERSION = "1.0.0"
HERE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------------------
# 一、9 个独立缓存 TTL 与非法参数校验节点（顶层字面量，供启动器静态 AST 读取）
# ---------------------------------------------------------------------------
NODES = {
    "msg_cache_ttl": {
        "id": "protocol_messages_cache_ttl",
        "protocol": "messages",
        "kind": "cache_ttl",
        "stream": False,
        "icon": "🧪",
        "title": "Messages TTL 写入与回读",
        "report_status": "独立 TTL 套件",
    },
    "msg_cache_ttl_stream": {
        "id": "protocol_messages_cache_ttl_stream",
        "protocol": "messages",
        "kind": "cache_ttl",
        "stream": True,
        "icon": "🧪",
        "title": "Messages 流式 TTL 写入与回读",
        "report_status": "独立 TTL 套件",
    },
    "resp_cache_ttl": {
        "id": "protocol_responses_cache_ttl",
        "protocol": "responses",
        "kind": "cache_ttl",
        "stream": False,
        "icon": "🧪",
        "title": "Responses TTL 写入与回读",
        "report_status": "独立 TTL 套件",
    },
    "resp_cache_ttl_stream": {
        "id": "protocol_responses_cache_ttl_stream",
        "protocol": "responses",
        "kind": "cache_ttl",
        "stream": True,
        "icon": "🧪",
        "title": "Responses 流式 TTL 写入与回读",
        "report_status": "独立 TTL 套件",
    },
    "chat_cache_ttl": {
        "id": "protocol_chat_cache_ttl",
        "protocol": "chat",
        "kind": "cache_ttl",
        "stream": False,
        "icon": "🧪",
        "title": "Chat TTL 写入与回读",
        "report_status": "独立 TTL 套件",
    },
    "chat_cache_ttl_stream": {
        "id": "protocol_chat_cache_ttl_stream",
        "protocol": "chat",
        "kind": "cache_ttl",
        "stream": True,
        "icon": "🧪",
        "title": "Chat 流式 TTL 写入与回读",
        "report_status": "独立 TTL 套件",
    },
    "msg_cache_ttl_validation": {
        "id": "protocol_messages_cache_ttl_validation",
        "protocol": "messages",
        "kind": "cache_validation",
        "stream": False,
        "icon": "🚫",
        "title": "Messages 缓存非法参数校验",
        "report_status": "独立 TTL 套件",
    },
    "resp_cache_ttl_validation": {
        "id": "protocol_responses_cache_ttl_validation",
        "protocol": "responses",
        "kind": "cache_validation",
        "stream": False,
        "icon": "🚫",
        "title": "Responses 缓存非法参数校验",
        "report_status": "独立 TTL 套件",
    },
    "chat_cache_ttl_validation": {
        "id": "protocol_chat_cache_ttl_validation",
        "protocol": "chat",
        "kind": "cache_validation",
        "stream": False,
        "icon": "🚫",
        "title": "Chat 缓存非法参数校验",
        "report_status": "独立 TTL 套件",
    },
}
NODE_KEYS = list(NODES)
ALL_CASE_KEYS = list(pcc.TTL_CASE_KEYS)
ConfigError = pcc.ConfigError


def load_config(path, channel, need_key=True, cache_provider=None):
    """Load cache_ttl config from unified config/protocol_thinking_config.yaml or legacy config.yaml."""
    cfg = pcc.load_config(
        path,
        channel,
        need_key=need_key,
        strict=False,
        cache_provider=cache_provider,
        section="cache_ttl",
    )
    if cfg.get("enforce_vendor_restriction") is None:
        cfg["enforce_vendor_restriction"] = False
    return cfg


def print_list():
    print("缓存 TTL 测试 · 9 个短时探针节点（--nodes 短键/原用例 ID/序号）与用例（--cases）：")
    for i, (key, node) in enumerate(NODES.items(), 1):
        label = (
            "每 TTL 档位 写入+短时回读（不验证真实过期）"
            if node["kind"] == "cache_ttl"
            else "合法对照 + 非法类型/模式 + （可选 1h 对照）+ 非法 TTL，共 3–4 次请求"
        )
        print(f"{i}. {key:<28} {node['icon']} {node['title']} [{node['id']}] {label}")
        for mode in pcc.node_modes(node, pcc.DEFAULTS, key):
            print(f"      - {pcc.case_key(node, mode):<30} {pcc.MODE_LABEL[mode]}")
    print("\n模式说明：")
    print("  --mode short    （默认）执行上述 9 个短时写读与非法参数校验节点")
    print("  --mode lifetime         委托 ttl_lifetime.py 执行真实 5m / 1h 存活、过期与续期验证")
    print("规则与参数统一由 config/protocol_thinking_config.yaml [cache_ttl] 管理。")


def resolve_nodes(spec, cfg=None):
    cfg = cfg or {}
    if not spec:
        if cfg.get("_enabled_nodes") is not None:
            return [k for k in cfg["_enabled_nodes"] if k in NODES]
        return list(NODE_KEYS)
    out = []
    for part in [x.strip() for x in spec.split(",") if x.strip()]:
        if part == "all":
            return list(NODE_KEYS)
        if part in NODES:
            k = part
        elif part.isdigit() and 1 <= int(part) <= len(NODE_KEYS):
            k = NODE_KEYS[int(part) - 1]
        else:
            k = next((x for x, n in NODES.items() if n["id"] == part), None)
        if not k:
            raise ConfigError(f"未知 TTL 节点 {part!r}，可选: {NODE_KEYS}（或原用例 ID / 序号 1-{len(NODE_KEYS)}）")
        if k not in out:
            out.append(k)
    return [k for k in NODE_KEYS if k in out]


def validate_nodes(cfg, nodes):
    """Validate optional vendor restriction (disabled by default in unified config)."""
    if cfg.get("enforce_vendor_restriction") is True:
        allowed, reason = pcc_cache_ttl._vendor_allowed(pcc, cfg)
        if not allowed:
            raise ConfigError(reason)


def _forward_lifetime(args):
    lt_argv = ["-c", args.config]
    if args.channel:
        lt_argv += ["--channel", args.channel]
    if args.cache_provider:
        lt_argv += ["--cache-provider", args.cache_provider]
    if args.vendor_profile:
        lt_argv += ["--vendor-profile", args.vendor_profile]
    if args.request_timeout is not None:
        lt_argv += ["--request-timeout", str(args.request_timeout)]
    if args.require_headers:
        lt_argv.append("--require-headers")
    if args.allow_missing_headers:
        lt_argv.append("--allow-missing-headers")
    if args.dry_run:
        lt_argv.append("--dry-run")
    if args.list:
        lt_argv.append("--list")
    if args.out_dir:
        lt_argv += ["--out-dir", args.out_dir]
    return ttl_lifetime.main(lt_argv)


def main(argv=None):
    default_cfg = PTC.resolve_default_config(__file__, os.path.join(HERE, "config.yaml"))
    ap = argparse.ArgumentParser(
        description="缓存 TTL 测试（9 个短时写入回读/参数校验节点 + 真实时效验证入口）"
    )
    ap.add_argument("-c", "--config", default=default_cfg)
    ap.add_argument("--channel", default=None, help="通道键（config/channels.yaml 的 channels 下），必填")
    ap.add_argument("--mode", choices=("short", "lifetime"), default="short",
                    help="运行模式：short（默认，9 个短时写读与参数校验节点）| lifetime（真实 5m/1h 存活与过期验证）")
    ap.add_argument("--nodes", default=None, help="逗号分隔 TTL 节点短键，默认按配置文件 enabled_nodes（全部 9 节点）")
    ap.add_argument("--cases", default=None, help="逗号分隔用例键（--list 查看），如 msg_ttl_5m,chat_invalid_cache_ttl")
    ap.add_argument("--list", action="store_true", help="列出全部 9 个节点与用例后退出（不读配置、不联网）")
    ap.add_argument("--dry-run", action="store_true", help="只打印将发送的请求（URL/脱敏请求头/请求体），不联网、不生成报告")
    ap.add_argument("--request-timeout", type=float, help="临时覆盖本轮所有请求的总时限（秒），优先于配置文件")
    ap.add_argument("--max-consecutive-errors", type=int, help="临时覆盖每协议连续运行错误停止阈值，0 禁用")
    ap.add_argument("--require-headers", "--cache-require-headers", dest="require_headers", action="store_true",
                    help="临时覆盖：强制要求返回 Msh 5m/1h 分档响应头（缺头判 FAIL）")
    ap.add_argument("--allow-missing-headers", action="store_true",
                    help="临时覆盖：允许缺少 Msh 分档响应头（缺头记证据不足，已返回头仍验一致性）")
    ap.add_argument("--require-field-name", "--cache-require-field-name", dest="require_field_name", action="store_true",
                    help="临时覆盖：非法参数校验要求错误明确指出具体字段名（缺字段名判 FAIL）")
    ap.add_argument("--cache-provider", choices=PROFILES.PROVIDERS, help="可选覆盖缓存提供方标签（默认 auto）")
    ap.add_argument("--vendor-profile", choices=("auto", "kimi", "glm", "deepseek", "mimo", "generic"), default=None,
                    help="可选覆盖厂商缓存适配档位：auto（默认按通道自动识别）| kimi（显式 5m/1h TTL）| glm / deepseek / mimo / generic（隐式缓存留存）")
    ap.add_argument("--out-dir", default=None, help="报告根目录，默认统一 reports/Cache TTL Tests_缓存TTL测试/")
    ap.add_argument("--version", action="version", version=VERSION)
    args = ap.parse_args(argv)

    if args.mode == "lifetime":
        return _forward_lifetime(args)
    if args.list:
        print_list()
        return 0
    if args.require_headers and args.allow_missing_headers:
        print("配置/参数错误：--require-headers 与 --allow-missing-headers 不能同时使用", file=sys.stderr)
        return 2

    try:
        case_filter = set(x.strip() for x in args.cases.split(",") if x.strip()) if args.cases else None
        if case_filter:
            bad = case_filter - set(ALL_CASE_KEYS)
            if bad:
                raise ConfigError(f"未知 TTL 用例 {sorted(bad)}，可选: {ALL_CASE_KEYS}")
        cfg = load_config(args.config, args.channel, need_key=not args.dry_run, cache_provider=args.cache_provider)
        if args.vendor_profile:
            cfg["ttl_vendor_profile"] = args.vendor_profile
        if args.request_timeout is not None:
            if not math.isfinite(args.request_timeout) or args.request_timeout <= 0:
                raise ConfigError("--request-timeout 必须为正数（秒）")
            cfg["runtime_request_timeout_s"] = args.request_timeout
        if args.max_consecutive_errors is not None:
            if args.max_consecutive_errors < 0:
                raise ConfigError("--max-consecutive-errors 必须大于等于 0")
            cfg["max_consecutive_errors"] = args.max_consecutive_errors
        if args.require_headers:
            cfg["cache_ttl_require_headers"] = True
            cfg["_cli_require_headers"] = True
        if args.allow_missing_headers:
            cfg["cache_ttl_require_headers"] = False
            cfg["_cli_allow_missing_headers"] = True
        if args.require_field_name:
            cfg["cache_validation_require_field_name"] = True
            cfg["_cli_require_field_name"] = True
        nodes = resolve_nodes(args.nodes, cfg)
        if case_filter and not args.nodes:
            nodes = [
                k for k in NODE_KEYS
                if any(pcc.case_key(NODES[k], m) in case_filter for m in pcc.node_modes(NODES[k], cfg, k))
            ]
        validate_nodes(cfg, nodes)
    except (ConfigError, OSError) as exc:
        print(f"配置/参数错误：{exc}", file=sys.stderr)
        return 2

    plan = []
    for n in nodes:
        modes = [m for m in pcc.node_modes(NODES[n], cfg, n) if not case_filter or pcc.case_key(NODES[n], m) in case_filter]
        if modes and NODES[n]["kind"] == "cache_validation":
            nrules = PTC.node_rules(cfg, n)
            req_ctrl = bool(nrules.get("require_valid_control", True))
            inc_1h = bool(nrules.get("include_1h_control", False))
            modes = pcc_cache_validation.ordered_modes(
                NODES[n]["protocol"], modes, require_control=req_ctrl, include_1h_control=inc_1h
            )
        if modes:
            plan.append((n, modes))
    if not plan:
        print("--nodes / --cases 过滤后没有可执行的 TTL 用例", file=sys.stderr)
        return 2

    key = cfg["api_key"]
    vkey, vprof = pcc_cache_ttl.resolve_vendor_profile(pcc, cfg)
    cmode = vprof.get("cache_mode", "explicit_ttl")
    print(f"缓存 TTL 测试 | channel={cfg['_channel_key']} ({cfg['channel_name']}) model={cfg['model_id']} key={pcc.mask(key)}")
    print(f"配置文件: {cfg.get('_config_path')}")
    print(f"厂商适配档位: {vprof.get('label', vkey)} [vendor={vkey}, cache_mode={cmode}]")
    if vprof.get("note"):
        print(f"适配说明: {vprof['note']}")
    print(" | ".join(
        f"{protocol}: {pcc.endpoint(cfg, protocol)}"
        for protocol in dict.fromkeys(NODES[n]["protocol"] for n, _ in plan)
    ))
    raw_v_hdr = vprof.get("headers_check_mode")
    v_hdr_label = "off" if (raw_v_hdr is False or vprof.get("cache_mode") == "implicit_retention") else raw_v_hdr
    hdr_mode = (
        "enforce(CLI)" if cfg.get("_cli_require_headers")
        else "info(CLI)" if cfg.get("_cli_allow_missing_headers")
        else (v_hdr_label or f"{cfg.get('default_headers_check_mode', 'info')}(Chat=enforce)")
    )
    fld_mode = (
        "enforce(CLI)" if cfg.get("_cli_require_field_name")
        else cfg.get("default_field_name_check_mode", "warn")
    )
    eff_ttls = vprof.get("ttl_values") or cfg["cache_ttl_values"]
    print(
        f"判定配置: 模式={cmode} | 档位={eff_ttls} | 回读间隔={cfg['cache_ttl_read_delay_s']}s | "
        f"Msh头检查={hdr_mode} | 非法参数校验={'启用' if vprof.get('supports_validation', True) else '自动SKIP(隐式缓存)'}({fld_mode}) | "
        f"厂商限制={'开' if cfg.get('enforce_vendor_restriction') else '关(全通道开放)'}"
    )

    request_total = sum(
        pcc._rounds(cfg, n, mode) for n, modes in plan for mode in modes
        if not pcc.case_skipped(cfg, n, mode)
    )
    record_total = sum(pcc._rounds(cfg, n, mode) for n, modes in plan for mode in modes)
    timeout_budget = sum(
        pcc._rounds(cfg, n, mode) * pcc.timeout_for(cfg, n, pcc.case_key(NODES[n], mode))
        for n, modes in plan for mode in modes
        if not pcc.case_skipped(cfg, n, mode)
    )
    print(f"计划 {request_total} 个串行请求；超时预算合计 {timeout_budget / 60:.1f} 分钟（短时写读与参数校验，不验证真实 5m/1h 过期）。")
    print(f"每协议连续运行错误阈值 {cfg['max_consecutive_errors']}（0=禁用）；慢请求提示阈值 {cfg['slow_request_s']:g}s。")

    if args.dry_run:
        cfg.setdefault("_run_id", f"cache-ttl-dryrun-{pcc.uuid.uuid4().hex[:6]}")
        for n, modes in plan:
            print(f"\n>>> [dry-run] 节点 {n} ({NODES[n]['id']}) 用例: {[pcc.case_key(NODES[n], m) for m in modes]}")
            pcc.run_node(n, cfg, modes, dry_run=True)
        print(f"\n[dry-run] 共计划 {request_total} 个串行请求，未发送任何请求，未生成报告。")
        return 0

    ts = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y%m%d_%H%M%S")
    cfg["_run_id"] = f"cache-ttl-{ts}"
    base = pcc._report_base(
        cfg.get("channel_name") or cfg.get("_channel_key"),
        cfg.get("model_id"),
        "缓存TTL测试",
        ts,
        nodes=args.nodes,
        cases=args.cases,
        all_nodes=list(NODE_KEYS),
    )
    root = str(report_root("cache_ttl", args.out_dir, script_file=__file__))
    out_dir = os.path.join(root, base)
    k = 1
    while os.path.exists(out_dir):
        out_dir = os.path.join(root, f"{base}_{k:02}")
        k += 1
    base = os.path.basename(out_dir)
    os.makedirs(out_dir)
    print(f"输出目录: {out_dir}")

    meta = PC.redact(
        pcc._meta(
            cfg,
            f"cache-ttl-{ts}",
            ts,
            [n for n, _ in plan],
            case_filter,
            tool_name="cache_ttl_bench",
            suite_title="缓存TTL测试",
        ),
        PC.secrets_of(cfg),
    )
    progress = RunProgress(
        out_dir,
        meta,
        request_total,
        record_total,
        cfg,
        lambda value: PC.redact(value, PC.secrets_of(cfg)),
    )
    cfg["_progress"] = progress
    results, interrupted, runtime_error = [], False, False
    with Transport(cfg) as transport:
        cfg["_transport"] = transport
        for i, (n, modes) in enumerate(plan, 1):
            print(
                f"\n>>> 节点 {i}/{len(plan)}: {n} {NODES[n]['icon']} {NODES[n]['id']} "
                f"用例 {[pcc.case_key(NODES[n], m) for m in modes]}",
                flush=True,
            )
            try:
                nr = pcc.run_node(n, cfg, modes)
            except KeyboardInterrupt:
                interrupted = True
                print("已中断；正在保存已完成请求与当前节点的部分结果。", file=sys.stderr)
                nr = pcc._partial_node(cfg, n, modes, "用户中断，本轮测试未完成")
            except Exception as e:
                runtime_error = True
                msg = PC.redact(f"节点异常：{type(e).__name__}: {e}", PC.secrets_of(cfg))
                nr = pcc._partial_node(cfg, n, modes, msg)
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
    pcc.write_html(paths["html"], meta, results, limit)
    pcc.write_md(paths["md"], meta, results, limit)
    pcc.write_jsonl(paths["jsonl"], meta, results)
    progress.finish(meta["run_status"], meta["timing"])
    with open(os.path.join(out_dir, "summary.json"), "w", encoding="utf-8") as stream:
        json.dump(
            {
                "channel": cfg["_channel_key"],
                "channel_name": cfg["channel_name"],
                "model_id": cfg["model_id"],
                "ts": ts,
                "run_status": meta["run_status"],
                "evidence_status": EV.aggregate(EV.status(r) for r in results),
                "timing": meta["timing"],
            },
            stream,
            ensure_ascii=False,
            indent=2,
        )
    register_report("cache_ttl", out_dir, {"model_id": cfg["model_id"], "channel": cfg["_channel_key"]}, script_file=__file__)
    counted = [r for r in results if r["ok"] is not None]
    print(f"\n报告: {paths['html']}\n      {paths['md']}\n      {paths['jsonl']}")
    print("结论: " + EV.summary(results))
    print(
        f"实际发送 {meta['timing']['request_count']} 个请求，请求累计 {meta['timing']['request_seconds']:.1f}s；"
        f"慢请求 {meta['timing']['slow_request_count']} 个。"
    )
    if meta["unexecuted_nodes"]:
        print("未执行节点：" + ", ".join(meta["unexecuted_nodes"]))
    if interrupted:
        return 130
    return SE.exit_code(counted)


if __name__ == "__main__":
    sys.exit(main())
