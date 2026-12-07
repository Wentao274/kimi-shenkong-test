"""Lossless report views of already-redacted HTTP evidence. No network or judging."""
import html
import json
import re
from urllib.parse import unquote_plus, urlsplit, urlunsplit
import _protocol_config as PC


def redact_http(value, secrets=()):
    """Redact HTTP credentials by their location, without clipping body text."""
    sensitive_values = [str(secret) for secret in secrets if secret]
    def headers(values):
        out = {}
        for name, value in values.items():
            if str(name).lower() in ('location', 'content-location', 'referer') and isinstance(value, str):
                out[name] = url(value)
                continue
            # Usage counters are evidence, not authentication tokens.
            counter = (re.search(r'(?:cache|prompt|completion|input|output|reasoning).*tokens?$', str(name), re.I)
                       and re.fullmatch(r'\d+(?:\.\d+)?', str(value))
                       and not re.search(r'auth|key|secret|cookie', str(name), re.I))
            if PC.HEADER_SECRET.search(str(name)) and not counter:
                if value:
                    sensitive_values.append(str(value))
                    if re.match(r'^(?:Bearer|Basic)\s+', str(value), re.I):
                        sensitive_values.append(str(value).split(None, 1)[1])
                out[name] = PC.mask(value)
            else:
                out[name] = value
        return out
    def url(value):
        try:
            parts = urlsplit(value)
            query = []
            for field in parts.query.split('&'):
                key, separator, content = field.partition('=')
                sensitive = PC.HEADER_SECRET.search(unquote_plus(key))
                if sensitive and content:
                    sensitive_values.extend([content, unquote_plus(content)])
                query.append(key + separator + ('***' if sensitive else content))
            sensitive_values.extend(unquote_plus(credential) for credential in (parts.username, parts.password) if credential)
            netloc = parts.netloc.rsplit('@', 1)[-1] if '@' in parts.netloc else parts.netloc
            return urlunsplit((parts.scheme, netloc, parts.path, '&'.join(query), parts.fragment))
        except ValueError:
            return value
    def locations(item):
        if isinstance(item, list):
            return [locations(entry) for entry in item]
        if not isinstance(item, dict):
            return item
        result = {}
        for name, item_value in item.items():
            key = str(name).lower()
            if key in ('headers', 'request_headers', 'response_headers') and isinstance(item_value, dict):
                result[name] = headers(item_value)
            elif key in ('url', 'request_url', 'response_url') and isinstance(item_value, str):
                result[name] = url(item_value)
            elif key in ('body', 'request_body', 'response_body'):
                result[name] = item_value
            else:
                result[name] = locations(item_value)
        return result
    result = locations(value)
    return PC.redact(result, sensitive_values)


def track_received(response):
    """Observe decoded bytes before line parsing, including interrupted fragments.

    Wrapping decoded iterators preserves HTTPX decompression and stream lifetime;
    collection is passive and never reads ahead or changes a request.
    """
    chunks = []
    started = [False]
    if response.is_stream_consumed:
        chunks.append(response.content)
        started[0] = True
    original_sync, original_async = response.iter_bytes, response.aiter_bytes
    def sync(*args, **kwargs):
        collect = not started[0]
        started[0] = True
        for chunk in original_sync(*args, **kwargs):
            if collect:
                chunks.append(chunk)
            yield chunk
    async def asynchronous(*args, **kwargs):
        collect = not started[0]
        started[0] = True
        async for chunk in original_async(*args, **kwargs):
            if collect:
                chunks.append(chunk)
            yield chunk
    response.iter_bytes, response.aiter_bytes = sync, asynchronous
    return chunks


def received_text(chunks):
    return b''.join(chunks).decode('utf-8', 'replace')


def capture(url, headers, body, status, response_headers, response_body, cfg):
    return redact_http({'url': url, 'request_headers': headers, 'request_body': body,
                      'http_status': status, 'response_headers': response_headers,
                      'response_body': response_body,
                      'note': '保留全部已接收内容；网络中断或上游输出截断仍以原执行状态为准。'}, PC.secrets_of(cfg))


def _entries(rows):
    for index, row in enumerate(rows, 1):
        label = str(row.get('key') or row.get('seq') or index)
        found = False
        for key, title in (('http_evidence', '请求与响应'), ('http_attempts', '请求与重试'),
                           ('judge_http_attempts', '判分请求与响应')):
            if row.get(key) is not None:
                found = True
                yield label + ' · ' + title, row[key]
        if not found:
            yield label + ' · 请求与响应', {'note': '该记录未保存完整 HTTP 证据（旧记录或请求未发送）；不能从摘要恢复原文。'}


def records_html(rows):
    return '<section class="node"><h2>完整请求与响应（已脱敏）</h2>' + ''.join(
        '<details><summary>' + html.escape(label) + '</summary><pre>'
        + html.escape(json.dumps(value, ensure_ascii=False, indent=2, default=str)) + '</pre></details>'
        for label, value in _entries(rows)) + '</section>'


def records_md(rows):
    parts = ['\n## 完整请求与响应（已脱敏）\n']
    for label, value in _entries(rows):
        text = json.dumps(value, ensure_ascii=False, indent=2, default=str)
        fence = '`' * max(3, 1 + max((len(m.group()) for m in re.finditer(r'`+', text)), default=0))
        parts += ['<details><summary>' + html.escape(label) + '</summary>', '', fence+'json', text, fence, '', '</details>', '']
    return '\n'.join(parts)
