"""Exercise the actual API, AgentScope transports and worker with offline providers."""
import asyncio
import json
from uuid import uuid4

import httpx
import pytest

from great_agent.cli import build_app
from great_agent.config import AppSettings
from great_agent.knowledge.web_search import SEARCH_URL, WebSearch
from great_agent.research.engine import model_fingerprint
from model_stream_fixtures import streaming_response
from test_conversation_agent import call, completion
from test_research_api import client
from test_research_desktop import packet

KEYS = {"GREAT_AGENT_MODEL_API_KEY": "fixture-glm", "GREAT_AGENT_DEEPSEEK_API_KEY": "fixture-deepseek"}
FLASH, PRO = "deepseek-flash", "deepseek-v4-pro"
URL = "https://api.deepseek.com/chat/completions"
KB = "/api/v1/knowledge"
RS = "/api/v1/research"
CHAT = "/api/v1/conversations"


@pytest.fixture
def config(valid_config):
    content = valid_config.read_text(encoding="utf-8").replace(
        "https://dashscope.aliyuncs.com/compatible-mode/v1", "https://open.bigmodel.cn/api/paas/v4"
    ).replace("qwen-plus", "glm-4.7")
    valid_config.write_text(content, encoding="utf-8")
    return valid_config


@pytest.fixture
def app(config):
    return build_app(AppSettings.load(config, KEYS))


def answer(model, value, *, stream=False):
    envelope = completion(json.dumps(value, ensure_ascii=False))
    envelope.update(model=model, usage={"prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28,
                                        "prompt_cache_hit_tokens": 10, "prompt_cache_miss_tokens": 10})
    return streaming_response(envelope) if stream else httpx.Response(200, json=envelope)


def test_environment_opt_in_and_explicit_research_provider(config):
    with config.open("a", encoding="utf-8") as out:
        out.write("\n[research.model]\nname='custom'\nbase_url='https://custom.invalid/v1'\n"
                  "alternatives={short='small'}\n")
    old = AppSettings.load(config, {"DEEPSEEK_API_KEY":"personal", "GREAT_AGENT_DEEPSEEK_API_KEY":"  "})
    assert old.model.profile_names() == {"default":"glm-4.7"}
    assert not WebSearch.from_settings(old).configured
    with pytest.raises(KeyError):
        old.model.profile(FLASH)
    settings = AppSettings.load(config, {**KEYS, "GREAT_AGENT_RESEARCH_MODEL_API_KEY":"separate"})
    assert model_fingerprint(old.model) == model_fingerprint(settings.model)
    assert settings.research.model.profile("short").api_key.get_secret_value() == "separate"
    for root in (settings.model, settings.research.model):
        for name in (FLASH, PRO):
            model = root.profile(name)
            assert model.name == name and model.api_key.get_secret_value() == "fixture-deepseek"
            assert str(model.base_url).rstrip("/") == "https://api.deepseek.com"
            assert model.response_format == "json_object"
    assert "fixture-deepseek" not in settings.model_dump_json() + repr(settings)
    assert "fixture-glm" not in settings.model_dump_json() + repr(settings)


def test_ambiguous_ids_cannot_reassign_legacy_conversations(config):
    config.write_text(config.read_text(encoding="utf-8").replace("[model]", "[model]\nalternatives={deepseek-flash='existing'}"), encoding="utf-8")
    with pytest.raises(ValueError, match="conflicts"):
        AppSettings.load(config, KEYS)


async def test_shared_menus_and_probe_never_publish_secrets(config):
    app = build_app(AppSettings.load(config, {"GREAT_AGENT_DEEPSEEK_API_KEY":"fixture-deepseek"}))
    sent = []
    def probe(request):
        sent.append(request)
        return httpx.Response(200, json=completion("OK")) if len(sent) <= 2 else httpx.Response(
            401, json={"error": "invalid fixture-deepseek"})
    app.state.services.knowledge_chat_service.engine.transport = httpx.MockTransport(probe)
    async with client(app) as api:
        for root in (KB, RS, CHAT):
            result = await api.get(root+"/model-profiles")
            assert [(x["id"],x["configured"]) for x in result.json()["items"]] == [
                (FLASH,True), (PRO,True)]
            assert "fixture" not in result.text and "api.deepseek.com" not in result.text
        assert (await api.post(KB+"/model-profiles/default/test", json={})).json()["ok"]
        assert (await api.post(KB+f"/model-profiles/{PRO}/test", json={})).json()["ok"]
        failure = await api.post(KB+f"/model-profiles/{FLASH}/test", json={})
        assert not failure.json()["ok"] and "fixture-deepseek" not in failure.text
        missing = await api.post(KB+"/model-profiles/arbitrary/test", json={})
        assert missing.status_code == 409 and missing.json()["error"]["code"] == "cloud_model_not_found"
    assert len(sent) == 3 and sent[0].url == URL
    assert json.loads(sent[1].content)["model"] == PRO
    assert sent[0].headers["Authorization"] == "Bearer fixture-deepseek"
    payload = json.loads(sent[0].content)
    assert payload["model"] == FLASH and payload["thinking"] == {"type":"disabled"}


