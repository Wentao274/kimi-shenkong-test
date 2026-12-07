#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""深空数能 · Kimi K3.1 专项与协议缓存一键测试启动器（客户独立版）。

仅包含以下三项完整测试套件：
  1. Kimi K3.1 专项能力测试（15 节点：kimi_bench/kimi.py --variant kimi-k3.1）
  2. 协议兼容与缓存测试（10 节点：protocol_cache_bench/pcc.py）
  3. 缓存 TTL 测试（9 个短时写读与非法校验节点 + 真实 5m/1h 存活过期续期验证：
     protocol_cache_bench/cache_ttl.py & protocol_cache_bench/ttl_lifetime.py）
"""
from __future__ import annotations

import argparse
import os
import platform
import re
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

LAUNCHER_DIR = Path(__file__).resolve().parent
APP_DIR = LAUNCHER_DIR.parent
PROJECT_ROOT = APP_DIR.parent
CONFIG_DIR = PROJECT_ROOT / "config"
CHANNELS_PATH = CONFIG_DIR / "channels.yaml"
MODEL_CONFIG_PATH = CONFIG_DIR / "model_capability_config.yaml"
PROTOCOL_CONFIG_PATH = CONFIG_DIR / "protocol_thinking_config.yaml"

KIMI_DIR = APP_DIR / "kimi_bench"
KIMI_SCRIPT = KIMI_DIR / "kimi.py"

PCC_DIR = APP_DIR / "protocol_cache_bench"
PCC_SCRIPT = PCC_DIR / "pcc.py"
CACHE_TTL_SCRIPT = PCC_DIR / "cache_ttl.py"
TTL_LIFETIME_SCRIPT = PCC_DIR / "ttl_lifetime.py"

for _p in (APP_DIR, KIMI_DIR, PCC_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import _model_capability_config as MCC
import _multimodal_assets as MA
import _protocol_thinking_config as PTC
import _report_paths as RP
import _shared_channels as SC
from kimi_bench import kimi as KIMI_MOD
from protocol_cache_bench import cache_ttl as CACHE_TTL_MOD
from protocol_cache_bench import pcc as PCC_MOD

LINE = "=" * 72
SUB = "-" * 72

TRACKED_SUITES: Tuple[Tuple[str, str, Path], ...] = (
    ("kimi", "Kimi K3.1 专项能力测试", KIMI_SCRIPT),
    ("pcc", "协议兼容与缓存测试", PCC_SCRIPT),
    ("cache_ttl", "缓存 TTL 测试", CACHE_TTL_SCRIPT),
)


def _mask_key(key: Any) -> str:
    s = str(key or "").strip()
    if not s:
        return "(未配置)"
    if len(s) <= 8:
        return s[:2] + "***"
    return f"{s[:4]}***{s[-4:]}"


def _ask(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        return ""
    except KeyboardInterrupt:
        print()
        return ""


def _pause(msg: str = "按回车继续...") -> None:
    _ask(f"\n{msg}")


def _open_path_in_browser(path: Path) -> None:
    target = path.resolve()
    try:
        if platform.system() == "Darwin":
            subprocess.Popen(["open", str(target)])
            return
        if platform.system() == "Windows":
            os.startfile(str(target))  # type: ignore[attr-defined]
            return
        webbrowser.open(target.as_uri())
    except Exception as exc:  # noqa: BLE001
        print(f"  [提示] 无法自动打开浏览器（{exc}），请手动打开：{target}")


def _open_in_editor(path: Path) -> None:
    target = path.resolve()
    print(f"\n  配置文件路径：{target}")
    try:
        sysname = platform.system()
        if sysname == "Darwin":
            subprocess.Popen(["open", "-t", str(target)])
            print("  已用默认文本编辑器打开，修改保存后回到本窗口即自动生效。")
        elif sysname == "Windows":
            subprocess.Popen(["notepad", str(target)])
            print("  已用记事本打开，修改保存后回到本窗口即自动生效。")
        else:
            editor = os.environ.get("EDITOR")
            if editor:
                subprocess.call([editor, str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
                print("  已尝试用系统默认编辑器打开。")
    except Exception as exc:  # noqa: BLE001
        print(f"  [提示] 自动打开编辑器失败（{exc}），请手动编辑上述文件。")


def _load_channels() -> Tuple[List[str], Dict[str, Dict[str, Any]]]:
    if not CHANNELS_PATH.is_file():
        return [], {}
    doc = SC.load_channels_file(str(CHANNELS_PATH))
    raw_channels = doc.get("channels") or {}
    enabled_keys: List[str] = []
    channels: Dict[str, Dict[str, Any]] = {}
    for key, entry in raw_channels.items():
        if not isinstance(entry, dict):
            continue
        if entry.get("enabled") is False:
            continue
        enabled_keys.append(str(key))
        channels[str(key)] = entry
    return enabled_keys, channels


def _channel_brief(ch_key: str, ch_cfg: Dict[str, Any]) -> str:
    cname = ch_cfg.get("channel_name") or ch_key
    model = ch_cfg.get("model_id") or "(未指定模型)"
    key_env = ch_cfg.get("api_key_env")
    raw_key = ch_cfg.get("api_key") or (os.environ.get(str(key_env)) if key_env else "")
    key_desc = _mask_key(raw_key)
    if key_env and not ch_cfg.get("api_key"):
        key_desc = f"{key_desc} (env:{key_env})"
    return f"{ch_key} · {cname} / {model} (Key: {key_desc})"


def _snapshot_report_dirs(suite_id: str, script: Path) -> set[str]:
    root = RP.report_root(suite_id, script_file=str(script))
    if not root.is_dir():
        return set()
    return {p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")}


def _find_new_report_dir(suite_id: str, script: Path, before: set[str]) -> Optional[Path]:
    root = RP.report_root(suite_id, script_file=str(script))
    if not root.is_dir():
        return None
    added = [p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".") and p.name not in before]
    if not added:
        return None
    added.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return added[0]


def _rc_label(rc: int) -> str:
    if rc == 0:
        return "通过 (退出码 0)"
    if rc == 1:
        return "存在未通过项 (退出码 1)"
    if rc == 130:
        return "用户中断 (退出码 130)"
    return f"异常退出 (退出码 {rc})"


def _run_script(
    suite_id: str,
    script: Path,
    args: List[str],
    *,
    offer_open_report: bool = True,
    pause_after: bool = True,
) -> Tuple[int, Optional[Path]]:
    if not script.is_file():
        print(f"\n  [错误] 未找到测试脚本：{script}")
        if pause_after:
            _pause("按回车返回菜单...")
        return 2, None

    cmd = [sys.executable, str(script), *args]
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")

    before = _snapshot_report_dirs(suite_id, script) if offer_open_report else set()
    print(f"\n{SUB}")
    print(f"开始执行：{script.name} {' '.join(args)}")
    print(f"{SUB}\n")

    rc = 0
    try:
        proc = subprocess.run(cmd, cwd=str(script.parent), env=env)
        rc = proc.returncode
    except KeyboardInterrupt:
        print("\n[已中断] 用户中止了当前测试。")
        rc = 130

    print(f"\n{SUB}")
    if rc == 0:
        print("执行完成：全部判定通过（退出码 0）。")
    elif rc == 1:
        print("执行完成：存在未通过项（FAIL，退出码 1），详细证据已写入报告。")
    elif rc == 130:
        print("执行中断：已尝试保存中断前的阶段性结果（退出码 130）。")
    else:
        print(f"执行结束（退出码 {rc}），请查看上方输出或报告详情。")

    new_dir: Optional[Path] = None
    if offer_open_report:
        new_dir = _find_new_report_dir(suite_id, script, before)
        if new_dir is not None and pause_after:
            html_file = RP.primary_report_file(new_dir, "html")
            if html_file and html_file.is_file():
                print(f"本次 HTML 报告：{html_file}")
                ans = _ask("是否立即用浏览器打开本次 HTML 报告？[Y/n] ").strip().lower()
                if ans not in ("n", "no"):
                    _open_path_in_browser(html_file)
                    return rc, new_dir

    if pause_after:
        _pause("按回车返回菜单...")
    return rc, new_dir


def _parse_node_selection(raw: str, node_keys: List[str]) -> Optional[List[str]]:
    text = raw.strip()
    if not text or text == "0":
        return None
    if text.lower() in ("all", "*"):
        return list(node_keys)
    picked: List[str] = []
    tokens = [t for t in re.split(r"[\s,，;；]+", text) if t]
    for tok in tokens:
        if tok in node_keys:
            if tok not in picked:
                picked.append(tok)
            continue
        m = re.fullmatch(r"(\d+)-(\d+)", tok)
        if m:
            lo, hi = int(m.group(1)), int(m.group(2))
            if lo > hi:
                lo, hi = hi, lo
            if lo < 1 or hi > len(node_keys):
                print(f"  [提示] 范围超出 1-{len(node_keys)}：{tok}")
                return []
            for idx in range(lo, hi + 1):
                k = node_keys[idx - 1]
                if k not in picked:
                    picked.append(k)
            continue
        if tok.isdigit():
            idx = int(tok)
            if 1 <= idx <= len(node_keys):
                k = node_keys[idx - 1]
                if k not in picked:
                    picked.append(k)
                continue
        print(f"  [提示] 无法识别的节点选项：{tok}")
        return []
    return [k for k in node_keys if k in picked]


# ==============================================================================
# 1. Kimi K3.1 专项能力测试菜单（15 节点）
# ==============================================================================
def _choose_and_run_kimi_nodes(channel: str) -> None:
    nodes_meta = MCC.list_section_nodes(str(MODEL_CONFIG_PATH), "kimi_k3_1")
    _, sec_doc, _ = MCC.load_section(str(MODEL_CONFIG_PATH), "kimi_k3_1")
    raw_nodes = sec_doc.get("nodes") or {}
    node_keys = [n["key"] for n in nodes_meta]
    while True:
        print(f"\n{SUB}\n选择 Kimi K3.1 专项测试节点（通道：{channel}）\n{SUB}")
        for idx, item in enumerate(nodes_meta, 1):
            key = item["key"]
            icon = str((raw_nodes.get(key) or {}).get("icon") or "•")
            hint = f" — {item['detail']}" if item.get("detail") else ""
            print(f"  {idx:>2}. {key:<28} {icon} {item['title']}")
            if hint:
                print(f"      {item['detail']}")
        print("\n  提示：支持多选，如 `1,5,15`、`1-6` 或 `all`；输入 `0` 返回。")
        raw = _ask("请输入节点序号或键名: ")
        selected = _parse_node_selection(raw, node_keys)
        if selected is None:
            return
        if not selected:
            continue
        print(f"  已选择 {len(selected)} 个节点：{', '.join(selected)}")
        args = [
            "-c", str(MODEL_CONFIG_PATH),
            "--variant", "kimi-k3.1",
            "--channel", channel,
            "--nodes", ",".join(selected),
        ]
        _run_script("kimi", KIMI_SCRIPT, args, offer_open_report=True)
        return


def _run_kimi_menu(channel: str, ch_cfg: Dict[str, Any]) -> None:
    while True:
        nodes_meta = MCC.list_section_nodes(str(MODEL_CONFIG_PATH), "kimi_k3_1")
        n_count = len(nodes_meta)
        print(f"\n{SUB}\nKimi K3.1 专项能力测试 · 通道 {_channel_brief(channel, ch_cfg)}\n{SUB}")
        for line in MCC.suite_summary_lines(str(MODEL_CONFIG_PATH), "kimi_k3_1", ch_cfg):
            print(f"  {line}")
        print()
        print(f"  1. 完整测试（运行全部 {n_count} 个启用节点：推理强度/结构化/Partial/工具/多模态等）")
        print(f"  2. 指定节点测试（从 {n_count} 个节点中自由勾选）")
        print("  3. 请求预览（dry-run，打印将发送的请求体，不发请求、不耗 Token）")
        print("  4. 编辑规则配置（config/model_capability_config.yaml）")
        print("  0. 返回主菜单")
        choice = _ask("\n请选择: ").strip()
        if choice in ("", "0"):
            return
        if choice == "1":
            args = ["-c", str(MODEL_CONFIG_PATH), "--variant", "kimi-k3.1", "--channel", channel]
            _run_script("kimi", KIMI_SCRIPT, args, offer_open_report=True)
        elif choice == "2":
            _choose_and_run_kimi_nodes(channel)
        elif choice == "3":
            args = ["-c", str(MODEL_CONFIG_PATH), "--variant", "kimi-k3.1", "--channel", channel, "--dry-run"]
            _run_script("kimi", KIMI_SCRIPT, args, offer_open_report=False)
        elif choice == "4":
            _open_in_editor(MODEL_CONFIG_PATH)
            _pause("修改保存后按回车继续...")
        else:
            print("  输入无效，请重新选择。")


# ==============================================================================
# 2. 协议兼容与缓存测试菜单（10 节点）
# ==============================================================================
def _choose_and_run_pcc_nodes(channel: str) -> None:
    nodes = PCC_MOD.NODES
    node_keys = list(nodes.keys())
    while True:
        print(f"\n{SUB}\n选择协议兼容与缓存测试节点（通道：{channel}）\n{SUB}")
        for idx, key in enumerate(node_keys, 1):
            meta = nodes[key]
            proto = str(meta.get("protocol") or "").capitalize()
            kind = str(meta.get("kind") or "")
            stream_tag = "流式" if meta.get("stream") else "非流式/综合"
            kind_map = {
                "compat": "基础协议兼容",
                "cache": f"{stream_tag}前缀与多轮缓存",
                "ext": "工具/多轮/思考扩展兼容",
                "tool_boundary": "Kimi 工具选择边界矩阵",
            }
            kind_txt = kind_map.get(kind, kind)
            print(f"  {idx:>2}. {key:<22} {meta.get('icon', '•')} [{proto:<9}] {meta['title']}（{kind_txt}）")
        print("\n  提示：支持多选，如 `1,2`、`9,10`、`1-8` 或 `all`；输入 `0` 返回。")
        raw = _ask("请输入节点序号或键名: ")
        selected = _parse_node_selection(raw, node_keys)
        if selected is None:
            return
        if not selected:
            continue
        print(f"  已选择 {len(selected)} 个节点：{', '.join(selected)}")
        args = ["-c", str(PROTOCOL_CONFIG_PATH), "--channel", channel, "--nodes", ",".join(selected)]
        _run_script("pcc", PCC_SCRIPT, args, offer_open_report=True)
        return


def _run_pcc_menu(channel: str, ch_cfg: Dict[str, Any]) -> None:
    while True:
        n_count = len(PCC_MOD.NODES)
        print(f"\n{SUB}\n协议兼容与缓存测试 · 通道 {_channel_brief(channel, ch_cfg)}\n{SUB}")
        for line in PTC.suite_summary_lines(str(PROTOCOL_CONFIG_PATH), "protocol_cache", ch_cfg):
            print(f"  {line}")
        print()
        print(f"  1. 完整测试（全部 {n_count} 个节点：Messages/Responses 兼容、非流式与流式缓存、扩展兼容、工具选择边界）")
        print(f"  2. 指定节点测试（从 {n_count} 个节点中自由勾选）")
        print("  3. 请求预览（dry-run，打印请求 URL/脱敏请求头/请求体，不发请求、不耗 Token）")
        print("  4. 编辑规则配置（config/protocol_thinking_config.yaml）")
        print("  0. 返回主菜单")
        choice = _ask("\n请选择: ").strip()
        if choice in ("", "0"):
            return
        if choice == "1":
            args = ["-c", str(PROTOCOL_CONFIG_PATH), "--channel", channel]
            _run_script("pcc", PCC_SCRIPT, args, offer_open_report=True)
        elif choice == "2":
            _choose_and_run_pcc_nodes(channel)
        elif choice == "3":
            args = ["-c", str(PROTOCOL_CONFIG_PATH), "--channel", channel, "--dry-run"]
            _run_script("pcc", PCC_SCRIPT, args, offer_open_report=False)
        elif choice == "4":
            _open_in_editor(PROTOCOL_CONFIG_PATH)
            _pause("修改保存后按回车继续...")
        else:
            print("  输入无效，请重新选择。")


# ==============================================================================
# 3. 缓存 TTL 测试菜单（9 短时节点 + 真实时效验证）
# ==============================================================================
def _choose_and_run_ttl_short_nodes(channel: str) -> None:
    nodes = CACHE_TTL_MOD.NODES
    node_keys = list(nodes.keys())
    while True:
        print(f"\n{SUB}\n选择短时 TTL 测试节点（通道：{channel}）\n{SUB}")
        for idx, key in enumerate(node_keys, 1):
            meta = nodes[key]
            proto = meta["protocol"].capitalize()
            kind_txt = "5m/1h 写入与回读" if meta["kind"] == "cache_ttl" else "非法参数 400 校验"
            print(f"  {idx}. {key:<27} {meta['icon']} [{proto:<9}] {meta['title']}（{kind_txt}）")
        print("\n  提示：支持多选，例如 `1,2`（Messages 非流式+流式）、`1-6` 或 `all`；输入 `0` 返回。")
        raw = _ask("请输入节点序号或键名: ")
        selected = _parse_node_selection(raw, node_keys)
        if selected is None:
            return
        if not selected:
            continue
        print(f"  已选择 {len(selected)} 个节点：{', '.join(selected)}")
        args = ["-c", str(PROTOCOL_CONFIG_PATH), "--channel", channel, "--nodes", ",".join(selected)]
        _run_script("cache_ttl", CACHE_TTL_SCRIPT, args, offer_open_report=True)
        return


def _run_ttl_lifetime_menu(channel: str) -> None:
    while True:
        try:
            _, sec, unified = PTC.load_section(str(PROTOCOL_CONFIG_PATH), "cache_ttl")
            lt = (sec.get("lifetime") if unified else {}) or {}
        except Exception:  # noqa: BLE001
            lt = {}
        protos = ",".join(str(x) for x in (lt.get("protocols") or ["chat", "messages"]))
        ttls = ",".join(str(x) for x in (lt.get("ttls") or ["5m", "1h"]))
        stream_mode = str(lt.get("stream_mode") or "both")
        conc = lt.get("concurrency") or 4

        print(f"\n{SUB}\n真实 TTL 存活与过期验证 · 通道 {channel}\n{SUB}")
        print(f"  当前配置 : 协议={protos} | 档位={ttls} | 传输={stream_mode} | 并发={conc}")
        print("  说明     : 真实等待 TTL 窗口验证存活、到期淘汰与命中续期，期间不发保活请求，进度实时落盘。")
        print()
        print("  1. 按当前配置完整运行（默认 5m + 1h，耗时约 65 分钟+）")
        print("  2. 快速验证：仅测 5m 档位（耗时约 8 分钟+，跳过 1h 档位）")
        print("  3. 自定义参数运行（自选协议 / TTL 档位 / 流式模式）")
        print("  4. 仅预览观测计划（dry-run，不发请求、不等待）")
        print("  0. 返回上级菜单")
        choice = _ask("\n请选择: ").strip()
        if choice in ("", "0"):
            return
        if choice == "1":
            args = ["-c", str(PROTOCOL_CONFIG_PATH), "--channel", channel]
            _run_script("cache_ttl", TTL_LIFETIME_SCRIPT, args, offer_open_report=True)
        elif choice == "2":
            args = ["-c", str(PROTOCOL_CONFIG_PATH), "--channel", channel, "--ttls", "5m"]
            _run_script("cache_ttl", TTL_LIFETIME_SCRIPT, args, offer_open_report=True)
        elif choice == "3":
            p_in = _ask(f"  协议（可选 chat,messages，直接回车沿用 {protos}）: ").strip()
            t_in = _ask(f"  TTL 档位（可选 5m,1h，直接回车沿用 {ttls}）: ").strip()
            s_in = _ask(f"  传输模式（both / non-stream / stream，直接回车沿用 {stream_mode}）: ").strip()
            args = ["-c", str(PROTOCOL_CONFIG_PATH), "--channel", channel]
            if p_in:
                args += ["--protocols", p_in]
            if t_in:
                args += ["--ttls", t_in]
            if s_in:
                args += ["--stream-mode", s_in]
            _run_script("cache_ttl", TTL_LIFETIME_SCRIPT, args, offer_open_report=True)
        elif choice == "4":
            args = ["-c", str(PROTOCOL_CONFIG_PATH), "--channel", channel, "--dry-run"]
            _run_script("cache_ttl", TTL_LIFETIME_SCRIPT, args, offer_open_report=False)
        else:
            print("  输入无效，请重新选择。")


def _run_cache_ttl_menu(channel: str, ch_cfg: Dict[str, Any]) -> None:
    while True:
        print(f"\n{SUB}\n缓存 TTL 测试 · 通道 {_channel_brief(channel, ch_cfg)}\n{SUB}")
        for line in PTC.suite_summary_lines(str(PROTOCOL_CONFIG_PATH), "cache_ttl", ch_cfg):
            print(f"  {line}")
        print()
        print("  1. 短时 TTL 完整测试（全部 9 个节点：Messages/Responses/Chat 5m·1h 写读 + 非法参数 400 校验，约 1 分钟）")
        print("  2. 短时 TTL 指定节点测试（自由勾选 1–9 节点）")
        print("  3. 真实 TTL 存活与过期验证（5m / 1h 存活、过期与命中续期，支持完整/仅 5m/自定义/预览）")
        print("  4. 短时测试请求预览（dry-run，检查请求 URL/头/体，不发请求、不耗 Token）")
        print("  5. 编辑规则配置（config/protocol_thinking_config.yaml）")
        print("  0. 返回主菜单")
        choice = _ask("\n请选择: ").strip()
        if choice in ("", "0"):
            return
        if choice == "1":
            args = ["-c", str(PROTOCOL_CONFIG_PATH), "--channel", channel]
            _run_script("cache_ttl", CACHE_TTL_SCRIPT, args, offer_open_report=True)
        elif choice == "2":
            _choose_and_run_ttl_short_nodes(channel)
        elif choice == "3":
            _run_ttl_lifetime_menu(channel)
        elif choice == "4":
            args = ["-c", str(PROTOCOL_CONFIG_PATH), "--channel", channel, "--dry-run"]
            _run_script("cache_ttl", CACHE_TTL_SCRIPT, args, offer_open_report=False)
        elif choice == "5":
            _open_in_editor(PROTOCOL_CONFIG_PATH)
            _pause("修改保存后按回车继续...")
        else:
            print("  输入无效，请重新选择。")


# ==============================================================================
# 4. 一键顺序运行全部三项测试
# ==============================================================================
def _run_all_three(channel: str, ch_cfg: Dict[str, Any], *, interactive: bool = True) -> int:
    plan: List[Tuple[str, str, Path, List[str]]] = [
        (
            "kimi",
            "Kimi K3.1 专项能力测试（15 节点）",
            KIMI_SCRIPT,
            ["-c", str(MODEL_CONFIG_PATH), "--variant", "kimi-k3.1", "--channel", channel],
        ),
        (
            "pcc",
            "协议兼容与缓存测试（10 节点）",
            PCC_SCRIPT,
            ["-c", str(PROTOCOL_CONFIG_PATH), "--channel", channel],
        ),
        (
            "cache_ttl",
            "缓存 TTL 短时测试（9 节点）",
            CACHE_TTL_SCRIPT,
            ["-c", str(PROTOCOL_CONFIG_PATH), "--channel", channel],
        ),
    ]

    print(f"\n{LINE}")
    print(f" 一键顺序运行全部三项测试 · 通道 {_channel_brief(channel, ch_cfg)}")
    print(LINE)
    for idx, (_, label, _, _) in enumerate(plan, 1):
        print(f"  {idx}. {label}")
    print("\n  说明：每项测试独立生成 HTML / Markdown / JSONL 报告；单项出现 FAIL 仍会继续执行后续套件。")
    print("        如需执行 5m/1h 真实等待过期验证，请在主菜单选择「3. 缓存 TTL 测试 → 3. 真实 TTL 存活与过期验证」。")

    if interactive:
        ans = _ask("\n确认开始一键顺序运行？[Y/n] ").strip().lower()
        if ans in ("n", "no"):
            return 0

    outcomes: List[Tuple[str, int, Optional[Path]]] = []
    for idx, (sid, label, script, args) in enumerate(plan, 1):
        print(f"\n{LINE}")
        print(f" [{idx}/{len(plan)}] {label}")
        print(LINE)
        rc, report_dir = _run_script(sid, script, args, offer_open_report=True, pause_after=False)
        outcomes.append((label, rc, report_dir))
        if rc == 130:
            print("\n检测到用户中断（Ctrl+C），停止后续套件执行。")
            break

    print(f"\n{LINE}")
    print(" 一键三项测试执行汇总")
    print(LINE)
    html_files: List[Path] = []
    overall_rc = 0
    for label, rc, report_dir in outcomes:
        if rc != 0 and overall_rc == 0:
            overall_rc = rc
        html_file = RP.primary_report_file(report_dir, "html") if report_dir else None
        if html_file and html_file.is_file():
            html_files.append(html_file)
            rpt_desc = str(html_file)
        elif report_dir:
            rpt_desc = str(report_dir)
        else:
            rpt_desc = "(未生成新报告)"
        print(f"  - {label}")
        print(f"      结果：{ _rc_label(rc) }")
        print(f"      报告：{rpt_desc}")

    if interactive:
        if html_files:
            ans = _ask(f"\n是否用浏览器一键打开全部 {len(html_files)} 份 HTML 报告？[Y/n] ").strip().lower()
            if ans not in ("n", "no"):
                for hf in html_files:
                    _open_path_in_browser(hf)
                return overall_rc
        _pause("按回车返回主菜单...")
    return overall_rc


# ==============================================================================
# 5. 测试报告中心（汇总三项测试报告）
# ==============================================================================
def _list_all_reports(suite_filter: Optional[str] = None) -> List[Dict[str, Any]]:
    wanted = {suite_filter} if suite_filter else {sid for sid, _, _ in TRACKED_SUITES}
    seen: Dict[Path, Dict[str, Any]] = {}

    for row in RP.indexed_reports(script_file=str(PCC_SCRIPT)):
        sid = row.get("suite")
        if sid not in wanted:
            continue
        rpath = (PROJECT_ROOT / row["path"]).resolve()
        if rpath.exists():
            seen[rpath] = {
                "suite": sid,
                "suite_short": RP.short_name(sid),
                "path": rpath,
                "run_name": row.get("run_name") or rpath.name,
                "date": row.get("date") or "",
                "channel": row.get("channel") or "",
                "model": row.get("model") or "",
                "status": row.get("status") or "",
            }

    for sid, _, script in TRACKED_SUITES:
        if sid not in wanted:
            continue
        root = RP.report_root(sid, script_file=str(script))
        if not root.is_dir():
            continue
        for entry in root.iterdir():
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            rpath = entry.resolve()
            if rpath in seen:
                continue
            meta = RP.report_metadata(rpath)
            seen[rpath] = {
                "suite": sid,
                "suite_short": RP.short_name(sid),
                "path": rpath,
                "run_name": meta.get("run_name") or rpath.name,
                "date": meta.get("date") or "",
                "channel": meta.get("channel") or "",
                "model": meta.get("model") or "",
                "status": meta.get("status") or "",
            }

    items = list(seen.values())
    items.sort(key=lambda r: (str(r.get("date") or ""), r["path"].stat().st_mtime), reverse=True)
    return items


def _reports_menu() -> None:
    reports_base = PROJECT_ROOT / "reports"
    suite_filter: Optional[str] = None
    filter_labels = {
        None: "全部三项",
        "kimi": "Kimi K3.1 专项",
        "pcc": "协议兼容与缓存",
        "cache_ttl": "缓存 TTL",
    }
    while True:
        items = _list_all_reports(suite_filter)
        print(f"\n{SUB}\n测试报告中心（筛选：{filter_labels[suite_filter]} | 目录：{reports_base}）\n{SUB}")
        if not items:
            print("  暂无匹配的测试报告。运行测试后报告会自动保存在 reports/ 目录下。")
        else:
            for idx, item in enumerate(items[:25], 1):
                st = item.get("status") or "-"
                dt = (item.get("date") or "")[:19].replace("T", " ")
                ch = item.get("channel") or ""
                md = item.get("model") or ""
                tag = f"{ch}/{md}" if (ch or md) else ""
                print(f"  {idx:>2}. [{item['suite_short']}] [{st:<11}] {dt:<19} {tag}")
                print(f"      {item['run_name']}")
        print(
            "\n  操作：输入编号打开 HTML 报告 | "
            "筛选: `a`全部 / `k`Kimi专项 / `p`协议缓存 / `t`缓存TTL | "
            "`d`打开报告目录 | `0`返回"
        )
        ans = _ask("请选择: ").strip().lower()
        if ans in ("", "0"):
            return
        if ans == "a":
            suite_filter = None
            continue
        if ans == "k":
            suite_filter = "kimi"
            continue
        if ans == "p":
            suite_filter = "pcc"
            continue
        if ans == "t":
            suite_filter = "cache_ttl"
            continue
        if ans == "d":
            reports_base.mkdir(parents=True, exist_ok=True)
            _open_path_in_browser(reports_base)
            continue
        if ans.isdigit():
            idx = int(ans)
            if 1 <= idx <= min(len(items), 25):
                target_dir = items[idx - 1]["path"]
                html_file = RP.primary_report_file(target_dir, "html")
                if html_file and html_file.is_file():
                    print(f"  正在打开：{html_file}")
                    _open_path_in_browser(html_file)
                else:
                    print(f"  未找到 HTML 报告，改为打开目录：{target_dir}")
                    _open_path_in_browser(target_dir)
                continue
        print("  输入无效，请重新选择。")


# ==============================================================================
# 6. 配置文件编辑与通道切换
# ==============================================================================
def _config_menu() -> None:
    while True:
        print(f"\n{SUB}\n编辑配置文件（保存后立即生效）\n{SUB}")
        print(f"  1. 通道配置（{CHANNELS_PATH.relative_to(PROJECT_ROOT)}）")
        print(f"  2. Kimi K3.1 专项测试规则（{MODEL_CONFIG_PATH.relative_to(PROJECT_ROOT)}）")
        print(f"  3. 协议兼容与缓存 TTL 测试规则（{PROTOCOL_CONFIG_PATH.relative_to(PROJECT_ROOT)}）")
        print("  0. 返回主菜单")
        ans = _ask("\n请选择: ").strip()
        if ans in ("", "0"):
            return
        if ans == "1":
            _open_in_editor(CHANNELS_PATH)
            _pause("修改保存后按回车继续...")
        elif ans == "2":
            _open_in_editor(MODEL_CONFIG_PATH)
            _pause("修改保存后按回车继续...")
        elif ans == "3":
            _open_in_editor(PROTOCOL_CONFIG_PATH)
            _pause("修改保存后按回车继续...")
        else:
            print("  输入无效，请重新选择。")


def _choose_channel(keys: List[str], channels: Dict[str, Dict[str, Any]], current: str) -> str:
    print(f"\n{SUB}\n切换测试通道（config/channels.yaml）\n{SUB}")
    for idx, key in enumerate(keys, 1):
        mark = " [当前]" if key == current else ""
        print(f"  {idx}. {_channel_brief(key, channels[key])}{mark}")
    raw = _ask("\n请输入序号（直接回车保持不变）: ").strip()
    if raw.isdigit():
        idx = int(raw)
        if 1 <= idx <= len(keys):
            return keys[idx - 1]
    return current


def _print_banner(ch_key: str, ch_cfg: Dict[str, Any]) -> None:
    print(f"\n{LINE}")
    print(" 深空数能 · Kimi K3.1 专项与协议缓存一键测试启动器")
    print(LINE)
    print(f"  当前通道     : {_channel_brief(ch_key, ch_cfg)}")
    print(f"  服务地址     : {ch_cfg.get('base_url') or '(未配置)'}")
    try:
        pcfg = PCC_MOD.load_config(str(PROTOCOL_CONFIG_PATH), ch_key, need_key=False, section="protocol_cache")
        print(
            "  协议端点     : "
            f"Chat={PCC_MOD.endpoint(pcfg, 'chat')} | "
            f"Messages={PCC_MOD.endpoint(pcfg, 'messages')} | "
            f"Responses={PCC_MOD.endpoint(pcfg, 'responses')}"
        )
    except Exception as exc:  # noqa: BLE001
        print(f"  [端点解析提示] {exc}")


# ==============================================================================
# 离线自检（--self-check）
# ==============================================================================
def _self_check(channel_override: Optional[str] = None) -> int:
    print(f"PROJECT_ROOT    : {PROJECT_ROOT}")
    print(f"CHANNELS        : {CHANNELS_PATH} (exists={CHANNELS_PATH.is_file()})")
    print(f"MODEL_CONFIG    : {MODEL_CONFIG_PATH} (exists={MODEL_CONFIG_PATH.is_file()})")
    print(f"PROTOCOL_CONFIG : {PROTOCOL_CONFIG_PATH} (exists={PROTOCOL_CONFIG_PATH.is_file()})")
    print(f"KIMI_SCRIPT     : {KIMI_SCRIPT} (exists={KIMI_SCRIPT.is_file()})")
    print(f"PCC_SCRIPT      : {PCC_SCRIPT} (exists={PCC_SCRIPT.is_file()})")
    print(f"CACHE_TTL       : {CACHE_TTL_SCRIPT} (exists={CACHE_TTL_SCRIPT.is_file()})")
    print(f"TTL_LIFETIME    : {TTL_LIFETIME_SCRIPT} (exists={TTL_LIFETIME_SCRIPT.is_file()})")

    # Verify official configs are cleaned up
    official_cfg = CONFIG_DIR / "official_channels.yaml"
    if official_cfg.exists():
        print(f"ERROR: 检测到未清理的官方配置文件：{official_cfg}", file=sys.stderr)
        return 2

    keys, channels = _load_channels()
    if not keys:
        print("ERROR: 未在 config/channels.yaml 中找到启用通道", file=sys.stderr)
        return 2
    ch = channel_override or keys[0]
    if ch not in channels:
        print(f"ERROR: 通道 {ch!r} 不存在，可选：{keys}", file=sys.stderr)
        return 2

    _print_banner(ch, channels[ch])

    # Verify all 3 suite configurations load cleanly
    kcfg = KIMI_MOD.load_config(str(MODEL_CONFIG_PATH), ch, variant="kimi-k3.1")
    k_nodes = KIMI_MOD.nodes_for(kcfg)
    pcfg = PCC_MOD.load_config(str(PROTOCOL_CONFIG_PATH), ch, need_key=True, section="protocol_cache")
    p_nodes = PCC_MOD.resolve_nodes(None, pcfg)
    tcfg = CACHE_TTL_MOD.load_config(str(PROTOCOL_CONFIG_PATH), ch, need_key=True)
    t_nodes = list(CACHE_TTL_MOD.NODES.keys())

    # Verify offline multimodal assets exist
    for asset_name in ("vision_ocr_card.png", "vision_compare_a.png", "vision_compare_b.png", "video_sample.mp4"):
        resolved = MA.resolve_asset_path(asset_name)
        if not resolved.is_file() or resolved.stat().st_size == 0:
            print(f"ERROR: 离线多模态素材缺失：{asset_name}", file=sys.stderr)
            return 2

    print(
        f"SELF_CHECK_OK: channel={ch}, model={kcfg['model_id']}, "
        f"profile_model={kcfg.get('profile_model')}, "
        f"kimi_nodes={len(k_nodes)}, pcc_nodes={len(p_nodes)}, ttl_nodes={len(t_nodes)}"
    )
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="深空数能 · Kimi K3.1 专项与协议缓存一键测试启动器")
    ap.add_argument("--self-check", action="store_true", help="离线校验配置、通道、节点与多模态素材后退出（不发请求）")
    ap.add_argument("--run-all", action="store_true", help="非交互模式：一键顺序运行全部三项测试（K3.1 专项 + 协议兼容与缓存 + 短时 TTL）")
    ap.add_argument("--channel", default=None, help="指定通道键（默认取 config/channels.yaml 中第一个启用通道）")
    args = ap.parse_args(argv)

    if args.self_check:
        return _self_check(args.channel)

    if args.run_all:
        keys, channels = _load_channels()
        if not keys:
            print(f"ERROR: {CHANNELS_PATH} 中没有已启用的通道。", file=sys.stderr)
            return 2
        ch = args.channel or keys[0]
        if ch not in channels:
            print(f"ERROR: 未找到通道 {ch!r}，可选：{keys}", file=sys.stderr)
            return 2
        return _run_all_three(ch, channels[ch], interactive=False)

    active_channel: Optional[str] = args.channel
    while True:
        try:
            keys, channels = _load_channels()
        except SystemExit as exc:
            print(f"\n[配置错误] {exc}")
            print(f"请检查配置文件：{CHANNELS_PATH}")
            ans = _ask("输入 `e` 编辑通道配置，或按回车退出: ").strip().lower()
            if ans == "e":
                _open_in_editor(CHANNELS_PATH)
                continue
            return 2

        if not keys:
            print(f"\n[提示] {CHANNELS_PATH} 中没有已启用的通道。")
            ans = _ask("输入 `e` 编辑通道配置，或按回车退出: ").strip().lower()
            if ans == "e":
                _open_in_editor(CHANNELS_PATH)
                continue
            return 2

        if active_channel not in channels:
            active_channel = keys[0]
        ch_cfg = channels[active_channel]

        _print_banner(active_channel, ch_cfg)
        print(SUB)
        print("  1. Kimi K3.1 专项能力测试（15 节点：推理强度 / 结构化 / Partial / 工具 / 原生多模态）")
        print("  2. 协议兼容与缓存测试（10 节点：Messages & Responses 兼容 / 流式与非流式缓存 / 工具选择边界）")
        print("  3. 缓存 TTL 测试（9 个短时 5m·1h 写读与非法校验节点 + 真实 5m/1h 存活过期续期验证）")
        print("  4. 一键顺序运行全部三项测试（K3.1 专项 → 协议兼容与缓存 → 短时缓存 TTL）")
        print("  5. 测试报告中心（浏览与一键打开 HTML / Markdown 报告）")
        print("  6. 编辑配置文件（通道配置 / Kimi K3.1 规则 / 协议与 TTL 规则）")
        if len(keys) > 1:
            print(f"  7. 切换测试通道（当前共 {len(keys)} 个启用通道）")
        print("  0. 退出")

        choice = _ask("\n请选择: ").strip()
        if choice == "0":
            print("\n已退出。")
            return 0
        if choice == "1":
            _run_kimi_menu(active_channel, ch_cfg)
        elif choice == "2":
            _run_pcc_menu(active_channel, ch_cfg)
        elif choice == "3":
            _run_cache_ttl_menu(active_channel, ch_cfg)
        elif choice == "4":
            _run_all_three(active_channel, ch_cfg, interactive=True)
        elif choice == "5":
            _reports_menu()
        elif choice == "6":
            _config_menu()
        elif choice == "7" and len(keys) > 1:
            active_channel = _choose_channel(keys, channels, active_channel)
        else:
            print("  输入无效，请重新选择。")


if __name__ == "__main__":
    raise SystemExit(main())
