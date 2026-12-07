#!/usr/bin/env python3
"""Chat/Messages cache retention, expiration and renewal probes.

Each cohort has its own prefix. Baseline and renewal reads refresh TTL; idle
cohorts are never polled or retried. All scheduling windows, protocols, TTL
tiers, concurrency and judgment thresholds are configurable via
config/protocol_thinking_config.yaml (cache_ttl.lifetime).
"""
from __future__ import annotations

import argparse
import asyncio
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import signal
import sys
import time
import uuid

_APP_ROOT = str(Path(__file__).resolve().parent.parent)
if _APP_ROOT not in sys.path:
    sys.path.insert(0, _APP_ROOT)
import _protocol_thinking_config as PTC

if __package__:
    from . import pcc
    from . import pcc_cache_ttl as cache
    from .pcc_transport import Transport
    from .ttl_lifetime_report import render_reports
else:
    import pcc
    import pcc_cache_ttl as cache
    from pcc_transport import Transport
    from ttl_lifetime_report import render_reports

VERSION = "1.1.0"
TTL_SECONDS = {"5m": 300, "1h": 3600}
DEFAULT_TTL_WINDOWS = {
    "5m": {
        "ttl_seconds": 300,
        "before_expiry_offset_s": 240,
        "after_expiry_offset_s": 420,
        "renewal_first_offset_s": 240,
        "renewal_second_offset_s": 480,
    },
    "1h": {
        "ttl_seconds": 3600,
        "beyond_5m_offset_s": 420,
        "beyond_5m_threshold_s": 300,
        "before_expiry_offset_s": 3300,
        "after_expiry_offset_s": 3900,
        "renewal_first_offset_s": 3300,
        "renewal_second_offset_s": 3900,
    },
}
DEFAULT_LIFETIME_RULES = {
    "headers_check_mode": "enforce",
    "min_hit_ratio": 0.9,
    "require_zero_write_on_hit": True,
    "min_rewrite_ratio": 0.9,
    "require_zero_read_on_expiry": True,
    "require_zero_read_on_cold_write": True,
    "max_clock_skew_s": 5.0,
    "max_completion_lag_s": 30.0,
}
TZ = timezone(timedelta(hours=8))
STATUSES = ("PASS", "INCONCLUSIVE", "FAIL", "ERROR", "INTERRUPTED")
REFERENCES = ["https://platform.kimi.com/docs/guide/context-caching",
              "https://platform.kimi.com/docs/api/chat",
              "https://platform.kimi.com/docs/api/messages"]


class Clock:
    def now(self):
        return time.monotonic()

    def wall(self):
        return time.time()

    async def sleep(self, seconds):
        await asyncio.sleep(seconds)


def stamp(epoch):
    return datetime.fromtimestamp(epoch, TZ).isoformat(timespec="milliseconds")


def worst(statuses):
    values = list(statuses)
    return max(values, key=STATUSES.index) if values else "INCONCLUSIVE"


def _merged_windows(ttl_windows=None):
    merged = copy.deepcopy(DEFAULT_TTL_WINDOWS)
    if isinstance(ttl_windows, dict):
        for ttl, spec in ttl_windows.items():
            if isinstance(spec, dict):
                merged.setdefault(str(ttl), {}).update(spec)
    return merged


def _merged_rules(rules=None, cfg=None):
    merged = copy.deepcopy(DEFAULT_LIFETIME_RULES)
    lt_rules = ((cfg or {}).get("_lifetime_cfg") or {}).get("rules")
    if isinstance(lt_rules, dict):
        merged.update({k: v for k, v in lt_rules.items() if v is not None})
    if isinstance(rules, dict):
        merged.update({k: v for k, v in rules.items() if v is not None})
    # Honor explicit CLI or legacy cfg["cache_ttl_require_headers"] flags
    if isinstance(cfg, dict):
        if cfg.get("_cli_require_headers") is True:
            merged["headers_check_mode"] = "enforce"
        elif cfg.get("_cli_allow_missing_headers") is True:
            merged["headers_check_mode"] = "info"
        elif "_lifetime_cfg" not in cfg and "cache_ttl_require_headers" in cfg:
            merged["headers_check_mode"] = "enforce" if cfg["cache_ttl_require_headers"] else "info"
    return merged


def make_plan(protocols=("chat", "messages"), ttls=("5m", "1h"), stream_mode="both", ttl_windows=None):
    if not protocols or not set(protocols) <= {"chat", "messages"}:
        raise ValueError("protocols 只支持 chat,messages")
    windows = _merged_windows(ttl_windows)
    if not ttls or not set(ttls) <= set(windows):
        raise ValueError(f"ttls 只支持 {','.join(windows)}")
    if stream_mode not in ("both", "non-stream", "stream"):
        raise ValueError("stream_mode 只支持 both/non-stream/stream")
    streams = [False, True] if stream_mode == "both" else [stream_mode == "stream"]
    plan = []
    for protocol in dict.fromkeys(protocols):
        for ttl in dict.fromkeys(ttls):
            win = windows[ttl]
            before = win["before_expiry_offset_s"]
            expired = win["after_expiry_offset_s"]
            ren1 = win.get("renewal_first_offset_s", before)
            ren2 = win.get("renewal_second_offset_s", 480 if ttl == "5m" else 3900)
            groups = [("before_expiry", [(before, "hit", "baseline")]),
                      ("after_expiry", [(expired, "expired", "baseline")]),
                      ("renewal", [(ren1, "hit", "baseline"),
                                   (ren2, "hit", "previous")])]
            if ttl == "1h" and win.get("beyond_5m_offset_s") is not None:
                groups.insert(0, ("beyond_5m", [(win["beyond_5m_offset_s"], "hit", "baseline")]))
            for stream in streams:
                for kind, points in groups:
                    plan.append({"id": f"{protocol}_{ttl}_{'stream' if stream else 'json'}_{kind}",
                                 "protocol": protocol, "ttl": ttl, "stream": stream, "kind": kind,
                                 "observations": [{"label": f"{kind}_{offset}s", "offset_s": offset,
                                                   "expect": expect, "anchor": anchor}
                                                  for offset, expect, anchor in points]})
    return plan


