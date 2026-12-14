"""Deterministic normalization, deduplication, quote checks and public counts."""
from __future__ import annotations

import hashlib
import html
import json
import re
import unicodedata
from urllib.parse import quote, unquote


def normalized(value):
    text = unicodedata.normalize('NFKC', str(value or '')).casefold()
    text = re.sub(r'[‐‑‒–—−]', '-', text)
    return re.sub(r'\s+', ' ', text).strip()


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def doi_key(value):
    value = re.sub(r'^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)', '', unquote(str(value or '')).strip(), flags=re.I)
    return value.casefold() if re.fullmatch(r'10\.\d{4,9}/[^\s<>]+', value) else ''


def papers_from_state(state):
    groups = {}
    for source, row in sorted(state.get('records', {}).items()):
        if row.get('item_type') in ('attachment', 'note', 'annotation'):
            continue
        doi = doi_key(row.get('doi'))
        identifier = 'doi:' + digest(doi)[:24] if doi else source
        groups.setdefault(identifier, []).append(row)
    papers, title_groups = [], {}
    for identifier, rows in groups.items():
        selected = max(rows, key=lambda r: (bool(r.get('abstract')), len(r.get('abstract', ''))))
        item = {k: selected.get(k, '' if k != 'tags' else []) for k in
                ('title', 'abstract', 'authors', 'date', 'doi', 'tags')}
        item.update(id=identifier, fingerprint=digest(rows), abstract_truncated=bool(selected.get('abstract_truncated')),
            source_item_keys=[{'connection_id': r['connection_id'], 'key': r['key'], 'version': r.get('version', 0)} for r in rows],
            evidence_source={'connection_id': selected['connection_id'], 'key': selected['key'], 'version': selected.get('version', 0)})
        title = re.sub(r'[^\w]+', ' ', normalized(item['title'])).strip()
        if title and title != '未命名条目':
            signature = (title, normalized(item['authors']), re.search(r'\d{4}', str(item['date'])))
            signature = (signature[0], signature[1], signature[2].group() if signature[2] else '')
            title_groups.setdefault(signature, []).append(identifier)
        judgment = state.get('judgments', {}).get(identifier, {})
        valid = judgment.get('fingerprint') == item['fingerprint'] and not state.get('stale')
        item.update(judgment if valid else {'relation': 'uncertain', 'reason': '尚未完成摘要核验。', 'evidence': [], 'subtype': ''})
        item['screened'] = valid and not judgment.get('retryable', False)
        papers.append(item)
    conflicts = [set(ids) for ids in title_groups.values() if len(ids) > 1]
    conflicting = set().union(*conflicts) if conflicts else set()
    for item in papers:
        if item['id'] in conflicting:
            item.update(relation='uncertain', reason='同名书目缺少一致标识或标识冲突，需核对后去重。', duplicate_uncertain=True)
    return papers, len(conflicts)


def checked_judgment(paper, judgment):
    value = judgment.model_dump() if hasattr(judgment, 'model_dump') else judgment
    evidence = value.get('evidence', [])
    valid = bool(evidence) and all(normalized(e.get('quote')) and normalized(e.get('quote')) in normalized(paper.get(e.get('field'), '')) for e in evidence)
    if not valid:
        return {'fingerprint': paper['fingerprint'], 'relation': 'uncertain', 'reason': '引文未通过原始元数据核验，待重新检查。',
                'evidence': [], 'subtype': '', 'retryable': True}
    result = {**value, 'fingerprint': paper['fingerprint'], 'retryable': False}
    result.pop('paper_id', None)
    # A model's confident label cannot manufacture missing abstract evidence.
    if not paper.get('abstract') or paper.get('abstract_truncated'):
        result.update(relation='uncertain', reason='摘要缺失或不完整；当前线索需补充摘要或正文核实。')
    elif result['relation'] == 'direct' and not any(e['field'] == 'abstract' for e in evidence):
        result.update(relation='uncertain', reason='仅有标题证据，尚不能确认摘要支持所问研究关系。')
    result['evidence_level'] = 'abstract' if any(e['field'] == 'abstract' for e in evidence) else 'title'
    return result


WARNING_TEXT = {
    'source_changed': '文献库版本发生变化，旧的核验结果已失效并重新扫描。',
    'source_unstable': '扫描期间文献库发生变化，请继续检索以重新核对。',
    'version_unknown': '数据源没有提供可验证的版本或实例标识，不能断言这是完整精确总数。',
    'legacy_metadata': '设备客户端较旧，已改用书目遍历和逐项元数据读取；建议更新客户端。',
    'repeated_page': '数据源重复返回同一页，扫描尚未完成。',
    'pagination_inconsistent': '分页存在重叠、跳页或总量不一致，需重新扫描，不能给出完整总数。',
    'source_unavailable': '部分数据源读取失败，已保留阶段性结果。',
    'model_unavailable': '模型核验暂未完成，已保留书目和进度。',
    'model_invalid': '部分模型结果未通过条目或引文校验，已保留为待核实。',
    'scope_limited': '连接数量超过本轮可查询范围，不能作为所有连接的完整结果。',
    'capacity_limit': '本次盘点达到容量上限，请缩小分类或连接范围。',
    'budget_limit': '本轮处理预算已用完，可继续完成剩余检索。',
}


