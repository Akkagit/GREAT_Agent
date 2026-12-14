"""Long selected skills retain the quick research evidence allowance."""
import json
from uuid import uuid4

import httpx
import pytest

from great_agent.adapters.model_provider import ModelProviderError
from great_agent.research.errors import ResearchContextBudgetError
from great_agent.skills.runtime import SkillRuntime
from test_research_budget import EvidenceTools, boundary, completion, engine, send, tool_call
from test_research_service import research  # noqa: F401 - shared worker fixture


def selected_skill(instructions):
    return SkillRuntime([{
        'id': 'paper-joy', 'name': 'PaperJoy', 'version': '1', 'version_id': 'frozen-v1',
        'sha256': 'a' * 64, 'instructions': instructions, 'references': [],
    }], lambda *args: pytest.fail('No reference read is needed for this fixture'))


@pytest.mark.parametrize('characters', [16003, 24000])
async def test_long_selected_skill_can_read_evidence_in_quick_mode(characters):
    runtime = selected_skill('严谨核对文献与实验依据。' * 1000 + '析' * (characters - 12000))
    # Exact long text, not a fake runtime with a shorter prompt than its usage.
    assert len(runtime._records['paper-joy']['instructions']) == characters
    sent, intents = [], []

    def respond(request):
        sent.append(json.loads(request.content))
        response = completion(calls=[tool_call('read_code_excerpt', {'material_id': 'code-version'}, 'read')]) \
            if len(sent) == 1 else completion('{"answer":"静态观察[C1]","source_ids":["C1"]}')
        return httpx.Response(200, json=response)

    async def before(messages, metrics):
        intents.append(metrics)

    result = await engine(respond).reply('按技能核查源码', context={},
        toolset=EvidenceTools('return(0);\n' * 900), mode='quick', skill_runtime=runtime, on_request=before)
    assert result['source_ids'] == ['C1']
    assert len(sent) == len(intents) == 2
    assert runtime.prompt in sent[0]['messages'][-1]['content']
    assert all(item['input_tokens_base_limit'] == 12000 for item in intents)
    assert all(item['input_tokens_skill_allowance'] > 30000 for item in intents)
    assert all(item['input_tokens_effective_limit'] == 12000 + item['input_tokens_skill_allowance'] for item in intents)
    assert all(item['input_tokens_estimated'] <= item['input_tokens_effective_limit'] for item in intents)
    assert result['metrics']['input_tokens_base_limit'] == 12000
    assert result['metrics']['input_tokens_skill_allowance'] == intents[0]['input_tokens_skill_allowance']
    assert result['metrics']['input_tokens_effective_limit'] == intents[0]['input_tokens_effective_limit']


async def test_skill_does_not_expand_the_tool_result_allowance():
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=completion(calls=[
            tool_call('read_code_excerpt', {'material_id': 'code-version'}, 'read')]))

    with pytest.raises(ModelProviderError) as raised:
        await engine(respond).reply('核查', context={}, toolset=EvidenceTools('中' * 6100), mode='quick',
                                    skill_runtime=selected_skill('析' * 16003))
    assert len(sent) == 1
    assert raised.value.code == 'research_context_budget'
    assert '上下文' in str(raised.value) and '缩小' in str(raised.value)


async def test_skill_does_not_expand_the_remaining_context_allowance():
    def forbidden(request):
        pytest.fail('Oversized research context must not reach the provider')

    with pytest.raises(ModelProviderError) as raised:
        await engine(forbidden).reply('析' * 7000, context={}, toolset=EvidenceTools(), mode='quick',
                                      skill_runtime=selected_skill('析' * 16003))
    assert raised.value.code == 'research_context_budget'


async def test_skill_allowance_keeps_an_exact_context_boundary():
    skill_prompt = selected_skill('析' * 16003).prompt + '\n'
    payload = {'messages': [{'role': 'user', 'content': skill_prompt + '核查现有结果'}]}
    probe, _, _, recorded, _ = boundary(skill_prompt=skill_prompt)
    await send(probe, payload)
    metrics = recorded[0]['metrics']
    base_estimate = metrics['input_tokens_estimated'] - metrics['input_tokens_skill_allowance']
    exact, budget, sent, _, _ = boundary(input_limit=base_estimate, skill_prompt=skill_prompt)
    await send(exact, payload)
    assert budget.requests == len(sent) == 1
    rejected, budget, sent, intents, responses = boundary(input_limit=base_estimate - 1, skill_prompt=skill_prompt)
    with pytest.raises(ResearchContextBudgetError):
        await send(rejected, payload)
    assert budget.requests == 0 and not sent and not intents and not responses


async def test_skill_at_the_serialized_cap_is_allowed_but_one_character_more_is_not():
    # CJK reaches both finite caps exactly: 40000 serialized chars / 80000 estimated tokens.
    skill_prompt = '析' * 40000
    accepted, budget, sent, intents, _ = boundary(skill_prompt=skill_prompt)
    await send(accepted, {'messages': [{'role': 'user', 'content': skill_prompt + '核查'}]})
    assert budget.requests == len(sent) == 1
    assert intents[0]['metrics']['input_tokens_skill_allowance'] == 80000
    with pytest.raises(ResearchContextBudgetError):
        boundary(skill_prompt=skill_prompt + 'a')


@pytest.mark.parametrize('instructions', ['析' * 40001, '\\' * 24000, '🙂' * 24000],
                         ids=['character-cap', 'serialized-escape-cap', 'estimate-cap'])
async def test_skill_prompt_has_finite_serialized_character_and_estimate_limits(instructions):
    def forbidden(request):
        pytest.fail('Over-budget skill must not reach the provider')

    with pytest.raises(ModelProviderError) as raised:
        await engine(forbidden).reply('核查', context={}, toolset=EvidenceTools(), mode='quick',
                                      skill_runtime=selected_skill(instructions))
    assert raised.value.code == 'research_context_budget'
    assert '技能' in str(raised.value)


async def test_context_budget_error_is_persisted_as_actionable_failure(research):
    service, worker, _, _ = research
    session = service.create_session(materials=[])
    session = service.update_settings(session['id'], expected_version=session['version'],
                                      model_profile_id='default', mode='quick')

    def forbidden(request):
        pytest.fail('Local context rejection must not reach the provider')

    service.engine = engine(forbidden)
    run = service.submit(session['id'], request_id=str(uuid4()), expected_version=session['version'],
                         message='析' * 7000)
    assert await worker.run_once()
    saved = service.repository.get_run(run['id'])
    assert saved['status'] == 'failed'
    assert saved['error_code'] == 'research_context_budget'
    assert '上下文' in saved['error_message'] and '缩小' in saved['error_message']