def make_retention_plan(protocols=("chat", "messages"), offsets_s=(60, 180, 300, 600), stream_mode="both"):
    """Build an empirical retention-curve plan for implicit-cache vendors (GLM / DeepSeek / generic)."""
    if not protocols or not set(protocols) <= {"chat", "messages"}:
        raise ValueError("protocols 只支持 chat,messages")
    if stream_mode not in ("both", "non-stream", "stream"):
        raise ValueError("stream_mode 只支持 both/non-stream/stream")
    clean_offsets = [int(x) for x in dict.fromkeys(offsets_s or [60, 180, 300]) if int(x) > 0]
    if not clean_offsets:
        raise ValueError("retention_probe_offsets_s 必须包含至少一个正整数秒数")
    streams = [False, True] if stream_mode == "both" else [stream_mode == "stream"]
    plan = []
    for protocol in dict.fromkeys(protocols):
        for stream in streams:
            for offset in clean_offsets:
                plan.append({
                    "id": f"{protocol}_implicit_{'stream' if stream else 'json'}_retention_{offset}s",
                    "protocol": protocol,
                    "ttl": "implicit",
                    "stream": stream,
                    "kind": "retention_probe",
                    "observations": [{
                        "label": f"retention_{offset}s",
                        "offset_s": offset,
                        "expect": "observe_retention",
                        "anchor": "baseline",
                    }],
                })
    return plan


def plan_summary(plan):
    return {"cohorts": len(plan), "planned_requests": sum(2 + len(c["observations"]) for c in plan),
            "max_idle_seconds": max((o["offset_s"] for c in plan for o in c["observations"]), default=0)}


def encoded(body):
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sanitized(value, cfg):
    keys = pcc.PC.secrets_of(cfg)
    for protocol in ("chat", "messages"):
        resolved = pcc.PC.resolve_protocol(cfg, protocol)
        for name, value_ in resolved["headers"].items():
            if name.lower() in ("authorization", "x-api-key", "api-key"):
                keys.extend([str(value_), str(value_).removeprefix("Bearer ")])
    return pcc.PC.redact(value, [key for key in keys if key])


async def live_sender(cfg, protocol, body):
    # One Transport/event loop per active worker: the existing PCC transport is
    # serial and must never be shared between concurrent probes. No retries.
    def send():
        with Transport(cfg) as transport:
            timeout = cfg.get("runtime_request_timeout_s") or cfg["request_timeout_s"]
            return transport.post(pcc.endpoint(cfg, protocol), pcc.headers(cfg, protocol),
                                  encoded(body), timeout, cfg["max_response_bytes"])
    return await asyncio.to_thread(send)


def response_evidence(cfg, case, raw, phase, rules=None, vprof=None):
    """Keep contract failures separate from an actual cache-lifetime verdict."""
    if raw.get("error") or raw.get("http_status") != 200 or raw.get("response_body_truncated"):
        return {"status": "ERROR", "ready": False, "checks": [], "metrics": {},
                "reason": raw.get("error_kind") or f"http_{raw.get('http_status')}"}
    eff_rules = _merged_rules(rules, cfg)
    vprof = vprof if isinstance(vprof, dict) else {}
    is_implicit = (
        case.get("ttl") == "implicit"
        or case.get("kind") == "retention_probe"
        or vprof.get("cache_mode") == "implicit_retention"
    )
    try:
        analysis, budget = cache.analyze_cache_response(pcc, case["protocol"], case["stream"], raw.get("response_body", ""))
        if not analysis.get("structure_ok"):
            return {"status": "FAIL", "ready": False, "checks": [], "metrics": {},
                    "reason": "protocol_structure_invalid", "analysis": analysis}
        record = dict(raw, usage=analysis.get("usage") or {}, stream=case["stream"],
                      round=1 if phase == "write" else 2, generation_budget_exhausted=budget)
        ev = cache.evidence(pcc, case["protocol"], record, case["ttl"], cfg=cfg)
        if is_implicit:
            ev["cache_mode"] = "implicit_retention"
        # Lifetime observations need their own hit/miss assertions; an expired
        # entry MUST be rewritten, so a generic read>0 assertion would be wrong.
        hdr_mode = "off" if is_implicit else eff_rules.get("headers_check_mode", "enforce")
        metric_rules = {
            "usage_fields_mode": "enforce",
            "write_check_mode": "off",
            "read_check_mode": "off",
            "ttl_bucket_split_mode": "off" if is_implicit else "enforce",
            "token_sum_bound_mode": "enforce",
            "applied_options_echo_mode": "off" if is_implicit else "enforce",
            "headers_check_mode": hdr_mode,
        }
        checks = [x for x in cache._metric_checks(case["protocol"], ev, cfg, rules=metric_rules, vprof=vprof)
                  if x["name"] not in ("首轮实际写入缓存", "同一请求回读命中缓存", "首轮干净前缀冷写建立基线（隐式缓存）")]
        metrics = {"write": ev["cache_write_tokens"], "read": ev["cache_read_tokens"],
                   "total_input": ev.get("total_input_tokens"),
                   "write_by_ttl": ev["cache_write_by_ttl"], "headers": ev["header_values"]}
        if is_implicit:
            ready = (type(metrics["read"]) is int and metrics["read"] >= 0
                     and type(metrics["total_input"]) is int and metrics["total_input"] > 0)
        else:
            ready = all(type(metrics[k]) is int and metrics[k] >= 0 for k in ("write", "read"))
        return {"status": "FAIL" if any(x["ok"] is False for x in checks) else "PASS",
                "ready": ready, "checks": checks, "metrics": metrics,
                "generation_budget_exhausted": budget}
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        return {"status": "FAIL", "ready": False, "checks": [], "metrics": {},
                "reason": "invalid_cache_evidence", "detail": type(exc).__name__}


