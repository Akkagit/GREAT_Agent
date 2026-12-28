from concurrent.futures import ThreadPoolExecutor
import json
from io import BytesIO
from pathlib import Path
import zipfile

from fastapi.testclient import TestClient
import httpx
import pytest

from great_agent.solver_config.catalog import VARIANTS
from great_agent.solver_config.proposer import propose
from great_agent.solver_config.store import ConfigurationStore, Conflict
from great_agent.solver_config.xml_config import ConfigurationError, inspect, parse_xml

TEMPLATES = Path(__file__).parents[1] / "src/great_agent/solver_config/templates"


def sample(variant="upd_classic", task="NL"):
    return (TEMPLATES / f"{variant}_{task}.xml").read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("variant,task", [(v, t) for v, p in VARIANTS.items() for t in p["tasks"]])
def test_real_sample_structures_and_task_specific_inputs(variant, task):
    parsed = inspect(sample(variant, task), variant, task)
    assert parsed["values"]["interval"] > 0
    assert parsed["values"]["begin"] < parsed["values"]["end"]
    roles = {r["role"] for r in parsed["inputs"] if r["required"]}
    if task == "NL":
        assert {"ambupd", "upd"} <= roles
        assert "observation" not in roles
    elif task in {"WL", "EWL", "EWL_epoch"}:
        assert {"observation", "ambflag", "bias"} <= roles
        if variant == "upd_if":
            assert ("ambflag13" in roles) == (task == "EWL")
    assert not any("decoder" in slot["requested"] for slot in parsed["inputs"])


def test_xml_versions_are_not_inferred_from_filename_or_coerced():
    with pytest.raises(ConfigurationError, match="不一致"):
        inspect(sample("upd_if"), "upd_classic", "NL")
    with pytest.raises(ConfigurationError, match="不一致"):
        inspect(sample(), "upd_classic", "WL")
    with pytest.raises(ConfigurationError, match="不一致"):
        inspect(sample("pvt_native", "RTKFLT"), "pvt_native", "PPPFLT")


@pytest.mark.parametrize("content", ['<!DOCTYPE config [<!ENTITY x "unsafe">]><config/>', '<config><gen/><gen/><inputs/><outputs/></config>', '<config>' + '<x>' * 30 + '</x>' * 30 + '<gen/><inputs/><outputs/></config>'])
def test_unsafe_ambiguous_or_deep_xml_is_rejected(content):
    with pytest.raises(ConfigurationError):
        parse_xml(content)


def test_typed_edits_preserve_unrelated_nodes_and_reject_invalid_combinations():
    xml = sample("pvt_native", "PPPFLT")
    before = inspect(xml, "pvt_native", "PPPFLT")
    after = inspect(xml, "pvt_native", "PPPFLT", {"interval": 60, "elevation": 12})
    assert after["values"]["interval"] == 60
    assert after["root"].find("process/sig_init_crd").text == before["root"].find("process/sig_init_crd").text
    assert after["root"].find("filter").attrib == before["root"].find("filter").attrib
    for patch in ({"executable": "evil"}, {"interval": True}, {"interval": float("nan")}, {"frequency": 3}, {"end": before["values"]["begin"]}):
        with pytest.raises(ConfigurationError):
            inspect(xml, "pvt_native", "PPPFLT", patch)


def test_revisions_proposals_are_account_owned_and_compare_and_swap(tmp_path):
    store = ConfigurationStore(tmp_path)
    draft = store.create("A", "upd_classic", "NL", sample(), "my.xml")
    with pytest.raises(FileNotFoundError):
        store.get("B", draft["id"])
    assert store.list("B") == []
    proposal = store.prepare_proposal("A", draft["id"], 1, {"interval": 60})
    assert store.get("A", draft["id"])["values"]["interval"] == 30
    assert store.accept("A", draft["id"], proposal["id"])["values"]["interval"] == 60
    with pytest.raises(Conflict):
        store.accept("A", draft["id"], proposal["id"])
    def competing(value):
        try:
            store.update("A", draft["id"], 2, changes={"interval": value})
            return "accepted"
        except Conflict:
            return "conflict"
    with ThreadPoolExecutor(2) as executor:
        assert sorted(executor.map(competing, (15, 120))) == ["accepted", "conflict"]
    assert len(list((store.directory("A", draft["id"]) / "revisions").glob("*.json"))) == 3


def upload(store, owner, config_id, name, content=b"GNSS fixture\n"):
    token, path = store.begin_upload(owner, config_id, name, len(content))
    path.write_bytes(content)
    return store.finish_upload(owner, config_id, token)