def public_result(state):
    papers, conflicts = papers_from_state(state)
    scopes = state.get('scopes', [])
    scan_complete = bool(scopes) and all(s.get('complete') for s in scopes) and not state.get('stale') and 'scope_limited' not in state.get('warnings', [])
    known_versions = bool(scopes) and all(s.get('source_version') and
        (s['identity']['backend'] == 'web' or s.get('server_id')) for s in scopes)
    verified_end = bool(scopes) and all(s.get('verified_end') for s in scopes)
    counts = {kind: sum(p['relation'] == kind for p in papers) for kind in ('direct', 'related', 'uncertain', 'excluded')}
    screened = sum(p['screened'] for p in papers)
    unfinished_scan = not scopes or any(not s.get('complete') for s in scopes) or state.get('stale')
    resumable = (unfinished_scan or screened < len(papers) or (known_versions and not verified_end)) and 'capacity_limit' not in state.get('warnings', [])
    exact = state['purpose'] == 'inventory' and scan_complete and known_versions and verified_end and screened == len(papers) and not counts['uncertain'] and not conflicts
    summary = {'purpose': state['purpose'], 'scan_complete': scan_complete, 'exact_count': bool(exact),
        'raw_records_seen': sum(s.get('raw_seen', 0) for s in scopes), 'unique_papers': len(papers),
        'screened_papers': screened, 'direct_count': counts['direct'], 'related_count': counts['related'],
        'uncertain_count': counts['uncertain'], 'excluded_count': counts['excluded'],
        'unresolved_duplicate_groups': conflicts, 'can_resume': bool(resumable), 'semantic': False, 'fulltext': False,
        'scope_names': [s['name'] + (' / ' + (s.get('collection_name') or s['collection']) + '（直接归属条目）'
            if s.get('collection') else '') for s in scopes],
        'warnings': list(dict.fromkeys(WARNING_TEXT[w] for w in state.get('warnings', []) if w in WARNING_TEXT))}
    if not known_versions and 'version_unknown' not in state.get('warnings', []):
        summary['warnings'].append(WARNING_TEXT['version_unknown'])
    return {'summary': summary, 'papers': papers, 'text': render_result(summary, papers)}


def safe_text(value, limit=500):
    text = html.escape(re.sub(r'\s+', ' ', str(value or ''))[:limit], quote=False)
    return re.sub(r'([\\`*_{}\[\]()<>#!|])', r'\\\1', text)


def render_result(summary, papers):
    lines = ['检索范围：' + '；'.join(safe_text(n) for n in summary['scope_names']) + '。',
        ('**按当前摘要判定口径，共确认 ' if summary['exact_count'] else '**目前已确认 ') + str(summary['direct_count']) + ' 篇直接相关文献**；'
        + f"相关方法 {summary['related_count']} 篇，待核实 {summary['uncertain_count']} 条。",
        f"已扫描 {summary['raw_records_seen']} 条记录，归并后 {summary['unique_papers']} 条书目；已核对 {summary['screened_papers']} 条。"
        + ('已完成范围内扫描。' if summary['scan_complete'] else '扫描尚未完成，以上不是文献库总数。'),
        '判断依据为库内标题和摘要；尚未读取论文正文。']
    for warning in summary['warnings']:
        lines.append(warning)
    shown = 0
    for relation, heading in [('direct', '直接相关'), ('related', '相关方法'), ('uncertain', '待核实')]:
        rows = [p for p in papers if p['relation'] == relation]
        if not rows:
            continue
        lines.extend(['', '**' + heading + '**'])
        for item in rows:
            if shown >= 60:
                break
            shown += 1
            title = safe_text(item['title'])
            doi = doi_key(item.get('doi'))
            if doi:
                title = '[' + title + '](https://doi.org/' + quote(doi, safe='/') + ')'
            lines.extend(['', f'{shown}. **{title}**',
                '   ' + safe_text(item['reason']) + (' 层次：' + safe_text(item.get('subtype'), 100) if item.get('subtype') else ''),
                '   Zotero 条目：' + '、'.join(ref['key'] for ref in item['source_item_keys']) + '。'])
            if item.get('evidence'):
                e = item['evidence'][0]
                lines.append('   ' + ('摘要' if e['field'] == 'abstract' else '标题') + '依据：“' + safe_text(e['quote'], 240) + '”。')
    if sum(p['relation'] != 'excluded' for p in papers) > shown:
        lines.append('\n回答展示前 60 条；完整结果可在下方检索结果列表中分页查看。')
    if summary['can_resume']:
        lines.append('\n可点击“继续文献检索”接着处理，已核验条目会保留。')
    return '\n\n'.join(lines)