def observation_verdict(case, record, anchor, baseline_write, observation, baseline, *, rules=None, ttl_windows=None, vprof=None):
    ev = record["evidence"]
    if not ev["ready"]:
        return {"status": "INCONCLUSIVE", "reason": "unusable_response_evidence"}
    eff_rules = _merged_rules(rules)
    windows = _merged_windows(ttl_windows)
    vprof = vprof if isinstance(vprof, dict) else {}
    max_skew = float(eff_rules.get("max_clock_skew_s", 5.0))
    max_lag = float(eff_rules.get("max_completion_lag_s", 30.0))

    lower = record["started_mono"] - anchor["finished_mono"]
    upper = record["finished_mono"] - anchor["started_mono"]
    skew = abs((record["finished_wall"] - anchor["finished_wall"]) -
               (record["finished_mono"] - anchor["finished_mono"]))
    timing = {"idle_age_min_s": lower, "idle_age_max_s": upper, "clock_skew_s": skew,
              "anchor_request": anchor["id"], "expected": observation["expect"]}
    if skew > max_skew or lower < 0:
        return dict(timing, status="INCONCLUSIVE", reason="clock_changed_or_host_suspended")
    # A much later successful miss cannot prove expiration at the intended
    # checkpoint. Include response completion in the deadline because the exact
    # server-side cache lookup time is unavailable.
    if record.get("planned_mono") is not None:
        timing["completion_lag_s"] = record["finished_mono"] - record["planned_mono"]
        if timing["completion_lag_s"] > max_lag:
            return dict(timing, status="INCONCLUSIVE", reason="missed_observation_window")

    # Implicit-cache empirical retention mode (GLM / DeepSeek / generic)
    if observation["expect"] == "observe_retention" or case.get("ttl") == "implicit":
        hit_ratio_floor = float(vprof.get("retention_hit_ratio", eff_rules.get("min_hit_ratio", 0.5)))
        min_survive_s = float(vprof.get("retention_min_survive_offset_s", 0))
        read_tok = ev["metrics"]["read"]
        ratio = (read_tok / baseline_write) if baseline_write > 0 else 0.0
        survived = ratio >= hit_ratio_floor
        if observation["expect"] == "hit":
            # Short baseline verification check right after cold write
            return dict(timing, survived=survived, hit_ratio=ratio,
                        status="PASS" if survived else "FAIL",
                        reason="implicit_cache_baseline_hit" if survived else "implicit_cache_baseline_miss")
        offset_s = float(observation.get("offset_s", 0))
        if min_survive_s > 0 and offset_s <= min_survive_s and not survived:
            return dict(timing, survived=False, hit_ratio=ratio, status="FAIL",
                        reason="implicit_cache_expired_before_floor")
        return dict(timing, survived=survived, hit_ratio=ratio, status="PASS",
                    reason="implicit_cache_survived" if survived else "implicit_cache_expired_observed")

    win = windows.get(case["ttl"]) or {"ttl_seconds": TTL_SECONDS.get(case["ttl"], 300)}
    min_hit_ratio = float(eff_rules.get("min_hit_ratio", 0.9))
    req_zero_write = bool(eff_rules.get("require_zero_write_on_hit", True))
    min_rewrite_ratio = float(eff_rules.get("min_rewrite_ratio", 0.9))
    req_zero_read = bool(eff_rules.get("require_zero_read_on_expiry", True))
    seconds = float(win.get("ttl_seconds", TTL_SECONDS.get(case["ttl"], 300)))
    beyond_5m_threshold = float(win.get("beyond_5m_threshold_s", 300))
    if observation["expect"] == "hit":
        if upper >= seconds:
            return dict(timing, status="INCONCLUSIVE", reason="missed_pre_expiry_window")
        if case["kind"] == "beyond_5m" and lower <= beyond_5m_threshold:
            return dict(timing, status="INCONCLUSIVE", reason="not_beyond_5m")
        if observation["anchor"] == "previous" and record["started_mono"] - baseline["finished_mono"] <= seconds:
            return dict(timing, status="INCONCLUSIVE", reason="renewal_not_beyond_original_ttl")
        hit_ok = ev["metrics"]["read"] >= baseline_write * min_hit_ratio
        write_ok = (ev["metrics"]["write"] == 0) if req_zero_write else True
        good = hit_ok and write_ok
        return dict(timing, status="PASS" if good else "FAIL",
                    reason="cache_survived" if good else "cache_expired_early_or_partial_hit")
    if lower <= seconds:
        return dict(timing, status="INCONCLUSIVE", reason="not_past_expiry")
    read_ok = (ev["metrics"]["read"] == 0) if req_zero_read else True
    rewrite_ok = ev["metrics"]["write"] >= baseline_write * min_rewrite_ratio
    good = read_ok and rewrite_ok
    return dict(timing, status="PASS" if good else "FAIL",
                reason="expired_and_rewritten" if good else "not_expired_or_not_rewritten_at_checkpoint")


