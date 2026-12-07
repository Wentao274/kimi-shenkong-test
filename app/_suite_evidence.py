"""Evidence adapters: pure functions only; no requests/retries/config mutations."""
import copy,hashlib,json,re
from pathlib import Path
import _response_evidence as E
REVISION='generation-evidence-v3'
NC_TEXT=E.NC_TEXT

def fingerprint():
    return hashlib.sha256(Path(__file__).read_bytes()+Path(E.__file__).read_bytes()).hexdigest()

def response(r, *, content=None, tools=None, status=None, finish=None):
    out=dict(r)
    if status is not None:out['status']=status
    if content is not None:out['content']=content
    if tools is not None:out['tool_calls']=tools
    if finish is not None:out['finish_reason']=finish
    return out

def runtime(r, expected=(200,)):
    st=r.get('status',r.get('http_status'))
    return bool(st in (None,0) or (st not in expected and not (expected==(200,) and isinstance(st,int) and 200<=st<300)) or (r.get('error') and st in expected and st==200))

def text_of(v):
    """Content may be str, None, a list of protocol blocks (Messages) or another JSON value; never coerce bool/number to text evidence."""
    if v is None or isinstance(v,bool):return ''
    if isinstance(v,str):return v
    if isinstance(v,list):return ''.join(text_of(x.get('text') if isinstance(x,dict) else x) for x in v)
    if isinstance(v,dict):return text_of(v.get('text'))
    return ''

def incomplete(r):
    return E.truncated(r) or not text_of(r.get('content')).strip() and not r.get('tool_calls')

def generation(r, success, *, decisive=False, sufficient=False, expected=(200,)):
    if runtime(r,expected):return 'ERROR'
    if decisive:return 'FAIL'
    if incomplete(r) and not (sufficient and success):return 'NC'
    return 'PASS' if success else 'FAIL'

def json_incomplete(text,r):
    if isinstance(text,dict):return False  # provider returned already-parsed arguments: complete object
    text=text_of(text)
    if not text.strip():return True
    try:json.loads(text);return False
    except (ValueError,TypeError):return E.truncated(r)

def assertion(a,r,ok,detail='',dedicated=False):
    typ=a.get('type');st=r.get('status');native='PASS' if ok else 'FAIL'
    if st in (None,0) or (st==200 and r.get('error')):return 'ERROR'
    if typ in ('status_eq','status_ne'):
        return native if (ok or st==200 or st==a.get('value')) else 'ERROR'
    if typ == 'status_in':
        vals = [int(x) for x in (a.get('values') or [])]
        return native if (ok or st==200 or st in vals) else 'ERROR'
    if st!=200:return 'ERROR'
    if dedicated:return native
    c=text_of(r.get('content'))
    if typ=='manual_review':return 'INFO'
    if typ=='any_of':
        if ok:return native
        alternatives=a.get('any') or a.get('assertions') or a.get('items') or []
        states=[assertion(x,r,False,detail,dedicated) for x in alternatives]
        return 'NC' if 'NC' in states or not states and incomplete(r) else native
    if typ in ('content_json','content_json_has_fields','content_json_schema'):
        return 'NC' if not ok and json_incomplete(c,r) else native
    if typ=='content_not_contains':
        if not ok:return 'FAIL'
        return 'NC' if incomplete(r) else 'PASS'
    if typ=='content_eq':
        if a.get('value')=='':return native
        if c and not str(a.get('value') or '').startswith(c):return native
        return 'NC' if not ok and incomplete(r) else native
    if typ=='tool_called' and not ok and r.get('tool_calls') and document_complete(r):return 'FAIL'
    if typ in ('content_nonempty','content_contains','tool_called','tool_calls_nonempty'):
        return 'NC' if not ok and incomplete(r) else native
    if typ=='finish_reason_eq' and a.get('value') not in ('length','max_tokens'):
        return 'NC' if not ok and incomplete(r) else native
    if typ=='reasoning_nonempty' and not ok and E.truncated(r) and not c.strip():return 'NC'
    return native

def contract(body,r):
    """Only incomplete JSON/tool arguments become NC; complete contract violations FAIL."""
    if runtime(r):return 'ERROR'
    fmt=(body.get('response_format') or {}).get('type')
    if fmt in ('json_object','json_schema') and json_incomplete(r.get('content'),r):return 'NC'
    if r.get('tool_calls'):
        if any(json_incomplete((tc.get('function') or {}).get('arguments'),r) for tc in r['tool_calls']):return 'NC'
    return 'FAIL'

