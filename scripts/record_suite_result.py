#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""记录单套件构建结果到 suite_results.properties（供 Jenkins 邮件汇总读取）。

用法：record_suite_result.py <suite_key> <suite_out_dir> <exit_code> <properties_file>

- suite_key      run_suites.sh 的套件键（kimi / pcc / cache_ttl / ttl_lifetime）
- suite_out_dir  该套件本轮的报告根目录（其下为原生 run 目录）
- exit_code      原生套件退出码（0=通过 1=FAIL 2=NC/配置 130=中断）
- properties     追加写入的目标文件（UTF-8，键值均为单行）

只读原生报告，复用框架 app/_report_paths.py 的元数据解析逻辑（不改动任何报告）：
  - 状态：report_metadata()（summary.json evidence_status / JSONL meta result_counts / md 头部结论）
  - 计数：kimi 套件取 JSONL 首行 meta.result_counts；pcc/cache_ttl 取 md 首行 evidence_summary.node_counts
  - 报告：primary_report_file() 定位原生 HTML

写入键（均带 <suite_key>. 前缀）：
  .selected / .rc / .status / .counts / .total / .run / .report_html / .channel / .model
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "app"))

import _report_paths as RP  # noqa: E402  框架原生报告元数据解析（只读）

# 邮件展示顺序
_ORDER = ("PASS", "FAIL", "ERROR", "NC", "WARN", "INFO", "SKIP", "BLOCKED")


def _counts_from_jsonl_meta(run_dir: Path):
    """kimi 套件：JSONL 首行 type=meta，携带 result_counts / result_total。"""
    for p in sorted(run_dir.glob("*.jsonl"))[:1]:
        try:
            with p.open(encoding="utf-8") as f:
                for _ in range(5):
                    line = f.readline(1_000_000)
                    if not line:
                        break
                    row = json.loads(line)
                    if isinstance(row, dict) and row.get("type") == "meta":
                        counts = row.get("result_counts")
                        if isinstance(counts, dict) and counts:
                            return counts, row.get("result_total")
        except (OSError, ValueError):
            continue
    return None, None


def _counts_from_md_head(run_dir: Path):
    """pcc / cache_ttl / ttl_lifetime：md 首行内嵌 evidence_summary JSON（node_counts/node_total）。"""
    for p in sorted(run_dir.glob("*.md"))[:1]:
        try:
            head = p.read_text(encoding="utf-8")[:65536]
        except OSError:
            continue
        for line in head.splitlines()[:10]:
            if '"node_counts"' not in line and '"result_counts"' not in line:
                continue
            raw = line.strip()
            if raw.startswith("证据统计："):
                raw = raw[len("证据统计："):]
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if isinstance(row, dict):
                counts = row.get("node_counts") or row.get("result_counts")
                if isinstance(counts, dict) and counts:
                    return counts, row.get("node_total") or row.get("result_total")
    return None, None


def _counts_from_summary_json(run_dir: Path):
    """兜底：summary.json / meta.json / results.json 顶层计数字段。"""
    for name in ("summary.json", "meta.json", "results.json"):
        p = run_dir / name
        if not p.is_file():
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        for key in ("result_counts", "node_counts", "counts", "evidence_counts", "status_counts"):
            value = doc.get(key)
            if isinstance(value, dict) and value:
                return value, doc.get("node_total") or doc.get("result_total")
    return None, None


def _status_from_rc(rc: int) -> str:
    if rc == 0:
        return "PASS"
    if rc == 1:
        return "FAIL"
    if rc == 130:
        return "SKIP"
    return "ERROR"


def _one_line(text) -> str:
    return str(text).replace("\r", " ").replace("\n", " ").strip()


def main() -> int:
    ap = argparse.ArgumentParser(description="记录单套件构建结果（只读原生报告）")
    ap.add_argument("suite")
    ap.add_argument("out_dir")
    ap.add_argument("rc", type=int)
    ap.add_argument("props")
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    run_dir = None
    if out_dir.is_dir():
        runs = [p for p in out_dir.iterdir() if p.is_dir() and not p.name.startswith(".")]
        if runs:
            run_dir = sorted(runs, key=lambda p: p.stat().st_mtime, reverse=True)[0]

    status, counts, total = "", None, None
    run_name, html_name, channel, model, date = "", "", "", "", ""
    if run_dir is not None:
        meta = RP.report_metadata(run_dir)
        status = str(meta.get("status") or "")
        run_name = str(meta.get("run_name") or run_dir.name)
        channel = _one_line(meta.get("channel") or "")
        model = _one_line(meta.get("model") or "")
        date = _one_line(meta.get("date") or "")
        counts, total = _counts_from_jsonl_meta(run_dir)
        if counts is None:
            counts, total = _counts_from_md_head(run_dir)
        if counts is None:
            counts, total = _counts_from_summary_json(run_dir)
        html = RP.primary_report_file(run_dir, "html")
        html_name = html.name if html else ""

    if not status:
        status = _status_from_rc(args.rc)

    counts_text = ""
    if counts:
        ordered = sorted(counts.items(), key=lambda kv: _ORDER.index(kv[0]) if kv[0] in _ORDER else 99)
        counts_text = " / ".join(f"{k} {v}" for k, v in ordered if v)
    if total in (None, "") and counts:
        try:
            total = sum(int(v) for v in counts.values() if isinstance(v, (int, float)) and not isinstance(v, bool))
        except (TypeError, ValueError):
            total = ""

    lines = [
        f"{args.suite}.selected=true",
        f"{args.suite}.rc={args.rc}",
        f"{args.suite}.status={_one_line(status)}",
    ]
    if counts_text:
        lines.append(f"{args.suite}.counts={_one_line(counts_text)}")
    if total not in (None, ""):
        lines.append(f"{args.suite}.total={total}")
    lines.append(f"{args.suite}.run={_one_line(run_name) if run_name else '(未生成报告)'}")
    if html_name:
        lines.append(f"{args.suite}.report_html={_one_line(run_name + '/' + html_name)}")
    if channel:
        lines.append(f"{args.suite}.channel={channel}")
    if model:
        lines.append(f"{args.suite}.model={model}")
    if date:
        lines.append(f"{args.suite}.date={date}")

    props = Path(args.props)
    props.parent.mkdir(parents=True, exist_ok=True)
    with props.open("a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("[record_suite_result] " + " | ".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