async def run_plan(cfg, plan, *, concurrency=4, sender=None, clock=None, on_event=None):
    if type(concurrency) is not int or not 1 <= concurrency <= 16:
        raise ValueError("concurrency 必须为 1–16")
    cfg = copy.deepcopy(cfg)
    if cfg.get("enforce_vendor_restriction") is True:
        allowed, reason = cache._vendor_allowed(pcc, cfg)
        if not allowed:
            raise ValueError(reason)
    lt_cfg = cfg.get("_lifetime_cfg") if isinstance(cfg.get("_lifetime_cfg"), dict) else {}
    vkey, vprof = cache.resolve_vendor_profile(pcc, cfg)
    is_implicit_plan = any(c.get("ttl") == "implicit" or c.get("kind") == "retention_probe" for c in plan)
    lifetime_mode = "implicit_retention" if is_implicit_plan else vprof.get("lifetime_mode", "explicit_ttl")
    rules = _merged_rules(None, cfg)
    windows = _merged_windows(lt_cfg.get("ttl_windows"))
    headers_mode = "off" if lifetime_mode == "implicit_retention" else str(rules.get("headers_check_mode") or "enforce").lower()
    cfg["cache_ttl_require_headers"] = headers_mode == "enforce"
    baseline_delay = float(lt_cfg.get("baseline_delay_s", 1))
    max_skew = float(rules.get("max_clock_skew_s", 5.0))
    max_lag = float(rules.get("max_completion_lag_s", 30.0))
    req_zero_read_cold = bool(rules.get("require_zero_read_on_cold_write", True))

    real_execution = sender is None and clock is None
    sender, clock = sender or live_sender, clock or Clock()
    semaphore = asyncio.Semaphore(concurrency)
    results, requests = [], []
    started = clock.wall()
    run_id = uuid.uuid4().hex
    interrupted = False

    def emit(event):
        if on_event:
            on_event(sanitized(event, cfg))

    async def send(case, body, phase, due=None):
        async with semaphore:
            start, wall = clock.now(), clock.wall()
            rec = {"id": f"{case['id']}_{phase}", "case_id": case["id"], "phase": phase,
                   "protocol": case["protocol"], "ttl": case["ttl"], "stream": case["stream"],
                   "started_mono": start, "started_wall": wall, "started_at": stamp(wall),
                   "planned_mono": due, "schedule_lag_s": max(0, start - due) if due is not None else 0,
                   "request_body_sha256": hashlib.sha256(encoded(body)).hexdigest(),
                   "status": "RUNNING"}
            requests.append(rec)
            emit({"type": "request_started", "request": copy.deepcopy(rec)})
            try:
                send_cfg = dict(cfg, _run_id=run_id, _session_id=case["id"], _req_id=rec["id"])
                raw = await sender(send_cfg, case["protocol"], copy.deepcopy(body))
            except asyncio.CancelledError:
                rec.update(status="INTERRUPTED", finished_mono=clock.now(), finished_wall=clock.wall(),
                           evidence={"status": "INTERRUPTED", "ready": False, "metrics": {}, "checks": [],
                                     "reason": "interrupted_request_may_have_reached_server"})
                emit({"type": "request_finished", "request": copy.deepcopy(rec)})
                raise
            except Exception as exc:
                raw = {"http_status": None, "error": str(exc), "error_kind": type(exc).__name__}
            rec.update(finished_mono=clock.now(), finished_wall=clock.wall())
            rec["finished_at"] = stamp(rec["finished_wall"])
            rec["response"] = sanitized(raw, cfg)
            rec["evidence"] = response_evidence(cfg, case, raw, phase, rules=rules, vprof=vprof)
            rec["status"] = rec["evidence"]["status"]
            emit({"type": "request_finished", "request": copy.deepcopy(rec)})
            return rec

    async def wait_until(due, anchor):
        while clock.now() < due:
            drift = abs((clock.wall() - anchor["finished_wall"]) - (clock.now() - anchor["finished_mono"]))
            if drift > max_skew:
                return False
            await clock.sleep(min(10, due - clock.now()))
        return True

    async def cohort(spec):
        case = dict(copy.deepcopy(spec), status="RUNNING", observations=[], requests=[],
                    contract_status="INCONCLUSIVE", lifetime_status="INCONCLUSIVE")
        results.append(case)
        # Nonce comes before any shared text so organization-wide caching cannot
        # accidentally match a preceding run or a sibling observation cohort.
        nonce = uuid.uuid4().hex + uuid.uuid4().hex
        prefix = nonce + "\n" + pcc.prefix(cfg["prefix_chars"], test_id=nonce)
        body = cache.request_body(pcc, cfg, spec["protocol"], spec["ttl"], spec["stream"], prefix)
        case["request_body_sha256"] = hashlib.sha256(encoded(body)).hexdigest()
        emit({"type": "cohort_created", "case_id": case["id"], "spec": spec,
              "request_body_sha256": case["request_body_sha256"], "request_body": body,
              "endpoint": pcc.endpoint(cfg, spec["protocol"]),
              "request_headers": pcc.masked_headers(
                  pcc.headers(cfg, spec["protocol"], run_id=run_id, session_id=case["id"]),
                  cfg.get("api_key", ""),
              )})
        try:
            is_implicit_case = spec.get("ttl") == "implicit" or spec.get("kind") == "retention_probe"
            prime = await send(spec, body, "write")
            case["requests"].append(prime["id"])
            ev = prime["evidence"]
            if not ev["ready"]:
                case.update(status=ev["status"], reason="cold_write_unusable")
                return
            initial = ev["metrics"]["total_input"] if is_implicit_case else ev["metrics"]["write"]
            if req_zero_read_cold and ev["metrics"]["read"] != 0:
                case.update(status=worst([ev["status"], "INCONCLUSIVE"]), reason="cold_prefix_contaminated")
                return
            if not initial or initial <= 0:
                case.update(status="FAIL", reason="cold_write_missing")
                return
            case["baseline_write_tokens"] = initial
            if baseline_delay > 0:
                await clock.sleep(baseline_delay)
            baseline = await send(spec, body, "baseline")
            case["requests"].append(baseline["id"])
            ev = baseline["evidence"]
            if not ev["ready"]:
                case.update(status=ev["status"], reason="baseline_read_unusable")
                return
            baseline_check = observation_verdict(spec, baseline, prime, initial,
                                                 {"expect": "hit", "anchor": "baseline"}, prime,
                                                 rules=rules, ttl_windows=windows, vprof=vprof)
            # The >5m condition belongs only to the scheduled observation.
            if baseline_check["reason"] == "not_beyond_5m":
                baseline_check = observation_verdict(dict(spec, kind="baseline"), baseline, prime, initial,
                                                     {"expect": "hit", "anchor": "baseline"}, prime,
                                                     rules=rules, ttl_windows=windows, vprof=vprof)
            case["baseline_check"] = baseline_check
            if baseline_check["status"] != "PASS":
                case.update(status=worst([ev["status"], baseline_check["status"]]), reason="baseline_hit_failed")
                return
            case["baseline_at"] = baseline["finished_at"]
            previous = baseline
            for obs in spec["observations"]:
                due = baseline["finished_mono"] + obs["offset_s"]
                if not await wait_until(due, baseline):
                    case["observations"].append(dict(obs, status="INCONCLUSIVE", reason="clock_changed_or_host_suspended"))
                    break
                rec = await send(spec, body, obs["label"], due)
                case["requests"].append(rec["id"])
                anchor = previous if obs["anchor"] == "previous" else baseline
                verdict = observation_verdict(spec, rec, anchor, initial, obs, baseline,
                                              rules=rules, ttl_windows=windows, vprof=vprof)
                result = dict(obs, **verdict, request_id=rec["id"], metrics=rec["evidence"]["metrics"])
                case["observations"].append(result)
                emit({"type": "observation", "case_id": case["id"], "observation": result})
                if verdict["status"] != "PASS" or not rec["evidence"]["ready"]:
                    break  # An uncertain touch must never become a new renewal baseline.
                previous = rec
            statuses = [r["evidence"]["status"] for r in requests if r["case_id"] == case["id"]]
            case["contract_status"] = worst(statuses)
            complete = len(case["observations"]) == len(spec["observations"])
            case["lifetime_status"] = worst([o["status"] for o in case["observations"]] + ([] if complete else ["INCONCLUSIVE"]))
            case["status"] = worst([case["contract_status"], case["lifetime_status"]])
        except asyncio.CancelledError:
            case.update(status="INTERRUPTED", reason="user_interrupted")
            raise
        except Exception as exc:
            case.update(status="ERROR", reason="cohort_runtime_error", detail=str(exc))
        finally:
            if case["contract_status"] == "INCONCLUSIVE":
                case["contract_status"] = worst([r["status"] for r in requests if r["case_id"] == case["id"]])
            emit({"type": "cohort_finished", "case": copy.deepcopy(case)})

    tasks = [asyncio.create_task(cohort(spec)) for spec in plan]
    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        interrupted = True
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    ordered = {spec["id"]: index for index, spec in enumerate(plan)}
    results.sort(key=lambda c: ordered[c["id"]])
    survived_offsets = sorted({
        o["offset_s"] for c in results for o in c.get("observations") or []
        if o.get("survived") is True
    })
    expired_offsets = sorted({
        o["offset_s"] for c in results for o in c.get("observations") or []
        if o.get("survived") is False
    })
    scope_text = (
        f"隐式自动缓存真实留存时长梯度实测（厂商档位：{vprof.get('label', vkey)}）；独立前缀采样，记录实测存活与衰减梯度"
        if lifetime_mode == "implicit_retention"
        else "OpenAI Chat Completions / Anthropic Messages 顶层缓存参数真实时效验证；按配置观测窗口判定，不测精确删除时刻"
    )
    summary = {"version": VERSION, "run_id": run_id, "started_at": stamp(started),
               "finished_at": stamp(clock.wall()), "status": "INTERRUPTED" if interrupted else worst(c["status"] for c in results),
               **plan_summary(plan), "actual_requests": len(requests), "concurrency": concurrency,
               "channel_name": cfg.get("channel_name"), "model_id": cfg.get("model_id"),
               "config_path": cfg.get("_config_path"),
               "vendor_profile": vkey,
               "vendor_label": vprof.get("label", vkey),
               "lifetime_mode": lifetime_mode,
               "observed_max_survived_s": max(survived_offsets) if survived_offsets else None,
               "observed_first_expired_s": min(expired_offsets) if expired_offsets else None,
               "headers_required": headers_mode == "enforce",
               "headers_check_mode": headers_mode,
               "effective_rules": rules,
               "ttl_windows": windows,
               "timing_mode": "wall-clock" if type(clock) is Clock else "injected-test-clock",
               "execution_mode": "live" if real_execution else "simulation",
               "max_observation_completion_lag_s": max_lag,
               "ttl_lifetime_verified": real_execution and not interrupted and bool(results) and all(c["status"] == "PASS" for c in results),
               "scope": scope_text,
               "cases": results, "requests": requests, "references": REFERENCES}
    return sanitized(summary, cfg)