def test_upload_binding_digest_check_bundle_and_original_preservation(tmp_path):
    store = ConfigurationStore(tmp_path)
    draft = store.create("A", "upd_classic", "NL", sample(), "UPD_NL.xml")
    assert not store.check("A", draft["id"], 1)["ready"]
    bindings = {}
    for index, slot in enumerate(draft["inputs"]):
        asset = upload(store, "A", draft["id"], f"folder/data{index}.dat")
        bindings[slot["id"]] = asset["id"]
    draft = store.update("A", draft["id"], 1, bindings=bindings)
    checked = store.check("A", draft["id"], 2)
    assert checked["ready"] and checked["execution_supported"] is False
    assert "ABMF_ambupd_2019307" not in checked["xml"]
    assert "results/upd/" in checked["xml"]
    assert store.original("A", draft["id"]) == sample()
    with zipfile.ZipFile(store.bundle("A", draft["id"], 2)) as archive:
        assert archive.read("config.xml").decode() == checked["xml"]
        manifest = json.loads(archive.read("manifest.json"))
        for file in manifest["files"]:
            assert archive.read(file["storage_path"]) == b"GNSS fixture\n"
    path = store.directory("A", draft["id"]) / checked["files"][0]["storage_path"]
    path.write_bytes(b"changed")
    assert not store.check("A", draft["id"], 2)["ready"]
    with pytest.raises(ConfigurationError):
        store.bundle("A", draft["id"], 2)


def test_upload_size_paths_reservations_and_foreign_binding(tmp_path):
    store = ConfigurationStore(tmp_path, max_file_bytes=20, max_files=2, max_total_bytes=20)
    a = store.create("A", "upd_classic", "NL", sample(), "a.xml")
    b = store.create("B", "upd_classic", "NL", sample(), "b.xml")
    for name in ("../x", "C:\\data\\x", "a/../../x", "evil.exe", "script.ps1", "/root/file"):
        with pytest.raises(ConfigurationError):
            store.begin_upload("A", a["id"], name, 1)
    token, path = store.begin_upload("A", a["id"], "data.rnx", 15)
    with pytest.raises(ConfigurationError):
        store.begin_upload("A", a["id"], "second.rnx", 10)
    path.write_bytes(b"short")
    with pytest.raises(ConfigurationError):
        store.finish_upload("A", a["id"], token)
    store.abort_upload("A", a["id"], token)
    asset = upload(store, "B", b["id"], "foreign.dat")
    with pytest.raises(ConfigurationError):
        store.update("A", a["id"], 1, bindings={a["inputs"][0]["id"]: asset["id"]})


def test_cannot_exclude_required_inputs_or_export_unknown_input_nodes(tmp_path):
    store = ConfigurationStore(tmp_path)
    xml = sample().replace("<inputs>", "<inputs><unregistered> private/path </unregistered>")
    draft = store.create("A", "upd_classic", "NL", xml, "case.xml")
    with pytest.raises(ConfigurationError):
        store.update("A", draft["id"], 1, excluded=["ambupd"])
    assert "unregistered" in store.check("A", draft["id"], 1)["issues"][0]


def test_api_configuration_roundtrip_without_starting_a_solver(app):
    with TestClient(app) as client:
        base = "/api/v1/solver-configurations"
        assert client.get(base + "/catalog").status_code == 200
        response = client.post(base, json={"variant": "upd_classic", "task": "NL", "template": True})
        assert response.status_code == 201, response.text
        draft = response.json()
        url = base + "/" + draft["id"]
        assert client.get(url).json()["values"]["interval"] == 30
        result = client.post(url + "/proposals", json={"expected_revision": 1, "changes": {"interval": 60}})
        assert result.status_code == 200, result.text
        proposal = result.json()
        assert client.post(url + "/proposals/" + proposal["id"] + "/accept", json={}).json()["revision"] == 2
        assert client.post(url + "/check", json={"expected_revision": 1}).status_code == 409
        assert client.get(url + "/bundle?revision=2").status_code == 422
        short = client.post(url + "/files?name=data.rnx&size=20", content=b"short")
        assert short.status_code == 422
        assert client.get(url).json()["files"] == []
        assert draft["source"] == "template"
        bindings = {}
        for index, slot in enumerate(draft["inputs"]):
            uploaded = client.post(url + f"/files?name=input{index}.dat&size=4", content=b"data")
            assert uploaded.status_code == 201, uploaded.text
            bindings[slot["id"]] = uploaded.json()["id"]
        assert client.patch(url + "/bindings", json={"expected_revision": 2, "bindings": bindings}).json()["revision"] == 3
        assert client.post(url + "/check", json={"expected_revision": 3}).json()["ready"]
        response = client.get(url + "/bundle?revision=3")
        assert response.status_code == 200
        with zipfile.ZipFile(BytesIO(response.content)) as archive:
            assert "60" in archive.read("config.xml").decode()
            assert len(json.loads(archive.read("manifest.json"))["files"]) == 3
        directory = app.state.solver_configuration_store.directory("local", draft["id"])
        assert not list((directory / "exports").glob("*/configuration.zip"))


