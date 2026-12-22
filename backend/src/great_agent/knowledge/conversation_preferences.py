"""Presentation and bounded analysis choices for document conversations."""
from dataclasses import dataclass
import re


DEFAULT_TITLE = '新对话'
TITLE_INSTRUCTION = '''
本轮是新对话的第一轮。在同一最终JSON中另加conversation_title字符串，
根据用户首个问题的主题语义概括标题，不超过15个字符，不照抄问题开头，不含引用或格式标记。
标题只作会话名称，不影响answer、source_ids与answerable的证据规则。
'''


def normalize_title(value: object) -> str:
    """An optional title must never invalidate a useful, grounded answer."""
    if not isinstance(value, str):
        return ''
    value = re.sub(r'\[[SWA]\d+\]', '', value)
    value = ''.join(char for char in value if char.isprintable() or char.isspace())
    value = ' '.join(value.split()).strip(' \"\'“”‘’`#*')
    return value[:15].rstrip()


MAX_KNOWLEDGE_MODEL_REQUESTS = 6
MAX_KNOWLEDGE_TOOL_CALLS = 8


@dataclass(frozen=True)
class AnalysisBudget:
    model_requests: int
    tool_calls: int
    seconds: int
    thinking: str | None
    retrieval_rounds: int


def analysis_budget(depth: str | None) -> AnalysisBudget:
    # Omitted depth preserves the pre-selector behavior for existing clients.
    if depth is None:
        return AnalysisBudget(4, 6, 90, None, retrieval_rounds=4)
    if depth == 'quick':
        return AnalysisBudget(3, 4, 60, 'disabled', retrieval_rounds=2)
    if depth == 'deep':
        return AnalysisBudget(MAX_KNOWLEDGE_MODEL_REQUESTS, MAX_KNOWLEDGE_TOOL_CALLS, 90, 'enabled', retrieval_rounds=4)
    raise ValueError('invalid knowledge analysis depth')
