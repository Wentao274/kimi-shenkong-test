"""Version-scoped public API contracts, never evidence of a backend's identity.

This module does not call providers. An explicit profile_model selects a claimed
contract for an alias; it does not promote a benchmark score to identity proof.
"""
from functools import lru_cache
import json
from pathlib import Path


@lru_cache(maxsize=1)
def catalog():
    return json.loads(Path(__file__).with_name('model_contracts.json').read_text(encoding='utf-8'))


def canonical(value):
    return str(value or '').strip().rsplit('/', 1)[-1].lower()


def resolve(cfg):
    selected=canonical(cfg.get('profile_model') or cfg.get('model_id'))
    record=catalog()['models'].get(selected)
    if not record:return None
    return dict(record, selected_model=selected,
                selection='explicit_profile_model' if cfg.get('profile_model') else 'exact_model_id',
                identity_verified=False)


def applies(cfg, family):
    contract=resolve(cfg)
    return contract if contract and contract.get('family')==family else None


def generation_defaults(cfg):
    """Safe normal-task defaults for exact documented models; never for negative probes."""
    c=resolve(cfg)
    if not c:return {}
    out={k:v for k,v in c.get('fixed_parameters',{}).items() if k in ('temperature','top_p')}
    if c.get('effort_default'):out['reasoning_effort']=c['effort_default']
    if c.get('thinking_field')=='enabled_only':out['thinking']={'type':'enabled'}
    return out


def validate_generation(cfg, body):
    """Fail before HTTP on an explicitly unsupported normal-task configuration.
    Leaves unknown aliases and all payloads untouched; callers own negative probes.
    """
    c=resolve(cfg)
    if not c:return body
    errors=[]
    if c.get('thinking_field')=='unsupported' and 'thinking' in body:errors.append('thinking 参数不受支持（始终思考）')
    if c.get('thinking_field')=='enabled_only' and (body.get('thinking') or {}).get('type')=='disabled':errors.append('不能关闭思考')
    if 'reasoning_effort' in body and c.get('effort') and body['reasoning_effort'] not in c['effort']:
        # DeepSeek documents aliases for effort tiers; retain those exact aliases.
        if not (c['family']=='deepseek' and body['reasoning_effort'] in ('minimal','medium','xhigh')):errors.append('reasoning_effort 取值不受支持')
    for key,value in c.get('fixed_parameters',{}).items():
        if key in body and body[key]!=value:errors.append(f'{key} 固定为 {value}')
    if errors:raise ValueError(c['selected_model']+' 普通任务参数无效：'+'；'.join(errors)+'。来源：'+', '.join(catalog()['sources'][k] for k in c['sources']))
    return body
