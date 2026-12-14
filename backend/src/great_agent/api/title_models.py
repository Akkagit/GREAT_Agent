import re
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator


class RenameTitleRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    title: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200)]

    @field_validator('title')
    @classmethod
    def single_line(cls, title: str) -> str:
        if re.search(r'[\x00-\x1f\x7f-\x9f\u2028\u2029]', title):
            raise ValueError('名称须为单行文本。')
        return title


class RenamedTitle(BaseModel):
    id: UUID
    custom_title: str
