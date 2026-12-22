"""Narrow routing for explicit full-paper requests and factual skill status."""
import re


def document_overview_requested(question: str) -> bool:
    return bool(re.search(
        r'创新点|主要创新|核心创新|创新之处|主要贡献|核心贡献|学术贡献|研究贡献|概括.{0,10}(研究|方法)|'
        r'(?:提出|有|取得)了?(?:什么|哪些)新的?(?:方法|发现)|'
        r'\b(?:main|key|primary|novel)\s+(?:scientific\s+)?(?:contributions?|innovations?)\b|'
        r'\b(?:summari[sz]e|overview of)\b.{0,36}\b(?:paper|article|study)\b', question, re.I
    ))


def paper_section_role(section: str) -> str | None:
    heading = re.sub(r'^\s*(?:\d+(?:\.\d+)*[.)、]?|[IVX]+[.)])\s*', '', section or '', flags=re.I)
    for role, prefix in (
        ("abstract", r"abstract\b|摘\s*要|概述"),
        ("introduction", r"introduction\b|引\s*言|绪\s*论"),
        ("conclusion", r"conclusions?\b|结\s*论|总结"),
        ("back_matter", r"references\b|bibliography\b|author\s*contributions?\b|"
                        r"acknowledg\w*\b|declarations?\b|参考文献|作者贡献|致谢"),
    ):
        if re.match(prefix, heading.lstrip(), re.I):
            return role
    return None


def full_document_requested(question: str) -> bool:
    if re.search(r'(?:不要|无需|不需要).{0,6}(?:全文|通读|精读|报告)', question):
        return False
    return bool(re.search(r'全文|通读|精读|深度.{0,8}(?:报告|剖析|解析)|'
                         r'(?:生成|产出|输出|撰写).{0,12}(?:分析|解析|剖析|阅读)报告', question))


def continue_full_document(question, previous, snapshot):
    """Keep full reading for follow-ups only to the exact same visible versions."""
    if re.search(r'(?:不要|无需|不需要).{0,6}(?:全文|通读|精读|报告)|只检索', question):
        return False
    coverage = (previous or {}).get('timings', {}).get('document_coverage', {})
    if coverage.get('mode') != 'full_document':
        return False
    keys = lambda docs: {(d['document_id'], d['version_id']) for d in docs}
    return bool(coverage.get('documents')) and keys(coverage['documents']) == keys(snapshot['document_versions'])


def skill_status_requested(question: str) -> bool:
    # A compound request to analyse a paper must still reach the paper engine.
    return (len(question) <= 160
            and not re.search(r'分析|解析|剖析|总结|报告|论文|文献', question)
            and bool(re.search(r'技能|skills?', question, re.I))
            and bool(re.search(r'调用|使用|加载|启用|挂载', question))
            and bool(re.search(r'是否|有没有|哪些|哪个|吗|么|状态', question)))


def skill_status_text(selected, previous):
    current = '、'.join(f"{item['name']} {item.get('version', '')}".strip() for item in selected)
    lines = [f'当前选择的技能：{current}。' if current else '当前没有选择技能。']
    usage = (previous or {}).get('timings', {}).get('skill_usage', {})
    loaded = {entry.get('id') for entry in usage.get('loaded', []) if isinstance(entry, dict)}
    mounted = [entry for entry in usage.get('selected', []) if isinstance(entry, dict) and entry.get('id') in loaded]
    if mounted:
        names = '、'.join(f"{item['name']} {item.get('version', '')}".strip() for item in mounted)
        lines.append(f'上一条已完成的模型回答已加载技能说明：{names}。')
        lines.append('加载技能说明表示模型收到了该技能的工作方法；是否读到完整论文，需另看正文读取记录。')
        coverage = previous.get('timings', {}).get('document_coverage')
        if coverage:
            lines.append(f"该轮已读取 {coverage.get('page_count', 0)} 页文本；"
                         + ('文本页面覆盖完整。' if coverage.get('complete') else '仍有文本页面缺口。'))
        else:
            lines.append('该轮使用局部检索片段，没有全文阅读记录。')
    elif previous:
        lines.append('上一条已完成的模型回答没有技能说明加载记录。')
    else:
        lines.append('本对话尚无已完成的模型回答可核对。')
    lines.append('本次状态核对来自服务端运行记录，未调用模型，也未执行技能脚本。')
    return '\n\n'.join(lines)
