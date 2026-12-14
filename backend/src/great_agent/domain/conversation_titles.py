"""Bound optional conversation presentation metadata without invalidating answers."""
import re


def normalize_conversation_title(value):
    if not isinstance(value, str):
        return ''
    value = re.sub(r'\[(?:E|C|L)\d+\]', '', value)
    return ' '.join(value.split()).strip(' \"\'“”‘’`#')[:15].rstrip()
