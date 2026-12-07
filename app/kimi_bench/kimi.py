#!/usr/bin/env python3
"""Kimi 专项能力测试（按实际模型版本）套件（kimi_bench）—— 从流水线执行报告 #6221 反推，可复制、可执行。

K3.1 当前为 23 个节点：原有 20 个能力节点后追加 Chat TTL、流式 TTL 与非法缓存参数校验。
K3 保留以下 12 个节点（与报告一一对应，节点键 → 报告用例）：
  reasoning_effort         feature_probe/kimi_k3_reasoning_effort
  json_mode                feature_probe/kimi_k3_json_mode
  structured_output        feature_probe/kimi_k3_structured_output
  partial_mode             feature_probe/kimi_k3_partial_mode
  tool_choice              feature_probe/kimi_k3_tool_choice
  dynamic_tools            feature_probe/kimi_k3_dynamic_tools
  fixed_params_negative    feature_probe/kimi_k3_fixed_params_negative
  multiturn_passback       feature_probe/kimi_k3_multiturn_passback
  multiturn_drop_reasoning feature_probe/kimi_k3_multiturn_drop_reasoning
  stop_sequence            feature_probe/kimi_k3_stop_sequence
  thinking_field_negative  feature_probe/kimi_k3_thinking_field_negative
  video_understanding      feature_probe/kimi_k3_video_understanding

Mac 免安装依赖运行：
  uv run --with httpx --with pyyaml python kimi.py -c config.yaml --channel dc
"""
from __future__ import annotations
import argparse, base64, copy, datetime, html, json, os, re, sys, time
from typing import Any, Dict, List, Optional

from collections import Counter
import httpx
import yaml

# Shared official registry: imports are offline; no config is copied or changed.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import _response_evidence as EV
import _model_contracts as MC
import _model_capability_config as MCC
from _report_paths import report_root, resolve_report, register_report
import _protocol_config as PC
import _full_report_evidence as FR
import _pcc_evidence_view as PEV

HERE = os.path.dirname(os.path.abspath(__file__))

# ===========================================================================
# 一、用例定义（请求体与断言逐字取自报告 #6221 的「流水线记录」与「执行日志」）
#     请求体键顺序与报告执行日志中实际发出的顺序一致；model / stream /
#     stream_options 由运行器在末尾追加（与报告一致）。
# ===========================================================================
MATH_Q = "9.9 和 9.11 哪个大？请仔细思考后给出详细推理过程再回答。"
TWO_DIGIT_Q1 = "我有一个两位数，十位比个位大 3，十位与个位之和是 9。这个数字是多少？"
TWO_DIGIT_Q2 = "如果把它的十位和个位交换，得到的新数字是多少？"
KALTSIT_SYS = ("下面你扮演凯尔希，请用凯尔希的语气和我对话。凯尔希是手机游戏《明日方舟》中的六星医疗职业医师分支干员。"
               "前卡兹戴尔勋爵，前巴别塔成员，罗德岛高层管理人员之一，罗德岛医疗项目领头人。"
               "在冶金工业、社会学、源石技艺、考古学、历史系谱学、经济学、植物学、地质学等领域皆拥有渊博学识。"
               "于罗德岛部分行动中作为医务人员提供医学理论协助与应急医疗器械，同时也作为罗德岛战略指挥系统的重要组成人员活跃在各项目中。")
TOOL_WEATHER = [{"type": "function", "function": {
    "name": "get_weather", "description": "查询指定城市的当前天气",
    "parameters": {"type": "object",
                   "properties": {"city": {"type": "string", "description": "城市名，例如 北京"}},
                   "required": ["city"]}}}]
TOOL_CALC = [{"type": "function", "function": {
    "name": "Calculator", "description": "计算器，只支持单个算术表达式的求值",
    "parameters": {"type": "object",
                   "properties": {"expr": {"type": "string",
                                           "description": "算术表达式，支持四则运算、指数运算、对数函数、三角函数，使用 javascript 语法"}},
                   "required": ["expr"]}}}]
BOOK_SCHEMA = {"type": "object", "properties": {
    "title": {"type": "string"},
    "authors": {"type": "array", "items": {"type": "string"}},
    "genre": {"type": "string", "enum": ["小说", "非虚构", "诗歌", "散文"]},
    "meta": {"type": "object", "properties": {"year": {"type": "integer"}, "rating": {"type": "number"}},
             "required": ["year", "rating"], "additionalProperties": False}},
    "required": ["title", "authors", "genre", "meta"], "additionalProperties": False}

S200 = {"type": "status_eq", "value": 200}

def _effort_step(key, name, effort):
    req = {"messages": [{"role": "user", "content": MATH_Q}], "max_completion_tokens": 8192}
    if effort:
        req["reasoning_effort"] = effort
    return {"key": key, "name": name, "request": req,
            "assertions": [S200, {"type": "content_nonempty"}, {"type": "reasoning_nonempty"}]}

def _neg_step(key, name, field, value, assertion):
    req = {"messages": [{"role": "user", "content": "你好"}]}
    if field == "frequency_penalty":     # 报告中该条键顺序为 frequency_penalty 在前
        req = {"messages": [{"role": "user", "content": "你好"}], field: value}
    else:
        req[field] = value
    req["max_completion_tokens"] = 64
    return {"key": key, "name": name, "request": req, "assertions": [assertion]}

NODES: Dict[str, Dict[str, Any]] = {
    "reasoning_effort": {
        "report_case": "feature_probe/kimi_k3_reasoning_effort", "icon": "🧠",
        "title": "思考强度 reasoning_effort", "report_status": "passed",
        "steps": [_effort_step("effort_low", "reasoning_effort=low", "low"),
                  _effort_step("effort_high", "reasoning_effort=high", "high"),
                  _effort_step("effort_max", "reasoning_effort=max", "max"),
                  _effort_step("effort_default", "reasoning_effort 缺省(默认 max)", None)]},
    "json_mode": {
        "report_case": "feature_probe/kimi_k3_json_mode", "icon": "🧾",
        "title": "JSON Mode（json_object）", "report_status": "passed",
        "steps": [{"key": "json_object", "name": "json_object 输出",
                   "request": {"messages": [
                       {"role": "system", "content": "请输出 JSON，包含 title（ string）、author（ string）、summary（ string）三个字段。"},
                       {"role": "user", "content": "总结一下：大语言模型正在改变软件测试的方式。"}],
                       "response_format": {"type": "json_object"}, "max_completion_tokens": 4096},
                   "assertions": [S200, {"type": "content_json"},
                                  {"type": "content_json_has_fields", "fields": ["title", "author", "summary"]}]}]},
    "structured_output": {
        "report_case": "feature_probe/kimi_k3_structured_output", "icon": "📐",
        "title": "结构化输出（json_schema strict）", "report_status": "passed",
        "steps": [{"key": "json_schema_strict", "name": "json_schema 严格输出",
                   "request": {"messages": [{"role": "user", "content": "介绍《三体》这本书，按给定 schema 输出结构化信息。"}],
                               "response_format": {"type": "json_schema", "json_schema": {
                                   "name": "book_info", "strict": True, "schema": BOOK_SCHEMA}},
                               "max_completion_tokens": 4096},
                   "assertions": [S200, {"type": "content_json_schema", "schema": BOOK_SCHEMA}]}]},
    "partial_mode": {
        "report_case": "feature_probe/kimi_k3_partial_mode", "icon": "✂️",
        "title": "Partial Mode 续写", "report_status": "passed",
        "steps": [{"key": "partial_continue", "name": "partial 续写",
                   "request": {"messages": [
                       {"role": "system", "content": KALTSIT_SYS},
                       {"role": "user", "content": "你怎么看待特蕾西娅和阿米娅？"},
                       {"role": "system", "content": KALTSIT_SYS},
                       {"role": "assistant", "name": "凯尔希", "content": "", "partial": True}],
                       "max_completion_tokens": 8192},
                   "assertions": [S200, {"type": "manual_review"}]}]},
    "tool_choice": {
        "report_case": "feature_probe/kimi_k3_tool_choice", "icon": "🛠️",
        "title": "tool_choice 控制", "report_status": "passed",
        "steps": [
            {"key": "tool_choice_required", "name": "tool_choice=required",
             "request": {"messages": [{"role": "user", "content": "北京今天天气怎么样？"}],
                         "tools": TOOL_WEATHER, "tool_choice": "required", "max_completion_tokens": 4096},
             "assertions": [S200, {"type": "finish_reason_eq", "value": "tool_calls"}, {"type": "tool_calls_nonempty"}]},
            {"key": "tool_choice_none", "name": "tool_choice=none",
             "request": {"messages": [{"role": "user", "content": "请查询北京的天气，必须调用 get_weather 工具，不要直接回答。"}],
                         "tools": TOOL_WEATHER, "tool_choice": "none", "max_completion_tokens": 4096},
             "assertions": [S200, {"type": "tool_calls_empty"}]},
            {"key": "tool_choice_function", "name": "tool_choice 指定函数",
             "request": {"messages": [{"role": "user", "content": "北京今天天气怎么样？"}],
                         "tools": TOOL_WEATHER,
                         "tool_choice": {"type": "function", "function": {"name": "get_weather"}},
                         "thinking": {"type": "disabled"}, "max_completion_tokens": 4096},
             "assertions": [S200, {"type": "tool_called", "name": "get_weather"}]}]},
    "dynamic_tools": {
        "report_case": "feature_probe/kimi_k3_dynamic_tools", "icon": "🧩",
        "title": "动态注入工具（system.tools）", "report_status": "failed",
        "steps": [{"key": "dynamic_calculator", "name": "动态注入 Calculator",
                   "request": {"messages": [
                       {"role": "system", "content": "你是一个乐于助人的助手。"},
                       {"role": "user", "content": "帮我计算一下 23 * 47 的结果。"},
                       {"role": "system", "tools": TOOL_CALC}], "max_completion_tokens": 4096},
                   "assertions": [S200, {"type": "tool_calls_nonempty"}, {"type": "tool_called", "name": "Calculator"}]}]},
    "fixed_params_negative": {
        "report_case": "feature_probe/kimi_k3_fixed_params_negative", "icon": "🌡️",
        "title": "固定采样参数（反向）", "report_status": "passed",
        "steps": [
            _neg_step("neg_temperature", "temperature=0.7", "temperature", 0.7, {"type": "status_eq", "value": 400}),
            _neg_step("neg_top_p", "top_p=0.5", "top_p", 0.5, {"type": "status_ne", "value": 200}),
            _neg_step("neg_n", "n=2", "n", 2, {"type": "status_ne", "value": 200}),
            _neg_step("neg_presence_penalty", "presence_penalty=0.5", "presence_penalty", 0.5, {"type": "status_ne", "value": 200}),
            _neg_step("neg_frequency_penalty", "frequency_penalty=0.5", "frequency_penalty", 0.5, {"type": "status_ne", "value": 200})]},
    "multiturn_passback": {
        "report_case": "feature_probe/kimi_k3_multiturn_passback", "icon": "🔁",
        "title": "多轮回传 reasoning_content", "report_status": "passed",
        "steps": [
            {"key": "passback_turn1", "name": "第 1 轮",
             "request": {"messages": [{"role": "user", "content": TWO_DIGIT_Q1}], "max_completion_tokens": 4096},
             "assertions": [S200, {"type": "content_nonempty"}]},
            {"key": "passback_turn2", "name": "第 2 轮(原样回传 reasoning_content)",
             "request": {"messages": [{"role": "user", "content": TWO_DIGIT_Q1}, {"$from_step": 0},
                                      {"role": "user", "content": TWO_DIGIT_Q2}], "max_completion_tokens": 4096},
             "assertions": [S200, {"type": "content_nonempty"}]}]},
    "multiturn_drop_reasoning": {
        "report_case": "feature_probe/kimi_k3_multiturn_drop_reasoning", "icon": "🥀",
        "title": "多轮丢弃 reasoning_content", "report_status": "passed",
        "steps": [
            {"key": "drop_turn1", "name": "第 1 轮",
             "request": {"messages": [{"role": "user", "content": TWO_DIGIT_Q1}], "max_completion_tokens": 4096},
             "assertions": [S200, {"type": "content_nonempty"}]},
            {"key": "drop_turn2", "name": "第 2 轮(丢弃 reasoning_content)",
             "request": {"messages": [{"role": "user", "content": TWO_DIGIT_Q1},
                                      {"$from_step": 0, "drop": ["reasoning_content"]},
                                      {"role": "user", "content": TWO_DIGIT_Q2}], "max_completion_tokens": 4096},
             "assertions": [S200, {"type": "manual_review"}]}]},
    "stop_sequence": {
        "report_case": "feature_probe/kimi_k3_stop_sequence", "icon": "🛑",
        "title": "stop 序列遵循", "report_status": "passed",
        "steps": [{"key": "stop_orange", "name": "stop 序列遵循",
                   "request": {"messages": [{"role": "user", "content": "请依次说出：苹果、香蕉、橘子、西瓜、葡萄。每个水果之间用顿号分隔，不要省略。"}],
                               "stop": ["橘子"], "max_completion_tokens": 1024},
                   "assertions": [S200, {"type": "content_nonempty"},
                                  {"type": "content_not_contains", "value": "橘子"},
                                  {"type": "finish_reason_eq", "value": "stop"}]}]},
    "thinking_field_negative": {
        "report_case": "feature_probe/kimi_k3_thinking_field_negative", "icon": "❌",
        "title": "thinking 字段（关闭生效 / 非法值校验）", "report_status": "failed",
        # 原报告 #6221 期望「发送 thinking 即返回非 200」，与 kimi-k3 官方现行为冲突（官方已支持 thinking 参数），
        # 故改为两项：① thinking=disabled 应 200 且无思考内容；② 非法 thinking 值应 400（官方行为，默认关闭，
        # 由配置 thinking_invalid_value_check 或命令行 --thinking-invalid-check 开启）。
        "steps": [{"key": "thinking_disabled_effective", "name": "thinking=disabled 关闭生效",
                   "description": "发送 thinking:{type:disabled}；判定 HTTP 200、正文非空且无 reasoning_content",
                   "request": {"messages": [{"role": "user", "content": "你好"}],
                               "thinking": {"type": "disabled"}, "max_completion_tokens": 256},
                   "assertions": [S200, {"type": "content_nonempty"}, {"type": "reasoning_empty"}]},
                  {"key": "thinking_invalid_value", "name": "thinking 非法值返回 400",
                   "description": "发送 thinking:{type:foo}；官方返回 400 invalid_request_error，判定 HTTP 400",
                   "enabled_by": "thinking_invalid_value_check",
                   "request": {"messages": [{"role": "user", "content": "你好"}],
                               "thinking": {"type": "foo"}, "max_completion_tokens": 64},
                   "assertions": [{"type": "status_eq", "value": 400}]}]},
    "video_understanding": {
        "report_case": "feature_probe/kimi_k3_video_understanding", "icon": "🎬",
        "title": "视频理解（六维总结）", "report_status": "failed", "request_timeout_s": 600,
        "steps": [{"key": "video_six_dim", "name": "视频内容六维总结",
                   "description": "上传 15s base64 MP4 视频，要求六维总结；语义断言为关键视觉元素任一命中",
                   "request": {"messages": [
                       {"role": "system", "content": "你是一个视频内容理解助手，请准确识别视频中的场景、人物、动作、文字和关键信息。"},
                       {"role": "user", "content": [
                           {"type": "video_url", "video_url": {"url": "{{asset:kimi_k3_video_sample.mp4}}"}},
                           {"type": "text", "text": "请识别并总结这个视频的内容，包括：1. 视频主题；2. 主要场景；3. 人物/物体；4. 关键动作；5. 视频中出现的文字；6. 可能的时间线。"}]}],
                       "max_completion_tokens": 2048},
                   "assertions": [S200, {"type": "content_nonempty"},
                                  {"type": "any_of", "any": [{"type": "content_contains", "value": v}
                                                             for v in ("火车", "纸板", "城市", "灯光")]}]}]},
}
NODE_KEYS = list(NODES.keys())

