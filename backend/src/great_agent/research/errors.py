"""Safe errors exposed by the research HTTP and worker boundaries."""

from great_agent.adapters.model_provider import ModelContextBudgetError


class ResearchContextBudgetError(ModelContextBudgetError):
    """A local context limit, with actionable text safe to persist for the UI."""

    code = 'research_context_budget'

    def __init__(self):
        super().__init__('科研上下文或所选技能超过本轮预算，请减少技能、缩小材料或问题范围，或新建对话。')


class ResearchError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 409, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = list(details or [])
