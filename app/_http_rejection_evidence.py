"""Pure HTTP rejection evidence: no transport, configuration access or retry."""
import hashlib,json,re
from decimal import Decimal, InvalidOperation
from pathlib import Path
POLICY='kimi-http-rejection-v2-allowed-set'
REVISION='kimi-behaviour-v4-http-allowed-set'
FATAL_HTTP={0,401,402,403,404,405,408,413,425,429}
PARAMS={'neg_temperature':'temperature','neg_top_p':'top_p','neg_n':'n','neg_presence_penalty':'presence_penalty','neg_frequency_penalty':'frequency_penalty'}

NUMBER=re.compile(r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?")
ALLOWED_HEAD=re.compile(
 r'\b(?:can\s+)?only\s+(?:(?:supports?|accepts?|allows?)\s+|be\s+)?(?:one\s+of\s+)?'
 r'|\bmust\s+(?:be\s+(?:equal\s+to\s+)?|equal\s+)(?:one\s+of\s+)?'
 r'|\bshould\s+be\s+(?:one\s+of\s+)?|\b(?:is\s+)?fixed\s+(?:at|to)\s+'
 r'|\b(?:allowed|supported|accepted)\s+values?\s*(?:is|are|:|=)?\s*(?:one\s+of\s+)?'
 r'|\bexpected\s*(?:value\s*)?(?::|=|is)?\s*'
 r'|(?:仅支持|只能为|必须为|允许值为)\s*', re.I)
NEGATED=re.compile(r'\b(?:must|should|can)\s*not\b|\bcannot\b|\bmustn\'t\b',re.I)
THINKING_DISABLE_UNSUPPORTED=re.compile(r"(?:does\s+not|doesn't|do\s+not|not)\s+support(?:s)?\s+(?:the\s+)?disabl(?:ed|ing)\s+thinking|thinking(?:\s+mode)?\s+(?:cannot|can't|can\s+not)\s+be\s+disabled|disabl(?:ed|ing)\s+thinking(?:\s+mode)?\s+(?:is\s+)?(?:not\s+supported|unsupported)",re.I)
SECRETISH=re.compile(r'invalid[_ ]api[_ ]key|api[_ ]key|token|unauthori[sz]ed|forbidden|insufficient[_ ](?:quota|balance)|model[_ ]not[_ ]found|permission',re.I)

def _numeric_set(text):
    """Read only a contiguous explicit enumeration, never all numbers in a tail."""
    text=text.lstrip();closing=None
    if text[:1] in ('[','{','('):closing={'[':']','{':'}','(':')'}[text[0]];text=text[1:].lstrip()
    values=[]
    while True:
        quote=text[:1] if text[:1] in ('"',"'") else ''
        if quote:text=text[1:]
        number=NUMBER.match(text)
        if not number:return None
        try:
            decimal=Decimal(number.group())
            if abs(decimal.as_tuple().exponent)>1000 or abs(decimal.adjusted())>1000:return None
            value=format(decimal,'f')
            if '.' in value:value=value.rstrip('0').rstrip('.')
            if not decimal:value='0'
        except InvalidOperation:return None
        values.append(value);text=text[number.end():]
        if quote:
            if not text.startswith(quote):return None
            text=text[1:]
        text=text.lstrip()
        if closing and text.startswith(closing):text=text[1:].lstrip();break
        if re.match(r'(?:\.\.|[~<>≤≥]|-(?:\s|\d)|to\b|through\b|至|到)',text,re.I):return None
        separator=re.match(r'(?:,\s*(?:(?:and|or)\s+)?|\b(?:and|or)\b\s*|[、，]|(?:或|和)\s*)',text,re.I)
        if separator:
            text=text[separator.end():].lstrip()
            continue
        if closing:return None
        break
    # These suffixes make a finite enumeration incomplete or contradict it.
    if re.match(r'(?:\.\.|[~<>≤≥]|-(?:\s|\d)|to\b|through\b|and\b|or\b|至|到|(?:is|are)\s+not\b)',text,re.I):return None
    return sorted(set(values),key=Decimal)


def allowed_values(message,param):
    """Extract this parameter's complete explicit set; ranges/uncertainty return None."""
    candidates=[]
    for found in re.finditer(r'(?<![A-Za-z_])'+re.escape(param)+r'(?![A-Za-z_])',message,re.I):
        clause=message[found.end():found.end()+240]
        other_names=set(PARAMS.values())|{'max_tokens','max_completion_tokens','request_id','request-id','trace_id','trace-id'}
        boundary=re.search(r'[;\n]|(?<![A-Za-z_])(?:'+ '|'.join(re.escape(x) for x in other_names)+r')(?![A-Za-z_])',clause,re.I)
        if boundary:clause=clause[:boundary.start()].rstrip(' ,')
        head=ALLOWED_HEAD.search(clause)
        if not head or NEGATED.search(clause[:head.end()]):continue
        prefix_words=set(re.findall(r'[A-Za-z_]+',clause[:head.start()].lower()))
        if prefix_words-{'is','invalid','unsupported','not','supported','value','parameter','the'}:continue
        value_text=clause[head.end():]
        values=_numeric_set(value_text)
        if values is None:return None
        if value_text.lstrip().startswith(('(', '[')) and len(values)==2 and not re.search(r'\bonly\b|one\s+of|\bvalues\b|允许值',head.group(),re.I):
            return None  # "must be [0, 1]" may denote an interval, not an enum.
        candidates.append(values)
    if not candidates or any(c!=candidates[0] for c in candidates[1:]):return None
    return candidates[0]


def allowed_value(message,param):
    """Legacy scalar accessor: only return a value for an explicit singleton set."""
    values=allowed_values(message,param)
    return values[0] if values and len(values)==1 else None

def fingerprint():return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
def scrub(text):
    return re.sub(r'(?:sk-|Bearer\s+)[A-Za-z0-9._-]{8,}',lambda m:m.group(0)[:4]+'…'+m.group(0)[-4:],str(text))
def inspect_response(r,case_key=None):
    st=r.get('status');key=case_key or r.get('_case_key') or ''
    out={'policy':POLICY,'case_key':key,'status':st,'state':'ERROR','reason':'运行/鉴权/限流/HTTP或解析错误'}
    if not isinstance(st,int) or st in FATAL_HTTP or st>=500 or st<200 or 300<=st<400:return out
    if st<300:
        if r.get('error'):return out
        out.update(state='OK',reason='HTTP成功；正文/工具规范独立判定');return out
    err=r.get('error')
    if isinstance(err,str) and re.match(r'^(?:\w*(?:Timeout|ConnectError|ConnectionError|ProtocolError|DecodeError|SSLError)|SSE.*解析|响应.*解析)',err):return out
    raw=r.get('raw_text') or r.get('raw_body') or ''
    parsed=None
    for value in (raw,err):
        if isinstance(value,dict):parsed=value;raw=json.dumps(value,ensure_ascii=False);break
        if isinstance(value,str):
            try:parsed=json.loads(value);raw=value;break
            except (ValueError,TypeError):pass
    error=parsed.get('error') if isinstance(parsed,dict) else None
    if isinstance(error,dict):message=error.get('message');typ=error.get('type');code=error.get('code')
    else:message=error if isinstance(error,str) else None;typ=None;code=None
    if not isinstance(message,str) or not message.strip():
        out['reason']='4xx缺少可解析API拒绝原因，不能只凭状态认定预期拒绝';return out
    if key=='thinking_disabled_effective' and st==400 and THINKING_DISABLE_UNSUPPORTED.search(message) and not SECRETISH.search(message):
        warning='错误类型标注为鉴权错误，协议分类不规范' if re.search('auth',str(typ or '')+' '+str(code or ''),re.I) else None
        signature={'type':typ,'code':code,'kind':'thinking_disable_unsupported'}
        out.update(state='REJECTED',reason='明确不支持关闭思考的合法拒绝；兼容观察，不计通过',parsed_error=True,error_type=typ,error_code=code,error_message=scrub(message)[:1200],body_sha256=hashlib.sha256(str(raw).encode()).hexdigest(),signature=signature,protocol_warning=warning)
        return out
    if re.search(r'invalid[_ ]api[_ ]key|authentication|unauthori[sz]ed|insufficient[_ ](?:quota|balance)|model[_ ]not[_ ]found',str(code or '')+' '+str(typ or '')+' '+message,re.I):return out
    signature={'type':typ,'code':code,'kind':'api_rejection'}
    param=PARAMS.get(key)
    if param:
        if not re.search(r'(?<![A-Za-z_])'+re.escape(param)+r'(?![A-Za-z_])',message,re.I) or not re.search(r'invalid|only|supported|accepted|must|should|fixed|allowed|expected|unsupported|仅支持|只能为|必须为|允许值为',message,re.I):
            out.update(state='NC',reason='拒绝原因不对应被测参数；证据不足（NC），需人工审查');return out
        values=allowed_values(message,param)
        signature.update(kind='parameter_constraint',parameter=param)
        if not values:
            out.update(state='NC',reason=f'已收到HTTP {st}且错误涉及参数{param}，但文案未明确给出可可靠提取的完整允许值（可能仅有否定、范围或含糊说明）；不能据此确认固定参数约束，需人工复核。',
                       parsed_error=True,error_type=typ,error_code=code,error_message=scrub(message)[:1200],
                       body_sha256=hashlib.sha256(str(raw).encode()).hexdigest(),signature=signature)
            return out
        if len(values)==1:signature['allowed']=values[0]
        else:signature['allowed_values']=values
    elif key=='tool_choice_function' and re.search('tool_choice',message,re.I) and re.search('thinking',message,re.I) and re.search('incompatible|not supported|unsupported',message,re.I):
        signature['kind']='specified_tool_incompatible_with_thinking'
    out.update(state='REJECTED',reason='完整API拒绝行为；不豁免规范断言',parsed_error=True,error_type=typ,error_code=code,error_message=scrub(message)[:1200],body_sha256=hashlib.sha256(str(raw).encode()).hexdigest(),signature=signature)
    return out

def validate_result(case,spec,result):
    errors=[]
    if result.get('normative_verdict') in ('ERROR','NC'):errors.append('规范证据为ERROR/NC')
    if spec.get('revision')!=REVISION:return errors
    if result.get('normative_verdict') not in ('PASS','FAIL','INFO'):errors.append('规范判定缺失或无效')
    ev=result.get('http_evidence') or {}
    if ev.get('policy')!=POLICY or ev.get('case_key')!=case or ev.get('state') not in ('OK','REJECTED'):errors.append('缺少同版本HTTP行为证据')
    if ev.get('status')!=(result.get('behaviour') or {}).get('status'):errors.append('HTTP行为状态不一致')
    if result.get('spec_fingerprint')!=spec.get('fingerprint') or not re.fullmatch(r'[0-9a-f]{64}',str(result.get('request_fingerprint',''))):errors.append('请求/规则指纹证据不匹配')
    if ev.get('state')=='REJECTED' and (not ev.get('parsed_error') or not ev.get('error_message') or not re.fullmatch(r'[0-9a-f]{64}',str(ev.get('body_sha256','')))):errors.append('拒绝原因/原始响应摘要缺失')
    if ev.get('status') in FATAL_HTTP or (isinstance(ev.get('status'),int) and ev['status']>=500):errors.append('运行错误不能成为有效行为')
    return errors