def report_basename(summary, plan=None, source_name=""):
    """Use the same channel/model/suite/scope/start-time convention as PCC."""
    started = summary.get("started_at")
    try:
        moment = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=TZ)
        timestamp = moment.astimezone(TZ).strftime("%Y%m%d_%H%M%S")
    except (ValueError, TypeError):
        match = re.search(r"20\d{6}_\d{6}", source_name)
        if not match:
            raise ValueError("原报告缺少可识别的开始时间，不能用重渲染时间替代测试时间")
        timestamp = match.group(0)
    def group(case):
        return f"{case['protocol']}_{case['ttl']}_{'stream' if case['stream'] else 'json'}"
    groups = list(dict.fromkeys(group(c) for c in (plan or summary.get("cases") or [])
                                if all(k in c for k in ("protocol", "ttl", "stream"))))
    all_groups = list(dict.fromkeys(group(c) for c in make_plan()))
    return pcc._report_base(summary.get("channel_name") or summary.get("channel_key"),
                            summary.get("model_id"), "TTL缓存真实时效验证", timestamp,
                            nodes=groups, all_nodes=all_groups)


def available_directory(parent, basename):
    """Reserve one directory; a same-second collision never overwrites a run."""
    parent = Path(parent)
    parent.mkdir(parents=True, exist_ok=True)
    for number in range(1, 10000):
        path = parent / (basename if number == 1 else f"{basename}_{number:02d}")
        try:
            path.mkdir()
            return path
        except FileExistsError:
            continue
    raise FileExistsError("同名报告过多，请选择其他输出目录")