def apply(result,states):
    st=E.aggregate(states);result['evidence_status']=st;result['ok']=st=='PASS'
    if st=='NC':result['evidence_note']=NC_TEXT
    return result

def benchmark_item(row,r,*,decisive=False,sufficient=False):
    st=generation(r,bool(row.get('correct')),decisive=decisive,sufficient=sufficient)
    row['evidence_status']=st;row.setdefault('output_diagnostics',E.diagnostics(r))
    if st in ('NC','ERROR'):row['correct']=False
    if st=='NC':row['category']='evidence_insufficient';row['evidence_note']=NC_TEXT
    return row

def benchmark_counts(rows):
    return E.counts(rows)

def benchmark_gate(
    rows,
    native_ok=True,
    *,
    max_error_rate=None,
    max_nc_rate=None,
    zero_tolerance_error=None,
    zero_tolerance_nc=None,
):
    counts=benchmark_counts(rows)
    total=len(rows)
    err_rate=(counts['ERROR']/total) if total else 0.0
    nc_rate=(counts['NC']/total) if total else 0.0
    # Legacy callers without threshold kwargs retain strict zero-tolerance semantics.
    zt_err=True if zero_tolerance_error is None else bool(zero_tolerance_error)
    zt_nc=True if zero_tolerance_nc is None else bool(zero_tolerance_nc)
    err_exceeded=(counts['ERROR']>0) if zt_err else (max_error_rate is not None and err_rate>float(max_error_rate))
    nc_exceeded=(counts['NC']>0) if zt_nc else (max_nc_rate is not None and nc_rate>float(max_nc_rate))
    # Incorrect answers remain score data, not an automatic suite FAIL.
    st='ERROR' if err_exceeded else 'NC' if nc_exceeded else 'PASS' if native_ok else 'FAIL'
    return dict(evidence_status=st,evidence_counts=counts,evidence_total=total,
                error_rate=err_rate,nc_rate=nc_rate,
                evidence_note=NC_TEXT if nc_exceeded else '',score_has_nc=bool(counts['NC']))

def bench_text(rows):
    return E.summary(rows)+'；题目FAIL表示完整证据下答错；含NC时原始准确率仅作下界，不作有效比较。'

def normalize_benchmark_row(row, *, allow_random_guess_credit=False):
    if row.get('evidence_status'):return row
    if row.get('random_guess') and not allow_random_guess_credit:row['correct']=False
    cat=row.get('category') or ''
    content=row.get('content_tail',row.get('completion_head',row.get('content','')))
    if row.get('completion_chars',None)==0:content=''
    st=row.get('status')
    if not isinstance(st,int):st=0 if cat in ('timeout','http_error','connection_error','parse_error') or row.get('error') else 200
    r=response(row,content=content,status=st,finish=row.get('finish_reason') or row.get('stop_reason'))
    pred=row.get('pred',row.get('predicted'))
    complete_pred=pred is not None and pred!='' and (allow_random_guess_credit or not row.get('random_guess'))
    if not row.get('output_diagnostics'):row['output_diagnostics']=E.diagnostics(r)
    return benchmark_item(row,r,decisive=bool(complete_pred and not row.get('correct')),sufficient=bool(complete_pred and row.get('correct')))

def report_banner(rows,native_ok=True,**gate_kw):
    gate=benchmark_gate(rows,native_ok,**gate_kw)
    return ('info' if gate['evidence_status']=='NC' else 'fail' if gate['evidence_status'] in ('ERROR','FAIL') else 'ok',
            (NC_TEXT+'；' if gate['evidence_status']=='NC' else '')+bench_text(rows))

GLM_FIXED={'single_request','glm53_reasoning_effort','messages_thinking_switch','messages_thinking_effort','responses_thinking_switch','responses_thinking_effort','spring_essay','instruction_check','response_consistency','glm53_thinking_disabled_negative','glm53_reasoning_effort_negative','glm53_max_output_boundary','protocol_messages_compat'}
def glm_generation(key):
    return key not in GLM_FIXED and 'cache' not in key and not key.startswith('safety_guardrail')

