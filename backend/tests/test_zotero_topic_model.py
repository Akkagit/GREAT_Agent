import json

import httpx
import pytest

from great_agent.config import ModelSettings
from test_knowledge_chat_engine import completion


def model(handler):
    from great_agent.runtime.zotero_topic_model import ZoteroTopicModel
    return ZoteroTopicModel(ModelSettings(base_url='https://fixture.invalid/v1',
        name='glm-4.7', api_key='SECRET'), transport=httpx.MockTransport(handler))


async def test_plan_is_schema_validated_and_has_no_tools_or_remote_side_effects():
    def respond(request):
        body = json.loads(request.content)
        assert not body.get('tools') and body['stream'] is False
        return httpx.Response(200, json=completion(json.dumps({'title': '主题', 'queries': ['clock'],
            'criteria': 'Clock modelling', 'collection_name': ''})))
    result = await model(respond).plan('查找库内时钟论文', [{'id': 'allowed', 'name': 'my library'}])
    assert result['queries'] == ['clock']


@pytest.mark.parametrize('reply', [
    {'title': 'x', 'queries': ['q'], 'criteria': 'c', 'collection_name': '', 'shell': 'bad'},
    {'title': 'x', 'queries': ['x' * 301], 'criteria': 'c', 'collection_name': ''},
])
async def test_invalid_model_plan_never_enters_retrieval(reply):
    from great_agent.adapters.model_provider import ModelAnswerValidationError
    with pytest.raises(ModelAnswerValidationError):
        await model(lambda _: httpx.Response(200, json=completion(json.dumps(reply)))).plan('q', [])


async def test_truncated_screening_response_is_not_a_valid_empty_result():
    from great_agent.adapters.model_provider import ModelOutputTruncatedError
    payload = completion('{"items":[]}'); payload['choices'][0]['finish_reason'] = 'length'
    with pytest.raises(ModelOutputTruncatedError):
        await model(lambda _: httpx.Response(200, json=payload)).screen('q', {}, [])
