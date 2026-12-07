"""Chat Completions response validation for the Kimi cache contract probes.

The parser is isolated from Messages/Responses and never performs network I/O.
Only one text-completion choice is expected by these cache probes.
"""


def _text(pcc, message, analysis):
    for field, target in (("content", "text"), ("reasoning_content", "thinking")):
        value = message.get(field)
        if value is not None and not isinstance(value, str):
            raise pcc._ParseError(f"Chat {field} 必须是字符串或 null")
        analysis[target] += value or ""
    if message.get("tool_calls"):
        raise pcc._ParseError("Chat 缓存正文探针意外返回工具调用")


def _finish(pcc, value, analysis):
    if value not in ("stop", "length"):
        raise pcc._ParseError("Chat 缓存响应缺少 stop/length 终止原因")
    analysis["stop_reason"] = value


def parse_object(pcc, obj, analysis):
    if obj.get("object") != "chat.completion":
        raise pcc._ParseError("Chat 响应 object 不是 chat.completion")
    choices = obj.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise pcc._ParseError("Chat 缓存响应必须有一个 choice")
    choice = pcc._object(choices[0], "Chat choice")
    if type(choice.get("index")) is not int or choice["index"] != 0:
        raise pcc._ParseError("Chat choice.index 必须为 0")
    message = pcc._object(choice.get("message"), "Chat message")
    if message.get("role") != "assistant":
        raise pcc._ParseError("Chat message.role 必须为 assistant")
    _text(pcc, message, analysis)
    _finish(pcc, choice.get("finish_reason"), analysis)
    pcc._merge_usage(analysis["usage"], obj.get("usage"))
    analysis["output_extracted"] = True


def parse_stream(pcc, body, analysis):
    finished = done = saw_choice = False
    for event, raw in pcc._sse_events(body):
        if done:
            raise pcc._ParseError("Chat SSE 在 [DONE] 后仍有事件")
        if raw == "[DONE]":
            if not finished:
                raise pcc._ParseError("Chat SSE 缺少 finish_reason")
            done = True
            continue
        obj = pcc._object(pcc._load_json(raw), "Chat SSE data")
        if obj.get("error") is not None:
            raise pcc._ParseError("Chat SSE 返回 error")
        if obj.get("object") != "chat.completion.chunk":
            raise pcc._ParseError("Chat SSE object 不是 chat.completion.chunk")
        choices = obj.get("choices")
        if not isinstance(choices, list) or len(choices) > 1:
            raise pcc._ParseError("Chat SSE choices 必须为最多一个 choice 的数组")
        analysis["events"]["chat.completion.chunk"] = analysis["events"].get("chat.completion.chunk", 0) + 1
        if choices:
            if finished:
                raise pcc._ParseError("Chat SSE 在 finish_reason 后仍有内容块")
            choice = pcc._object(choices[0], "Chat SSE choice")
            if type(choice.get("index")) is not int or choice["index"] != 0:
                raise pcc._ParseError("Chat SSE choice.index 必须为 0")
            delta = pcc._object(choice.get("delta"), "Chat SSE delta")
            if delta.get("role") not in (None, "assistant"):
                raise pcc._ParseError("Chat SSE delta.role 必须为 assistant")
            _text(pcc, delta, analysis)
            saw_choice = True
            if choice.get("finish_reason") is not None:
                _finish(pcc, choice["finish_reason"], analysis)
                finished = True
        elif not finished:
            raise pcc._ParseError("Chat SSE 统计块出现在终止原因之前")
        if obj.get("usage") is not None:
            if not finished:
                raise pcc._ParseError("Chat SSE usage 应在终止块或最终统计块返回")
            # The last accounting object is authoritative, including missing
            # fields; an earlier value must not conceal a missing final field.
            analysis["usage"] = dict(pcc._object(obj["usage"], "Chat SSE usage"))
    if not saw_choice or not finished or not done:
        raise pcc._ParseError("Chat SSE 未完整终止，需 choice、finish_reason 和 [DONE]")
    analysis["output_extracted"] = True
