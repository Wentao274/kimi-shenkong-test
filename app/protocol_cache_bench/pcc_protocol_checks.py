"""Protocol-specific probe contracts; no transport or credentials."""

if __package__:
    from . import pcc_profiles
else:
    import pcc_profiles


GLM53_MODEL_SOURCE = "https://docs.bigmodel.cn/cn/guide/models/text/glm-5.3"
GLM53_RESPONSES_SOURCE = "https://docs.bigmodel.cn/cn/guide/develop/responses/introduction"
DEEPSEEK_MESSAGES_SOURCE = "https://api-docs.deepseek.com/guides/anthropic_api/"
DEEPSEEK_RESPONSES_SOURCE = "https://api-docs.deepseek.com/guides/responses_api/"
DEEPSEEK_MODELS_SOURCE = "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/"
MIMO_MESSAGES_SOURCE = "https://mimo.mi.com/docs/api/chat/anthropic"
MIMO_RESPONSES_SOURCE = "https://mimo.mi.com/docs/api/chat/openai-responses"
MIMO_THINKING_SOURCE = "https://mimo.mi.com/docs/en-US/quick-start/usage-guide/text-generation/deep-thinking"
MIMO_V26_MODELS = {"mimo-v2.6-pro", "mimo-v2.6-pro-ultraspeed", "mimo-v2.6-flash"}
COMPAT_TEXT = "协议兼容测试通过"
MEMORY_TEXT = "蓝鲸-4721"


def is_glm53(cfg):
    """Do not extend the GLM-5.3 contract to Flash or other model versions."""
    return (str(cfg.get("model_id") or "").rsplit("/", 1)[-1].lower() == "glm-5.3"
            and pcc_profiles.vendor_family(cfg) == "glm")


def is_mimo_v26(cfg):
    """Match confirmed Xiaomi MiMo V2.6 models with documented Messages/Responses thinking."""
    if pcc_profiles.vendor_family(cfg) != "mimo":
        return False
    model = str(cfg.get("model_id") or "").rsplit("/", 1)[-1].lower()
    declared = str(cfg.get("profile_model") or "").rsplit("/", 1)[-1].lower()
    return model in MIMO_V26_MODELS or declared in MIMO_V26_MODELS


def cache_thresholds_required(cfg):
    """GLM-5.3 defaults to observations; strict explicitly opts into acceptance targets."""
    return not is_glm53(cfg) or cfg.get("profile") == "strict"


def exact_text_check(text, expected, reliable=True):
    """Ignore surrounding whitespace only; keep protocol and content failures separate."""
    return {
        "name": "正文符合只回复要求（仅忽略首尾空白）",
        "ok": ((text or "").strip() == expected) if reliable else None,
        "detail": (f"期望={expected!r}；实际={(text or '')[:160]!r}" if reliable
                   else "响应结构或传输失败，未取得可靠正文；不把解析空串判为内容错误"),
        "reason": "content_mismatch",
    }


def compat_content_check(record):
    reliable = (record.get("http_status") == 200 and not record.get("protocol_error")
                and not record.get("error_kind") and not record.get("response_body_truncated"))
    return exact_text_check(record.get("text"), COMPAT_TEXT, reliable)


def glm53_thinking_probe(protocol):
    """Use only documented controls; Messages tests observability of default thinking."""
    return {
        "kind": "default_thinking_observation" if protocol == "messages" else "documented_reasoning_probe",
        "request_fields": {} if protocol == "messages" else {"reasoning": {"effort": "max"}},
        "source": GLM53_MODEL_SOURCE if protocol == "messages" else GLM53_RESPONSES_SOURCE,
        "scope": ("观察单次算术请求的默认思考证据；未验证 Messages thinking/budget_tokens 参数控制或 signature"
                  if protocol == "messages" else
                  "验证单次算术请求的 reasoning.effort=max 及思考证据；未验证其它 effort 映射或 summary 参数"),
    }


