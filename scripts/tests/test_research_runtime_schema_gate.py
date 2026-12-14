"""Local deployment gate follows the application schema without starting services."""
from pathlib import Path
import runpy
import sqlite3
import sys

import pytest

from great_agent.db.schema import RUNTIME_SCHEMA_REVISION


@pytest.mark.skipif(sys.platform != 'win32', reason='Local Windows deployment gate')
@pytest.mark.parametrize('revision,accepted', [(RUNTIME_SCHEMA_REVISION, True), ('0010', False), ('9999', False)])
def test_local_runtime_checks_current_application_revision(tmp_path, revision, accepted):
    script = Path(__file__).resolve().parents[2] / 'deploy/local/research-task-runtime.py'
    if not script.exists():
        pytest.skip('Local deployment script is not installed')
    namespace = runpy.run_path(str(script))
    target = tmp_path / 'gate.sqlite3'
    with sqlite3.connect(target) as db:
        db.executescript('CREATE TABLE alembic_version(version_num TEXT);'
                        'CREATE TABLE research_runs(id TEXT,status TEXT);'
                        'CREATE TABLE research_model_calls(id TEXT,run_id TEXT,status TEXT);')
        db.execute('INSERT INTO alembic_version VALUES (?)', (revision,))
    gate = namespace['database_gate']
    gate.__globals__['DATABASE'] = target
    if accepted:
        assert gate()['schema'] == revision
    else:
        with pytest.raises(RuntimeError):
            gate()


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows deployment')
def test_api_can_recover_while_worker_requires_review(tmp_path):
    script = Path(__file__).resolve().parents[2] / 'deploy/local/research-task-runtime.py'
    if not script.exists():
        pytest.skip('Local deployment script is not installed')
    namespace = runpy.run_path(str(script))
    target = tmp_path / 'gate.sqlite3'
    with sqlite3.connect(target) as db:
        db.executescript('CREATE TABLE alembic_version(version_num TEXT);'
                        'CREATE TABLE research_runs(id TEXT,status TEXT);'
                        'CREATE TABLE research_model_calls(id TEXT,run_id TEXT,status TEXT);'
                        "INSERT INTO research_runs VALUES ('r1','running');"
                        "INSERT INTO research_model_calls VALUES ('c1','r1','unknown');")
        db.execute('INSERT INTO alembic_version VALUES (?)', (RUNTIME_SCHEMA_REVISION,))
    gate = namespace['database_gate']
    gate.__globals__['DATABASE'] = target
    assert gate('api')['unknown_model_calls']
    with pytest.raises(RuntimeError, match='manual review'):
        gate('research-worker')
