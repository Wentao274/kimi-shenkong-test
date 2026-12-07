"""Local progress and timing evidence; never sends model requests."""
from __future__ import annotations

import contextlib
import datetime
import json
import os
from pathlib import Path
import threading
import time


def timestamp():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec="seconds")


def timing_summary(results, slow_request_s=15):
    rows = [(node["node"], r) for node in results for r in node.get("records", []) if r.get("sent")]
    measured = [(n, r) for n, r in rows if isinstance(r.get("latency_ms"), (int, float))]
    slow = [{"node": n, "case": r["case"], "round": r["round"],
             "seconds": round(r["latency_ms"] / 1000, 3), "status": r["status"],
             "ttfb_seconds": round(r["ttfb_ms"] / 1000, 3) if r.get("ttfb_ms") is not None else None,
             "output_tokens": (r.get("usage") or {}).get("output_tokens"),
             "reasoning_tokens": ((r.get("usage") or {}).get("output_tokens_details") or {}).get("reasoning_tokens"),
             "thinking_tokens": ((r.get("usage") or {}).get("output_tokens_details") or {}).get("thinking_tokens"),
             "http_status": r.get("http_status"), "request_id": r.get("request_id", "")}
            for n, r in measured if r["latency_ms"] >= slow_request_s * 1000]
    slow.sort(key=lambda r: r["seconds"], reverse=True)
    return {"request_count": len(rows), "request_seconds": round(sum(r["latency_ms"] for _, r in measured) / 1000, 3),
            "slow_request_s": slow_request_s, "slow_request_count": len(slow), "slow_requests": slow,
            "nodes": [{"node": n["node"], "elapsed_s": round(n.get("elapsed_s", 0), 3),
                       "request_seconds": round(sum(r.get("latency_ms") or 0 for r in n.get("records", []) if r.get("sent")) / 1000, 3)}
                      for n in results],
            "note": "慢请求阈值仅用于定位耗时，不改变协议或缓存通过判定；缓存轮次保持串行。非流式 TTFB 包含服务端完整生成等待，不能视为模型首 token 延迟。"}


class RunProgress:
    """Append-only evidence plus an atomically replaced live status file."""

    def __init__(self, out_dir, meta, planned_requests, planned_records, cfg, redact):
        self.directory = Path(out_dir)
        self.redact = redact
        self.started = time.monotonic()
        self.interval = cfg.get("progress_interval_s", 10)
        self.slow_s = cfg.get("slow_request_s", 15)
        self.lock = threading.RLock()
        self.failure = None
        self.recorded = set()
        self.state = {"run_id": meta["run_id"], "run_status": "running", "started_at": timestamp(),
                      "planned_requests": planned_requests, "planned_records": planned_records,
                      "sent_requests": 0, "completed_requests": 0, "resolved_records": 0,
                      "blocked_requests": 0, "skipped_requests": 0, "active_request": None}
        self.event("run_started", meta=meta)

    def _save(self):
        snapshot = {**self.state, "updated_at": timestamp(), "elapsed_s": round(time.monotonic() - self.started, 3)}
        path = self.directory / "progress.json"
        temp = self.directory / ".progress.json.tmp"
        with temp.open("w", encoding="utf-8") as stream:
            json.dump(self.redact(snapshot), stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)

    def event(self, kind, **fields):
        with self.lock:
            if self.failure is not None:
                raise OSError("实时进度写入失败") from self.failure
            with (self.directory / "progress.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(self.redact({"type": kind, "at": timestamp(), **fields}), ensure_ascii=False) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            self._save()

    @contextlib.contextmanager
    def waiting(self, node, record):
        started = time.monotonic()
        with self.lock:
            self.state["sent_requests"] += 1
            self.state["active_request"] = {"node": node, "case": record["case"], "round": record["round"],
                                            "timeout_s": record["timeout_s"], "started_at": timestamp(), "elapsed_s": 0}
            count, total = self.state["sent_requests"], self.state["planned_requests"]
            self.event("request_started", node=node, record=record)
        print(f"    开始 [{count}/{total}] {record['case']} #{record['round']}，总时限 {record['timeout_s']:g}s", flush=True)
        stop = threading.Event()

        def heartbeat():
            while not stop.wait(self.interval):
                elapsed = time.monotonic() - started
                with self.lock:
                    if self.state["active_request"] is not None:
                        self.state["active_request"]["elapsed_s"] = round(elapsed, 3)
                    try:
                        self._save()
                    except OSError as exc:
                        self.failure = exc
                        return
                label = "慢请求，仍在等待接口" if elapsed >= self.slow_s else "等待接口"
                print(f"      {record['case']} #{record['round']}：{label} {elapsed:.0f}s / {record['timeout_s']:g}s", flush=True)

        worker = threading.Thread(target=heartbeat, name="pcc-progress", daemon=True)
        worker.start()
        try:
            yield
        finally:
            stop.set()
            worker.join()

    def record(self, node, record):
        with self.lock:
            identity = (node, record["seq"])
            if identity in self.recorded:
                return
            self.state["resolved_records"] += 1
            if record.get("sent"):
                self.state["completed_requests"] += 1
            if record["status"] == "blocked":
                self.state["blocked_requests"] += 1
            if record["status"] == "skipped":
                self.state["skipped_requests"] += 1
            self.state["active_request"] = None
            self.state["last_request"] = {"node": node, "case": record["case"], "round": record["round"],
                                          "status": record["status"], "latency_ms": record.get("latency_ms")}
            self.event("request_finished", node=node, record=record)
            self.recorded.add(identity)

    def finish(self, status, timing):
        with self.lock:
            self.state["run_status"] = status
            self.state["active_request"] = None
            self.state["timing"] = timing
            self.event("run_finished", run_status=status, timing=timing)