# ===========================================================================
# 一·补、按模型版本选择“期望行为基线”（2026-11-10）
#   NODES 的断言来自 K3（报告 #6221 + 官方通道校正）。被测模型是 K3.1 时改用 K3.1 的期望；
#   都匹配不上（如 kimi-k3.2 / k2.x）→ 仍按 K3 定义发请求收集数据，但所有节点标“不可比”，不判通过/失败。
#   K3.1 的调整只采用 Moonshot 官方文档里写明的行为；社区数据不进判定。
# ===========================================================================
EXPECT_PROFILES: Dict[str, Dict[str, Any]] = {
    "kimi-k3": {
        "label": "Kimi K3",
        "source": "流水线报告 #6221 反推 + 官方通道 kimi-k3 行为校正（thinking 字段）",
        "docs": ["https://platform.kimi.ai/docs/guide/kimi-k3-quickstart"],
        "checked_at": "2026-11-10",
        "official_run_verified": True,
        "step_overrides": {},
    },
    "kimi-k3.1": {
        "label": "Kimi K3.1 Pro",
        "source": "Moonshot 官方文档（K3.1 Pro Quickstart、Model Parameter Reference、Reasoning Effort），2026-11-10 查阅；"
                  "尚未用官方通道 kimi-k3.1-pro 实测校正",
        "docs": ["https://platform.kimi.ai/docs/guide/kimi-k3-1-pro-quickstart",
                 "https://platform.kimi.ai/docs/api/models-overview",
                 "https://platform.kimi.ai/docs/guide/use-reasoning-effort"],
        "checked_at": "2026-11-10",
        "official_run_verified": False,
        # 官方文档写明：K3.1 Pro 与 kimi-k3 参数约束相同；始终思考、不能关闭思维链；thinking 是 K2.x 专属参数。
        # 其余节点（reasoning_effort/json/schema/partial/tool_choice/动态工具/固定采样参数/多轮回传/stop/视频）官方文档与 K3 一致，沿用 K3 断言。
        "step_overrides": {
            "tool_choice_function": {
                "request_drop": ["thinking"],
                "note": "K3.1：请求去掉 thinking:{type:disabled}（官方：K3.1 Pro 始终思考，thinking 仅 K2.x 参数），只考察 tool_choice 指定函数",
            },
            "thinking_disabled_effective": {
                "assertions": [{"type": "manual_review"}],
                "note": "K3.1：官方文档写明“K3.1 Pro 始终思考、不能关闭思维链”，K3 的“关闭生效”期望不适用；本项仅记录响应，不判定",
            },
        },
    },
}


from kimi_bench import k31_profile as K31
from kimi_bench import kimi_cache as CACHE
from kimi_bench import kimi_unified as KU
K31.install(EXPECT_PROFILES, NODES)
# The current official parameter table explicitly covers K3 and K3.1; no historical channel behavior is a contract.
EXPECT_PROFILES["kimi-k3"].update(copy.deepcopy(EXPECT_PROFILES["kimi-k3.1"]))
EXPECT_PROFILES["kimi-k3"]["label"] = "Kimi K3（Moonshot公开规范）"
EXPECT_PROFILES["kimi-k3"]["checked_at"] = "2026-11-21"
EXPECT_PROFILES["kimi-k3"]["official_run_verified"] = False
EXPECT_PROFILES["kimi-k3.1"] = K31.enhance_profile(EXPECT_PROFILES["kimi-k3.1"])

def nodes_for(cfg):
    """Effective version-isolated plan; unified config builds deduplicated K3 / K3.1 nodes without duplicate TTL."""
    if isinstance(cfg, dict) and cfg.get("_unified_section_doc"):
        variant = cfg.get("_variant") or cfg.get("_expect_profile_key") or "kimi-k3"
        return KU.build_plan(cfg, cfg["_unified_section_doc"], variant)
    if cfg.get("_expect_profile_key") != "kimi-k3.1":return NODES
    plan=copy.deepcopy(NODES)
    if "multiturn_drop_reasoning" in plan:plan["multiturn_drop_reasoning"]["observation_only"]=True
    if "tool_choice" in plan and "dynamic_tools" in plan:plan.update(K31.extra_nodes(NODES))
    plan = K31.enhance_nodes(plan)
    plan.update(CACHE.nodes(cfg))
    return plan


def _model_tokens(mid):
    s = (mid or "").strip().lower()
    if "/" in s:
        s = s.rsplit("/", 1)[-1]
    return [t for t in re.split(r"[-_.\s]+", s) if t]


def profile_match_score(model_id, key):
    """仅匹配已核验的精确公开型号；供应商后缀不自动等价。"""
    c = MC.resolve({'model_id': model_id})
    return 100 if c and c.get('profile') == key else 0


def resolve_expect_profile(model_id, forced=None):
    """返回 (profile_key|None, profile|None, 说明)。forced 可为 auto / none / 档案键。"""
    if forced and forced not in ("auto",):
        if forced == "none":
            return None, None, "手动指定 --expect-profile none：不使用期望基线（全部不可比）"
        if forced not in EXPECT_PROFILES:
            raise SystemExit(f"未知期望基线 {forced!r}，可选: {list(EXPECT_PROFILES)} / auto / none")
        k = forced
        note = f"手动指定 --expect-profile {k}"
        if not profile_match_score(model_id, k):
            note += f"（⚠️ 与被测模型 {model_id} 不是同版本，结论仅供参考）"
        return k, EXPECT_PROFILES[k], note
    best, bs = None, 0
    for k in EXPECT_PROFILES:
        s = profile_match_score(model_id, k)
        if s > bs:
            best, bs = k, s
    if not best:
        return None, None, f"缺少同版本期望基线/不可比：{model_id!r} 未匹配到 {list(EXPECT_PROFILES)}（按 K3 定义发请求仅供参考）"
    return best, EXPECT_PROFILES[best], f"自动匹配（{model_id!r} → {best}）"


