from io import BytesIO
from contextlib import closing
import sqlite3
from types import SimpleNamespace
from uuid import uuid4
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from great_agent.api.skills import router
from great_agent.skills.errors import SkillError
from great_agent.skills.library import SkillLibrary


def test_account_permissions_scope_checks_and_export(tmp_path):
    app = FastAPI()
    app.include_router(router)
    app.state.settings = SimpleNamespace(web_auth_enabled=True)
    valid_id = uuid4()
    def require_conversation(identity):
        if identity != valid_id:
            raise SkillError("not_found", "missing", 404)
    app.state.services = SimpleNamespace(skill_library=SkillLibrary(tmp_path),
                                        conversation_service=SimpleNamespace(get_conversation=require_conversation))

    @app.middleware("http")
    async def accounts(request, next_request):
        request.state.web_auth_username = request.headers.get("account", "")
        request.state.web_auth_user_id = request.headers.get("account-id", request.state.web_auth_username)
        request.state.web_auth_role = "admin" if request.state.web_auth_username == "alice" else "user"
        return await next_request(request)

    @app.exception_handler(SkillError)
    async def error(request, exception):
        return JSONResponse({"error": {"code": exception.code}}, status_code=exception.status_code)

    zip_bytes = BytesIO()
    with ZipFile(zip_bytes, "w") as archive:
        archive.writestr("SKILL.md", "# Inspect observations")
        archive.writestr("scripts/local.py", "42")
    root = "/api/v1/skills"
    with TestClient(app) as http:
        assert http.get(root).status_code == 401
        http.headers["account"] = "bob"
        preview = http.post(root + "/upload", files={"file": ("inspect.zip", zip_bytes.getvalue())}).json()
        candidate = preview["candidates"][0]
        assert {e["path"] for e in candidate["files"]} == {"SKILL.md", "scripts/local.py"}
        create = {"preview_id": preview["preview_id"], "entry_path": candidate["entry_path"]}
        assert http.post(root + "/install", headers={"account": "alice"}, json=create).status_code == 404
        assert http.post(root + "/install", headers={"account": "bob", "account-id": "new-owner"},
                         json=create).status_code == 404
        installed = http.post(root + "/install", json=create).json()
        sid = installed["id"]
        local = http.post(root + "/desktop-instructions", json={"skill_ids": [sid]})
        assert local.json()["items"] == [{"id": sid, "name": installed["name"], "instructions": "# Inspect observations"}]
        assert installed["installed_by"] == "bob" and installed["source"] == "zip"
        assert http.get(root).json()["can_manage"] is False
        assert http.get(root + "/" + sid + "/download").content.startswith(b"PK")
        assert http.patch(root + "/" + sid, json={"enabled": False}).status_code == 403
        assert http.delete(root + "/" + sid).status_code == 403
        key = root + "/selection/conversation/"
        assert http.put(key + str(uuid4()), json={"skill_ids": [sid]}).status_code == 404
        assert http.put(key + str(valid_id), json={"skill_ids": [sid]}).json() == {"skill_ids": [sid]}
        assert http.get(key + str(valid_id)).json() == {"skill_ids": [sid]}
        http.headers["account"] = "alice"
        assert http.get(root).json() == {"items": [installed], "can_manage": True}
        assert http.patch(root + "/" + sid, json={"enabled": False}).json()["enabled"] is False
        assert http.get(key + str(valid_id)).json() == {"skill_ids": []}
        assert http.post(root + "/desktop-instructions", json={"skill_ids": [sid]}).status_code == 409
        assert http.delete(root + "/" + sid).json()["installed"] is False
    with closing(sqlite3.connect(tmp_path / "catalog.sqlite3")) as db:
        assert db.execute("SELECT action,actor FROM skill_events ORDER BY id").fetchall() == [
            ("install", "account:bob"), ("disable", "account:alice"), ("uninstall", "account:alice")]