class ReportWriter:
    def __init__(self, directory, *, reserved=False):
        self.directory = Path(directory)
        if not reserved:
            self.directory.mkdir(parents=True, exist_ok=False)
        self.path = self.directory / (self.directory.name + ".jsonl")
        self.paths = {}

    def event(self, event):
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
            f.flush()

    def finish(self, summary):
        self.paths = render_reports(self.directory, summary, self.path, basename=self.directory.name)
        pcc.register_report("cache_ttl", self.directory, summary, script_file=__file__)
        return self.paths


def rerender_report(source, output=None):
    """Format recorded evidence only; never resolve credentials or send requests."""
    source = Path(source).expanduser().resolve()
    if source.is_file():
        source = source.parent
    summary_path = source / "summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    if not isinstance(summary, dict):
        raise ValueError("summary.json 必须为对象")
    events = source / "events.jsonl"
    if not events.exists():
        events = source / (source.name + ".jsonl")
    if not events.exists():
        candidates = list(source.glob("*.jsonl"))
        if len(candidates) != 1:
            raise ValueError("找不到唯一的原始事件 JSONL；请保留完整报告目录")
        events = candidates[0]
    plan = None
    with events.open(encoding="utf-8") as f:
        for line in f:
            item = json.loads(line)
            if item.get("type") == "plan":
                plan = item.get("plan")
                break
    name = report_basename(summary, plan, source.name)
    destination = available_directory(Path(output).expanduser().resolve() if output else source.parent, name)
    shutil.copy2(summary_path, destination / "summary.json")
    try:
        paths = render_reports(destination, summary, events, basename=destination.name)
        pcc.register_report("cache_ttl", destination, summary, script_file=__file__)
    except BaseException:
        # Incomplete exports must not appear as valid reports. Source untouched.
        shutil.rmtree(destination)
        raise
    return paths


def parser():
    default_cfg = PTC.resolve_default_config(__file__, str(Path(__file__).with_name("config.yaml")))
    ap = argparse.ArgumentParser(description="缓存 TTL 真实存活、过期与续期验证（由 config/protocol_thinking_config.yaml 配置驱动）")
    ap.add_argument("-c", "--config", default=default_cfg)
    ap.add_argument("--channel")
    ap.add_argument("--cache-provider", choices=pcc.PROFILES.PROVIDERS,
                    help="可选覆盖缓存提供方标签（默认 auto）")
    ap.add_argument("--vendor-profile", choices=("auto", "kimi", "glm", "deepseek", "mimo", "generic"), default=None,
                    help="可选覆盖厂商缓存适配档位：auto（按通道识别）| kimi（显式 5m/1h）| glm/deepseek/mimo/generic（隐式留存梯度实测）")
    ap.add_argument("--protocols", default=None, help="逗号分隔协议（chat,messages）；不传则沿用配置文件 cache_ttl.lifetime.protocols")
    ap.add_argument("--ttls", default=None, help="逗号分隔 TTL（5m,1h）；不传则沿用配置文件 cache_ttl.lifetime.ttls")
    ap.add_argument("--stream-mode", choices=("both", "non-stream", "stream"), default=None,
                    help="传输方式；不传则沿用配置文件 cache_ttl.lifetime.stream_mode")
    ap.add_argument("--concurrency", type=int, default=None, help="同时在途请求上限（1-16）；不传则沿用配置文件")
    ap.add_argument("--request-timeout", type=float, default=None, help="临时覆盖单次请求总时限（秒）")
    ap.add_argument("--require-headers", action="store_true", help="强制要求返回 Msh 分档响应头（缺头判 FAIL）")
    ap.add_argument("--allow-missing-headers", action="store_true", help="允许缺分档头（仅记证据不足；已有错误头仍失败）")
    ap.add_argument("--dry-run", action="store_true", help="预览计划，不发请求、不等待、不解析通道密钥")
    ap.add_argument("--list", action="store_true", help="显示定时观测计划")
    ap.add_argument("--out-dir", default=None, help="报告根目录，默认 reports/Cache TTL Tests_缓存TTL测试/")
    ap.add_argument("--render-report", metavar="DIR", help="只用已有 summary/JSONL 重新生成报告，不读密钥、不发送请求")
    return ap


