import json
from types import SimpleNamespace

import httpx

from test_knowledge_chat_engine import completion, engine, evidence, read


async def test_frozen_document_and_skills_precede_dynamic_history_and_question():
    requests = []
    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=completion(json.dumps({
            'answer': '正文支持此结论[S1]', 'source_ids': ['S1'], 'answerable': True})))
    document = {'prompt': 'UNIQUE_FIXED_DOCUMENT', 'evidence': [{'source_id': 'S1'}],
                'coverage': {'mode': 'full_document', 'page_count': 1}}
    skill = SimpleNamespace(prompt='UNIQUE_FIXED_SKILL', usage={}, read_reference=lambda **kw: {})
    for first_turn, history, question in [(True, 'OLDER_QUESTION_A', 'CURRENT_QUESTION_A'), (False, 'OLDER_QUESTION_B', 'CURRENT_QUESTION_B')]:
        await engine(respond).reply(question, [{'role': 'user', 'text': history}], evidence, read,
                                    full_document_context=document, skill_runtime=skill, generate_title=first_turn)
    first = requests[0]['messages']
    stable_index = next(i for i, m in enumerate(first) if 'UNIQUE_FIXED_DOCUMENT' in str(m))
    history_index = next(i for i, m in enumerate(first) if 'OLDER_QUESTION_A' in str(m))
    assert stable_index < history_index
    assert first[stable_index]['role'] == 'user'
    assert requests[0]['messages'][:stable_index + 1] == requests[1]['messages'][:stable_index + 1]
    for body in requests:
        encoded = json.dumps(body['messages'])
        assert encoded.count('UNIQUE_FIXED_DOCUMENT') == 1
        assert encoded.count('UNIQUE_FIXED_SKILL') == 1
        assert all('UNIQUE_FIXED_' not in str(m) for m in body['messages'] if m['role'] == 'system')