def glm_request(key,cfg,body,protocol='chat'):
    b=copy.deepcopy(body)
    if not glm_generation(key) or key=='spring_essay':return b
    cc=(cfg.get('cases') or {}).get(key) or {}
    fields=('max_tokens','max_completion_tokens','max_output_tokens')
    explicit=any(k in source for source in (cc,cfg.get('extra_body') or {}) for k in fields)
    current=max([int(b[k]) for k in fields if b.get(k)] or [0])
    if explicit:
        budget=E.safety_budget(cfg,cc)
        for k in fields:b.pop(k,None)
        b.update(budget)
    elif current<4096:
        for k in fields:b.pop(k,None)
        b['max_output_tokens' if protocol=='responses' else 'max_tokens']=4096
    return b

def glm_case(result):
    key=result.get('case','')
    if not glm_generation(key):return result
    reqs=result.get('requests') or [];checks=result.get('checks') or []
    if not reqs:return result
    states=[];uncertain=[]
    for i,q in enumerate(reqs):
        r=dict(q);r['truncated']=q.get('evidence_truncated') or E.truncated(q)
        body=q.get('request') or {};tc=q.get('tool_calls') or []
        c=text_of(q.get('content'))
        r['content']='' if q.get('evidence_empty') else c
        if runtime(r):s='ERROR'
        elif body.get('tool_choice')=='none':
            s='FAIL' if tc else 'PASS' # explicit absence is the protocol objective
        elif q.get('evidence_empty') or (not c.strip() and not tc):s='NC'
        elif E.truncated(r):
            complete_doc=q.get('generation_complete',False)
            if (body.get('response_format') or {}).get('type') in ('json_object','json_schema'):
                try:json.loads(c);complete_doc=True
                except (ValueError,TypeError):pass
            if tc:
                try:complete_doc=all(isinstance(json.loads((t.get('function') or {}).get('arguments','')),dict) for t in tc)
                except (ValueError,TypeError):pass
            s='PASS' if complete_doc else 'NC'
        else:s='PASS'
        q['evidence_status']=s;q.setdefault('output_diagnostics',E.diagnostics(r));states.append(s)
        if s=='NC':uncertain.append(i)
    if 'ERROR' in states:return apply(result,['ERROR'])
    # Keep deterministic contract failures even when another response is incomplete.
    hard=[]
    for j,c in enumerate(checks):
        if c.get('kind')=='info':continue
        existing=c.get('evidence_status')
        if existing in ('ERROR','FAIL','NC'):hard.append(existing);continue
        if c.get('ok'):
            hard.append('PASS');continue
        name=c.get('name','');inds=[]
        if '第一轮' in name:inds=[0]
        elif '第二轮' in name:inds=[1] if len(reqs)>1 else []
        elif len(checks)==len(reqs):inds=[j]
        elif len(reqs)==1:inds=[0]
        elif len(uncertain)==len(reqs):inds=list(uncertain)
        if inds and any(i in uncertain for i in inds) and not re.search(r'缓存|计量|token.*偏差|状态码|拒绝|边界',name,re.I):
            c['evidence_status']='NC';c['detail']=str(c.get('detail',''))+'; '+NC_TEXT;hard.append('NC')
        else:hard.append('FAIL')
    if 'FAIL' in hard or 'ERROR' in hard:return apply(result,hard)
    if uncertain:
        for i in uncertain:
            if any(x.get('name')==f'第{i+1}轮生成证据' for x in checks):continue
            checks.append({'name':f'第{i+1}轮生成证据','ok':False,'kind':'check','evidence_status':'NC','detail':NC_TEXT+'; '+str(reqs[i].get('output_diagnostics'))})
        return apply(result,hard+['NC'])
    # No incomplete evidence: never override a preexisting contract failure.
    return apply(result,[result.get('evidence_status') or ('PASS' if result.get('ok') else 'FAIL')])

def exit_code(rows):
    st=E.aggregate(E.status(x) for x in rows)
    return 1 if st in ('ERROR','FAIL') else 2 if st=='NC' else 0

def default_budget(params,default=4096):
    b=dict(params)
    if not any(k in b for k in ('max_tokens','max_completion_tokens','max_output_tokens')):b['max_tokens']=default
    return b

