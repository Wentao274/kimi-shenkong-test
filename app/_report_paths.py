"""Shared report locations and a safe, per-run index. No network or config loading.

Default reports are <project>/reports/<English full name_中文>/<run name>.
Explicit output directories retain their CLI meaning. Legacy paths are read-only
discovery locations; migration never rewrites report bytes or uses symlinks.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path

SUITE_FOLDERS = {
    'admission': 'admission_bench', 'kimi': 'kimi_bench', 'glm': 'glm_bench',
    'deepseek': 'deepseek_bench', 'mimo': 'mimo_bench', 'pcc': 'protocol_cache_bench',
    'tpb': 'thinking_param_bench', 'qps': 'qps_bench',
    'sla': 'latency_sla_bench', 'cca': 'concurrency_cache_bench', 'lcc': 'long_context_cache_bench',
    'kvv': 'kimi_vendor_verifier_bench', 'kvb': 'kimi_k3_vendor_baseline_bench',
    'gpqa': 'gpqa_bench', 'apv': 'agent_provider_verifier_bench',
    'eai': 'endpoint_accuracy_bench',
}
REPORT_NAMES = {
    'admission': 'Model Admission Tests_模型准入测试',
    'kimi': 'Kimi Model Capability Tests_Kimi模型专项测试',
    'glm': 'GLM Model Capability Tests_GLM模型专项测试',
    'deepseek': 'DeepSeek Model Capability Tests_DeepSeek模型专项测试',
    'mimo': 'MiMo Model Capability Tests_MiMo模型专项测试',
    'mimo_official': 'MiMo Official Test Suite_MiMo官方测试用例',
    'pcc': 'Protocol Compatibility and Cache Tests_协议兼容与缓存测试',
    'cache_ttl': 'Cache TTL Tests_缓存TTL测试',
    'tpb': 'Reasoning and Parameter Tests_思考与参数测试',
    'qps': 'Throughput Benchmark_吞吐性能测试',
    'sla': 'Latency Service Level Benchmark_分档延迟服务水平测试',
    'cca': 'Concurrency and Cache Acceptance_高并发与前缀缓存验收测试',
    'lcc': 'Long Context and Cache Tests_长上下文与缓存测试',
    'kvv': 'Kimi Vendor Verification_Kimi服务商能力验证',
    'kvb': 'Vendor Compatibility and Performance Tests_厂商兼容与性能综合核验',
    'gpqa': 'Graduate Level Science Question Answering_研究生级科学问答测试',
    'apv': 'Agent Provider Verification_智能体服务商工具调用验证',
    'eai': 'Endpoint Accuracy Evaluation_端点准确率评测',
    'connectivity': 'Interface Connectivity Checks_接口连通性检查',
}
SUITE_SHORT_NAMES = {
    'admission': '通用准入',
    'kimi': 'Kimi专项',
    'glm': 'GLM专项',
    'deepseek': 'DeepSeek专项',
    'mimo': 'MiMo专项',
    'mimo_official': 'MiMo官方用例',
    'pcc': '协议缓存',
    'cache_ttl': '缓存TTL',
    'tpb': '协议思考',
    'qps': 'QPS压测',
    'sla': '延迟SLA',
    'cca': '高并发与缓存验收',
    'lcc': '长上下文',
    'kvv': 'Kimi KVV',
    'kvb': '厂商兼容性能',
    'gpqa': 'GPQA科学',
    'apv': 'APV工具调用',
    'eai': 'EAI准确率',
    'connectivity': '接入检查',
}
ALIASES = {v: k for k, v in SUITE_FOLDERS.items()}
ALIASES.update({v: k for k, v in REPORT_NAMES.items()})
ALIASES.update({v: k for k, v in SUITE_SHORT_NAMES.items()})
ALIASES.update({v.removesuffix('_bench'): k for k, v in SUITE_FOLDERS.items()})
ALIASES.update({'protocol_cache': 'pcc', 'cache_ttl_lifetime': 'cache_ttl', 'ttl': 'cache_ttl',
                'thinking_param': 'tpb', 'long_context': 'lcc', 'lcc_retest': 'lcc', 'latency_sla': 'sla',
                'qps_video': 'qps', 'qps_multimodal': 'qps',
                'concurrency_cache': 'cca', 'perf_accept': 'cca', 'customer_perf': 'cca',
                'kimi_k3': 'kimi', 'kimi_k3_1': 'kimi',
                'glm_5_3': 'glm', 'glm_5_3_flash': 'glm',
                'deepseek_v4_pro': 'deepseek', 'deepseek_v4_1_flash': 'deepseek',
                'mimo_v2_6_pro': 'mimo', 'mimo_v2_6': 'mimo',
                'mimo-official': 'mimo_official', 'mimo_official_bench': 'mimo_official',
                'vendor_compat_perf': 'kvb',
                'Kimi Compatibility and Performance Tests_Kimi兼容与性能测试': 'kvb'})


def suite_id(suite):
    key = ALIASES.get(str(suite), str(suite))
    if key not in REPORT_NAMES:
        raise ValueError('Unknown report suite: ' + str(suite))
    return key


def report_name(suite):
    return REPORT_NAMES[suite_id(suite)]


def short_name(suite):
    return SUITE_SHORT_NAMES.get(suite_id(suite), report_name(suite))


def project_root(script_file=None):
    def from_code_root(directory):
        # app/ contains implementation only. A legacy project actually named
        # "app" with its own channels.yaml remains a standalone project.
        has_parent_cfg = (directory.parent / 'config' / 'channels.yaml').is_file() or (directory.parent / 'channels.yaml').is_file()
        has_self_cfg = (directory / 'config' / 'channels.yaml').is_file() or (directory / 'channels.yaml').is_file()
        if directory.name == 'app' and (has_parent_cfg or not has_self_cfg):
            return directory.parent
        return directory

    if script_file:
        p = Path(script_file).resolve()
        # A supplied suite script also makes the helper easy to test in isolation.
        if p.parent.name in SUITE_FOLDERS.values() or p.parent.name in ('official_baseline_manager', '一键测试启动器'):
            return from_code_root(p.parent.parent)
        if p.name in ('_report_paths.py', 'report_manager.py'):
            return from_code_root(p.parent)
    return from_code_root(Path(__file__).resolve().parent)


def report_root(suite, output=None, *, script_file=None):
    if output is not None and str(output).strip():
        return Path(output).expanduser().resolve()
    return project_root(script_file) / 'reports' / report_name(suite)


def report_roots(suite, output=None, *, script_file=None, include_legacy=True):
    roots = [report_root(suite, output, script_file=script_file)]
    if output is None and include_legacy:
        roots.extend(legacy_report_roots(project_root(script_file), suite))
    return list(dict.fromkeys(roots))


def legacy_report_roots(root, suite):
    """Discovery/migration sources only; neither is a default write location."""
    root = Path(root)
    sid = suite_id(suite)
    roots = [root / 'reports' / sid]
    folder = SUITE_FOLDERS.get(sid)
    if folder is not None:
        roots.append(root / folder / 'reports')
        if (root / 'app').exists() or (root / 'app').is_symlink():
            roots.append(root / 'app' / folder / 'reports')
    return roots


def _migrated_path(path, root):
    edges = []
    for manifest in sorted((root / 'reports' / '.migrations').glob('*.json'), reverse=True):
        try:
            data = json.loads(manifest.read_text(encoding='utf-8'))
            if data.get('state') == 'rolled_back':
                continue
            for row in data.get('operations', []):
                if row.get('state') == 'rolled_back':
                    continue
                source, target = Path(row['source']), Path(row['target'])
                if source.is_absolute() or target.is_absolute() or '..' in source.parts or '..' in target.parts:
                    continue
                edges.append((root / source, root / target))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    # A previous migration target can itself have moved. Follow exact recorded
    # edges (including collision suffixes) without rewriting historical manifests.
    def follow(current, visited):
        if current in visited or len(visited) >= 32:
            return None
        visited = visited | {current}
        for old, target in edges:
            try:
                candidate = target / current.relative_to(old)
            except ValueError:
                continue
            if candidate in visited or not candidate.resolve().is_relative_to(root):
                continue
            newer = follow(candidate, visited)
            if newer:
                return newer
            if candidate.exists():
                return candidate
        return None
    return follow(path, set())


def resolve_report(path, suite=None, *, script_file=None):
    """Resolve existing paths, migration manifests and legacy suite/reports paths.

    Returns the original absolute path when absent, letting callers retain their
    own not-found message. A bare run name can be resolved when suite is known.
    """
    p = Path(path).expanduser().resolve()
    root = project_root(script_file)
    found = _migrated_path(p, root)
    if found:
        return found
    if p.exists() and any(p.is_relative_to(root / 'reports' / name) for name in REPORT_NAMES.values()):
        return p
    # An existing local legacy report can share its name with a separately
    # migrated report from the other layout. Do not substitute that other run.
    for sid in REPORT_NAMES:
        if p.exists() and any(p.is_relative_to(base) for base in legacy_report_roots(root, sid)):
            return p
    parts = p.parts
    # Support paths copied from an older project location, including a path to
    # the short directory itself or to a nested request artifact.
    for i in range(len(parts) - 1):
        if parts[i] == 'reports' and parts[i + 1] in (*REPORT_NAMES, *REPORT_NAMES.values()):
            sid = suite_id(parts[i + 1])
            tail = Path(*parts[i + 2:])
            canonical = root / 'reports' / report_name(sid) / tail
            if parts[i + 1] in REPORT_NAMES.values() and canonical.exists():
                return canonical
            for base in legacy_report_roots(root, sid):
                found = _migrated_path(base / tail, root)
                if found:
                    return found
            if canonical.exists():
                return canonical
            for base in legacy_report_roots(root, sid):
                if (base / tail).exists():
                    return base / tail
    for sid, folder in SUITE_FOLDERS.items():
        for i in range(len(parts) - 1):
            if parts[i:i + 2] == (folder, 'reports'):
                tail = Path(*parts[i + 2:])
                bases = legacy_report_roots(root, sid)
                if i and parts[i - 1] == 'app':
                    bases = list(reversed(bases))
                for base in bases:
                    found = _migrated_path(base / tail, root)
                    if found:
                        return found
                direct = root / 'reports' / report_name(sid) / Path(*parts[i + 2:])
                if direct.exists():
                    return direct
                for base in bases:
                    if (base / tail).exists():
                        return base / tail
    if p.exists():
        return p
    if suite:
        for parent in report_roots(suite, script_file=script_file):
            candidate = parent / Path(path).name
            if candidate.exists():
                return candidate
    return p


def _atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.' + path.name + '.', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _safe_scalar(value):
    if not isinstance(value, (str, int, float, bool)) or len(str(value)) > 512:
        return None
    text = str(value)
    if re.search(r'(?i)(?:sk-[\w-]{6,}|bearer\s+\S+|https?://)', text):
        return None
    return value


def _report_date(value, run_name=''):
    """Normalize index dates to Beijing ISO time without editing report content."""
    tz = timezone(timedelta(hours=8))
    match = re.search(r'(20\d{6}_\d{6})', run_name)
    if match:
        try:
            return datetime.strptime(match.group(1), '%Y%m%d_%H%M%S').replace(tzinfo=tz).isoformat(timespec='seconds')
        except ValueError:
            pass
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)) or re.fullmatch(r'\d{10}(?:\.\d+)?|\d{13}', str(value)):
            stamp = float(value)
            if stamp >= 1e12:
                stamp /= 1000
            return datetime.fromtimestamp(stamp, tz).isoformat(timespec='seconds')
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=tz)
        return moment.astimezone(tz).isoformat(timespec='seconds')
    except (ValueError, OverflowError, OSError):
        return None


def _status_from_counts(counts):
    if not isinstance(counts, dict) or not counts:
        return None
    def _num(k):
        v = counts.get(k)
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0
    if _num('ERROR') > 0:
        return 'ERROR'
    if _num('FAIL') > 0:
        return 'FAIL'
    if _num('NC') > 0:
        return 'NC'
    if _num('PASS') > 0:
        return 'PASS'
    if _num('WARN') > 0:
        return 'WARN'
    if _num('INFO') > 0:
        return 'INFO'
    if _num('SKIP') > 0 or _num('BLOCKED') > 0:
        return 'SKIP'
    return None


def _status_from_md_head(text):
    head = "\n".join(text.splitlines()[:40])
    # Parse dict-style counts e.g. {'PASS': 15, 'FAIL': 0, 'NC': 0, 'ERROR': 0}
    m_dict = re.search(r"\{[^{}\n]*'(?:PASS|FAIL|ERROR|NC)'[^{}\n]*\}", head)
    if m_dict:
        counts = {}
        for k, v in re.findall(r"'(PASS|FAIL|ERROR|NC|INFO|SKIP|BLOCKED|WARN)'\s*:\s*(\d+)", m_dict.group(0)):
            counts[k] = int(v)
        st = _status_from_counts(counts)
        if st:
            return st
    # Parse summary count line e.g. 8/8 通过；FAIL=0；ERROR=0；NC=0
    if re.search(r"FAIL\s*=\s*\d+", head):
        counts = {}
        for k in ('FAIL', 'ERROR', 'NC', 'WARN', 'INFO', 'SKIP', 'BLOCKED'):
            mm = re.search(rf"\b{k}\s*=\s*(\d+)", head)
            if mm:
                counts[k] = int(mm.group(1))
        m_pass = re.search(r"(\d+)\s*/\s*(\d+)\s*通过", head)
        if m_pass:
            counts['PASS'] = int(m_pass.group(1))
        st = _status_from_counts(counts)
        if st:
            return st
    # Explicit overall verdict markers
    if re.search(r"全部通过|0/\d+\s*节点未通过|总判定[：:]\s*✅?\s*通过|总体结论[：:]\s*✅?\s*PASS", head):
        return 'PASS'
    if re.search(r"总判定[：:]\s*❌?\s*未通过|总体结论[：:]\s*❌?\s*FAIL", head):
        return 'FAIL'
    if re.search(r"总判定[：:]\s*⚠️?\s*(?:ERROR|异常)", head):
        return 'ERROR'
    return None


def primary_report_file(run_dir, kind='html'):
    """Locate the main .html or .md report file inside a report unit."""
    p = Path(run_dir)
    ext = '.' + str(kind).lstrip('.').lower()
    if p.is_file():
        return p if p.suffix.lower() == ext else None
    if not p.is_dir():
        return None
    cands = sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() == ext)
    if not cands:
        return None
    preferred_names = (
        p.name + ext,
        '报告' + ext,
        '对比报告' + ext,
        'report' + ext,
        'official_report' + ext,
    )
    by_name = {f.name: f for f in cands}
    for name in preferred_names:
        if name in by_name:
            return by_name[name]
    return cands[0]


def report_metadata(run_dir, metadata=None):
    """Whitelist descriptive fields only; never copy configs, endpoints or keys."""
    directory = Path(run_dir)
    sources = [metadata or {}]
    md_head_text = ''
    if directory.is_dir():
        for name in ('meta.json', 'summary.json', 'results.json'):
            try:
                doc = json.loads((directory / name).read_text(encoding='utf-8'))
                if isinstance(doc, dict):
                    sources.append(doc)
            except (OSError, ValueError):
                pass
        # Older and native reports put meta / evidence_summary in the first few JSONL rows.
        for p in sorted(directory.glob('*.jsonl'))[:1]:
            try:
                with p.open(encoding='utf-8') as f:
                    for _ in range(5):
                        line = f.readline(1_000_000)
                        if not line:
                            break
                        if not line.strip():
                            continue
                        row = json.loads(line)
                        if isinstance(row, dict) and row.get('type') in (None, 'meta', 'evidence_summary', 'pipeline_run', 'summary', 'run_meta'):
                            sources.append(row.get('meta', row))
            except (OSError, ValueError, TypeError):
                pass
        for md in sorted(directory.glob('*.md'))[:1]:
            try:
                md_head_text = md.read_text(encoding='utf-8')[:65536]
                if not any(isinstance(x, dict) and any(k in x for k in ('channel_name', 'channel', 'channel_key', 'model_id', 'model')) for x in sources):
                    match = re.search(r'## 配置快照[^\n]*\n+```json\n(.*?)\n```', md_head_text, re.S)
                    if match:
                        value = json.loads(match.group(1))
                        if isinstance(value, dict):
                            sources.append(value)
            except (OSError, ValueError):
                pass
    aliases = {
        'channel_name': ('channel_name',),
        'channel_key': ('channel_key', 'channel'),
        'channel': ('channel_name', 'channel', 'channel_key'),
        'model': ('model_id', 'model'),
        'date': ('date', 'created_at', 'timestamp', 'time', 'started_at', 'ts'),
        'status': ('evidence_status', 'verdict', 'overall', 'status'),
        'title': ('title', 'report_name'),
    }
    out = {}
    for key, names in aliases.items():
        for source in sources:
            if not isinstance(source, dict):
                continue
            value = next((_safe_scalar(source[n]) for n in names if _safe_scalar(source.get(n)) is not None), None)
            if value is not None:
                out[key] = value
                break
    # Prefer human-readable channel_name as primary `channel` if found in any source.
    if out.get('channel_name'):
        out['channel'] = out['channel_name']
    # Derive concise verdict when status is absent or only a generic execution marker.
    raw_st = str(out.get('status') or '').strip()
    if not raw_st or raw_st in ('completed', 'completed_with_errors'):
        derived = None
        for source in sources:
            if not isinstance(source, dict):
                continue
            for ck in ('result_counts', 'counts', 'evidence_counts'):
                derived = _status_from_counts(source.get(ck))
                if derived:
                    break
            if derived:
                break
        if not derived and md_head_text:
            derived = _status_from_md_head(md_head_text)
        if not derived and raw_st == 'completed_with_errors':
            derived = 'ERROR'
        if not derived:
            for source in sources:
                if isinstance(source, dict) and isinstance(source.get('results'), list) and source['results']:
                    rs = [str(r.get('result') or '') for r in source['results'] if isinstance(r, dict)]
                    if rs:
                        derived = 'PASS' if all(x == '正常' for x in rs) else 'FAIL'
                        break
        if derived:
            out['status'] = derived
    name = directory.name
    normalized_date = _report_date(out.get('date'), name)
    if normalized_date:
        out['date'] = normalized_date
    else:
        out.pop('date', None)
    # Keep ambiguous old names intact instead of guessing model/channel identity.
    out['run_name'] = name
    return out


def register_report(suite, run_dir, metadata=None, *, script_file=None):
    root = project_root(script_file)
    run = Path(run_dir).expanduser().resolve()
    if not run.exists():
        raise FileNotFoundError(run)
    sid = suite_id(suite)
    try:
        stored_path = str(run.relative_to(root))
    except ValueError:
        stored_path = str(run)
    record = {'suite': sid, 'suite_name': report_name(sid), 'short_name': short_name(sid), 'path': stored_path,
              **report_metadata(run, metadata),
              'indexed_at': datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='seconds')}
    record['files'] = sorted(p.name for p in run.iterdir() if p.is_file() and p.suffix in ('.html', '.md', '.json', '.jsonl')) if run.is_dir() else [run.name]
    rid = hashlib.sha256(str(run).encode()).hexdigest()[:24]
    _atomic_json(root / 'reports' / '.index' / (rid + '.json'), record)
    return record


def indexed_reports(*, script_file=None):
    root = project_root(script_file)
    rows = []
    for p in (root / 'reports' / '.index').glob('*.json'):
        try:
            row = json.loads(p.read_text(encoding='utf-8'))
            if (root / row['path']).exists():
                row['suite_name'] = report_name(row['suite'])
                row['short_name'] = short_name(row['suite'])
                row['date'] = _report_date(row.get('date'), row.get('run_name', '')) or ''
                rows.append(row)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(rows, key=lambda r: (str(r.get('date', '')), r['suite'], r['run_name']), reverse=True)
