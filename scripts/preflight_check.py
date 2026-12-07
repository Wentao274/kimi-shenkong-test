#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建前预检：通道解析 + API 连通性检查（可选生成构建级 channels.yaml 覆盖）。

用法（Jenkins「API 连通性预检」阶段）：
  python scripts/preflight_check.py --channel dc_kimi-k3.1 [--base-url URL] \
      [--api-key KEY] [--model-id ID] [--write-channels <构建目录>/channels.yaml] \
      [--timeout 30] [--dry-run]

说明：
- 不带覆盖参数：直接使用仓库 config/channels.yaml 的原生通道配置（BENCH_CHANNELS_FILE 亦可）。
- 带 --write-channels：把覆盖值合并写入构建目录的 channels.yaml，并打印
  BENCH_CHANNELS_FILE 导出提示（后续套件经该环境变量走构建级配置，框架原生机制，
  不改仓库 config/channels.yaml；拉取报告时该文件被排除，避免密钥进入 Jenkins 归档）。
- 连通性：按通道协议配置（auth_mode: bearer / x-api-key / none）对 Chat Completions
  发送最小请求，HTTP 2xx 判通过；--dry-run 只打印解析结果不发请求。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "app"))

import _shared_channels as SC  # noqa: E402  框架原生通道加载器（与套件同一套解析逻辑）

DEFAULT_CFG = str(REPO / "config" / "protocol_thinking_config.yaml")


def _mask(key: str) -> str:
    if not key:
        return "(空)"
    if len(key) <= 12:
        return "***"
    return key[:5] + "***" + key[-4:]


def _load_channel_doc(channel: str):
    """解析通道文件（原生优先级：BENCH_CHANNELS_FILE > 仓库 config/channels.yaml）。"""
    path = SC.find_channels_file(DEFAULT_CFG)
    if not path:
        raise SystemExit("[preflight] 未找到 channels.yaml（config/ 下）")
    doc = SC.load_channels_file(path)
    ch = (doc.get("channels") or {}).get(channel)
    if not isinstance(ch, dict):
        raise SystemExit(f"[preflight] 通道 {channel!r} 不存在于 {path}，可选: {list((doc.get('channels') or {}).keys())}")
    return path, doc, ch


def _apply_overrides(ch: dict, base_url: str, api_key: str, model_id: str) -> None:
    """把 Jenkins 覆盖参数合并进通道配置（仅内存/构建级副本，不动仓库文件）。"""
    if base_url:
        ch["base_url"] = base_url
        protocols = dict(ch.get("protocols") or {})
        chat = dict(protocols.get("chat") or {})
        chat["url"] = base_url.rstrip("/") + "/v1/chat/completions"
        protocols["chat"] = chat
        ch["protocols"] = protocols
    if api_key:
        ch["api_key"] = api_key
        ch.pop("api_key_env", None)
    if model_id:
        ch["model_id"] = model_id


def _chat_endpoint(ch: dict) -> str:
    chat = (ch.get("protocols") or {}).get("chat") or {}
    url = chat.get("url")
    if isinstance(url, str) and url.strip():
        return url.strip()
    return str(ch.get("base_url") or "").rstrip("/") + "/v1/chat/completions"


def main() -> int:
    ap = argparse.ArgumentParser(description="通道解析 + API 连通性预检")
    ap.add_argument("--channel", required=True, help="通道键")
    ap.add_argument("--base-url", default="", help="可选覆盖：API 根地址")
    ap.add_argument("--api-key", default="", help="可选覆盖：API Key")
    ap.add_argument("--model-id", default="", help="可选覆盖：模型名")
    ap.add_argument("--write-channels", default="", help="生成构建级 channels.yaml 的目标路径")
    ap.add_argument("--timeout", type=float, default=30.0, help="连通性请求超时秒数")
    ap.add_argument("--dry-run", action="store_true", help="只打印解析结果，不发请求")
    args = ap.parse_args()

    path, doc, ch = _load_channel_doc(args.channel)

    if args.write_channels:
        _apply_overrides(ch, args.base_url.strip(), args.api_key.strip(), args.model_id.strip())
        import yaml
        out = Path(args.write_channels)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8") as f:
            yaml.safe_dump(doc, f, allow_unicode=True, sort_keys=False)
        # 后续套件经 BENCH_CHANNELS_FILE 走构建级通道文件（框架原生机制）
        os.environ[SC.ENV_FILE] = str(out)
        SC._cache.pop(path, None)
        path = str(out)
        doc = SC.load_channels_file(path)
        print(f"[preflight] 构建级通道文件已生成: {out}")
        print(f"[preflight] 请在后续阶段导出: export {SC.ENV_FILE}={out}")

    # 与 Kimi 专项套件同一套通道规范化（base_url root 规则 + overrides.kimi）
    resolved, _ = SC.suite_channels(doc, "kimi")
    rch = resolved.get(args.channel)
    if not isinstance(rch, dict):
        raise SystemExit(f"[preflight] 通道 {args.channel!r} 规范化失败")

    endpoint = _chat_endpoint(rch)
    api_key = str(rch.get("api_key") or "")
    model = str(rch.get("model_id") or "")
    auth_mode = str(((rch.get("protocols") or {}).get("chat") or {}).get("auth_mode") or "bearer")

    print(f"[preflight] channel={args.channel} model={model or '(未配置)'} auth_mode={auth_mode}")
    print(f"[preflight] chat={endpoint} key={_mask(api_key)}")

    if not api_key:
        print("[preflight] ERROR: 通道缺少 api_key —— 请在 Jenkins 构建参数 API_KEY 中填写，或直接在 config/channels.yaml 配置密钥", file=sys.stderr)
        return 2
    if not model:
        print("[preflight] ERROR: 通道缺少 model_id", file=sys.stderr)
        return 2

    if args.dry_run:
        print("[preflight] dry-run：未发送请求")
        return 0

    import httpx
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if auth_mode == "bearer":
        headers["Authorization"] = f"Bearer {api_key}"
    elif auth_mode == "x-api-key":
        headers["x-api-key"] = api_key
    payload = {"model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 8}

    try:
        resp = httpx.post(endpoint, json=payload, headers=headers, timeout=args.timeout)
    except Exception as exc:  # noqa: BLE001
        print(f"[preflight] ERROR: 请求异常: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    body_head = resp.text[:300].replace("\n", " ")
    print(f"[preflight] HTTP {resp.status_code} · 响应片段: {body_head}")
    if 200 <= resp.status_code < 300:
        print(f"[preflight] API 连通性检查通过: HTTP {resp.status_code}")
        return 0
    print(f"[preflight] ERROR: API 连通性检查失败, HTTP状态码: {resp.status_code}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