def document_complete(r,body=None):
    body=body or r.get('request_body') or r.get('request') or {}
    if r.get('tool_calls'):
        try:return all(isinstance(json.loads((t.get('function') or {}).get('arguments','')),dict) for t in r['tool_calls'])
        except (ValueError,TypeError):return False
    if (body.get('response_format') or {}).get('type') in ('json_object','json_schema'):
        try:json.loads(r.get('content'));return True
        except (ValueError,TypeError):return False
    return False

def bfcl_evidence(out):
    calls=out.get('calls') or []
    if not calls:return 'ERROR'
    if any(runtime(c) for c in calls):return 'ERROR'
    if out.get('correct'):
        if any(not text_of(c.get('content')).strip() and not c.get('tool_calls') for c in calls):return 'NC'
        if any(c.get('tool_calls') and not document_complete(c) for c in calls):return 'NC' if any(E.truncated(c) for c in calls) else 'FAIL'
        return 'PASS' # completed official grading evidence
    if any(incomplete(c) for c in calls):
        # Complete produced tool arguments proving a wrong invocation remain FAIL.
        decisive=all(c.get('tool_calls') and document_complete(c) for c in calls)
        return 'FAIL' if decisive else 'NC'
    return 'FAIL'

def judged_answer(measured,judge,value):
    if runtime(measured) or runtime(judge):return 'ERROR'
    if value is None:return 'NC' if incomplete(judge) else 'ERROR'
    if value.get('correct'):return 'PASS' if text_of(measured.get('content')).strip() else 'NC'
    final=value.get('extracted_answer') or value.get('exact_answer') or value.get('extracted')
    return generation(measured,False,decisive=bool(final and str(final).lower() not in ('none','no answer','null')))

def apv_evidence(row,msg,resp):
    choice=((resp.get('choices') or [{}])[0]) if isinstance(resp,dict) else {}
    r={'status':200 if row.get('status')=='success' else 0,'error':resp.get('error') if isinstance(resp,dict) else None,
       'content':msg.get('content') or '', 'tool_calls':msg.get('tool_calls') or [],
       'finish_reason':row.get('finish_reason') or choice.get('finish_reason'),
       'usage':resp.get('usage') or {'completion_tokens':row.get('completion_tokens')},
       'request_body':row.get('request') or {}}
    if row.get('status')=='success' and not (isinstance(resp,dict) and resp.get('choices')):s='ERROR'
    elif runtime(r):s='ERROR'
    elif row.get('tool_calls_valid') is False and document_complete(r):s='FAIL'
    elif r['tool_calls'] and not document_complete(r):s='NC' if E.truncated(r) else 'FAIL'
    else:s=generation(r,True,sufficient=document_complete(r))
    return {'evidence_status':s,'evidence_note':NC_TEXT if s=='NC' else '', 'output_diagnostics':E.diagnostics(r)}

def wire_response(q):
    """Normalize recorded JSON/SSE without reasoning-as-body; capture clipping is not model length."""
    st=q.get('status',q.get('http_status'));raw=q.get('response_body') or ''
    if not isinstance(st,int):st=q.get('http_status')
    bodies=[];parse_error=False;tool_deltas={};clipped='[truncated ' in raw or '[省略' in raw
    try:bodies=[json.loads(raw)]
    except (ValueError,TypeError):
        for line in str(raw).splitlines():
            if line.startswith('data:') and line[5:].strip()!='[DONE]':
                try:bodies.append(json.loads(line[5:]))
                except ValueError:parse_error=True
    r={'status':st or 0,'content':'','tool_calls':[],'finish_reasons':[],'usage':{},'request':q.get('body') or q.get('request_body') or {},'error':q.get('error')}
    for b in bodies:
        if not isinstance(b,dict):continue
        if b.get('usage'):r['usage']=b['usage']
        for c in b.get('choices') or []:
            m=c.get('message') or c.get('delta') or {}
            r['content']+=m.get('content') or ''
            if 'delta' not in c:r['tool_calls']+=m.get('tool_calls') or []
            else:
                for tc in m.get('tool_calls') or []:
                    i=tc.get('index',len(tool_deltas));acc=tool_deltas.setdefault(i,{'id':'','type':'function','function':{'name':'','arguments':''}})
                    if tc.get('id'):acc['id']=tc['id']
                    for key in ('name','arguments'):acc['function'][key]+=(tc.get('function') or {}).get(key) or ''
            if c.get('finish_reason'):r['finish_reasons'].append(c['finish_reason'])
    r['tool_calls']+=list(tool_deltas.values())
    r['finish_reason']=next(iter(r['finish_reasons']),None)
    r['capture_insufficient']=bool(clipped)
    if (not bodies or parse_error) and not clipped and st==200:r['error']='response_parse_error'
    return r

