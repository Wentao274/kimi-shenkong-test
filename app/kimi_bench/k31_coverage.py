"""K3.1 coverage additions inspired by report #13904, without copying its verdicts.

All samples are explicit steps so preview, execution and official baseline specs
describe the same request count. This module never calls a model.
"""
import copy


CRT_PROMPT = "求最小正整数：除7余3，除11余5，除13余7。只输出最终数字，不要解释、Markdown或其他文字。"
EFFORT_PURPOSE = ("检查reasoning_effort参数是否被接受、已知答案423是否正确、重复请求是否稳定，以及最终正文格式和结束状态。"
                  "low/high/max各3次，缺省1次；数字正确但夹带解释、Markdown或空白也会因精确格式要求失败。"
                  "这不是综合智力基准，也不能证明模型内部实际使用了不同计算量。")
ORDER_SCHEMA = {
    "type": "object",
    "properties": {
        "order_id": {"type": "string"},
        "amount": {"type": "number"},
        "paid": {"type": "boolean"},
        "phone": {"type": ["string", "null"]},
        "note": {"type": "string"},
    },
    "required": ["order_id", "amount", "paid", "phone", "note"],
    "additionalProperties": False,
}
ORDER_VALUE = {
    "order_id": "A-102", "amount": 108.5, "paid": False, "phone": None,
    "note": '客户说"周五送达"',
}
WEATHER_SCHEMA = {
    "type": "object", "properties": {"city": {"type": "string", "enum": ["北京"]}},
    "required": ["city"], "additionalProperties": False,
}


def exact_assertions(value):
    return [
        {"type": "status_eq", "value": 200},
        {"type": "content_eq", "value": value},
        {"type": "finish_reason_eq", "value": "stop"},
    ]


def effort_steps():
    steps = []
    for effort in ("low", "high", "max", None):
        key = "effort_" + (effort or "default")
        for sample in range(1, 2 if effort is None else 4):
            request = {
                "messages": [{"role": "user", "content": CRT_PROMPT}],
                "max_completion_tokens": 8192, "stream": False,
            }
            if effort is not None:
                request["reasoning_effort"] = effort
            steps.append({
                "key": key if sample == 1 else key + "_repeat" + str(sample),
                "name": "reasoning_effort=" + (effort or "缺省") + " / 样本 " + str(sample),
                "request": request, "assertions": exact_assertions("423"),
                "description": EFFORT_PURPOSE + "每次样本独立记录，不因后续成功覆盖失败，也不自动重试。",
            })
    return steps


def final_answer_steps():
    steps = []
    for mode, stream in (("stream", True), ("nonstream", False)):
        for sample in range(1, 4):
            key = "k31_" + mode
            steps.append({
                "key": key if sample == 1 else key + "_repeat" + str(sample),
                "name": ("流式" if stream else "非流式") + "最终答案 / 样本 " + str(sample),
                "request": {
                    "messages": [{"role": "user", "content": "计算23*47，仅输出结果整数，不要解释、Markdown或其他文字。"}],
                    "stream": stream, "max_completion_tokens": 4096,
                },
                "assertions": exact_assertions("1081"),
                "description": "三次独立采样逐条记录，任何失败不会被最后一次成功覆盖；只校验最终content。",
            })
    return steps


def tool_loop_node(stream):
    key = "k31_tool_loop" if stream else "k31_tool_loop_nonstream"
    tools = [{"type": "function", "function": {
        "name": "get_weather", "description": "查询指定城市的温度。",
        "parameters": copy.deepcopy(WEATHER_SCHEMA),
    }}]
    user = {"role": "user", "content": "查询北京温度，请调用get_weather且仅调用一次。"}
    base = {"tools": tools, "stream": stream, "max_completion_tokens": 4096}
    call = dict(copy.deepcopy(base), messages=[copy.deepcopy(user)], tool_choice="required")
    final = dict(copy.deepcopy(base), messages=[
        copy.deepcopy(user), {"$from_step": 0},
        {"$tool_results_from_step": 0, "fixture": {"city": "北京", "weather": "晴", "temperature_c": 24}},
        {"role": "user", "content": "只输出工具结果中的温度数字，不要单位、解释、Markdown或其他文字。"},
    ], tool_choice="none")
    return {
        "title": "K3.1 " + ("流式" if stream else "非流式") + "工具闭环与精确参数",
        "icon": "🔁", "report_case": "k31/" + key.removeprefix("k31_"),
        "steps": [
            {"key": key + "_call", "name": "只调用一次北京天气工具",
             "request": call, "assertions": [
                 {"type": "status_eq", "value": 200},
                 {"type": "tool_called", "name": "get_weather"},
                 {"type": "tool_arguments_schema", "name": "get_weather", "count": 1, "schema": copy.deepcopy(WEATHER_SCHEMA)},
                 {"type": "finish_reason_eq", "value": "tool_calls"},
             ]},
            {"key": key + "_final", "name": "回传真实call_id与模拟结果并核对24",
             "depends_on": [0], "request": final,
             "assertions": exact_assertions("24") + [{"type": "tool_calls_empty"}]},
        ],
    }


