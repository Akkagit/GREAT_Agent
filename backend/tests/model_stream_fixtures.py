"""Wire-only fixtures for service tests exercising real streaming transports."""
from copy import deepcopy
import json

import httpx


def streaming_response(completion):
    chunk = {**completion, 'object': 'chat.completion.chunk', 'choices': []}
    for choice in completion['choices']:
        delta = deepcopy(choice['message'])
        if delta.get('tool_calls'):
            delta['tool_calls'] = [{**call, 'index': index}
                                   for index, call in enumerate(delta['tool_calls'])]
        chunk['choices'].append({'index': choice.get('index', 0), 'delta': delta,
                                 'finish_reason': choice['finish_reason']})
    return httpx.Response(200, headers={'content-type': 'text/event-stream'},
        content=('data: ' + json.dumps(chunk, ensure_ascii=False) + '\n\ndata: [DONE]\n\n').encode())