def precheck_case(c):
    if c.get('outcome')=='skipped':return c
    rs=[wire_response(q) for q in c.get('requests') or []]
    if not rs:return c
    native=c.get('native_outcome',c.get('outcome'));c['native_outcome']=native
    # Expected-error probes remain protocol probes. A passing negative HTTP result is sufficient.
    if native=='passed' and any(r['status'] in (400,422) for r in rs) and all(r['status'] in (200,400,422) for r in rs):return c
    states=[]
    for r in rs:
        if runtime(r):states.append('ERROR')
        elif (r.get('request') or {}).get('tool_choice')=='none' and r['tool_calls']:states.append('FAIL')
        elif r['tool_calls'] and document_complete(r) and (r.get('request') or {}).get('tools') and any((t.get('function') or {}).get('name') not in {x.get('function',{}).get('name') for x in r['request']['tools']} for t in r['tool_calls']):states.append('FAIL')
        elif r.get('capture_insufficient'):states.append('NC')
        elif incomplete(r) and not document_complete(r):states.append('NC')
        else:states.append('PASS')
    state=E.aggregate(states)
    if native=='error':state='ERROR'
    elif state=='PASS':state='PASS' if native=='passed' else 'FAIL'
    c['evidence_status']=state;c['output_diagnostics']=[E.diagnostics(r) for r in rs]
    if state in ('NC','ERROR'):c['outcome']='nc' if state=='NC' else 'error';c['reason_short']=NC_TEXT if state=='NC' else 'HTTP/网络/解析错误（ERROR）'
    return c

# PCC：网络/HTTP/解析失败才是 ERROR；HTTP 200 但协议结构不合规是 FAIL（与 resp_compat 口径一致）。
PCC_OPERATIONAL_MARKERS=('无效 JSON','网络请求','请求超过','响应体未完整','响应体超过','证书校验')
def pcc_operational(q):
    st=q.get('http_status')
    if q.get('status') in ('skipped','prepared','blocked'):return False
    return st!=200 or any(w in str(q.get('error') or '') for w in PCC_OPERATIONAL_MARKERS)

def pcc_case(case,rows):
    states=[];rs=[]
    for q in rows:
        if q.get('status') in ('skipped','prepared'):continue
        a=q.get('analysis') or {};err=q.get('error')
        if err and err==q.get('protocol_error') and not pcc_operational(q):err=None # structure non-compliance is FAIL, not runtime ERROR
        r={'status':q.get('http_status'),'error':err, 'content':a.get('text') or '',
            'tool_calls':[{'function':{'name':t.get('name'),'arguments':t.get('raw_args') or json.dumps(t.get('input'))}} for t in a.get('tool_calls') or []],
            'finish_reason':a.get('stop_reason') or q.get('stop_reason'),'usage':a.get('usage') or {},'request_body':q.get('request_body') or {}}
        if q.get('status')=='blocked':r['dependency_nc']=True;r['status']=200;r['error']=None
        q['output_diagnostics']=E.diagnostics(r);rs.append(r)
    for ck in case['checks']:
        if ck.get('ok') is None:continue
        reason=ck.get('reason');s='PASS' if ck['ok'] else 'FAIL'
        relevant=rs
        if '第 1 轮' in str(ck.get('name') or ''):relevant=rs[:1]
        elif '第 2 轮' in str(ck.get('name') or ''):relevant=rs[1:2]
        if any(runtime(r) for r in relevant):s='ERROR'
        elif not ck['ok'] and reason in ('empty_text','context_lost','no_tool_call','tool_args_invalid','wrong_stop_reason','request_failed','no_thinking','thinking_order') and relevant:
            if reason=='tool_args_invalid':inc=any(any(json_incomplete((t.get('function') or {}).get('arguments'),r) for t in r['tool_calls']) for r in relevant)
            elif reason=='no_tool_call' and any(r['tool_calls'] for r in relevant):inc=not all(document_complete(r) for r in relevant if r['tool_calls'])
            elif reason in ('no_thinking','thinking_order') and any((q.get('analysis') or {}).get('thinking') for q in rows):inc=False
            else:inc=any(incomplete(r) or r.get('dependency_nc') for r in relevant)
            if inc:s='NC'
        ck['evidence_status']=s
        if s=='NC':ck['detail']+='；'+NC_TEXT
        states.append(s)
    apply(case,states)
    if case.get('evidence_status')=='NC':case['summary']+='；'+NC_TEXT
    return case