def apply_expect_profile(step, profile):
    """按期望档案调整单个用例（不修改 NODES 原对象）。返回 (step副本, 调整说明|None)。"""
    ov = ((profile or {}).get("step_overrides") or {}).get(step["key"])
    if not ov:
        return step, None
    s = copy.deepcopy(step)
    for k in ov.get("request_drop") or []:
        s["request"].pop(k, None)
    if "request" in ov:s["request"] = copy.deepcopy(ov["request"])
    if "name" in ov:s["name"] = ov["name"]
    if "assertions" in ov:
        s["assertions"] = copy.deepcopy(ov["assertions"])
    s["profile_note"] = ov.get("note")
    return s, ov.get("note")

# ===========================================================================
# 二、通用工具
# ===========================================================================
def deep_merge(a, b):
    out = copy.deepcopy(a or {})
    for k, v in (b or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out

# ---- 公共通道：合并上级目录的 channels.yaml（见 ../_shared_channels.py；找不到时只用本 config.yaml，行为同改造前）----
SHARED_SUITE_ID = "kimi"


def _merge_shared_channels(raw, cfg_path):
    mod = sys.modules.get("_shared_channels")
    if mod is None:
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "_shared_channels.py")
        if not os.path.isfile(p):
            return raw
        import importlib.util
        spec = importlib.util.spec_from_file_location("_shared_channels", p)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["_shared_channels"] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            sys.modules.pop("_shared_channels", None)
            raise
    return mod.merge_into(raw, SHARED_SUITE_ID, cfg_path, __file__)


def load_config(path, channel, variant=None):
    with open(path, "r", encoding="utf-8-sig") as f:
        raw = yaml.safe_load(f) or {}
    unified = MCC.is_unified_doc(raw)
    merged_raw = _merge_shared_channels({"channels": raw.get("channels") or {}} if unified else raw, path)
    ch_name = channel
    channels = merged_raw.get("channels") or {}
    if not ch_name:
        print("未指定通道：必须用 --channel 手动选择一个通道（不再自动使用 default_channel）。可选: " + str(list(channels)), file=sys.stderr)
        sys.exit(2)
    if ch_name not in channels:
        raise SystemExit(f"找不到通道 {ch_name!r}，可选: {list(channels)}")
    ch_cfg = channels[ch_name]
    if unified:
        chosen_variant = variant or MCC.detect_variant_from_channel("kimi", ch_cfg)
        sec_key = MCC.normalize_section(chosen_variant)
        if sec_key not in ("kimi_k3", "kimi_k3_1"):
            raise SystemExit(f"Kimi 专项仅支持 kimi-k3 / kimi-k3.1 变体，收到: {chosen_variant!r}")
        _, sec_doc, _ = MCC.load_section(path, sec_key)
        defaults = copy.deepcopy(sec_doc.get("execution") or {})
        cfg = deep_merge(defaults, ch_cfg)
        cfg["_unified_config"] = True
        cfg["_unified_section"] = sec_key
        cfg["_unified_section_doc"] = sec_doc
        cfg["_variant"] = "kimi-k3.1" if sec_key == "kimi_k3_1" else "kimi-k3"
        cfg["_nodes_cfg"] = sec_doc.get("nodes") or {}
        cfg["_variant_info"] = sec_doc.get("variant_info") or {}
        vinfo = cfg["_variant_info"]
        cfg["_expect_profile_key"] = cfg["_variant"]
        cfg["_expect_profile"] = {
            "label": str(vinfo.get("title") or cfg["_variant"]),
            "source": "Moonshot 官方公开文档 + config/model_capability_config.yaml 统一规则配置",
            "docs": list(vinfo.get("docs") or []),
            "checked_at": "2026-11-21",
            "official_run_verified": True,
        }
        cfg["_expect_profile_how"] = "统一规则配置 config/model_capability_config.yaml（按变体隔离）"
    else:
        cfg = deep_merge(merged_raw.get("defaults") or {}, ch_cfg)
        cfg["_unified_config"] = False
        if variant:
            sec_key = MCC.normalize_section(variant)
            cfg["_variant"] = "kimi-k3.1" if sec_key == "kimi_k3_1" else "kimi-k3"
    cfg["_channel_key"] = ch_name
    cfg["_config_dir"] = os.path.dirname(os.path.abspath(path))
    cfg["_config_path"] = os.path.abspath(path)
    for k in ("base_url", "model_id"):
        if not cfg.get(k):
            raise SystemExit(f"通道 {ch_name!r} 缺少 {k}")
    return cfg


def _report_base(channel_name, model_id, suite, ts, nodes=None, cases=None, all_nodes=None, all_cases=None):
    """报告目录/文件名：通道名称_模型id_用例名称[-部分节点(..)/用例(..)]_时间日期。"""
    def clean(s, n=60):
        s = re.sub(r'[\\/:*?"<>|\s]+', "_", str(s or "")).strip("_.")
        return s[:n] or "x"
    def pick(arg):
        if not arg:
            return []
        if isinstance(arg, str):
            arg = arg.split(",")
        return [str(x).strip() for x in arg if str(x).strip()]
    def fmt(xs):
        return "(" + ("+".join(xs) if len(xs) <= 3 else "+".join(xs[:3]) + f"等{len(xs)}个") + ")"
    scope = []
    ns = pick(nodes)
    if ns and [x.lower() for x in ns] != ["all"] and not (all_nodes and set(ns) >= set(map(str, all_nodes))):
        scope.append("节点" + fmt(ns))
    cs = pick(cases)
    if cs and not (all_cases and set(cs) >= set(map(str, all_cases))):
        scope.append("用例" + fmt(cs))
    tag = suite + ("-部分" + "-".join(scope) if scope else "")
    return f"{clean(channel_name)}_{clean(model_id)}_{clean(tag, 120)}_{ts}"

def safe_name(s):
    s = re.sub(r"[^\w\u4e00-\u9fff\-.]+", "_", (s or "").strip(), flags=re.U)
    return s.strip("_")[:80] or "x"

def mask(k):
    if not k:
        return ""
    return k[:2] + "***" if len(k) <= 8 else k[:4] + "***" + k[-4:]

def now_ts():
    return datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

def trunc(s, n):
    s = s if isinstance(s, str) else ("" if s is None else str(s))
    return s if len(s) <= n else s[:n] + f"...[truncated {len(s)-n} chars]"

def _evidence_fence(text, language=""):
    text = str(text or "")
    mark = "`" * max(3, max((len(m.group()) for m in re.finditer(r"`+", text)), default=0) + 1)
    return mark + language + "\n" + text + "\n" + mark

def _shorten_body_for_log(body, limit=600):
    """仅用于终端 dry-run 预览；持久化报告不调用此函数。"""
    def walk(x):
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items()}
        if isinstance(x, list):
            return [walk(v) for v in x]
        if isinstance(x, str) and len(x) > limit:
            return x[:limit] + f"...[truncated {len(x)-limit} chars]"
        return x
    return walk(body)

# ===========================================================================
# 三、请求层：OpenAI Chat Completions（流式 SSE，与报告一致）
# ===========================================================================
SAVE_LIMIT = 8192   # 兼容历史配置/调用；报告不再按此值截断原始证据

