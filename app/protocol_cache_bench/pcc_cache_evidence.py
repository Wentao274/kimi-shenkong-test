"""Compact, untruncated cache controls and final accounting evidence.

This is an observation only; strict protocol parsers retain sole authority for
protocol verdicts. Missing fields stay missing, including in malformed streams.
"""
from __future__ import annotations
import hashlib
import json

CONTROL_KEYS = {"cache_control", "prompt_cache_options", "prompt_cache_retention", "prompt_cache_key", "prompt_cache_breakpoint"}


def _controls(value, path='$'):
    found = {}
    if isinstance(value, dict):
        for key, child in value.items():
            location = path + '.' + key
            if key in CONTROL_KEYS:
                found[location] = child
            elif isinstance(child, (dict, list)):
                found.update(_controls(child, location))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            if isinstance(child, (dict, list)):
                found.update(_controls(child, f'{path}[{index}]'))
    return found


def _objects(record):
    raw = record.get('response_body') or ''
    if not record.get('stream'):
        try:
            yield 'json', json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            return
    else:
        data, event = [], ''
        for line in raw.replace('\r\n','\n').replace('\r','\n').split('\n') + ['']:
            if not line:
                if data:
                    try:
                        yield event, json.loads('\n'.join(data))
                    except (ValueError, RecursionError):
                        pass
                data, event = [], ''
            elif line.startswith('event:'):
                event = line[6:].strip()
            elif line.startswith('data:'):
                data.append(line[5:].lstrip(' '))


def cache_evidence(record):
    body = record.get('request_body') or {}
    controls = _controls(body)
    prefix = body.get('system', body.get('instructions'))
    if prefix is None:
        prefix = body.get('messages', body.get('input'))
    digest = hashlib.sha256(json.dumps(prefix, ensure_ascii=False, sort_keys=True).encode()).hexdigest() if prefix is not None else None
    accounting = []
    for event, obj in _objects(record):
        if not isinstance(obj, dict):
            continue
        kind = obj.get('type') or event
        src = obj.get('message') if kind == 'message_start' else obj.get('response', obj)
        if not isinstance(src, dict):
            continue
        evidence = {key: src[key] for key in ('usage', 'prompt_cache_options', 'cache_control', 'stop_reason', 'status', 'incomplete_details') if key in src}
        if kind == 'message_delta' and isinstance(obj.get('delta'), dict):
            evidence['stop_reason'] = obj['delta'].get('stop_reason')
        if evidence or kind == 'message_stop':
            accounting.append({'event': kind or event, **evidence})
    return {'observational_only': True, 'request_controls': controls,
            'requested_stream': body.get('stream'), 'max_output_tokens': body.get('max_output_tokens', body.get('max_completion_tokens', body.get('max_tokens'))),
            'prefix_sha256': digest, 'phase': record.get('phase') or (record.get('ttl_evidence') or {}).get('phase'),
            'parsed_usage': record.get('usage', {}), 'response_accounting': accounting,
            'cache_response_headers': {key: value for key, value in (record.get('response_headers') or {}).items() if key.lower().startswith('msh-usage-cache-')},
            **({'ttl_evidence': record['ttl_evidence']} if 'ttl_evidence' in record else {}),
            **({'validation_evidence': record['validation_evidence']} if 'validation_evidence' in record else {})}