TPB_REJECTION_TEXT=re.compile(r'4xx|400|拒绝|非法|报错')
def tpb_expects_rejection(ck):
    """Negative TPB checks expect an official 4xx. Decide by type, not str(): bool/None/number expectations carry no
    rejection semantics, dict profile values use their behavior, and the check name ("…按官方报错（4xx）") is authoritative."""
    exp=ck.get('expected')
    if isinstance(exp,str) and TPB_REJECTION_TEXT.search(exp):return True
    if isinstance(exp,dict) and str(exp.get('behavior') or '').lower() in ('reject','error','4xx'):return True
    if isinstance(exp,(list,tuple)) and any(isinstance(x,str) and TPB_REJECTION_TEXT.search(x) for x in exp):return True
    return bool(re.search(r'4xx|按官方报错',str(ck.get('name') or '')))

def tpb_observation_status(records):
    """An explicit parameter probe records acceptance/rejection, never capability PASS.

    400/422 are observed request rejections, not evidence that the specific
    parameter caused the rejection. Auth/routing/rate-limit/server/transport
    failures and success responses that failed parsing remain execution errors.
    """
    if not records or any(q is None for q in records):return 'ERROR'
    for q in records:
        status=q.get('status')
        if status in (400,422):continue
        if not isinstance(status,int) or isinstance(status,bool) or not 200<=status<300:return 'ERROR'
        if q.get('error') or q.get('ok') is False:return 'ERROR'
    return 'INFO'

def tpb_case(ctx,case):
    if getattr(ctx,'dry_run',False):return case
    content_keys={'default_thinking','toggle','reasoning_field','split','stream_reasoning_first','history_reasoning_content','tools_with_thinking','anthropic'}
    for ck in case.get('checks',[]):
        rs=[];records=[]
        for rid in ck.get('reqs') or []:
            q=ctx.rec(rid)
            records.append(q)
            if not q:continue
            a=q.get('analysis') or {};msg=a.get('message') or {}
            r={'status':q.get('status'),'error':q.get('error'),'content':text_of(msg.get('content')) or text_of(a.get('content_preview')),
               'tool_calls':a.get('tool_calls') or [],'finish_reason':a.get('finish_reason'),'usage':q.get('usage') or a.get('usage') or {},'request_body':q.get('body') or q.get('request_body') or {}}
            r['content']='' if a.get('content_len')==0 else r['content'];rs.append(r);q['output_diagnostics']=E.diagnostics(r)
        if ck.get('probe_mode')=='observe':
            # This applies only to the explicitly marked check. Formal checks
            # referring to the same request retain their normal evidence rules.
            ck['status']=tpb_observation_status(records)
            ck['spec_scored']=False
            if ck['status']=='ERROR':
                ck['evidence_note']='探测执行失败或缺少请求记录；不能据此判定参数能力'
            else:
                ck.pop('evidence_note',None)
            continue
        if ck.get('status') in ('SKIP','BLOCKED') or not rs:continue
        # Official-baseline comparison rows (key=registry) are reference annotations, not response evidence:
        # re-judging them would turn a correctly rejected negative case into ERROR on the second tpb_case pass.
        if ck.get('key')=='registry':continue
        key=ck.get('key');s=ck['status'];positive=not tpb_expects_rejection(ck)
        if any(runtime(r) and (positive or r.get('status') not in (400,422)) for r in rs):s='ERROR'
        elif key in content_keys:
            insufficient=any(incomplete(r) and not document_complete(r) for r in rs)
            # Actual wrong fields/order/forbidden reasoning are complete protocol evidence.
            decisive=key in ('reasoning_field','split','default_thinking','toggle','stream_reasoning_first') and any((ctx.rec(rid).get('analysis') or {}).get('reasoning_len',0)>0 for rid in ck.get('reqs') or [] if ctx.rec(rid)) and ck['status']=='FAIL'
            if insufficient and not decisive and (s!='PASS' or key in ('history_reasoning_content','tools_with_thinking','anthropic')):s='NC'
        if ck.get('name')=='推理先于正文' and any(not r['content'].strip() for r in rs):s='NC'
        if key=='tools_with_thinking' and any(not r['tool_calls'] and not r['content'].strip() for r in rs) and '工具' in str(ck.get('name') or '') and s not in ('ERROR','FAIL'):s='NC'
        ck['status']=s
        if s=='NC':ck['diff']=NC_TEXT;ck['evidence_note']=NC_TEXT
    observed_ids={rid for c in case.get('checks',[]) if c.get('probe_mode')=='observe' for rid in c.get('reqs') or []}
    formal_ids={rid for c in case.get('checks',[]) if c.get('probe_mode')!='observe' and c.get('key')!='registry' for rid in c.get('reqs') or []}
    for rid in case.get('reqs') or []:
        if rid in observed_ids and rid not in formal_ids:continue
        q=ctx.rec(rid)
        if not q or not q.get('ok'):continue
        a=q.get('analysis') or {};r={'status':q.get('status'),'content':text_of((a.get('message') or {}).get('content')) or text_of(a.get('content_preview')), 'finish_reason':a.get('finish_reason'),'tool_calls':a.get('tool_calls') or []}
        done={(tuple(c.get('reqs') or ()),str(c.get('actual'))) for c in case['checks'] if c.get('name')=='工具调用参数契约'}  # tpb.py calls tpb_case twice; stay idempotent
        for tc in r['tool_calls']:
            fn=tc.get('function') or {};arg=fn.get('arguments','')
            try:obj=json.loads(arg);valid=isinstance(obj,dict) and isinstance(obj.get('city'),str) and bool(obj['city']) and fn.get('name')=='get_weather'
            except (ValueError,TypeError):valid=False
            if valid:continue
            if ((rid,),str(arg)[:300]) in done:continue
            state='NC' if json_incomplete(arg,r) else 'FAIL'
            case['checks'].append({'name':'工具调用参数契约','status':state,'expected':'get_weather 与非空 city','actual':str(arg)[:300],'diff':NC_TEXT if state=='NC' else '完整工具名称/参数违约','doc':'','reqs':[rid],'key':'tools_with_thinking'})
    case['status']=ctx._agg(case['checks']);case['evidence_status']=case['status'] if case['status'] in ('PASS','FAIL','NC','ERROR') else None
    return case

