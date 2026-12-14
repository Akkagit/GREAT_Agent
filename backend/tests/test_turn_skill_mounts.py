import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import httpx
import pytest

import test_conversation_agent as ordinary
import test_knowledge_chat_engine as knowledge
import test_research_engine as research
from model_stream_fixtures import streaming_response
from test_conversations import context
from test_knowledge_chat_repository import env as knowledge_env
from test_knowledge_chat_service import service as knowledge_service
from test_research_service import research as research_env, create as research_session
from test_shared_skill_library import SkillLibrary, install, package
from great_agent.db.conversation_repository import ConversationConflict
from great_agent.research.errors import ResearchError
from great_agent.skills.errors import SkillError
from sqlalchemy.exc import IntegrityError


class FrozenRuntime:
    prompt = "method-marker-v1"

    def __init__(self):
        self.usage = {"selected": ["example"], "loaded": ["example"], "references": []}

    def read_reference(self, skill_id, path, start_line=1, max_lines=120):
        assert (skill_id, path) == ("example", "guide.md")
        self.usage["references"].append(path)
        return {"text": "reference-marker-v1"}


@pytest.mark.parametrize("workspace", ["ordinary", "knowledge", "research"])
async def test_actual_outbound_skill_and_reference(workspace):
    runtime = FrozenRuntime()
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        names = {tool["function"]["name"] for tool in body["tools"]}
        assert "read_skill_reference" in names and "propose_plan_change" not in names
        assert "method-marker-v1" in str(body["messages"])
        if len(requests) == 1:
            response = knowledge.completion(calls=[knowledge.call("read_skill_reference", {
                "skill_id": "example", "path": "guide.md"})])
        else:
            assert "reference-marker-v1" in str(body["messages"])
            answer = {"answer": "证据不足", "source_ids": [], "answerable": False}
            response = knowledge.completion(json.dumps(answer if workspace == "knowledge" else {"answer": "分析方法"}))
        return httpx.Response(200, json=response)

    if workspace == "ordinary":
        result = await ordinary.engine(respond).reply("q", history=[], context=None, state=None,
            propose=None, skill_runtime=runtime)
        metrics = result.metrics
    elif workspace == "knowledge":
        result = await knowledge.engine(respond).reply("q", history=[], search_knowledge=knowledge.evidence,
            read_evidence=knowledge.read, skill_runtime=runtime)
        metrics = result["metrics"]
    else:
        result = await research.engine(respond).reply("q", context={}, toolset=research.Tools(), skill_runtime=runtime)
        metrics = result["metrics"]
    assert len(requests) == 2
    assert metrics["tool_calls"] == 1
    assert metrics["skill_usage"]["references"] == ["guide.md"]


@pytest.mark.parametrize("workspace", ["conversation", "knowledge"])
async def test_durable_selection_and_replay(workspace, context, knowledge_env, tmp_path):
    lib = SkillLibrary(tmp_path / "skills")
    skill = install(lib, package("frozen-method-v1"))
    ids = [skill["id"]]
    scope_id = None
    requests = []
    skill_usage_expected = True

    def respond(request):
        payload = json.loads(request.content)
        requests.append(payload)
        names = {tool["function"]["name"] for tool in payload["tools"]}
        assert ("read_skill_reference" in names) == skill_usage_expected
        assert ("frozen-method-v1" in str(payload["messages"])) == skill_usage_expected
        if len(requests) == 1:
            call = knowledge.call("read_skill_reference", {"skill_id": ids[0], "path": "references/notes.md"})
            return streaming_response(knowledge.completion(calls=[call]))
        if len(requests) == 2:
            assert "second line" in str(payload["messages"])
        return streaming_response(knowledge.completion(json.dumps({
            "answer": "证据不足", "source_ids": [], "answerable": False})))

    if workspace == "conversation":
        service = context[0]
        scope_id = service.ensure_conversation()["id"]
        service.engine = ordinary.engine(respond)
    else:
        scope_id = knowledge_env[5]["id"]
        service = knowledge_service(knowledge_env, engine=knowledge.engine(respond))
    service.skill_library = lib
    scope = f"{workspace}:{scope_id}"
    request_id = str(uuid4())
    with pytest.raises(SkillError):
        await service.send_message(scope_id, "q", request_id, skill_ids=["missing"])
    accepted = await service.send_message(scope_id, "q", request_id, skill_ids=ids)
    assert accepted["timings"]["skill_usage"]["references"][0]["version_id"] == skill["version_id"]
    assert lib.get_selection(scope) == ids
    install(lib, package("method-v2"), update_skill_id=ids[0], is_admin=True)
    lib.uninstall(ids[0])
    assert await service.send_message(scope_id, "q", request_id) == accepted
    assert await service.send_message(scope_id, "q", request_id, skill_ids=ids) == accepted
    with pytest.raises(ConversationConflict):
        await service.send_message(scope_id, "q", request_id, skill_ids=[])
    assert len(requests) == 2
    skill_usage_expected = False
    await service.send_message(scope_id, "q", str(uuid4()), skill_ids=[])
    assert lib.get_selection(scope) == [] and len(requests) == 3
    with service.repository.sessions() as session:
        assert all(name in ("main", "temp") for _, name, _ in
                   session.connection().exec_driver_sql("PRAGMA database_list"))