async def test_desktop_knowledge_concurrent_profiles(app):
    sent = {}
    async def respond(request):
        data = json.loads(request.content)
        sent[data["model"]] = (str(request.url), request.headers["Authorization"], data["thinking"])
        await asyncio.sleep(0)
        return answer(data["model"], {"answer":"结论 [S1]", "source_ids":["S1"], "answerable":True})
    service = app.state.services.knowledge_chat_service
    service.engine.transport = httpx.MockTransport(respond)
    async with client(app) as api:
        async def ask(profile, depth):
            return await api.post(KB+"/desktop-answer", headers={"X-Great-Client":"desktop"}, json={
                "message":"PPP", "model_profile_id":profile, "analysis_depth":depth,
                "passages":[{"title":"Paper","location":"P1","text":"PPP evidence"}]})
        results = await asyncio.gather(ask("default","quick"), ask(FLASH,"quick"), ask(PRO,"deep"))
        assert all(r.status_code == 200 and "[S1]" in r.json()["answer"] for r in results)
        assert (await ask("arbitrary", "quick")).status_code == 409
    assert sent[FLASH] == (URL, "Bearer fixture-deepseek", {"type":"disabled"})
    assert sent[PRO] == (URL, "Bearer fixture-deepseek", {"type":"enabled"})
    assert sent["glm-4.7"] == ("https://open.bigmodel.cn/api/paas/v4/chat/completions",
                               "Bearer fixture-glm", {"type":"disabled", "clear_thinking":True})
    assert service.engine.settings.name == "glm-4.7"
    rows = app.state.usage_store.rows("2000","2100")
    assert {row["model"] for row in rows} == {"glm-4.7",FLASH,PRO}
    assert all(row["cached_tokens"] == 10 and row["source"] == "desktop" for row in rows)


async def test_web_knowledge_keeps_search_on_zhipu(app):
    service = app.state.services.knowledge_chat_service
    sent = []
    def provider(request):
        sent.append((str(request.url),request.headers["Authorization"]))
        if request.url == SEARCH_URL:
            return httpx.Response(200,json={"search_result":[
                {"title":"IGS", "link":"https://igs.org/news", "content":"PPP test"}]})
        return answer(FLASH, {"answer":"公告 [W1]", "source_ids":["W1"], "answerable":True}, stream=True)
    service.engine.transport = service.web_search.transport = httpx.MockTransport(provider)
    async with client(app) as api:
        chat = (await api.post(KB+"/conversations", json={"model_profile_id":FLASH})).json()
        result = await api.post(KB+f"/conversations/{chat['id']}/messages", json={
            "message":"查询 IGS 公告", "request_id":str(uuid4()), "analysis_depth":"quick", "web_search":True})
        assert result.status_code == 200 and "[W1]" in result.text, result.text
    assert sent == [(SEARCH_URL,"Bearer fixture-glm"), (URL,"Bearer fixture-deepseek")]


async def test_workbench_persists_selection_and_tool_thinking_for_this_turn(app):
    sent = []
    def respond(request):
        data = json.loads(request.content)
        sent.append((str(request.url), request.headers["Authorization"], data))
        if len(sent) == 1:
            tool = completion(calls=[call("get_capabilities")])
            tool["choices"][0]["message"]["reasoning_content"] = "fixture-tool-context"
            return streaming_response(tool)
        return answer(data["model"], {"answer":"已核对"}, stream=True)
    app.state.services.conversation_service.engine.transport = httpx.MockTransport(respond)
    async with client(app) as api:
        chat = (await api.post(CHAT,json={})).json()
        route = CHAT+"/"+chat["id"]
        async def send(**opts):
            return await api.post(route+"/messages",json={"message":"检查能力","client_request_id":str(uuid4()), **opts})
        assert (await send(model_profile_id="arbitrary")).status_code >= 400
        result = await send(model_profile_id=PRO, analysis_depth="deep")
        assert result.status_code == 200, result.text
        assert (await api.get(route)).json()["settings"]["model_profile_id"] == PRO
        assert (await send(analysis_depth="quick")).status_code == 200
        assert (await send(model_profile_id="default")).status_code == 200
    assert [p["model"] for _,_,p in sent] == [PRO,PRO,PRO,"glm-4.7"]
    assert [p["thinking"]["type"] for _,_,p in sent[:3]] == ["enabled","enabled","disabled"]
    assert all(url == URL and key == "Bearer fixture-deepseek" and p["stream_options"]["include_usage"]
               for url,key,p in sent[:3])
    assert "fixture-tool-context" in str(sent[1][2]["messages"])
    assert "fixture-tool-context" not in str(sent[2][2]["messages"])


@pytest.mark.parametrize("desktop", [True, False])
async def test_research_worker_uses_frozen_profile_and_no_other_key(app, desktop):
    sent = []
    def respond(request):
        data = json.loads(request.content)
        sent.append((str(request.url), request.headers["Authorization"], data["model"], data["thinking"]))
        return answer(data["model"], {"answer":"先核对资料。", "source_ids":[]}, stream=True)
    service = app.state.services.research_service
    service.engine.transport = httpx.MockTransport(respond)
    async with client(app) as api:
        session = (await api.post(RS+"/sessions", json={"model_profile_id":FLASH, "mode":"quick"})).json()
        route = RS+"/sessions/"+session["id"]
        body = {**packet(), "model_profile_id":PRO} if desktop else {
            "request_id":str(uuid4()), "expected_version":1, "message":"是否需要补充资料？"}
        result = await api.post(route+("/desktop-runs" if desktop else "/runs"), json=body)
        assert result.status_code == 202, result.text
        rid = result.json()["id"]
        await app.state.research_worker.run_once()
        run = (await api.get(RS+"/runs/"+rid)).json()
        assert run["status"] == "completed", run
        assert "fixture-" not in json.dumps(service.repository.get_run(rid))
    assert sent == [(URL,"Bearer fixture-deepseek",PRO if desktop else FLASH,{"type":"enabled" if desktop else "disabled"})]
    assert service.engine.settings.name == "glm-4.7"