def load_lifetime_settings(config):
    """Read cache_ttl.lifetime and vendor-restriction metadata without resolving API keys."""
    defaults = {
        "dry_run": False,
        "protocols": ["chat", "messages"],
        "ttls": ["5m", "1h"],
        "stream_mode": "both",
        "concurrency": 4,
        "baseline_delay_s": 1,
        "heartbeat_interval_s": 30,
        "ttl_windows": copy.deepcopy(DEFAULT_TTL_WINDOWS),
        "rules": copy.deepcopy(DEFAULT_LIFETIME_RULES),
        "enforce_vendor_restriction": False,
        "allowed_vendors": [],
        "vendor_profile": "auto",
        "vendor_profiles": {},
    }
    path = Path(config).expanduser()
    if not path.is_file():
        return defaults
    _, sec, unified = PTC.load_section(str(path.resolve()), "cache_ttl")
    if not unified:
        return defaults
    ex = sec.get("execution") if isinstance(sec.get("execution"), dict) else {}
    lt = sec.get("lifetime") if isinstance(sec.get("lifetime"), dict) else {}
    out = copy.deepcopy(defaults)
    for k in ("dry_run", "protocols", "ttls", "stream_mode", "concurrency", "baseline_delay_s", "heartbeat_interval_s"):
        if k in lt and lt[k] is not None:
            out[k] = copy.deepcopy(lt[k])
    out["ttl_windows"] = _merged_windows(lt.get("ttl_windows"))
    out["rules"] = _merged_rules(lt.get("rules"))
    if "enforce_vendor_restriction" in ex:
        out["enforce_vendor_restriction"] = bool(ex["enforce_vendor_restriction"])
    if isinstance(ex.get("allowed_vendors"), list):
        out["allowed_vendors"] = list(ex["allowed_vendors"])
    if ex.get("vendor_profile"):
        out["vendor_profile"] = str(ex["vendor_profile"])
    if isinstance(sec.get("vendor_profiles"), dict):
        out["vendor_profiles"] = copy.deepcopy(sec["vendor_profiles"])
    return out


def lifetime_channel_profile(config, channel):
    """Read only routing metadata; never resolve API-key environment variables."""
    import yaml
    if not channel:
        raise ValueError("实际运行须指定 --channel；无通道时可用 --dry-run 查看示例计划")
    path = str(Path(config).expanduser().resolve())
    with open(path, encoding="utf-8-sig") as stream:
        raw_file = yaml.safe_load(stream) or {}
    if PTC.is_unified_doc(raw_file):
        sec = raw_file.get("cache_ttl") or {}
        ex = dict(sec.get("execution") or {}) if isinstance(sec, dict) else {}
        merge_base = {"defaults": ex, "channels": raw_file.get("channels") or {}}
        raw = pcc._merge_shared_channels(merge_base, path, suite_id="cache_ttl")
    else:
        raw = pcc._merge_shared_channels(raw_file, path, suite_id="cache_ttl")
    channels = raw.get("channels") or {}
    if channel not in channels:
        raise ValueError(f"找不到通道 {channel!r}")
    defaults = pcc._normalize(raw.get("defaults"), "defaults")
    selected = pcc._normalize(channels[channel], "channels." + channel)
    cfg = dict(defaults)
    cfg.update(selected)
    if (selected.get("profile") or defaults.get("profile") or raw.get("profile")) == "strict":
        cfg.update(pcc._normalize(defaults.get("strict"), "defaults.strict"))
        cfg.update(pcc._normalize(selected.get("strict"), "channels." + channel + ".strict"))
    keys = ("vendor_profile", "family", "profile_model", "type", "model_id", "cache_provider",
            "enforce_vendor_restriction", "allowed_vendors")
    return {key: cfg[key] for key in keys if key in cfg}


async def execute(cfg, plan, concurrency, writer):
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    handlers = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        handlers[sig] = signal.getsignal(sig)
        try:
            loop.add_signal_handler(sig, task.cancel)
        except NotImplementedError:  # Windows event loops lack this API.
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(task.cancel))

    def event(value):
        writer.event(value)
        kind = value["type"]
        if kind == "request_finished":
            rec = value["request"]
            print(f"[{rec['finished_at'] if 'finished_at' in rec else '中断'}] {rec['id']}: {rec['status']}", flush=True)
        elif kind == "observation":
            obs = value["observation"]
            print(f"  {value['case_id']} {obs['label']}: {obs['status']} / {obs['reason']}", flush=True)

    hb_interval = float(((cfg.get("_lifetime_cfg") or {}).get("heartbeat_interval_s")) or 30)

    async def heartbeat():
        while True:
            await asyncio.sleep(hb_interval)
            print(f"[{stamp(time.time())}] TTL 任务运行中；等待不发送保活请求，已完成证据实时保存在 {writer.path}", flush=True)

    monitor = asyncio.create_task(heartbeat())
    try:
        return await run_plan(cfg, plan, concurrency=concurrency, on_event=event)
    finally:
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.remove_signal_handler(sig)
            except NotImplementedError:
                pass
            signal.signal(sig, handlers[sig])


