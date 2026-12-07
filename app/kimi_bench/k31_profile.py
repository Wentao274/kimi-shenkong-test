"""K3-series documented contract, pure definitions/evaluators; never performs I/O to a model."""
import copy,hashlib,json,re
from pathlib import Path
from kimi_bench import k31_coverage as COVERAGE
BASE_REVISION='kimi-k31-contract-20261111-v1'
REVISION='kimi-k31-contract-20261118-v5-partial-prefix'
DOCS=['https://platform.kimi.ai/docs/guide/kimi-k3-1-pro-quickstart',
      'https://platform.kimi.ai/docs/api/models-overview',
      'https://platform.kimi.ai/docs/guide/use-tool-choice',
      'https://platform.kimi.ai/docs/guide/use-dynamic-tool-loading',
      'https://platform.kimi.ai/docs/guide/use-thinking-models']
def fingerprint():
 h=hashlib.sha256()
 for p in (Path(__file__),Path(COVERAGE.__file__)):h.update(p.name.encode());h.update(p.read_bytes())
 return h.hexdigest()

def enhance_nodes(plan):return COVERAGE.enhance_nodes(plan)

def inspect_http_response(r,case_key,http_module):
 """Reuse the known thinking rejection rule while retaining each sample's key."""
 key=case_key or r.get('_case_key') or ''
 disabled={'thinking_disabled_effective','thinking_disabled_greeting','thinking_disabled_math','thinking_disabled_writing'}
 evidence=copy.deepcopy(http_module.inspect_response(r,'thinking_disabled_effective' if key in disabled else key))
 evidence['case_key']=key
 return evidence

def install(profiles,base):
 p=profiles['kimi-k3.1'];p.update(source='Moonshot官方公开文档，2026-11-16重新核查；规范与官方实测对照独立，未对新请求进行真实重跑',docs=DOCS,checked_at='2026-11-16',specialization_revision=BASE_REVISION,official_run_verified=False)
 ov={}
 def put(key,**kw):ov[key]=kw
 put('tool_choice_function',request_drop=['thinking'],name='K3.1 specified工具与thinking不兼容（反向）',assertions=[{'type':'status_eq','value':400},{'type':'k31_rejection','kind':'specified_tool_incompatible_with_thinking'}],note='官方明确：始终思考时指定函数应400；这是版本负向边界，不是正向工具能力豁免')
 for s in base['reasoning_effort']['steps']:
  put(s['key'],assertions=[{'type':'status_eq','value':200},{'type':'content_nonempty'}],note='reasoning_content官方写明may be returned；仅诊断，不要求每次非空，也不以它代替最终正文；本节点只验证参数接收，不证明档位内部计算量')
 put('tool_choice_required',assertions=[{'type':'status_eq','value':200},{'type':'k31_tool_finish'},{'type':'tool_called','name':'get_weather'},{'type':'k31_tool_arguments','name':'get_weather','required':['city']}],note='required必须真实调用声明工具，参数须为合法JSON且city非空')
 put('tool_choice_none',assertions=[{'type':'status_eq','value':200},{'type':'tool_calls_empty'},{'type':'content_nonempty'}],note='none不得调用工具，且必须有最终正文')
 req=copy.deepcopy(base['dynamic_tools']['steps'][0]['request']);req['tool_choice']='required';req['messages'][1]['content']='请调用 Calculator 工具计算 23 * 47，不要心算直接回答。'
 put('dynamic_calculator',request=req,assertions=[{'type':'status_eq','value':200},{'type':'k31_tool_finish'},{'type':'tool_called','name':'Calculator'},{'type':'k31_tool_arguments','name':'Calculator','required':['expr']}],note='动态声明仍要求支持；auto允许不调用，强制调用测试预先设置required。旧auto响应不能用于此新请求判定')
 put('partial_continue',request={'messages':[{'role':'user','content':'计算3+4。续写已有答案前缀，只输出结果数字7，不要解释。'},{'role':'assistant','content':'答案：','partial':True}],'max_completion_tokens':8192},assertions=[{'type':'status_eq','value':200},{'type':'k31_answer_number','value':'7'}],note='使用非空partial前缀和可验证结果；校验最终content续写，不能用reasoning替代')
 for key,value in [('passback_turn1','63'),('passback_turn2','36')]:put(key,assertions=[{'type':'status_eq','value':200},{'type':'k31_answer_number','value':value}],note='保留完整assistant消息；同时校验两轮最终答案，不只验证200/非空')
 put('drop_turn2',assertions=[{'type':'k31_compatibility_observation'}],note='删除reasoning违反推荐完整回传方式；文档未保证具体拒绝码，仅兼容性观察INFO/NC，不作核心能力通过依据')
 put('thinking_disabled_effective',name='K3.1 thinking=disabled兼容性观察（关闭能力N/A）',assertions=[{'type':'k31_compatibility_observation'}],note='N/A：K3.1关闭思考不是支持能力。仅记录不支持字段的接受/拒绝，200且无reasoning不证明能关闭；不自动判PASS')
 put('thinking_invalid_value',assertions=[{'type':'k31_compatibility_observation'}],note='不支持thinking字段；文档未规定非法值一定返回哪种错误，仅兼容观察，开关仍尊重显式配置')
 for key,param,allowed in [('neg_temperature','temperature','1'),('neg_top_p','top_p','0.95'),('neg_n','n','1'),('neg_presence_penalty','presence_penalty','0'),('neg_frequency_penalty','frequency_penalty','0')]:
  put(key,assertions=[{'type':'status_eq','value':400},{'type':'k31_rejection','kind':'parameter_constraint','parameter':param,'allowed':allowed}],note='必须400且拒绝原因对应被测固定参数及允许值；无关400、鉴权、限流和5xx不算通过')
 p['step_overrides']=ov