def thinking_steps(existing):
    invalid = next((copy.deepcopy(s) for s in existing if s["key"] == "thinking_invalid_value"), None)
    steps = [{
        "key": "thinking_control", "name": "同入口基础正例（不携带thinking字段）",
        "request": {
            "messages": [{"role": "user", "content": "只回复OK。"}],
            "reasoning_effort": "low", "stream": False, "max_completion_tokens": 8192,
        },
        "assertions": exact_assertions("OK"),
    }]
    for key, name, prompt in (
        ("thinking_disabled_effective", "只回复OK", "只回复OK。"),
        ("thinking_disabled_greeting", "寒暄", "你好。"),
        ("thinking_disabled_math", "数学", "计算23乘以47，只输出结果。"),
        ("thinking_disabled_writing", "写作", "用一句话描写春天。"),
    ):
        steps.append({
            "key": key, "name": "thinking=disabled 兼容观察 / " + name,
            "depends_on": [0],
            "request": {
                "messages": [{"role": "user", "content": prompt}],
                "thinking": {"type": "disabled"}, "stream": False, "max_tokens": 2048,
            },
            "assertions": [{"type": "k31_compatibility_observation"}],
            "description": "报告的200+reasoning_empty预期与当前规范冲突；保留多场景观察。明确拒绝或成功接受只记INFO，空/截断为NC，鉴权或服务错误为ERROR，不证明关闭思考能力。",
        })
    if invalid:
        invalid["depends_on"] = [0]
        steps.append(invalid)
    return steps


def new_nodes():
    state_first = {"role": "user", "content": "记住：订单编号A-102，原金额100元。只回复OK。"}
    return {
        "k31_tool_loop_nonstream": tool_loop_node(False),
        "k31_multiturn_state": {
            "title": "K3.1 多轮订单状态更新", "icon": "🧠", "report_case": "k31/multiturn_state",
            "steps": [
                {"key": "k31_state_remember", "name": "记住订单编号和初始金额",
                 "request": {"messages": [copy.deepcopy(state_first)], "stream": False, "max_completion_tokens": 4096},
                 "assertions": exact_assertions("OK")},
                {"key": "k31_state_update", "name": "回传完整assistant并更新金额为108",
                 "depends_on": [0], "request": {
                     "messages": [copy.deepcopy(state_first), {"$from_step": 0},
                                  {"role": "user", "content": "原金额加8元。仅输出JSON对象，恰好包含order_id和amount两个字段，使用记住的订单编号和更新后的数值金额。"}],
                     "stream": False, "max_completion_tokens": 4096,
                     "response_format": {"type": "json_object"},
                 }, "assertions": [
                     {"type": "status_eq", "value": 200},
                     {"type": "content_json_eq", "value": {"order_id": "A-102", "amount": 108}},
                     {"type": "finish_reason_eq", "value": "stop"},
                 ]},
            ],
        },
        "k31_business_schema": {
            "title": "K3.1 订单结构化提取（流式/非流式）", "icon": "📐", "report_case": "k31/business_schema",
            "steps": [{
                "key": "k31_business_" + mode, "name": "订单提取 / " + ("流式" if stream else "非流式"),
                "request": {
                    "messages": [{"role": "user", "content":
                        '按schema提取订单。订单编号：A-102；金额：108.5；尚未付款；没有提供电话。'
                        'note字段必须逐字保留以下两个标记之间的内容，不包括标记，不补句号：<note>客户说"周五送达"</note>。'
                        'paid使用布尔值，phone缺失使用null，不要补造信息。'}],
                    "response_format": {"type": "json_schema", "json_schema": {
                        "name": "order_info", "strict": True, "schema": copy.deepcopy(ORDER_SCHEMA),
                    }}, "stream": stream, "max_completion_tokens": 8192,
                }, "assertions": [
                    {"type": "status_eq", "value": 200},
                    {"type": "content_json_schema", "schema": copy.deepcopy(ORDER_SCHEMA)},
                    {"type": "content_json_eq", "value": copy.deepcopy(ORDER_VALUE)},
                    {"type": "finish_reason_eq", "value": "stop"},
                ],
            } for mode, stream in (("nonstream", False), ("stream", True))],
        },
        "k31_regression_budget": {
            "title": "K3.1 极小输出预算截断（1/5/32）", "icon": "🧪", "report_case": "k31/regression_budget",
            "steps": [{
                "key": "k31_budget_" + str(budget), "name": "max_tokens=" + str(budget),
                "request": {
                    "messages": [{"role": "user", "content": "详细介绍太阳系的八大行星，至少写500字。"}],
                    "stream": False, "max_tokens": budget,
                }, "assertions": [
                    {"type": "status_eq", "value": 200},
                    {"type": "finish_reason_eq", "value": "length"},
                ], "description": "固定预算截断探针：只要求HTTP200及length；usage原样记录，不要求completion_tokens<=max_tokens，不据计量差额推断额外计费。",
            } for budget in (1, 5, 32)],
        },
    }