def chat_request(cfg, payload, *, stream=True, timeout=300.0):
    transport = PC.resolve_protocol(cfg, "chat")
    url, headers = transport["url"], transport["headers"]
    r = {"url": url, "status": 0, "error": None, "content": "", "reasoning": "", "tool_calls": [],
         "finish_reasons": [], "usage": {}, "model": None, "resp_headers": {}, "raw_text": "",
         "latency_ms": None, "ttfb_ms": None, "ttft_ms": None,
         "timeout_s": timeout, "stream": bool(payload.get("stream", stream)),
         "request_headers": PC.redact(headers, PC.secrets_of(cfg))}
    t0 = time.perf_counter()
    received = None
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout, connect=30.0), verify=cfg.get("verify_ssl", cfg.get("verify_tls", True)), trust_env=cfg.get("trust_env", False)) as client:
            with client.stream("POST", url, headers=headers, json=payload) as resp:
                r["ttfb_ms"] = (time.perf_counter() - t0) * 1000
                received = FR.track_received(resp)
                r["status"] = resp.status_code
                r["resp_headers"] = dict(resp.headers)
                ctype = (resp.headers.get("content-type") or "").lower()
                if "text/event-stream" not in ctype:
                    text = resp.read().decode("utf-8", "replace")
                    r["raw_text"] = text
                    if resp.status_code >= 400:
                        r["error"] = text.strip()[:2000] or f"HTTP {resp.status_code}"
                    try:   # 非流式 JSON 兜底解析
                        obj = json.loads(text)
                        if obj.get("error"):r["error"] = json.dumps(obj["error"],ensure_ascii=False)
                        for ch in obj.get("choices") or []:
                            m = ch.get("message") or {}
                            r["assistant_message"] = copy.deepcopy(m)
                            r["content"] += m.get("content") or ""
                            r["reasoning"] += m.get("reasoning_content") or ""
                            r["tool_calls"] += m.get("tool_calls") or []
                            if ch.get("finish_reason"):
                                r["finish_reasons"].append(ch["finish_reason"])
                        r["usage"] = obj.get("usage") or {}
                    except Exception as e:
                        if resp.status_code < 400:r["error"] = "响应JSON解析失败: " + type(e).__name__
                else:
                    raw, tcs = [], []
                    for line in resp.iter_lines():
                        if isinstance(line, bytes):
                            line = line.decode("utf-8", "replace")
                        raw.append(line)
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            obj = json.loads(data)
                        except Exception as e:
                            r["error"] = "SSE解析失败: " + type(e).__name__
                            continue
                        if obj.get("error"):
                            r["error"] = json.dumps(obj["error"], ensure_ascii=False)
                        r["model"] = obj.get("model") or r["model"]
                        if obj.get("usage"):
                            r["usage"] = obj["usage"]
                        for ch in obj.get("choices") or []:
                            if ch.get("finish_reason"):
                                r["finish_reasons"].append(ch["finish_reason"])
                            if ch.get("usage") and not r["usage"]:
                                r["usage"] = ch["usage"]
                            d = ch.get("delta") or {}
                            if (d.get("content") or d.get("reasoning_content") or d.get("tool_calls")) and r["ttft_ms"] is None:
                                r["ttft_ms"] = (time.perf_counter() - t0) * 1000
                            if d.get("content"):
                                r["content"] += d["content"]
                            if d.get("reasoning_content"):
                                r["reasoning"] += d["reasoning_content"]
                            for tc in d.get("tool_calls") or []:
                                idx = tc.get("index", 0)
                                while len(tcs) <= idx:
                                    tcs.append({"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                                if tc.get("id"):
                                    tcs[idx]["id"] = tc["id"]
                                fn = tc.get("function") or {}
                                tcs[idx]["function"]["name"] += fn.get("name") or ""
                                tcs[idx]["function"]["arguments"] += fn.get("arguments") or ""
                    r["tool_calls"] = tcs
                    r["raw_text"] = "\n".join(raw)
                    if resp.status_code >= 400 and not r["error"]:
                        r["error"] = f"HTTP {resp.status_code}"
    except Exception as e:
        if "raw" in locals():
            r["raw_text"] = "\n".join(raw)
        r["status"] = 0
        r["error"] = f"{type(e).__name__}: {e}"
    r["latency_ms"] = (time.perf_counter() - t0) * 1000
    if received is not None:
        # Report evidence includes interrupted JSON and unfinished SSE lines;
        # joining the bytes happens after the original latency measurement.
        r["raw_text"] = FR.received_text(received)
    return r

# ===========================================================================
# 四、断言引擎（与报告断言类型一一对应）
# ===========================================================================
def _json_equal(left, right):
    """JSON value equality: object order is irrelevant; booleans are not numbers."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_json_equal(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_json_equal(a, b) for a, b in zip(left, right))
    return left == right


def _schema_errors(inst, sch, path="$"):
    """迷你 JSON Schema 校验（覆盖本用例用到的 type/properties/required/additionalProperties/items/enum）。"""
    errs = []
    t = sch.get("type")
    if isinstance(t, list):
        alternatives = [_schema_errors(inst, dict(sch, type=kind), path) for kind in t]
        return [] if any(not errors for errors in alternatives) else [f"{path}: 不符合联合类型 {t}"]
    tmap = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}
    if t == "integer":
        if not (isinstance(inst, int) and not isinstance(inst, bool)):
            return [f"{path}: 期望 integer，实际 {type(inst).__name__}"]
    elif t == "number":
        if not (isinstance(inst, (int, float)) and not isinstance(inst, bool)):
            return [f"{path}: 期望 number，实际 {type(inst).__name__}"]
    elif t in tmap and not isinstance(inst, tmap[t]):
        return [f"{path}: 期望 {t}，实际 {type(inst).__name__}"]
    if "enum" in sch and not any(_json_equal(inst, v) for v in sch["enum"]):
        errs.append(f"{path}: {inst!r} 不在 enum {sch['enum']}")
    if t == "object":
        props = sch.get("properties") or {}
        for k in sch.get("required") or []:
            if k not in inst:
                errs.append(f"{path}: 缺少必填字段 {k}")
        if sch.get("additionalProperties") is False:
            for k in inst:
                if k not in props:
                    errs.append(f"{path}: 不允许的额外字段 {k}")
        for k, v in inst.items():
            if k in props:
                errs += _schema_errors(v, props[k], f"{path}.{k}")
    if t == "array" and "items" in sch:
        for i, v in enumerate(inst):
            errs += _schema_errors(v, sch["items"], f"{path}[{i}]")
    return errs

def _parse_json_content(s):
    s = (s or "").strip()
    try:
        return json.loads(s), None
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"

def _evaluate_original(a, r):
    """返回 (verdict, detail)。verdict ∈ PASS / FAIL / INFO。
    硬规则：status==0（连接失败/超时等传输层错误）时任何断言都判 FAIL，包括反向用例。"""
    t = a["type"]
    st = r["status"]
    if st == 0:
        return "FAIL", f"{t}: 请求未完成（传输层错误，status=0）：{r.get('error')}"
    if t == "status_eq":
        return ("PASS" if st == a["value"] else "FAIL"), f"status_eq: http_status={st}, 期望 {a['value']}"
    if t == "status_ne":
        ok = st != a["value"] and st >= 100
        return ("PASS" if ok else "FAIL"), f"status_ne: http_status={st}, 期望非 {a['value']}"
    if t == "content_nonempty":
        n = len(r["content"])
        return ("PASS" if n > 0 else "FAIL"), f"content_nonempty: content 长度 {n}"
    if t == "reasoning_nonempty":
        n = len(r["reasoning"])
        return ("PASS" if n > 0 else "FAIL"), f"reasoning_nonempty: reasoning_content 长度 {n}"
    if t == "reasoning_empty":
        n = len(r["reasoning"])
        return ("PASS" if n == 0 else "FAIL"), f"reasoning_empty: reasoning_content 长度 {n}，期望 0"
    if t == "content_json":
        obj, err = _parse_json_content(r["content"])
        if err:
            return "FAIL", f"content_json: content 不是合法 JSON（{err}）"
        return "PASS", f"content_json: content 为合法 JSON ({type(obj).__name__})"
    if t == "content_json_has_fields":
        obj, err = _parse_json_content(r["content"])
        if err or not isinstance(obj, dict):
            return "FAIL", f"content_json_has_fields: content 不是 JSON 对象（{err or type(obj).__name__}）"
        miss = [f for f in a["fields"] if f not in obj]
        return ("FAIL", f"content_json_has_fields: 缺少字段 {miss}") if miss else \
               ("PASS", f"content_json_has_fields: 字段齐全: {a['fields']}")
    if t == "content_json_schema":
        obj, err = _parse_json_content(r["content"])
        if err:
            return "FAIL", f"content_json_schema: content 不是合法 JSON（{err}）"
        errs = _schema_errors(obj, a["schema"])
        return ("FAIL", "content_json_schema: " + "; ".join(errs[:6])) if errs else \
               ("PASS", "content_json_schema: content 通过 JSON Schema 校验")
    if t == "content_json_eq":
        obj, err = _parse_json_content(r["content"])
        ok = err is None and _json_equal(obj, a["value"])
        return ("PASS" if ok else "FAIL"), f"content_json_eq: {err or repr(obj)[:300]}；期望 {a['value']!r}"
    if t == "tool_arguments_schema":
        calls = r.get("tool_calls") or []
        if len(calls) != a.get("count", 1):
            return "FAIL", f"tool_arguments_schema: 调用次数 {len(calls)}，期望 {a.get('count', 1)}"
        seen = set()
        for call in calls:
            fn = call.get("function") or {}
            cid = call.get("id")
            if call.get("type") != "function" or not isinstance(cid, str) or not cid.strip() or cid in seen or fn.get("name") != a["name"]:
                return "FAIL", "tool_arguments_schema: 工具类型、名称或唯一 call_id 不符"
            seen.add(cid)
            args, err = _parse_json_content(fn.get("arguments"))
            if err:
                return "FAIL", "tool_arguments_schema: 参数不是合法 JSON：" + err
            errs = _schema_errors(args, a["schema"])
            if errs:
                return "FAIL", "tool_arguments_schema: " + "; ".join(errs[:6])
        return "PASS", "tool_arguments_schema: 次数、名称、call_id 和参数 schema 全部符合"
    if t == "manual_review":
        return "INFO", "manual_review: 人工复核项，仅记录、不自动通过"
    if t == "finish_reason_eq":
        fr = r["finish_reasons"]
        return ("PASS" if a["value"] in fr else "FAIL"), f"finish_reason_eq: finish_reasons={fr}, 期望含 {a['value']}"
    names = [tc["function"]["name"] for tc in r["tool_calls"] if tc.get("function")]
    if t == "tool_calls_nonempty":
        return ("PASS" if names else "FAIL"), f"tool_calls_nonempty: tool_calls={names or '无'}"
    if t == "tool_calls_empty":
        return ("PASS" if not names else "FAIL"), f"tool_calls_empty: tool_calls={names or '无'}"
    if t == "tool_called":
        return ("PASS" if a["name"] in names else "FAIL"), f"tool_called: tool_calls={names or '无'}, 期望调用 {a['name']}"
    if t == "content_eq":
        c = r["content"]
        return ("PASS" if c == a["value"] else "FAIL"), f"content_eq: content={c[:200]!r}, 期望 {a['value']!r}"
    if t == "prefixed_content_eq":
        c = a["prefix"] + (r.get("content") or "")
        return ("PASS" if c == a["value"] else "FAIL"), f"prefixed_content_eq: 前缀拼接后={c[:200]!r}，期望 {a['value']!r}"
    if t == "content_not_contains":
        ok = a["value"] not in r["content"]
        return ("PASS" if ok else "FAIL"), f"content_not_contains: content {'不含' if ok else '包含'} {a['value']!r}"
    if t == "content_contains":
        ok = a["value"] in r["content"]
        return ("PASS" if ok else "FAIL"), f"content_contains: content {'含' if ok else '不含'} {a['value']!r}"
    if t == "any_of":
        subs = [evaluate(x, r) for x in a["any"]]
        if any(v == "PASS" for v, _ in subs):
            hit = [d for v, d in subs if v == "PASS"]
            return "PASS", "any_of: 命中 " + " | ".join(hit)
        return "FAIL", "any_of 全部失败: " + " | ".join(f"{v} {d}" for v, d in subs)
    return "FAIL", f"未知断言类型 {t}"

def _inspect_http_response(r, case_key=None):
    """Share the existing unsupported-thinking classifier across its four probes."""
    import _http_rejection_evidence as HR
    return K31.inspect_http_response(r, case_key, HR)


def evaluate(a,r,cfg=None):
    t=a['type'];st=r.get('status');http=_inspect_http_response(r)
    if http['state'] in ('ERROR','NC'):
        if t in ('kimi_fixed_param_rejection','kimi_specified_tool_rejection'):
            res=KU.evaluate_unified_assertion(a,r,http,EV,cfg or {})
            if res is not None:return res
        return http['state'],http['reason']
    # Unified configurable assertions (multimodal, configurable rejection modes, etc.)
    uni_res=KU.evaluate_unified_assertion(a,r,http,EV,cfg or {})
    if uni_res is not None:return uni_res
    # A complete API rejection is observable behaviour, not a transport error.
    # Positive unsupported functionality still FAILs its original assertions.
    if t.startswith('k31_'):
        result=K31.evaluate(a,r,http,EV)
        if result is not None:return result
    if http['state']=='REJECTED':return _evaluate_original(a,r)
    if t=='finish_reason_eq' and a.get('value')!='length' and EV.truncated(r):
        return 'NC',EV.NC_TEXT+'；正常结束条件未能验证'
    if t=='any_of':
        subs=[evaluate(x,r) for x in a['any']]
        if any(v=='PASS' for v,d in subs):return 'PASS','any_of: 已有完整证据命中'
        state=EV.aggregate(v for v,d in subs)
        return state,'any_of: '+' | '.join(d for v,d in subs)
    if t=='tool_arguments_schema' and EV.truncated(r):
        # A complete wrong identity/value remains a failure. Incomplete arguments
        # or an unfinished call count cannot prove compliance.
        calls=r.get('tool_calls') or []
        for call in calls:
            fn=call.get('function') or {}
            if fn.get('name') and fn['name']!=a['name']:
                return 'FAIL','tool_arguments_schema: 工具名称不符'
            args,err=_parse_json_content(fn.get('arguments'))
            if not err and _schema_errors(args,a['schema']):
                return 'FAIL','tool_arguments_schema: 完整参数值不符合 schema'
        return 'NC',EV.NC_TEXT+'；工具调用尚未完整结束'
    original=_evaluate_original(a,r)
    content=r.get('content') or ''
    if t=='content_not_contains' and a.get('value') in content:return original
    if t=='content_eq' and content and not str(a.get('value','')).startswith(content):return original
    if t.startswith('content_json') and content.strip():
        parsed,err=_parse_json_content(content)
        if not err:return original # complete valid JSON already proves schema/field violations
    content_types={'content_nonempty','content_json','content_json_has_fields','content_json_schema',
                   'content_eq','prefixed_content_eq','content_contains','content_not_contains','content_json_eq','tool_arguments_schema','tool_calls_nonempty','tool_called'}
    if t in content_types:
        if t=='content_eq' and a.get('value')=='':return original # explicitly testing empty output
        missing=not content.strip() and not r.get('tool_calls')
        # Complete valid JSON is sufficient evidence even with a length finish; malformed partial JSON is not.
        needs_whole=t in ('content_eq','prefixed_content_eq','content_not_contains')
        if missing or (EV.truncated(r) and (original[0]!='PASS' or needs_whole)):
            return 'NC',EV.NC_TEXT+'; '+str(EV.diagnostics(r))
    return original

# ===========================================================================
# 五、步骤执行
# ===========================================================================
def _resolve_assets(obj, cfg):
    """把 {{asset:...}} 替换为离线的 data:<mime>;base64,...（支持 PNG/JPG/MP4）。"""
    if isinstance(obj, dict):
        return {k: _resolve_assets(v, cfg) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_resolve_assets(v, cfg) for v in obj]
    if isinstance(obj, str) and re.fullmatch(r"\{\{asset:(.+?)\}\}", obj):
        return KU.resolve_asset_url(obj, cfg, HERE)
    return obj

def output_budget_for(step,cfg):
    if step.get('preserve_request_budget'):
        return {}
    body=step['request']
    assertions=step.get('assertions') or []
    dedicated=bool(body.get('stop')) or any((a.get('type')=='finish_reason_eq' and a.get('value')=='length') or (a.get('type')=='status_ne' and a.get('value')==200) or (a.get('type')=='status_eq' and a.get('value')!=200) for a in assertions)
    if dedicated:return {}
    cc=(cfg.get('cases') or {}).get(step['key']) or {}
    fields=('max_tokens','max_completion_tokens','max_output_tokens')
    explicit=any(k in source for source in (cc,cfg.get('extra_body') or {}) for k in fields)
    if not explicit and any(k in body for k in fields):return {}
    return EV.safety_budget(cfg,cc)

class DependencyBlocked(RuntimeError):
    pass

def step_dependencies(step):
    dependencies = set(step.get("depends_on") or [])
    for message in step["request"]["messages"]:
        for field in ("$from_step", "$tool_results_from_step"):
            if isinstance(message, dict) and field in message:
                dependencies.add(message[field])
    return dependencies


def selected_step_indices(steps, case_filter=None):
    """Include transitive prerequisites; reject invalid forward/cyclic references."""
    need = {i for i, step in enumerate(steps) if not case_filter or step["key"] in case_filter}
    pending = list(need)
    while pending:
        index = pending.pop()
        for dependency in step_dependencies(steps[index]):
            if type(dependency) is not int or not 0 <= dependency < index:
                raise ValueError(f"步骤 {steps[index]['key']} 的前置索引无效：{dependency!r}")
            if dependency not in need:
                need.add(dependency)
                pending.append(dependency)
    return need


def planned_request_count(cfg, nodes=None, case_filter=None):
    """Count physical requests, including paired cache writes/reads and prerequisites."""
    plan = nodes_for(cfg)
    count = 0
    for key in (nodes if nodes is not None else plan):
        steps = plan[key]["steps"]
        for index in selected_step_indices(steps, case_filter):
            step = steps[index]
            if not step.get("enabled_by") or cfg.get(step["enabled_by"]):
                count += step.get("request_count", 1)
    return count


def build_request(step, prev_results, cfg):
    msgs = []
    for m in step["request"]["messages"]:
        if isinstance(m, dict) and "$from_step" in m:
            pr = prev_results.get(m["$from_step"])
            if cfg.get("_dry_run") and not pr:
                msgs.append(copy.deepcopy(m))
                continue
            if not pr or pr["status"] != 200 or not (pr["content"] or pr["tool_calls"]):
                raise DependencyBlocked(f"前置步骤 #{m['$from_step']} 未成功，无法构造回传消息")
            if pr.get("_evidence_status", "PASS") != "PASS":
                raise DependencyBlocked(f"前置步骤 #{m['$from_step']} 未通过，停止依赖请求")
            am = copy.deepcopy(pr.get("assistant_message") or {"role": "assistant", "content": pr["content"]})
            am.setdefault("role", "assistant")
            if pr["reasoning"]:
                am["reasoning_content"] = pr["reasoning"]
            if pr["tool_calls"]:
                am["tool_calls"] = pr["tool_calls"]
            for k in m.get("drop") or []:
                am.pop(k, None)
            msgs.append(am)
        elif isinstance(m, dict) and "$tool_results_from_step" in m:
            pr=prev_results.get(m["$tool_results_from_step"]) or {}
            if cfg.get("_dry_run") and not pr:
                msgs.append(copy.deepcopy(m))
                continue
            if pr.get("_evidence_status", "PASS") != "PASS":
                raise DependencyBlocked("前置工具调用未通过，停止依赖请求")
            calls=pr.get("tool_calls") or []
            if not calls:raise DependencyBlocked("前置步骤未产生工具调用，不能伪造tool_call_id")
            for call in calls:
                if not call.get("id"):raise DependencyBlocked("前置工具调用缺少call_id")
                msgs.append({"role":"tool","tool_call_id":call["id"],"content":json.dumps(m["fixture"],ensure_ascii=False)})
        else:
            msgs.append(copy.deepcopy(m))
    body = {}
    for k, v in step["request"].items():
        body[k] = msgs if k == "messages" else copy.deepcopy(v)
    budget=output_budget_for(step,cfg)
    if budget:
        for key in ('max_tokens','max_completion_tokens','max_output_tokens'):body.pop(key,None)
        body.update(budget)
    body["model"] = cfg["model_id"]
    body["stream"] = step["request"].get("stream", True)
    if body["stream"]:body["stream_options"] = {"include_usage": True}
    else:body.pop("stream_options",None)
    return _resolve_assets(PC.prepare_payload(cfg,"chat",body), cfg)

def _exec_log(step, body, r, verdicts):
    lines = [f"=== {step['name']} ==="]
    if step.get("description"):
        lines.append(step["description"])
    lines.append("# 请求头")
    lines += [f"{k}: {v}" for k, v in r.get("request_headers", {}).items()]
    lines.append("# 请求体")
    lines.append(json.dumps(body, ensure_ascii=False))
    lines.append("# 响应头")
    keep = ("date", "content-type", "content-length", "transfer-encoding", "x-tokenwoo-request-id", "x-request-id")
    lines += [f"{k}: {v}" for k, v in (r.get("resp_headers") or {}).items() if k.lower() in keep]
    if r["status"] == 0:
        lines.append(f"error: {r.get('error')}")
    elif r["status"] >= 400:
        lines.append("error: " + (r.get("raw_text") or ""))
    else:
        lines.append(r.get("raw_text") or "")
    for v, d in verdicts:
        lines.append(f"{v} {d}")
    return "\n".join(lines)

def run_step(step, idx, prev_results, cfg, timeout):
    t_start = datetime.datetime.now().strftime("%H:%M:%S")
    try:
        if not cfg.get("_dry_run"):
            for dependency in step.get("depends_on") or []:
                prior = prev_results.get(dependency) or {}
                if prior.get("_evidence_status") != "PASS":
                    raise DependencyBlocked(f"前置步骤 #{dependency} 未通过，停止依赖请求")
        body = build_request(step, prev_results, cfg)
    except Exception as e:
        setup_status="BLOCKED" if isinstance(e,DependencyBlocked) else "ERROR"
        return {"key": step["key"], "name": step["name"], "verdict": setup_status, "start": t_start,
                "summary": f"构造请求失败：{e}", "checks": [{"verdict": setup_status, "detail": (EV.NC_TEXT if setup_status=="NC" else "构造请求错误")}],
                "request": None, "response": None, "log": f"=== {step['name']} ===\n构造请求失败：{e}"}, None
    if cfg.get("_dry_run"):
        print(json.dumps(_shorten_body_for_log(body, 200), ensure_ascii=False))
        return None, None
    r = chat_request(cfg, body, timeout=timeout)
    r["_case_key"]=step["key"]
    import _http_rejection_evidence as HR
    http_evidence=_inspect_http_response(r,step["key"])
    # Explicit truncation/stop contract probes retain their original fixed semantics.
    dedicated=bool(body.get('stop')) or any(a.get('type')=='finish_reason_eq' and a.get('value')=='length' for a in step['assertions'])
    if dedicated and r.get('status')==200 and not r.get('error'):
        verdicts = [
            (KU.evaluate_unified_assertion(a, r, http_evidence, EV, cfg or {}) or _evaluate_original(a, r))
            for a in step["assertions"]
        ]
    else:
        verdicts = [evaluate(a, r, cfg) for a in step["assertions"]]
    supplemental = [K31.evaluate(a, r, http_evidence, EV)
                    for a in step.get("supplemental_assertions", [])]
    hard = [v for v, _ in verdicts if v not in ("INFO", "WARN")]
    has_warn = any(v == "WARN" for v, _ in verdicts)
    has_info = any(v == "INFO" for v, _ in verdicts)
    if any(v in ("ERROR","FAIL","NC") for v in hard):
        verdict = EV.aggregate(hard)
    elif has_warn:
        verdict = "FAIL" if cfg.get("strict_mode") else "WARN"
    else:
        verdict = "INFO" if (has_info and not hard) else "PASS"
    fails = [d for v, d in verdicts if v == "FAIL"]
    err = r.get("error")
    summary = (f"HTTP {r['status']} · {r['latency_ms']:.0f} ms" +
               (f" · 错误：{trunc(err, 240)}" if err and verdict == "FAIL" else "") +
               (f" · 未通过：{trunc(fails[0], 200)}" if fails and not err else ""))
    r["_evidence_status"]=verdict
    u = r.get("usage") or {}
    resp_rec = {"status": r["status"], "latency_ms": round(r["latency_ms"], 1),
                "ttfb_ms": round(r["ttfb_ms"], 1) if r.get("ttfb_ms") is not None else None,
                "ttft_ms": round(r["ttft_ms"], 1) if r["ttft_ms"] is not None else None,
                "timeout_s": r.get("timeout_s"), "stream": bool(r.get("stream", body.get("stream"))),
                "response_headers": dict(r.get("resp_headers") or {}),
                "request_id": (r.get("resp_headers") or {}).get("x-tokenwoo-request-id") or (r.get("resp_headers") or {}).get("x-request-id") or "",
                "http_evidence":http_evidence, "error": err, "finish_reasons": r["finish_reasons"], "usage": u, "output_diagnostics":EV.diagnostics(dict(r,request_body=body)),
                "content": r["content"], "content_chars": len(r["content"]),
                "reasoning_content": r["reasoning"], "reasoning_chars": len(r["reasoning"]),
                "tool_calls": r["tool_calls"], "raw_body": r.get("raw_text") or ""}
    res = {"compatibility_only":any(a["type"]=="k31_compatibility_observation" for a in step["assertions"]), "key": step["key"], "name": step["name"], "verdict": verdict, "start": t_start, "summary": summary,
           "checks": [{"verdict": v, "detail": d} for v, d in verdicts],
           "supplemental_checks": [{"verdict": v, "detail": d} for v, d in supplemental],
           "request": {"url": r["url"], "headers": r["request_headers"], "body": copy.deepcopy(body)},
           "response": resp_rec, "log": _exec_log(step, body, r, verdicts + supplemental)}
    return PC.redact(res, PC.secrets_of(cfg)), r

def run_node(nkey, cfg, case_filter):
    plan = nodes_for(cfg)
    node = plan[nkey]
    node_index = list(plan).index(nkey) + 1
    if node.get("cache_node"):
        result = CACHE.run(sys.modules[__name__], nkey, cfg, case_filter)
        if result is not None:
            result["node_index"] = node_index
            return result
        return None
    timeout = float(node.get("request_timeout_s") or cfg.get("request_timeout_s") or 300)
    t0 = time.perf_counter()
    steps = node["steps"]
    need = selected_step_indices(steps, case_filter)
    if not need:
        return None
    prev, results = {}, []
    for i, s in enumerate(steps):
        if i not in need:
            continue
        sw = s.get("enabled_by")
        if sw and not cfg.get(sw):
            print(f"    - {s['key']}: 跳过（开关 {sw}=false，默认关闭）", flush=True)
            continue
        if cfg.get("_unified_config"):
            pnote = None
        else:
            s, pnote = apply_expect_profile(s, cfg.get("_expect_profile"))
            if pnote:
                print(f"    - {s['key']}: [{cfg.get('_expect_profile_key')}] {pnote}", flush=True)
        res, raw = run_step(s, i, prev, cfg, timeout)
        if res is None:
            continue
        if pnote:
            res["profile_note"] = pnote
        if raw is not None:
            prev[i] = raw
        results.append(res)
        print(f"    - {s['key']}: {res['verdict']} | {res['summary']}", flush=True)
        iv = float(cfg.get("interval_s") or 0)
        if iv > 0:
            time.sleep(iv)
    if cfg.get("_dry_run"):
        return None
    hard = [x for x in results if x["verdict"] != "INFO"]
    ok = bool(results) and all(x["verdict"] in ("PASS", "INFO") for x in results)
    first_err = next((x for x in results if x["verdict"] == "FAIL"), None)
    comparable = bool(cfg.get("_unified_config")) or (cfg.get("_expect_profile") is not None)
    result = {"node": nkey, "node_index": node_index, "title": node["title"], "icon": node["icon"], "report_case": node["report_case"],
            "report_status": node.get("report_status"), "ok": ok, "steps": results,
            "comparable": comparable, "status": (("INFO" if results and all(x["verdict"]=="INFO" for x in results) else EV.aggregate(x["verdict"] for x in results)) if comparable else "NC"),
            "expect_profile": cfg.get("_expect_profile_key"),
            "checks_passed": f"{sum(1 for x in hard if x['verdict']=='PASS')}/{len(hard)}",
            "informational_count": sum(1 for x in results if x["verdict"] == "INFO"),
            "error": (f"{first_err['name']}：{first_err['summary']}" if first_err else ""),
            "elapsed_s": time.perf_counter() - t0, "timeout_s": timeout}
    if node.get("observation_only") and results and all(x["verdict"] in ("PASS","INFO") for x in results):result["status"]="INFO"
    if any(x['verdict']=='ERROR' for x in results):result['status']='ERROR'
    return result

# ===========================================================================
# 六、报告：jsonl / md / html
# ===========================================================================
def _meta(cfg, run_id, ts):
    return {"run_id": run_id, "ts": ts, "channel": cfg.get("_channel_key"), "channel_name": cfg.get("channel_name"),
            "model_id": cfg.get("model_id"), "base_url": cfg.get("base_url"),
            "chat_path": cfg.get("chat_path", "/v1/chat/completions"), "api_key_masked": mask(cfg.get("api_key") or ""),
            "official_baseline": cfg.get("_official_pin"),
            "expect_profile": cfg.get("_expect_profile_key"), "expect_profile_how": cfg.get("_expect_profile_how"),
            "expect_profile_source": (cfg.get("_expect_profile") or {}).get("source"),
            "expect_profile_official_run_verified": (cfg.get("_expect_profile") or {}).get("official_run_verified")}

def write_jsonl(path, cfg, results, run_id, ts):
    results = PC.redact(results, PC.secrets_of(cfg))
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps({"type": "meta", **_meta(cfg, run_id, ts), "result_counts":dict(Counter(node_status(r) for r in results)), "result_total":len(results)}, ensure_ascii=False) + "\n")
        for nr in results:
            f.write(json.dumps({"type": "node", **{k: v for k, v in nr.items() if k != "steps"}},
                               ensure_ascii=False, default=str) + "\n")
            for s in nr["steps"]:
                f.write(json.dumps({"type": "case", "node": nr["node"], **{k: v for k, v in s.items() if k != "log"}},
                                   ensure_ascii=False, default=str) + "\n")

VMARK = {"BLOCKED":"⏸️", "PASS":"✅","FAIL":"❌","INFO":"ℹ️","NC":"⚪","ERROR":"❌ ERROR","WARN":"⚠️"}
NODE_MARK = {"BLOCKED":"⏸️ 前置阻塞", "PASS": "✅ PASS", "FAIL": "❌ FAIL", "WARN": "⚠️ WARN", "NC": "⚪ 不可比 / 证据不足（NC），需人工审查", "INFO": "ℹ️ 记录项", "ERROR":"❌ ERROR"}


def node_status(r):
    """PASS / FAIL / NC（不可比）。旧结果没有 status 字段时按 ok 判断（兼容旧 jsonl）。"""
    st = r.get("status")
    if st in NODE_MARK:
        return st
    return "PASS" if r.get("ok") else "FAIL"


def _counts(results):
    st = [node_status(r) for r in results]
    return st.count("FAIL")+st.count("ERROR"), st.count("NC"), st.count("PASS")


def profile_lines(cfg):
    """报告头部：期望基线版本与来源。"""
    k, p = cfg.get("_expect_profile_key"), cfg.get("_expect_profile")
    if not p:
        return [f"期望行为基线：⚠️ 缺少同版本基线 / 不可比（{cfg.get('_expect_profile_how') or ''}）",
                "建议：确认该版本的官方行为后再判定；如需对照官方实测请在主菜单 1 选择官方通道运行"]
    checked = f"（查阅 {p.get('checked_at')}）" if p.get("checked_at") else ""
    docs_str = " , ".join(p.get("docs") or [])
    src_line = f"基线来源：{p['source']}" + (f"；文档：{docs_str}{checked}" if docs_str else checked)
    return [
        f"期望行为基线：{p['label']}（`{k}`）｜被测模型：{cfg.get('model_id')}｜{cfg.get('_expect_profile_how') or ''}",
        src_line,
    ]

def write_md(path, cfg, results, run_id, ts):
    results = PC.redact(results, PC.secrets_of(cfg))
    n_fail, n_nc, n_pass = _counts(results)
    st_counts = Counter(node_status(r) for r in results)
    n_info = st_counts.get("INFO", 0)
    total = len(results)
    info_tail = f"，{n_info}/{total} 信息观察" if n_info else ""
    concl = (f"**{n_fail}/{total} 节点未通过**（{n_pass}/{total} 通过{info_tail}）" if not n_nc else
             f"**{n_fail}/{total} 节点未通过**（{n_pass}/{total} 通过{info_tail}，{n_nc}/{total} NC：证据不足需人工审查 / 缺少同版本期望基线）")
    suite_label = (cfg.get("_variant_info") or {}).get("title") or ("Kimi K3.1 专项能力测试" if cfg.get("_variant") == "kimi-k3.1" else "Kimi K3 专项能力测试" if cfg.get("_variant") == "kimi-k3" else "Kimi 专项能力测试（按实际模型版本）")
    L = [f"# {suite_label}报告", "",
         f"- 通道：`{cfg.get('_channel_key')}` / {cfg.get('channel_name') or ''}",
         f"- 模型：`{cfg.get('model_id')}`",
         f"- 接口：`{cfg.get('base_url')}{cfg.get('chat_path', '/v1/chat/completions')}`",
         f"- API Key：`{mask(cfg.get('api_key') or '')}`",
         f"- 运行 ID：`{run_id}`  时间：{ts}",
         *[f"- {x}" for x in profile_lines(cfg)],
         f"- 结论：{concl}", f"- 状态计数（含NC的总分母）：{dict(st_counts)} / {len(results)}", "",
         "## 1. 节点总览", "",
         "| # | 节点键 | 节点 | 结果 | checks_passed | 信息项 | 错误 | 耗时 |",
         "|---|---|---|---|---|---|---|---|"]
    for i, r in enumerate(results, 1):
        i = r.get("node_index", i)
        L.append(f"| {i} | `{r['node']}` | {r['icon']} {r['title']} | {NODE_MARK[node_status(r)]} | "
                 f"{r['checks_passed']} | {r['informational_count']} | "
                 f"{trunc(r['error'], 160).replace('|','/')} | {r['elapsed_s']:.1f}s |")
    L += ["", "## 2. 节点执行明细", ""]
    for i, r in enumerate(results, 1):
        i = r.get("node_index", i)
        L += [f"### 节点 {i} {r['icon']} {r['title']}（`{r['node']}` / {r['report_case']}）— {({'BLOCKED':'前置阻塞', 'PASS': 'passed', 'FAIL': 'failed', 'WARN': 'warn', 'NC': EV.NC_TEXT, 'ERROR':'ERROR', 'INFO':'记录项'})[node_status(r)]}", "",
              "| 用例键 | 检查项 | 结果 | 摘要 |", "|---|---|---|---|"]
        for s in r["steps"]:
            L.append(f"| `{s['key']}` | {s['name']} | {VMARK[s['verdict']]} {s['verdict']} | {s['summary'].replace('|','/')} |")
        L.append("")
        req_seq = 0
        default_url = f"{cfg.get('base_url', '').rstrip('/')}{cfg.get('chat_path', '/v1/chat/completions')}" if cfg.get("base_url") else ""
        is_cache_node = "cache" in str(r.get("node") or "").lower()
        for s in r["steps"]:
            L += [f"#### {VMARK[s['verdict']]} {s['name']}（`{s['key']}`）", ""]
            if s.get("profile_note"):
                L.append(f"- 📌 期望基线调整：{s['profile_note']}")
            for c in s["checks"]:
                L.append(f"- {VMARK[c['verdict']]} {c['detail'].replace('|','/')}")
            for c in s.get("supplemental_checks", []):
                L.append(f"- ℹ️ 客户期望对照（独立记录，不计规范得分）：{c['detail'].replace('|','/')}")
            if s.get("cache_records"):
                L.append("")
                L += CACHE.render_md(s)
            if s.get("response"):
                req_seq += 1
                rr = s["response"]
                req_meta = s.get("request") or {}
                view = PEV.build_request_view(
                    rr,
                    seq=req_seq,
                    label=str(s.get("name") or s.get("key") or ""),
                    default_url=str(req_meta.get("url") or default_url),
                    verdict_override=s.get("verdict"),
                    is_cache_case=is_cache_node,
                    request_headers_override=req_meta.get("headers"),
                    request_body_override=req_meta.get("body"),
                )
                L.append("")
                L += PEV.render_request_md(view)
            log_lines = str(s.get("log") or "").splitlines()
            if log_lines:
                L += PEV.render_exec_log_md(log_lines)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L))

CSS = """
:root{--ok:#16a34a;--fail:#dc2626;--info:#2563eb;--card:#121a2b;--fg:#e5e7eb;--muted:#94a3b8}
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC","Noto Sans SC",sans-serif;background:linear-gradient(180deg,#0b1220,#111827);color:var(--fg)}
.wrap{max-width:1280px;margin:0 auto;padding:28px 20px 60px}
header{background:var(--card);border:1px solid #1f2a44;border-radius:16px;padding:22px 24px;margin-bottom:22px}
header h1{margin:0 0 8px;font-size:22px}
header .meta{color:var(--muted);font-size:13px;line-height:1.7}
.banner{display:inline-block;margin-top:10px;padding:6px 14px;border-radius:999px;font-weight:700;font-size:15px}
.banner.fail{background:rgba(220,38,38,.15);color:#fca5a5;border:1px solid rgba(220,38,38,.4)}
.banner.ok{background:rgba(22,163,74,.15);color:#86efac;border:1px solid rgba(22,163,74,.4)}
.banner.nc{background:rgba(148,163,184,.15);color:#cbd5e1;border:1px solid rgba(148,163,184,.4)}
.nodecard.nc{border-color:rgba(148,163,184,.6)}.nodecard.nc .badge{background:rgba(148,163,184,.25);color:#e2e8f0}
.node.nc{border-color:rgba(148,163,184,.45)}
.flow{display:flex;flex-wrap:wrap;gap:10px;padding:6px 2px 14px;margin:6px 0 24px}
.nodecard{flex:0 0 148px;display:block;text-decoration:none;color:inherit;background:var(--card);border:1px solid #1f2a44;border-radius:14px;padding:14px;position:relative}
.nodecard.ok{border-color:rgba(22,163,74,.6);background:linear-gradient(180deg,rgba(22,163,74,.12),var(--card))}
.nodecard.fail{border-color:rgba(220,38,38,.7);background:linear-gradient(180deg,rgba(220,38,38,.14),var(--card))}
.nodecard .idx{color:var(--muted);font-size:11px}
.nodecard .icon{font-size:22px;margin-top:2px}
.nodecard .name{font-weight:700;margin-top:4px;font-size:13px;min-height:34px}
.nodecard .key{color:var(--muted);font-size:10.5px;word-break:break-all}
.nodecard .badge{display:inline-block;margin-top:8px;font-size:11px;font-weight:700;padding:2px 9px;border-radius:999px}
.nodecard.ok .badge{background:rgba(22,163,74,.25);color:#86efac}
.nodecard.fail .badge{background:rgba(220,38,38,.25);color:#fca5a5}
.nodecard .sub{margin-top:6px;color:var(--muted);font-size:11px}
.node{background:var(--card);border:1px solid #1f2a44;border-radius:14px;padding:18px 20px;margin:16px 0}
.node.fail{border-color:rgba(220,38,38,.45)}.node.ok{border-color:rgba(22,163,74,.35)}
.node h2{margin:0 0 6px;font-size:18px}
.node .rc{color:var(--muted);font-size:12px}
.node .err{color:#fca5a5;font-size:12px;margin:6px 0;word-break:break-all}
.casecards{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:10px;margin:12px 0 16px}
.casecard{display:block;text-decoration:none;color:inherit;background:#0e1626;border:1px solid #1f2a44;border-radius:12px;padding:11px}
.casecard.PASS{border-color:rgba(22,163,74,.5)}.casecard.FAIL{border-color:rgba(220,38,38,.6)}.casecard.INFO{border-color:rgba(37,99,235,.6)}
.casecard .cn{font-weight:700;font-size:13px}.casecard .ck{color:var(--muted);font-size:11px;margin-top:3px}
.cb{display:inline-block;margin-top:6px;font-size:10px;font-weight:700;padding:2px 8px;border-radius:999px}
.cb.PASS{background:rgba(22,163,74,.22);color:#86efac}.cb.FAIL{background:rgba(220,38,38,.22);color:#fca5a5}.cb.INFO{background:rgba(37,99,235,.25);color:#93c5fd}
.case{border-top:1px solid #1f2a44;padding:12px 0}
.case h3{margin:0 0 6px;font-size:14.5px}
.summary{color:#cbd5e1;font-size:12.5px;word-break:break-all}
table{width:100%;border-collapse:collapse;font-size:12px;margin-top:6px}
th,td{border-bottom:1px solid #1f2a44;padding:6px 8px;text-align:left;vertical-align:top}
th{color:var(--muted);font-weight:600}
code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
code{word-break:break-all}
pre{background:#0a0f1a;padding:12px;border-radius:8px;overflow:auto;max-height:380px;font-size:11.5px;white-space:pre-wrap;word-break:break-all}
details{margin-top:8px}summary{cursor:pointer;color:#93c5fd}
""" + PEV.REQ_CSS

def _e(x):
    return html.escape("" if x is None else str(x))

def write_html(path, cfg, results, run_id, ts):
    results = PC.redact(results, PC.secrets_of(cfg))
    n_fail, n_nc, n_pass = _counts(results)
    total = len(results)
    title = f"{n_pass}/{total} 节点通过；状态计数："+str(dict(Counter(node_status(r) for r in results)))
    if n_nc:
        title += f" · {n_nc} 个不可比（缺少同版本期望基线）"
    cards, secs = [], []
    for i, r in enumerate(results, 1):
        i = r.get("node_index", i)
        cls = {"BLOCKED":"nc", "PASS": "ok", "FAIL": "fail", "WARN": "nc", "NC": "nc", "ERROR":"fail", "INFO": "nc"}[node_status(r)]
        cards.append(f'<a class="nodecard {cls}" href="#node-{_e(r["node"])}"><div class="idx">节点 {i}</div>'
                     f'<div class="icon">{r["icon"]}</div><div class="name">{_e(r["title"])}</div>'
                     f'<div class="key">{_e(r["node"])}</div><div class="badge">{_e(NODE_MARK[node_status(r)].split(" ", 1)[1])}</div>'
                     f'<div class="sub">checks {r["checks_passed"]} · {r["elapsed_s"]:.1f}s</div></a>')
        cc, blocks = [], []
        req_seq = 0
        default_url = f"{cfg.get('base_url', '').rstrip('/')}{cfg.get('chat_path', '/v1/chat/completions')}" if cfg.get("base_url") else ""
        is_cache_node = "cache" in str(r.get("node") or "").lower()
        for s in r["steps"]:
            v = s["verdict"]
            cc.append(f'<a class="casecard {v}" href="#case-{_e(r["node"])}-{_e(s["key"])}"><div class="cn">{_e(s["name"])}</div>'
                      f'<div class="ck">{_e(s["key"])}</div><div class="cb {v}">{v}</div></a>')
            rows = "".join(f'<tr><td>{VMARK[c["verdict"]]} {c["verdict"]}</td><td><code>{_e(c["detail"])}</code></td></tr>'
                           for c in s["checks"])
            rows += "".join(f'<tr><td>ℹ️ 客户期望对照（不计规范得分）</td><td>{_e(c["detail"])}</td></tr>'
                            for c in s.get("supplemental_checks", []))
            det = CACHE.render_html(s) if s.get("cache_records") else ""
            if s.get("response"):
                req_seq += 1
                rr = s["response"]
                req_meta = s.get("request") or {}
                view = PEV.build_request_view(
                    rr,
                    seq=req_seq,
                    label=str(s.get("name") or s.get("key") or ""),
                    default_url=str(req_meta.get("url") or default_url),
                    verdict_override=v,
                    is_cache_case=is_cache_node,
                    request_headers_override=req_meta.get("headers"),
                    request_body_override=req_meta.get("body"),
                )
                det = det + PEV.render_request_html(f'req-{r["node"]}-{req_seq}', view)
            pn = f'<p class="summary">📌 期望基线调整：{_e(s["profile_note"])}</p>' if s.get("profile_note") else ""
            log_html = PEV.render_exec_log_html(str(s.get("log") or "").splitlines())
            blocks.append(f'<div class="case" id="case-{_e(r["node"])}-{_e(s["key"])}"><h3>{VMARK[v]} {_e(s["name"])} <code>({_e(s["key"])})</code></h3>{pn}'
                          f'<p class="summary">{_e(s["summary"])}</p><table><tr><th>断言</th><th>详情</th></tr>{rows}</table>{det}'
                          f'{log_html}</div>')
        err = f'<div class="err">错误：{_e(r["error"])}</div>' if r["error"] else ""
        secs.append(f'<section class="node {cls}" id="node-{_e(r["node"])}"><h2>节点 {i} {r["icon"]} {_e(r["title"])} — {({"BLOCKED":"前置阻塞", "PASS": "passed", "FAIL": "failed", "WARN": "warn", "NC": EV.NC_TEXT, "ERROR":"ERROR", "INFO": "记录项"})[node_status(r)]}</h2>'
                    f'<div class="rc">{_e(r["report_case"])} · 节点键 <code>{_e(r["node"])}</code> · checks_passed {r["checks_passed"]} · 信息项 {r["informational_count"]} · 超时 {r["timeout_s"]:.0f}s</div>'
                    f'{err}<div class="casecards">{"".join(cc)}</div>{"".join(blocks)}</section>')
    suite_label = (cfg.get("_variant_info") or {}).get("title") or ("Kimi K3.1 专项能力测试" if cfg.get("_variant") == "kimi-k3.1" else "Kimi K3 专项能力测试" if cfg.get("_variant") == "kimi-k3" else "Kimi 专项能力测试（按实际模型版本）")
    st_all = [node_status(r) for r in results]
    banner_cls = "fail" if n_fail else ("nc" if (n_nc or any(s in ("BLOCKED", "WARN") for s in st_all)) else "ok")
    doc = ("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\"/>"
           f"<title>{_e(suite_label)} — {_e(title)}</title><style>{CSS}</style></head><body><div class=\"wrap\">"
           f"<header><h1>{_e(suite_label)}</h1><div class=\"meta\">"
           f"通道：{_e(cfg.get('_channel_key'))} / {_e(cfg.get('channel_name'))} &nbsp;|&nbsp; 模型：{_e(cfg.get('model_id'))}<br/>"
           f"接口：{_e(cfg.get('base_url'))}{_e(cfg.get('chat_path', '/v1/chat/completions'))} &nbsp;|&nbsp; Key：{_e(mask(cfg.get('api_key') or ''))}<br/>"
           f"Run：{_e(run_id)} &nbsp;|&nbsp; 时间：{_e(ts)} &nbsp;|&nbsp; 严格判定：{'开' if cfg.get('strict_mode') else '关'} &nbsp;|&nbsp; 失败策略：{_e(cfg.get('on_failure') or 'continue')}<br/>"
           + "<br/>".join(_e(x) for x in profile_lines(cfg)) + "</div>"
           f'<div class="banner {banner_cls}">{_e(title)}</div></header>'
           f'<div class="flow">{"".join(cards)}</div>' + "".join(secs) +
           '<footer style="color:#64748b;font-size:12px;margin-top:24px">kimi_bench · 统一配置 config/model_capability_config.yaml</footer></div></body></html>')
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)

# ===========================================================================
# 七、main
# ===========================================================================
def print_list(cfg=None):
    print("节点（--nodes）与用例（--cases）：")
    for i, (k, n) in enumerate(nodes_for(cfg or {}).items(), 1):
        print(f"{i:>2}. {k:<26} {n['icon']} {n['title']}  [{n['report_case']}]")
        for s in n["steps"]:
            print(f"      - {s['key']:<24} {s['name']}")

def main():
    default_cfg = MCC.resolve_default_config(__file__, "config.yaml")
    ap = argparse.ArgumentParser(description="Kimi K3 / K3.1 专项能力测试套件（独立变体 + 统一规则配置）")
    ap.add_argument("-c", "--config", default=default_cfg)
    ap.add_argument("--channel", default=None, help="通道键（config/channels.yaml 或 config/official_channels.yaml 下）")
    ap.add_argument("--variant", default=None, choices=["kimi-k3", "kimi-k3.1"], help="显式指定测试变体：kimi-k3 或 kimi-k3.1")
    ap.add_argument("--nodes", default=None, help="逗号分隔节点键，默认该变体全部启用节点（--list 查看）")
    ap.add_argument("--cases", default=None, help="逗号分隔用例键，仅执行匹配的用例（多轮第 2 轮会自动带上第 1 轮）")
    ap.add_argument("--list", action="store_true", help="列出全部节点与用例后退出")
    ap.add_argument("--dry-run", action="store_true", help="只打印将发送的请求体，不发请求")
    ap.add_argument("--strict", action="store_true", default=None, help="单次临时开启严格判定（覆盖配置文件）")
    ap.add_argument("--timeout", type=float, default=None, help="单次临时覆盖单请求超时秒数")
    ap.add_argument("--on-failure", choices=["continue", "stop"], default=None, help="单次临时覆盖失败策略")
    ap.add_argument("--thinking-invalid-check", action="store_true",
                    help="开启节点 thinking_field_compat 的「非法 thinking 值观察」用例")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--expect-profile", default=None,
                    help="期望行为基线：auto / kimi-k3 / kimi-k3.1 / none")
    ap.add_argument("--official-baseline", default=None, help="正式实测基线：auto / none / 已启用过的 baseline_id（默认读取统一配置）")
    ap.add_argument("--official-store", default=None)
    args = ap.parse_args()
    args.out_dir = str(report_root('kimi', args.out_dir, script_file=__file__))
    if args.list:
        list_variant = args.variant or args.expect_profile or "kimi-k3.1"
        if os.path.isfile(args.config):
            try:
                sec_key = MCC.normalize_section(list_variant)
                _, sec_doc, is_uni = MCC.load_section(args.config, sec_key)
                if is_uni:
                    print_list({"_unified_section_doc": sec_doc, "_variant": "kimi-k3.1" if sec_key == "kimi_k3_1" else "kimi-k3"})
                    return
            except Exception:  # noqa: BLE001
                pass
        print_list({"_expect_profile_key": list_variant})
        return
    cfg = load_config(args.config, args.channel, variant=args.variant)
    if args.strict is True:
        cfg["strict_mode"] = True
    if args.timeout is not None:
        cfg["request_timeout_s"] = float(args.timeout)
    if args.on_failure is not None:
        cfg["on_failure"] = args.on_failure
    if args.thinking_invalid_check:
        cfg["thinking_invalid_value_check"] = True
    if cfg.get("_unified_config"):
        vkey = cfg.get("_variant") or "kimi-k3"
        pk = vkey
        prof = copy.deepcopy(EXPECT_PROFILES.get(vkey) or EXPECT_PROFILES["kimi-k3"])
        vinfo = cfg.get("_variant_info") or {}
        if vinfo.get("title"):
            prof["label"] = vinfo["title"]
        if vinfo.get("docs"):
            prof["docs"] = list(vinfo["docs"])
        prof["source"] = "Moonshot 官方公开文档 + config/model_capability_config.yaml 统一规则配置"
        prof["checked_at"] = "2026-11-21"
        prof["official_run_verified"] = True
        how = f"统一配置变体（{vkey} · 配置段 {cfg.get('_unified_section')} · 被测模型 {cfg.get('model_id')}）"
    else:
        pk, prof, how = resolve_expect_profile(cfg.get("profile_model") or cfg.get("model_id"), args.expect_profile or cfg.get("expect_profile"))
        if prof is None:
            raise SystemExit("未执行：该模型没有本套件已核实的精确版本规范；请使用通用准入，或在中央通道明确声明 profile_model（不验证模型身份）。")
    cfg["_expect_profile_key"], cfg["_expect_profile"], cfg["_expect_profile_how"] = pk, prof, how
    plan = nodes_for(cfg)
    plan_keys = list(plan)
    if args.official_baseline is not None and str(args.official_baseline).strip().lower() not in ("none", "off", ""):
        print("[提示] Kimi 专项已停用旧版官方基线仓库对照，按 config/model_capability_config.yaml 官方规范独立判定；如需对照官方表现请在主菜单 1 选官方通道运行。", file=sys.stderr)
    if args.nodes:
        nodes = [x.strip() for x in args.nodes.split(",") if x.strip()]
        bad = [n for n in nodes if n not in plan]
        if bad:
            raise SystemExit(f"未知节点 {bad}，可选: {plan_keys}")
    else:
        nodes = [k for k in plan_keys if plan[k].get("enabled", True) is not False]
    case_filter = set(x.strip() for x in args.cases.split(",") if x.strip()) if args.cases else None
    if case_filter:
        allk = {s["key"] for n in plan.values() for s in n["steps"]}
        bad = case_filter - allk
        if bad:
            raise SystemExit(f"未知用例 {sorted(bad)}，用 --list 查看")
    cache_selected = any(plan[key].get("cache_node") and selected_step_indices(plan[key]["steps"], case_filter)
                         for key in nodes)
    if cache_selected:
        CACHE.validate_config(cfg)
    suite_title = (cfg.get("_variant_info") or {}).get("title") or (
        "Kimi K3.1 专项能力测试" if cfg.get("_variant") == "kimi-k3.1" else "Kimi K3 专项能力测试"
    )
    print(f"{suite_title} | channel={cfg['_channel_key']} model={cfg['model_id']}")
    print(f"接口: {cfg['base_url'].rstrip('/')}{cfg.get('chat_path', '/v1/chat/completions')} | key={mask(cfg.get('api_key') or '')}")
    for x in profile_lines(cfg):
        print(x)
    print(f"本轮计划 {planned_request_count(cfg, nodes, case_filter)} 次请求（严格判定={'开' if cfg.get('strict_mode') else '关'}，超时={cfg.get('request_timeout_s', 300)}s）。")
    if args.dry_run:
        cfg["_dry_run"] = True
        for n in nodes:
            print(f"\n>>> [dry-run] 节点 {n}")
            run_node(n, cfg, case_filter)
        return
    ts = now_ts()
    report_tag = "KimiK3.1专项能力测试" if cfg.get("_variant") == "kimi-k3.1" else "KimiK3专项能力测试" if cfg.get("_variant") == "kimi-k3" else "Kimi专项能力测试"
    base = _report_base(cfg.get("channel_name") or cfg.get("_channel_key"), cfg.get("model_id"), report_tag, ts,
                        nodes=args.nodes, cases=args.cases, all_nodes=plan_keys)
    out_dir = os.path.join(args.out_dir, base)
    os.makedirs(out_dir, exist_ok=True)
    print(f"输出目录: {out_dir}")
    results = []
    for i, n in enumerate(nodes, 1):
        node_index = plan_keys.index(n) + 1
        print(f"\n>>> 节点 {node_index}（本轮 {i}/{len(nodes)}）: {n} ({plan[n]['title']})", flush=True)
        try:
            nr = run_node(n, cfg, case_filter)
        except Exception as e:
            nr = {"node": n, "node_index": node_index, "title": plan[n]["title"], "icon": plan[n]["icon"], "report_case": plan[n]["report_case"],
                  "report_status": plan[n].get("report_status"), "ok": False, "status": "ERROR", "checks_passed": "0/0",
                  "informational_count": 0, "error": f"节点异常：{type(e).__name__}: {e}", "elapsed_s": 0.0,
                  "timeout_s": 0, "steps": []}
        if nr is None:
            print("    （--cases 过滤后本节点无用例，跳过）")
            continue
        print(f"    => {NODE_MARK[node_status(nr)]} | checks_passed={nr['checks_passed']}; informational={nr['informational_count']}", flush=True)
        results.append(nr)
        if cfg.get("on_failure") == "stop" and node_status(nr) in ("FAIL", "ERROR"):
            print("    [on_failure=stop] 遇到失败节点，中止后续执行。", flush=True)
            break
    run_id = f"{cfg.get('_unified_section') or 'kimi'}-{ts}"
    paths = {ext: os.path.join(out_dir, f"{base}.{ext}") for ext in ("html", "md", "jsonl")}
    write_html(paths["html"], cfg, results, run_id, ts)
    write_md(paths["md"], cfg, results, run_id, ts)
    write_jsonl(paths["jsonl"], cfg, results, run_id, ts)
    register_report('kimi', out_dir, {"model_id": cfg["model_id"], "channel_name": cfg.get("channel_name"), "variant": cfg.get("_variant")}, script_file=__file__)
    n_fail, n_nc, n_pass = _counts(results)
    print(f"\n报告: {paths['html']}")
    print(f"结论: {n_fail}/{len(results)} 节点未通过" + (f"，{n_nc} 个不可比（缺少同版本期望基线）" if n_nc else ("" if n_fail else f"（通过 {n_pass}/{len(results)}；记录项不算通过）")))
    sys.exit(1 if n_fail else 2 if n_nc else 0)

if __name__ == "__main__":
    main()