def enhance_profile(profile):
 """Apply #13904 coverage contracts only after the legacy K3 profile is cloned."""
 p=copy.deepcopy(profile)
 p.update(source='Moonshot官方公开文档，2026-11-16重新核查；规范与官方实测对照独立，2026-11-17按报告#13904补充可验证场景，未进行真实模型重跑',specialization_revision=REVISION,official_run_verified=False)
 p['source']+='；2026-11-18核对K3.1官网Partial Mode示例，新增固定前缀续写行为用例，未进行真实通道重跑'
 p['docs']=list(dict.fromkeys(p.get('docs',[])+['https://platform.kimi.com/docs/guide/kimi-k3-1-pro-quickstart#partial-mode','https://platform.kimi.com/docs/api/chat']))
 ov=p.setdefault('step_overrides',{})
 for s in COVERAGE.effort_steps():
  ov[s['key']]={'request':s['request'],'assertions':s['assertions'],'note':COVERAGE.EFFORT_PURPOSE+'重复是预先计划样本，不是失败重试。'}
 ov['partial_continue']['assertions']=[{'type':'status_eq','value':200},{'type':'prefixed_content_eq','prefix':'答案：','value':'答案：7'}]
 ov['partial_continue']['note']='使用非空partial前缀和可验证结果；按官方调用方式拼接已有前缀与返回content，精确校验答案：7，重复前缀或额外后缀失败；不能用reasoning替代'
 return p

def extra_nodes(base):
 weather=copy.deepcopy(base['tool_choice']['steps'][0]['request'])
 weather['tool_choice']='required'
 finish={'messages':[{'role':'user','content':'北京今天天气怎么样？'},{'$from_step':0},{'$tool_results_from_step':0,'fixture':{'city':'北京','weather':'晴','temperature_c':24}},{'role':'user','content':'根据工具结果报告北京温度，必须写出数字24。'}], 'tools':copy.deepcopy(weather['tools']),'tool_choice':'none','max_completion_tokens':4096}
 auto=copy.deepcopy(base['dynamic_tools']['steps'][0]['request']);auto['tool_choice']='auto'
 return {
 'k31_dynamic_auto':{'title':'K3.1 动态工具auto兼容性（不强制调用）','icon':'🧩','report_case':'k31/dynamic_auto','steps':[{'key':'k31_dynamic_auto','name':'auto可选工具或直接正确回答','request':auto,'assertions':[{'type':'status_eq','value':200},{'type':'k31_auto_result','value':'1081','name':'Calculator','required':['expr']}]}]},
 'k31_tool_loop':{'title':'K3.1 工具结果回传闭环','icon':'🔁','report_case':'k31/tool_loop','steps':[{'key':'k31_tool_loop_call','name':'声明工具并required调用','request':weather,'assertions':[{'type':'status_eq','value':200},{'type':'tool_called','name':'get_weather'},{'type':'k31_tool_arguments','name':'get_weather','required':['city']}]},{'key':'k31_tool_loop_final','name':'完整assistant+匹配tool_call_id后验证最终正文','request':finish,'assertions':[{'type':'status_eq','value':200},{'type':'tool_calls_empty'},{'type':'k31_answer_number','value':'24'}]}]},
 'k31_streaming':{'title':'K3.1 流式/非流式最终正文','icon':'🌊','report_case':'k31/streaming','steps':[{'key':'k31_'+name,'name':name+'最终正文算术校验','request':{'messages':[{'role':'user','content':'计算23*47，仅输出结果整数。'}],'stream':stream,'max_completion_tokens':4096},'assertions':[{'type':'status_eq','value':200},{'type':'k31_answer_number','value':'1081'}]} for name,stream in [('stream',True),('nonstream',False)]]}}

