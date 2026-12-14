"""Non-blocking presentation metadata for automatically named conversations."""
import re


DEFAULT_TITLE = '新对话'


def normalize_title(value: object) -> str:
    """Bound a model's summary without making a useful answer fail validation."""
    if not isinstance(value, str):
        return ''
    value = re.sub(r'\[(?:E|C|L)\d+\]', '', value)
    value = ' '.join(value.split()).strip(' \"\'“”‘’`#')
    return value[:15].rstrip()