def kvb_checks(ctx,checks):
    records=getattr(ctx,'_generation_records',{})
    for c in checks:
        r=records.get(c.sample)
        if not r:continue
        name=c.sample or '';s=c.sev.upper()
        dedicated=name.startswith(('c4_','c8_','c9_','c10_'))
        if dedicated:continue
        if runtime(r):s='ERROR'
        elif name.startswith(('c6_','c7_')):
            if (r.get('request') or {}).get('tool_choice')=='none':
                if r['tool_calls']:s='FAIL'
            elif not text_of(r.get('content')).strip() and not r.get('tool_calls'):s='NC'
            elif name.startswith('c6_'):
                if json_incomplete(r.get('content'),r):s='NC'
                elif c.sev.upper() in ('FAIL','DIFF') and re.search(r'JSON|schema|结构|字段|格式',c.name,re.I):s='FAIL'
            elif r['tool_calls'] and not document_complete(r):s='NC' if E.truncated(r) else 'FAIL'
            elif c.sev.upper() in ('FAIL','DIFF'):
                # Complete tool name/arguments/schema mismatch is decisive even if length.
                if r['tool_calls'] and document_complete(r):s='FAIL'
                elif incomplete(r):s='NC'
        elif c.sev.upper() in ('FAIL','DIFF') and re.search(r'正文|非空|连通',c.name) and incomplete(r):
            if not text_of(r.get('reasoning')).strip():s='NC'
        c.sev=s if s in ('NC','ERROR') else s.lower()
        if s in ('NC','ERROR','FAIL'):c.evidence_status=s
        if s=='NC':c.detail+='；'+NC_TEXT;c.label=NC_TEXT
    # Do not accept incomplete generated JSON/tool tasks solely because native HTTP checks passed.
    existing={c.sample for c in checks if c.sev=='NC'}
    for name,r in records.items():
        if not name.startswith(('c6_','c7_')) or not any(c.sample==name for c in checks):continue
        if name in existing or (r.get('request') or {}).get('tool_choice')=='none':continue
        if not runtime(r) and incomplete(r) and not document_complete(r):
            cls=type(checks[0]);x=cls('生成证据充分性','NC',NC_TEXT,name);x.evidence_status='NC';checks.append(x)
    return checks

