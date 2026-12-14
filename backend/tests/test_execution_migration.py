from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import inspect, text

from test_api import api_context, valid_spec
from test_execution_preview import preview_context
from great_agent.db.engine import create_engine_and_session_factory
from great_agent.db.models import Base, DailyTaskModel, ExecutionApprovalModel, ExecutionPreviewModel, PlanProposalModel
from great_agent.services.plan_service import PlanService


def seed_historical_experiment(engine, spec, *, frozen=False):
    experiment_id, revision_id = uuid4(), uuid4()
    ids = {'experiment': str(experiment_id), 'revision': str(revision_id)}
    # Seed the historical columns before exercising the current ORM after upgrade.
    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO experiments (id, status, created_at, updated_at)
            VALUES (:experiment, :status, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        """), {**ids, 'status': 'ready' if frozen else 'draft'})
        connection.execute(text("""
            INSERT INTO plan_revisions (id, experiment_id, number, source, spec_json, is_frozen, created_at)
            VALUES (:revision, :experiment, 1, 'initial', :spec, :frozen, CURRENT_TIMESTAMP)
        """), {**ids, 'spec': spec.model_dump_json(), 'frozen': frozen})
        connection.execute(text("UPDATE experiments SET current_revision_id = :revision WHERE id = :experiment"), ids)
    return experiment_id, revision_id


@pytest.mark.parametrize('bootstrapped', [False, True])
def test_upgrade_preserves_history_and_handles_app_created_tables(tmp_path, valid_spec, bootstrapped):
    database = tmp_path / 'historical.db'
    config = Config(str(Path(__file__).parents[2] / 'alembic.ini'))
    config.set_main_option('sqlalchemy.url', f'sqlite:///{database.as_posix()}')
    config.set_main_option('path_separator', 'os')
    command.upgrade(config, '0001')
    engine, sessions = create_engine_and_session_factory(database)
    plans = PlanService(sessions)
    experiment_id, _ = seed_historical_experiment(engine, valid_spec, frozen=True)
    if bootstrapped:
        # build_app creates missing tables before an operator runs Alembic.
        Base.metadata.create_all(engine)
    command.upgrade(config, 'head')
    assert plans.get_current_spec(experiment_id) == valid_spec
    assert plans.get_current_revision(experiment_id).is_frozen
    assert len(plans.list_experiments()) == 1
    assert {'execution_previews', 'execution_approvals', 'plan_proposals'} <= set(inspect(engine).get_table_names())
    engine.dispose()


def test_upgrade_preserves_a_bootstrapped_pending_proposal(tmp_path, valid_spec):
    database = tmp_path / "pending.db"
    config = Config(str(Path(__file__).parents[2] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{database.as_posix()}")
    config.set_main_option("path_separator", "os")
    command.upgrade(config, "0002")
    engine, sessions = create_engine_and_session_factory(database)
    Base.metadata.create_all(engine)
    experiment_id, revision_id = seed_historical_experiment(engine, valid_spec)
    proposal_id = uuid4()
    with sessions.begin() as session:
        session.add(PlanProposalModel(
            id=str(proposal_id), experiment_id=str(experiment_id), base_revision_id=str(revision_id),
            source="card", candidate_json=valid_spec.model_dump_json(),
            candidate_hash=PlanService._candidate_hash(valid_spec), diff_json="[]",
        ))

    command.upgrade(config, "head")

    restored = PlanService(sessions).get_proposal(experiment_id, proposal_id)
    assert restored.status == "pending"
    assert restored.base_revision_id == revision_id
    assert restored.candidate == valid_spec
    engine.dispose()


def test_proposal_migration_preserves_reviewed_xml_and_execution_authorizations(preview_context):
    _, services, sessions, experiment = preview_context
    preview = services.task_service.execution_service.prepare(experiment.id, expected_revision=1)
    services.task_service.execution_service.confirm(
        experiment.id, preview_id=preview.id, expected_revision=1, confirmed=True,
    )
    tables = [DailyTaskModel.__table__, ExecutionPreviewModel.__table__, ExecutionApprovalModel.__table__]
    with sessions() as session:
        before = {table.name: session.execute(table.select()).all() for table in tables}
    config = Config(str(Path(__file__).parents[2] / "alembic.ini"))
    database = Path(sessions.kw["bind"].url.database)
    config.set_main_option("sqlalchemy.url", f"sqlite:///{database.as_posix()}")
    config.set_main_option("path_separator", "os")
    command.stamp(config, "0002")

    command.upgrade(config, "head")

    with sessions() as session:
        after = {table.name: session.execute(table.select()).all() for table in tables}
    assert before == after
    assert len(after["execution_approvals"]) == 1
    assert services.task_service.execution_service.get(preview.id) == preview