def test_a_role_can_bind_multiple_files_and_replace_original_slot_count(tmp_path):
    store = ConfigurationStore(tmp_path)
    draft = store.create("A", "upd_classic", "NL", sample(), "case.xml")
    first = upload(store, "A", draft["id"], "new/site1.ambupd")
    second = upload(store, "A", draft["id"], "new/site2.ambupd")
    updated = store.update("A", draft["id"], 1, role_files={"ambupd": [first["id"], second["id"]]})
    slots = [slot for slot in updated["inputs"] if slot["tag"] == "ambupd"]
    assert len(slots) == 2
    assert [updated["bindings"][slot["id"]] for slot in slots] == [first["id"], second["id"]]
    updated = store.update("A", draft["id"], 2, role_files={"ambupd": [second["id"]]})
    assert len([slot for slot in updated["inputs"] if slot["tag"] == "ambupd"]) == 1
    assert "ambupd:1" not in updated["bindings"]
    with pytest.raises(ConfigurationError):
        store.update("A", draft["id"], 3, role_files={"ambupd": [second["id"], second["id"]]})


def test_authenticated_api_drafts_files_and_proposals_are_private(valid_config):
    from great_agent.app import create_app
    from great_agent.config import AppSettings
    from great_agent.web_auth import initialize_web_auth
    from test_web_auth import ORIGIN, PASSWORD, login, write_initial_credentials

    settings = AppSettings.load(valid_config, {}).model_copy(update={"web_auth_enabled": True})
    write_initial_credentials(settings.project_root)
    initialize_web_auth(settings.project_root, database_path=settings.database_path.with_name("web_auth.db"))
    app = create_app(settings)
    base = "/api/v1/solver-configurations"
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as admin, TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as member:
        assert member.get(base + "/catalog").status_code == 401
        assert login(admin).status_code == 200
        from great_agent.web_auth import AuthStore, COOKIE
        auth_store = AuthStore(settings.project_root, database_path=settings.database_path.with_name("web_auth.db"))
        auth_store.create_user(admin.cookies.get(COOKIE), "solver-member", PASSWORD, PASSWORD)
        assert login(member, "solver-member", PASSWORD).status_code == 200
        draft = admin.post(base, json={"variant": "upd_classic", "task": "NL", "template": True}).json()
        url = base + "/" + draft["id"]
        assert member.get(base).json()["items"] == []
        assert member.get(url).status_code == 404
        assert member.get(url + "/original").status_code == 404
        assert member.post(url + "/files?name=data.dat&size=4", content=b"data").status_code == 404
        assert member.post(url + "/check", json={"expected_revision": 1}).status_code == 404
        assert member.get(url + "/bundle?revision=1").status_code == 404
        proposal = admin.post(url + "/proposals", json={"expected_revision": 1, "changes": {"interval": 60}}).json()
        assert member.post(url + "/proposals/" + proposal["id"] + "/accept", json={}).status_code == 404
        assert admin.get(url).json()["revision"] == 1


@pytest.mark.asyncio
async def test_natural_language_is_bounded_and_local_validation_still_applies(tmp_path):
    from great_agent.config import ModelSettings
    settings = ModelSettings(base_url="https://example.invalid/v1", name="test", api_key="test")
    store = ConfigurationStore(tmp_path)
    draft = store.create("A", "upd_classic", "NL", sample(), "case.xml")
    def response(request):
        body = json.loads(request.content)
        assert "comments" not in body["messages"][1]["content"]
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"changes":{"interval":60}}'}, "finish_reason": "stop"}]})
    changes = await propose(settings, draft, "采样间隔改成60秒", transport=httpx.MockTransport(response))
    proposal = store.prepare_proposal("A", draft["id"], 1, changes)
    assert proposal["changes"] == {"interval": 60}
    assert store.get("A", draft["id"])["revision"] == 1
    with pytest.raises(ConfigurationError):
        store.prepare_proposal("A", draft["id"], 1, {"interval": -1})