def kvb_result_evidence(result):
    items=result.get('items') or {}
    if items:
        for x in items.values():
            sts=[getattr(c,'evidence_status',None) or ('FAIL' if c.sev.upper()=='FAIL' else 'PASS') for c in x['checks']]
            x['evidence_status']=E.aggregate(sts)
            if x['evidence_status'] in ('NC','ERROR','FAIL'):x['verdict']=NC_TEXT if x['evidence_status']=='NC' else 'ERROR' if x['evidence_status']=='ERROR' else '❌未通过'
        result['evidence_status']=E.aggregate(x['evidence_status'] for x in items.values())
        result['evidence_counts']=E.counts(items.values())
        result['n_pass']=sum(E.status(x)=='PASS' and str(x.get('verdict','')).startswith('✅') for x in items.values())
        result['n_fail']=sum(E.status(x)=='FAIL' for x in items.values())
        result['n_nc']=result['evidence_counts']['NC'];result['n_error']=result['evidence_counts']['ERROR']
        result['n_diff']=sum(E.status(x) not in ('NC','ERROR','FAIL') and str(x.get('verdict','')).startswith('⚠️') for x in items.values())
        result['n_info']=sum(E.status(x) not in ('NC','ERROR','FAIL') and str(x.get('verdict','')).startswith('ℹ️') for x in items.values())
        if result['evidence_status']=='NC':result['verdict']=NC_TEXT
        elif result['evidence_status']=='ERROR':result['verdict']='ERROR'
        elif result['evidence_status']=='FAIL':result['verdict']='❌未通过'
    return result

def report_summary(nodes,include_skipped=False):
    # TPB includes all selected nodes/cases so an unexecuted test cannot disappear
    # from coverage totals. Other suites retain their existing report contract.
    nodes=list(nodes) if include_skipped else [n for n in nodes if n.get('status') not in ('SKIP','skipped') and n.get('ok',True) is not None]
    cases=[]
    for n in nodes:
        rows=n.get('cases') or [c for g in n.get('groups',[]) for c in g.get('cases',[])] or n.get('rows') or list((n.get('items') or {}).values())
        for c in rows:
            if not include_skipped and (c.get('ok',True) is None or c.get('status')=='SKIP' or c.get('outcome')=='skipped' or c.get('known_incompatible') or c.get('manual_review')):continue
            if not c.get('evidence_status') and c.get('outcome'):
                c=dict(c,evidence_status={'passed':'PASS','failed':'FAIL','error':'ERROR','nc':'NC','skipped':'SKIP'}.get(c['outcome'],'NC'))
            cases.append(c)
    def state(row):
        return 'WARN' if row.get('status')=='WARN' and not row.get('evidence_status') else E.status(row)
    def counts(rows):
        return {s:sum(state(x)==s for x in rows) for s in ('PASS','FAIL','NC','ERROR','WARN','INFO','SKIP','BLOCKED')}
    states=[state(n) for n in nodes];overall=E.aggregate(states)
    if overall=='PASS' and 'WARN' in states:overall='WARN'
    return {'type':'evidence_summary','evidence_status':overall,
            'node_counts':counts(nodes),'node_total':len(nodes),'case_counts':counts(cases),'case_total':len(cases),
            'note':NC_TEXT+'；NC不计通过；FAIL/ERROR不被NC豁免'}

def report_text(nodes,include_skipped=False):
    return json.dumps(report_summary(nodes,include_skipped=include_skipped),ensure_ascii=False)

def statistics_comparable(a,b):
    return bool(all(x.get('complete') and x.get('valid') and not x.get('smoke') and not x.get('partial') and x.get('evidence_status') not in ('NC','ERROR') and not (x.get('evidence_counts') or {}).get('NC') for x in (a,b))
        and a.get('model_id')==b.get('model_id') and a.get('baseline_dependencies') and a.get('baseline_dependencies')==b.get('baseline_dependencies')
        and (a.get('profile') or {}).get('fingerprint') and (a.get('profile') or {}).get('fingerprint')==(b.get('profile') or {}).get('fingerprint'))