def documented_thinking_probe(cfg, protocol):
    if is_glm53(cfg):
        return glm53_thinking_probe(protocol)
    family = pcc_profiles.vendor_family(cfg)
    if cfg.get("supports_thinking") is not True:
        return None
    model = str(cfg.get("model_id") or "").rsplit("/", 1)[-1].lower()
    declared = str(cfg.get("profile_model") or "").rsplit("/", 1)[-1].lower()
    if family == "mimo":
        contract = model if model in MIMO_V26_MODELS else (declared if declared in MIMO_V26_MODELS else None)
        identity = ("请求型号按 MiMo 官方 V2.6 列表匹配" if model in MIMO_V26_MODELS else
                    "依据显式 profile_model 声明匹配；未独立确认路由别名" if contract else "请求型号未匹配 MiMo 官方 V2.6 已确认型号")
        if not contract:
            return {"kind": "mimo_default_thinking_observation", "request_fields": {},
                    "source": MIMO_THINKING_SOURCE,
                    "model_contract": None, "model_identity_basis": identity,
                    "scope": "MiMo 单次算术默认思考观察；型号未确认，不发送或验收额外思考参数"}
        return {
            "kind": "mimo_documented_thinking_probe",
            "request_fields": ({"thinking": {"type": "enabled"}}
                               if protocol == "messages" else {"reasoning": {"effort": "high"}}),
            "source": MIMO_MESSAGES_SOURCE if protocol == "messages" else MIMO_RESPONSES_SOURCE,
            "model_contract": contract, "model_identity_basis": identity,
            "model_identity_source": MIMO_THINKING_SOURCE,
            "scope": ("MiMo V2.6 单次算术思考探测：Messages thinking.type=enabled；默认开启思考，不强依赖 budget_tokens"
                      if protocol == "messages" else
                      "MiMo V2.6 单次算术思考探测：Responses reasoning.effort=high（官方非 none 即开启思考，不请求 summary）")
                     + "；型号依据：" + identity + "（" + contract + "）",
        }
    if family != "deepseek":
        return None
    models = {"deepseek-flash": "deepseek-flash", "deepseek-v4.1-flash-1017": "deepseek-flash",
              "deepseek-v4-flash": "deepseek-flash", "deepseek-v4-flash-vision-exp": "deepseek-flash",
              "deepseek-v4-pro": "deepseek-v4-pro", "deepseek-v4-pro-0813": "deepseek-v4-pro"}
    contract = models.get(model) or models.get(declared)
    identity = ("请求型号按官方版本表匹配" if model in models else
                "依据显式 profile_model 声明匹配；未独立确认路由别名" if contract else "请求型号未匹配官方已列型号或版本")
    if not contract:
        return {"kind": "deepseek_default_thinking_observation", "request_fields": {},
                "source": "https://api-docs.deepseek.com/guides/thinking_mode/",
                "model_contract": None, "model_identity_basis": identity,
                "scope": "DeepSeek 单次算术默认思考观察；型号映射未确认，不发送或验收 thinking/budget_tokens/effort/summary 控制"}
    return {
        "kind": "deepseek_documented_thinking_probe",
        "request_fields": ({"thinking": {"type": "enabled"}, "output_config": {"effort": "high"}}
                           if protocol == "messages" else {"reasoning": {"effort": "high"}}),
        "source": DEEPSEEK_MESSAGES_SOURCE if protocol == "messages" else DEEPSEEK_RESPONSES_SOURCE,
        "model_contract": contract, "model_identity_basis": identity,
        "model_identity_source": DEEPSEEK_MODELS_SOURCE,
        "scope": ("DeepSeek 单次算术思考探测：thinking.type=enabled、output_config.effort=high；不验收被官方忽略的 budget_tokens"
                  if protocol == "messages" else
                  "DeepSeek 单次算术思考探测：reasoning.effort=high；官方接受 summary 但不生成摘要，本用例不请求或验收摘要")
                 + "；型号依据：" + identity + "（" + contract + "）",
    }


def observable_thinking(analysis):
    """Positive evidence only. An absent/zero counter does not prove no thinking."""
    details = (analysis.get("usage") or {}).get("output_tokens_details") or {}
    if not isinstance(details, dict):
        details = {}
    counts = {k: details[k] for k in ("thinking_tokens", "reasoning_tokens")
              if type(details.get(k)) is int and details[k] > 0}
    present = (bool(analysis.get("thinking")) or bool(analysis.get("signature"))
               or analysis.get("reasoning_items", 0) > 0 or bool(counts))
    return bool(present), counts


THINKING_SKIPPED = "supports_thinking=false：配置未启用思考探测，未发送；不代表模型不支持思考或已关闭默认思考"