async def test_queued_research_retry_keeps_version_after_uninstall(research_env, tmp_path):
    service, worker, _, _ = research_env
    lib = service.skill_library = SkillLibrary(tmp_path / "skills")
    skill = install(lib, package("frozen-method-v1"))
    ids = [skill["id"]]
    session = research_session(service)
    sid = session["id"]
    scope = f"research:{sid}"
    lib.set_selection(scope, ids)
    request = dict(expected_version=session["version"], request_id=str(uuid4()), message="如何分析？")
    accepted = service.submit(sid, **request)
    install(lib, package("updated-method-v2"), update_skill_id=ids[0], is_admin=True)
    lib.uninstall(ids[0])
    assert service.submit(sid, **request, skill_ids=ids) == accepted
    with pytest.raises(ResearchError):
        service.submit(sid, **request, skill_ids=[])
    service.cancel(accepted["id"])
    retry = service.retry(accepted["id"], request_id=str(uuid4()))
    requests = []

    def respond(request):
        payload = json.loads(request.content)
        requests.append(payload)
        assert "frozen-method-v1" in str(payload["messages"])
        assert "updated-method-v2" not in str(payload["messages"])
        if len(requests) == 1:
            call = knowledge.call("read_skill_reference", {"skill_id": ids[0], "path": "references/notes.md"})
            return streaming_response(research.completion(calls=[call]))
        assert "second line" in str(payload["messages"])
        return streaming_response(research.completion(json.dumps({"answer": "可核查观测连续性。"})))

    service.engine = research.engine(respond)
    assert await worker.run_once()
    run = service.get_run(retry["id"])
    assert run["status"] == "completed"
    assert run["usage"]["skill_usage"]["references"][0]["version_id"] == skill["version_id"]
    assert len(requests) == 2


@pytest.mark.parametrize("workspace", ["conversation", "knowledge", "research"])
async def test_selection_rolls_back_with_rejected_run(workspace, context, knowledge_env, research_env, tmp_path):
    lib = SkillLibrary(tmp_path / "skills")
    old, new = [install(lib, package(source=source))["id"] for source in ("github", "clawhub")]
    if workspace == "research":
        service = research_env[0]
        cid = research_session(service)["id"]
        sessions = service.repository.sessions
        table = "research_runs"
    elif workspace == "knowledge":
        service = knowledge_service(knowledge_env)
        cid, sessions, table = knowledge_env[5]["id"], knowledge_env[-1], "conversation_runs"
    else:
        service, _, _, sessions = context
        cid = service.ensure_conversation()["id"]
        table = "conversation_runs"
    service.skill_library = lib
    scope = f"{workspace}:{cid}"
    lib.set_selection(scope, [old])
    with sessions.begin() as session:
        session.connection().exec_driver_sql(f"CREATE TRIGGER reject_turn BEFORE INSERT ON {table} "
            "BEGIN SELECT RAISE(ABORT, 'test rejected write'); END")
    with pytest.raises(IntegrityError):
        if workspace == "research":
            service.submit(cid, request_id=str(uuid4()), expected_version=1, message="q", skill_ids=[new])
        else:
            await service.send_message(cid, "q", str(uuid4()), skill_ids=[new])
    assert lib.get_selection(scope) == [old]
    with sessions() as session:
        assert all(name in ("main", "temp") for _, name, _ in
                   session.connection().exec_driver_sql("PRAGMA database_list"))


def test_later_selection_edit_survives_running_turn(context, tmp_path, monkeypatch):
    from great_agent.runtime.turn_skills import TurnSkills

    service = context[0]
    cid = service.ensure_conversation()["id"]
    scope = f"conversation:{cid}"
    lib = SkillLibrary(tmp_path / "skills")
    chosen, next_choice = [install(lib, package(source=source))["id"] for source in ("github", "clawhub")]
    staged, release, edit_started = Event(), Event(), Event()
    original = lib.stage_turn_selection

    def hold_acceptance(*args):
        result = original(*args)
        staged.set()
        assert release.wait(5)
        return result

    def edit_selection():
        edit_started.set()
        lib.set_selection(scope, [next_choice])

    monkeypatch.setattr(lib, "stage_turn_selection", hold_acceptance)
    binding = TurnSkills(lib, scope, [chosen])
    with ThreadPoolExecutor(max_workers=2) as pool:
        accepted = pool.submit(service.repository.claim, cid, 'q', str(uuid4()), 90, turn_skills=binding)
        try:
            assert staged.wait(5)
            edited = pool.submit(edit_selection)
            assert edit_started.wait(5)
        finally:
            release.set()
        accepted.result(timeout=5)
        edited.result(timeout=5)
    assert binding.snapshot[0]["id"] == chosen
    assert lib.get_selection(scope) == [next_choice]
