from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from great_agent.skills.errors import SkillError
from great_agent.skills.library import SkillLibrary


def package(text="one", *, source="github", files=None, selected_path=None):
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for path, content in (files or {
            "folder/SKILL.md": f"---\nname: survey\ndescription: Survey guidance\n---\n{text}",
            "folder/references/notes.md": f"{text}\nsecond line",
            "folder/scripts/task.py": "raise RuntimeError()",
        }).items():
            archive.writestr(path, content)
    return SimpleNamespace(source=source, identity="org/survey", version=text, revision=text,
                           origin_url="", archive=stream.getvalue(), selected_path=selected_path)


def install(lib, pkg, **kwargs):
    preview = lib.prepare(pkg, "user")
    return lib.install(preview["preview_id"], preview["candidates"][0]["entry_path"],
                       actor="user", **kwargs)


def test_retained_runtime_and_admin_update(tmp_path):
    lib = SkillLibrary(tmp_path)
    first = install(lib, package())
    other = install(lib, package(source="clawhub"))
    assert other["id"] != first["id"]
    lib.set_selection("knowledge:a", [first["id"]])
    assert SkillLibrary(tmp_path).get_selection("knowledge:a") == [first["id"]]
    assert lib.get_selection("knowledge:b") == []
    snapshot = lib.freeze([first["id"]])
    with pytest.raises(SkillError):
        install(lib, package("two"))
    with pytest.raises(SkillError):
        install(lib, package("two"), update_skill_id=first["id"])
    second = install(lib, package("two"), update_skill_id=first["id"], is_admin=True)
    assert first["version_id"] != second["version_id"]
    lib.uninstall(first["id"])
    with pytest.raises(SkillError):
        lib.freeze([first["id"]])
    runtime = lib.runtime(snapshot)
    assert "one" in runtime.prompt and "two" not in runtime.prompt
    assert runtime.read_reference(first["id"], "references/notes.md", 1, 1)["text"] == "one"
    for skill_id, path in [(other["id"], "references/notes.md"), (first["id"], "scripts/task.py"),
                           (first["id"], "../SKILL.md")]:
        with pytest.raises(SkillError):
            runtime.read_reference(skill_id, path)
    assert len(runtime.usage["references"]) == 1
    with ZipFile(BytesIO(lib.export(first["id"], first["version_id"]))) as archive:
        assert archive.read("scripts/task.py") == b"raise RuntimeError()"
    restore = lib.prepare(package("two"), "user")
    candidate = restore["candidates"][0]
    assert candidate["existing_skill_id"] == first["id"] and candidate["requires_admin"]
    with pytest.raises(SkillError):
        lib.install(restore["preview_id"], candidate["entry_path"], actor="user")
    restored = lib.install(restore["preview_id"], candidate["entry_path"], actor="user", is_admin=True)
    assert restored["id"] == first["id"] and restored["installed"] and restored["enabled"]
    assert lib.get_selection("knowledge:a") == []


@pytest.mark.parametrize("path", ["../x", "/a", "D:/foo", "foo:bar", "a\\b", "nul.txt",
                                  "foo./bar", "FOlder/a", "folder/SKILL.MD", "folder/SKILL.md/more"])
def test_invalid_archive_fails_before_publication(tmp_path, path):
    lib = SkillLibrary(tmp_path)
    # ZipFile normalizes backslashes when writing on Windows. Replace a
    # same-length placeholder to exercise that raw archive member name.
    files = {"folder/SKILL.md": "guide", "a!b" if path == "a\\b" else path: "more"}
    pkg = package(files=files)
    if path == "a\\b":
        pkg.archive = pkg.archive.replace(b"a!b", b"a\\b")
    with pytest.raises(SkillError):
        lib.prepare(pkg, "user")
    assert lib.list_skills() == []


def test_candidate_selection_and_parallel_install(tmp_path):
    lib = SkillLibrary(tmp_path)
    pkg = package(files={"a/SKILL.md": "Alpha", "b/SKILL.md": "Bravo"}, selected_path="b")
    preview = lib.prepare(pkg, "user")
    assert [c["entry_path"] for c in preview["candidates"]] == ["b/SKILL.md"]
    with pytest.raises(SkillError):
        lib.install(preview["preview_id"], "a/SKILL.md", actor="user")
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: install(lib, pkg), range(3)))
    assert len({r["id"] for r in results}) == len(lib.list_skills()) == 1


def test_context_and_reference_budgets(tmp_path):
    lib = SkillLibrary(tmp_path)
    item = install(lib, package(files={"SKILL.md": "method", "notes.txt": "a" * 7000}))
    sid = item["id"]
    runtime = lib.runtime(lib.freeze([sid]))
    for _ in range(4):
        result = runtime.read_reference(sid, "notes.txt")
        assert len(result["text"]) == 6000 and result["truncated"]
    with pytest.raises(SkillError):
        runtime.read_reference(sid, "notes.txt")
    long = install(lib, package(files={"long/SKILL.md": "a" * 23999}))
    with pytest.raises(SkillError):
        lib.set_selection("research:b", [sid, long["id"]])
    assert lib.get_selection("research:b") == []
    with pytest.raises(SkillError):
        lib.freeze([sid] * 6)


def test_catalog_updates_rollback_with_primary_transaction(tmp_path):
    from sqlalchemy import create_engine

    lib = SkillLibrary(tmp_path / "skills")
    sid = install(lib, package())["id"]
    engine = create_engine("sqlite:///" + str(tmp_path / "main.db"))
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE turns(id INTEGER PRIMARY KEY)")
    for commit, ids in ((True, [sid]), (False, [])):
        with engine.connect() as conn:
            conn.detach()
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            frozen = lib.stage_turn_selection(conn, "conversation:A", ids)
            assert [s["id"] for s in frozen] == ids
            conn.exec_driver_sql("INSERT INTO turns DEFAULT VALUES")
            if commit:
                conn.commit()
            else:
                conn.rollback()
    assert lib.get_selection("conversation:A") == [sid]
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM turns").scalar_one() == 1
    engine.dispose()


def test_explicit_zip_update_can_change_filename_and_wrapper(tmp_path):
    lib = SkillLibrary(tmp_path)
    pkg = package(source="zip")
    pkg.identity = "manual-v1.zip"
    first = install(lib, pkg)
    pkg = package(source="zip", files={"manual-v2/SKILL.md": "updated"})
    pkg.identity = "manual-v2.zip"
    updated = install(lib, pkg, is_admin=True, update_skill_id=first["id"])
    assert updated["id"] == first["id"] and updated["reference"] == "manual-v1.zip"
    assert updated["entry_path"] == "manual-v2/SKILL.md"
    assert install(lib, pkg)["id"] == first["id"]
    other = install(lib, package(source="clawhub"))
    with pytest.raises(SkillError):
        install(lib, pkg, is_admin=True, update_skill_id=other["id"])