def main(argv=None):
    ap = parser()
    args = ap.parse_args(argv)
    try:
        if args.render_report:
            paths = rerender_report(args.render_report, args.out_dir)
            print(f"报告已更新：{paths['html']}；使用原始证据，未发送模型请求。")
            return 0
        if args.require_headers and args.allow_missing_headers:
            raise ValueError("--require-headers 与 --allow-missing-headers 不能同时使用")
        settings = load_lifetime_settings(args.config)
        protocols = (
            tuple(x.strip() for x in args.protocols.split(",") if x.strip())
            if args.protocols is not None else tuple(settings["protocols"])
        )
        ttls = (
            tuple(x.strip() for x in args.ttls.split(",") if x.strip())
            if args.ttls is not None else tuple(settings["ttls"])
        )
        stream_mode = args.stream_mode if args.stream_mode is not None else settings["stream_mode"]
        concurrency = args.concurrency if args.concurrency is not None else int(settings["concurrency"])
        if not 1 <= concurrency <= 16:
            raise ValueError("concurrency 必须为 1–16")
        if args.request_timeout is not None and (not math.isfinite(args.request_timeout) or args.request_timeout <= 0):
            raise ValueError("--request-timeout 必须为正数（秒）")
        preview = args.dry_run or args.list or bool(settings.get("dry_run"))
        prof = {}
        if args.channel or not preview:
            prof = lifetime_channel_profile(args.config, args.channel)
            if args.cache_provider:
                prof["cache_provider"] = args.cache_provider
            if prof.get("enforce_vendor_restriction") is True:
                allowed, reason = cache._vendor_allowed(pcc, prof)
                if not allowed:
                    raise ValueError(reason)
        vkey, vprof = PTC.resolve_cache_ttl_vendor_profile(
            {"execution": {"vendor_profile": settings.get("vendor_profile", "auto")},
             "vendor_profiles": settings.get("vendor_profiles") or {}},
            prof if args.channel else {"vendor_profile": "kimi"},
            vendor_override=args.vendor_profile,
        )
        lt_mode = vprof.get("lifetime_mode", "explicit_ttl")
        if lt_mode == "implicit_retention" and args.ttls is None:
            offsets = vprof.get("retention_probe_offsets_s") or [60, 180, 300]
            plan = make_retention_plan(protocols, offsets, stream_mode)
        else:
            plan = make_plan(protocols, ttls, stream_mode, ttl_windows=settings["ttl_windows"])
        hdr_mode = (
            "off" if lt_mode == "implicit_retention"
            else "enforce" if args.require_headers
            else "info" if args.allow_missing_headers
            else str((settings.get("rules") or {}).get("headers_check_mode") or "enforce").lower()
        )
        description = plan_summary(plan)
        print(f"TTL 真实时效验证：{description['cohorts']} 组，最多 {description['planned_requests']} 请求，"
              f"并发 {concurrency}，预计 {description['max_idle_seconds'] / 60:g} 分钟 + 预热/请求耗时。")
        print(f"配置文件：{args.config}")
        if vprof:
            print(f"厂商适配档位：{vprof.get('label', vkey)} [lifetime_mode={lt_mode}]")
        hdr_text = {"enforce": "必须返回", "info": "缺失仅记录", "off": "关闭检查(隐式缓存)"}.get(hdr_mode, hdr_mode)
        print(f"每组独立前缀，定时观察不重试。分档头={hdr_text}；"
              f"厂商限制={'开启' if settings.get('enforce_vendor_restriction') else '关闭(全通道开放)'}")
        if preview:
            for c in plan:
                points = ", ".join(f"{o['offset_s']/60:g}min:{o['expect']}" for o in c["observations"])
                print(f"  {c['id']}: 冷写 → {settings['baseline_delay_s']:g}s基线回读 → {points}")
            print("仅预览" + (f"通道 {args.channel} 计划" if args.channel else "计划示例（未选择通道）")
                  + "；未解析通道密钥、未发请求、未验证真实时效。")
            return 0
        cfg = pcc.load_config(args.config, args.channel, cache_provider=args.cache_provider, section="cache_ttl")
        if args.vendor_profile:
            cfg["ttl_vendor_profile"] = args.vendor_profile
        if args.request_timeout is not None:
            cfg["runtime_request_timeout_s"] = args.request_timeout
        if args.require_headers:
            cfg["_cli_require_headers"] = True
            cfg["cache_ttl_require_headers"] = True
        elif args.allow_missing_headers:
            cfg["_cli_allow_missing_headers"] = True
            cfg["cache_ttl_require_headers"] = False
        name = report_basename({"channel_name": cfg.get("channel_name") or args.channel,
                                "model_id": cfg["model_id"], "started_at": datetime.now(TZ).isoformat()}, plan)
        directory = available_directory(pcc.report_root("cache_ttl", args.out_dir, script_file=__file__), name)
        writer = ReportWriter(directory, reserved=True)
        writer.event({"type": "plan", "plan": plan, "summary": description, "concurrency": concurrency,
                      "channel_name": cfg.get("channel_name"), "model_id": cfg["model_id"]})
        summary = asyncio.run(execute(cfg, plan, concurrency, writer))
        writer.finish(summary)
        print(f"结果：{summary['status']}；报告：{writer.paths['html']}")
        return {"PASS": 0, "FAIL": 1, "INCONCLUSIVE": 2, "ERROR": 2, "INTERRUPTED": 130}[summary["status"]]
    except (ValueError, OSError) as exc:
        ap.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