def _has_rejection_location(r,http):
 """Keep explicit rejection contradictions separate from generic error wording."""
 for raw in (r.get('raw_text'),r.get('raw_body'),r.get('error')):
  try:body=json.loads(raw) if isinstance(raw,str) else raw
  except (TypeError,ValueError):continue
  error=body.get('error') if isinstance(body,dict) else None
  if isinstance(error,dict) and any(error.get(k) not in (None,'',[]) for k in ('param','field','parameter','path')):
   return True
 # A bare "type" or "parameter" in a generic error is not a field location.
 # Naming a concrete parameter retains the existing stricter causal check.
 fields=('tool_choice','thinking','messages','tools','max_tokens','max_completion_tokens',
         'max_output_tokens','temperature','top_p','n','presence_penalty','frequency_penalty',
         'response_format','reasoning_effort','stream','content')
 message=http.get('error_message') or ''
 return any(re.search(r'(?<![A-Za-z0-9_])'+re.escape(name)+r'(?![A-Za-z0-9_])',message,re.I) for name in fields)


def evaluate(a,r,http,ev):
 t=a['type'];content=r.get('content') or '';trunc=ev.truncated(r)
 if t=='k31_customer_tool_expectation':
  calls=r.get('tool_calls') or []
  called=any((c.get('function') or {}).get('name')==a['name'] for c in calls)
  observation='已观察到调用'+a['name'] if called else '未观察到调用'+a['name']
  if http.get('state') in ('ERROR','NC') or trunc:observation+='；响应证据不完整，不能据此判断客户期望是否满足'
  return 'INFO','客户附加期望（必须调用工具）：'+observation+'。原始请求未设置tool_choice，auto允许直接正确回答；该比较不改变规范判定。'
 if t=='k31_rejection':
  sig=http.get('signature') or {}
  if a.get('kind')=='parameter_constraint':
   parameter=a['parameter'];expected=a['allowed']
   if http.get('state')=='NC':return 'NC',http.get('reason') or '拒绝文案不足以确认完整允许值，需人工复核'
   if http.get('state')!='REJECTED' or r.get('status')!=400 or sig.get('kind')!='parameter_constraint' or sig.get('parameter')!=parameter:
    return 'FAIL',f'固定参数反向检查：要求HTTP 400且拒绝原因明确对应{parameter}；本次未同时满足，不能认定符合固定值{expected}的约束。'
   values=sig.get('allowed_values') or ([sig['allowed']] if sig.get('allowed') is not None else None)
   if not values:return 'NC',f'已确认HTTP 400及参数{parameter}，但错误文案没有给出可可靠提取的完整允许值；官方要求固定为{expected}，当前证据不足。'
   observed='{'+', '.join(values)+'}';ok=values==[expected]
   detail=f'已确认HTTP 400，拒绝原因对应参数{parameter}。官方要求固定值{expected}；本次错误文案声明允许值{observed}。'
   if ok:return 'PASS',detail+'声明与固定参数约束一致。'
   return 'FAIL',detail+'失败原因是允许值声明与规范不一致，不是已证明其他值实际可用。文案中其他值的实际接受情况及效果未知；如需确认，可另行人工测试这些值，本次未执行。'
  if (a.get('kind')=='specified_tool_incompatible_with_thinking' and http.get('state')=='REJECTED'
      and r.get('status')==400 and sig.get('kind')=='api_rejection' and not _has_rejection_location(r,http)):
   return 'NC','已确认 HTTP 400 拒绝及结构化错误响应；错误信息未定位具体参数。当前用例未以匹配的合法对照建立拒绝归因，无法确认是否因 specified 工具与 thinking 不兼容；缺少定位不判功能失败，也不记通过。'
  ok=http.get('state')=='REJECTED' and r.get('status')==400 and all(sig.get(k)==a[k] for k in ['kind','parameter','allowed'] if k in a)
  return ('PASS' if ok else 'FAIL'),'K3.1拒绝边界：'+json.dumps(sig,ensure_ascii=False)+'；要求'+json.dumps(a,ensure_ascii=False)
 if t=='k31_compatibility_observation':
  if http['state']=='REJECTED':
   sig=http.get('signature') or {};warn=http.get('protocol_warning')
   text='兼容性观察：通道明确拒绝（'+str(sig.get('kind'))+'：'+str(http.get('error_message') or '')[:160]+'）；属合法不支持行为，原正向要求N/A，不计通过、不判通道失败'
   return 'INFO',text+('；⚠️'+warn if warn else '')
  if not content.strip() or trunc:return 'NC',ev.NC_TEXT
  return 'INFO','兼容性观察：请求被接受（HTTP 200）；不证明该偏离用法/不支持字段实际生效，不计通过、不判通道失败'
 if http['state']=='REJECTED':return 'FAIL','正向能力返回API拒绝，不是功能通过'
 if t=='k31_tool_finish':
  if trunc:return 'NC',ev.NC_TEXT+'；工具生成截断'
  return ('PASS' if 'tool_calls' in (r.get('finish_reasons') or []) else 'FAIL'),'工具调用必须正常以tool_calls结束'
 if t=='k31_auto_result':
  if r.get('tool_calls'):return evaluate(dict(a,type='k31_tool_arguments'),r,http,ev)
  return evaluate(dict(a,type='k31_answer_number'),r,http,ev)
 if t=='k31_customer_auto_result':
  if r.get('tool_calls'):
   args=evaluate(dict(a,type='k31_tool_arguments'),r,http,ev)
   if args[0]!='PASS':return args
   return evaluate({'type':'k31_tool_finish'},r,http,ev)
  answer=evaluate(dict(a,type='k31_answer_number'),r,http,ev)
  if answer[0]!='PASS':return answer
  if 'stop' not in (r.get('finish_reasons') or []):return 'FAIL','客户auto请求直接回答必须正常以stop结束'
  return 'PASS','客户auto请求返回正确最终答案1081并正常结束；未调用工具仍符合auto规范，客户必须调用工具的期望单独记录。'
 if t=='k31_answer_number':
  if not content.strip():return 'NC',ev.NC_TEXT
  hit=re.search(r'(?<![\d.])'+re.escape(a['value'])+r'(?![\d.])',content)
  if trunc:return 'NC',ev.NC_TEXT+'；最终回答被截断，数字出现也不足以确定完整答案'
  return ('PASS' if hit else 'FAIL'),'最终正文必须包含独立数字'+a['value']+'；实测'+content[:160]
 if t=='k31_tool_arguments':
  calls=r.get('tool_calls') or []
  if not calls:return ('NC' if not content.strip() or trunc else 'FAIL'),(ev.NC_TEXT if not content.strip() or trunc else '完整正文未调用所需工具')
  for c in calls:
   if c.get('type')!='function' or not c.get('id') or (c.get('function') or {}).get('name')!=a['name']:return 'FAIL','工具类型/名称/call_id不符'
   try:args=json.loads(c['function'].get('arguments') or '')
   except (ValueError,TypeError):return ('NC' if trunc else 'FAIL'),(ev.NC_TEXT if trunc else '工具参数不是合法JSON')
   if not isinstance(args,dict) or any(not isinstance(args.get(k),str) or not args[k].strip() for k in a['required']):return 'FAIL','完整工具参数缺少必需非空字符串：'+str(a['required'])
  return ('NC' if trunc else 'PASS'),(ev.NC_TEXT if trunc else '工具名称、call_id及JSON必需参数有效')
 return None


def compare_behavior(case,expected,actual,compatibility_only=False):
    """Do not turn documented optional/non-guaranteed observations into universal requirements."""
    if compatibility_only:
        return {'status':'INFO','observed_match':expected==actual,'reason':'非规范兼容观察：差异保留展示，不升级为规范FAIL或PASS'}
    e=copy.deepcopy(expected);a=copy.deepcopy(actual);ignored=['reasoning_present']
    if case in ('k31_dynamic_auto','k31_customer_dynamic_auto') and e.get('status')==a.get('status')==200:
        ignored+=['tool_names','finish_reasons'] # either validated tool or validated final answer is allowed
    for field in ignored:e.pop(field,None);a.pop(field,None)
    return {'status':'PASS' if e==a else 'FAIL','ignored_optional_fields':ignored,'reason':'仅忽略官方未保证固定的reasoning返回/auto选择；原始证据与核心断言独立保留'}