def customer_dynamic_node(base_request):
    """Customer's original implicit-auto request plus a required control."""
    original = copy.deepcopy(base_request)
    original.pop("tool_choice", None)
    original.pop("max_tokens", None)
    original.pop("max_output_tokens", None)
    original.update(reasoning_effort="low", stream=False, max_completion_tokens=8192)
    original["messages"][1]["content"] = "帮我计算一下 23 * 47 的结果。"
    required = copy.deepcopy(original)
    required["tool_choice"] = "required"
    return {
        "title": "K3.1 客户动态工具请求（非流式、low、8192）",
        "icon": "🧩", "report_case": "k31/dynamic_customer_low",
        "description": "复现客户的非流式low请求，并用同条件required对照区分auto选择与工具协议能力；保留原有流式auto/required节点。",
        "steps": [
            {"key": "k31_customer_dynamic_auto", "name": "客户原始请求：隐式auto（另记必须调用工具的客户期望）",
             "request": original, "preserve_request_budget": True,
             "assertions": [{"type": "status_eq", "value": 200},
                            {"type": "k31_customer_auto_result", "name": "Calculator", "required": ["expr"], "value": "1081"}],
             "supplemental_assertions": [{"type": "k31_customer_tool_expectation", "name": "Calculator"}],
             "description": "请求未指定tool_choice，规范auto允许有效工具调用或直接正确回答。客户必须调用Calculator的期望单独记录INFO，不冒充规范必选行为；8192预算固定。"},
            {"key": "k31_customer_dynamic_required", "name": "同条件required对照：必须调用Calculator",
             "request": required, "preserve_request_budget": True,
             "assertions": [{"type": "status_eq", "value": 200}, {"type": "k31_tool_finish"},
                            {"type": "tool_called", "name": "Calculator"},
                            {"type": "k31_tool_arguments", "name": "Calculator", "required": ["expr"]}],
             "description": "与客户原始请求仅相差tool_choice=required；必须产生有效Calculator调用。两步独立执行，不以auto是否调用工具阻断本步骤。"},
        ],
    }


def partial_prefix_step():
    """Check suffix-only continuation independently of the arithmetic probe."""
    return {
        "key": "partial_prefix_contract",
        "name": "Partial 前缀续写（完整目标与新增后缀分离）",
        "request": {
            "messages": [
                {"role": "user", "content": "请严格输出字符串 PARTIAL_MODE_OK，不要引号、解释或额外空白。"},
                {"role": "assistant", "content": "PARTIAL_", "partial": True},
            ],
            "stream": False,
            "max_completion_tokens": 8192,
        },
        "assertions": [
            {"type": "status_eq", "value": 200},
            {"type": "prefixed_content_eq", "prefix": "PARTIAL_", "value": "PARTIAL_MODE_OK"},
            {"type": "finish_reason_eq", "value": "stop"},
            {"type": "tool_calls_empty"},
        ],
        "description": (
            "预填 PARTIAL_，只接受新增正文 MODE_OK；客户端拼接后必须恰为 PARTIAL_MODE_OK。"
            "重复前缀、错字或额外内容不通过；不以HTTP200或reasoning代替正文。"
            "空正文/预算截断按证据不足处理。该用例检查前缀续写行为，不能单凭失败确定哪层丢弃了partial字段。"
        ),
    }


def enhance_nodes(plan):
    """Return a new K3.1-only plan; do not mutate legacy K3 definitions."""
    plan = copy.deepcopy(plan)
    if "partial_mode" in plan:
        plan["partial_mode"]["steps"].append(partial_prefix_step())
        plan["partial_mode"]["title"] = "Partial Mode 前缀续写（2 个用例）"
    if "reasoning_effort" in plan:
        plan["reasoning_effort"]["steps"] = effort_steps()
        plan["reasoning_effort"]["title"] = "思考强度三档与缺省（10次精确答案验证）"
        plan["reasoning_effort"]["description"] = EFFORT_PURPOSE
    if "k31_streaming" in plan:
        plan["k31_streaming"]["steps"] = final_answer_steps()
        plan["k31_streaming"]["title"] = "K3.1 最终答案完整性（流式/非流式各3次）"
    if "thinking_field_negative" in plan:
        node = plan["thinking_field_negative"]
        node["steps"] = thinking_steps(node["steps"])
        node["title"] = "K3.1 thinking字段多场景兼容观察（含入口正例）"
        node["observation_only"] = True
    if "k31_tool_loop" in plan:
        plan["k31_tool_loop"] = tool_loop_node(True)
        plan.update(new_nodes())
    if "dynamic_tools" in plan:
        plan["k31_dynamic_customer_low"] = customer_dynamic_node(plan["dynamic_tools"]["steps"][0]["request"])
    return plan
