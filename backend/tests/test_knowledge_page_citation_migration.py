"""Page citations migrate legacy chunk records without relabelling their source."""
from pathlib import Path

from alembic import command
from sqlalchemy import inspect, text
import pytest

from test_knowledge_chat_migration import migration_config
from test_knowledge_chat_repository import env, trace  # noqa: F401
from test_knowledge_full_document_context import replace_document, build
from great_agent.db.schema import require_runtime_schema, upgrade_runtime_database
from great_agent.db.knowledge_translation_repository import KnowledgeTranslationRepository


def test_legacy_chunk_citations_upgrade_and_roundtrip_without_losing_history(env):
    repo = env[0]
    run, _, snapshot = repo.claim_turn(env[5]['id'], 'question', 'old-citation', 90)
    trace(repo, run, snapshot)
    result = repo.complete_turn(run.id, answer='Original[S1]', source_ids=['S1'], timings={})
    original = repo.get_citation(env[5]['id'], result['assistant_message']['id'], 'S1')
    translations = KnowledgeTranslationRepository(env[-1])
    translations.put('migration-cache', original, 'zh-CN', 'model-v1', 'translation-v1', '历史译文')
    database = env[-1].kw['bind'].url.database
    config = migration_config(Path(database))
    command.stamp(config, '0011')
    command.downgrade(config, '0010')
    engine = env[-1].kw['bind']
    columns = {column['name']: column for column in inspect(engine).get_columns('knowledge_message_citations')}
    assert 'page_id' not in columns and not columns['chunk_id']['nullable']
    with pytest.raises(RuntimeError, match='migration'):
        require_runtime_schema(engine)
    backup = upgrade_runtime_database(Path(database))
    assert backup.exists()
    require_runtime_schema(engine)
    old = repo.get_citation(env[5]['id'], result['assistant_message']['id'], 'S1')
    assert old['available'] and old['source_kind'] == 'chunk' and old['page_id'] is None
    assert old['chunk_id'] and old['evidence_text'].startswith('PPP')
    assert translations.get('migration-cache') == '历史译文'
    with engine.connect() as connection:
        assert connection.execute(text('PRAGMA foreign_key_check')).all() == []


def test_downgrade_refuses_to_destroy_existing_page_citations(env):
    repo = env[0]
    run, _, snapshot = replace_document(env, ['Real page source.'])
    context = build(repo, snapshot)
    repo.save_trace(run.id, queries=[], candidates=[], evidence=context['evidence'],
        outbound_messages=[], budget={}, timings={}, mode='full_document')
    repo.complete_turn(run.id, answer='Page[S1]', source_ids=['S1'], timings={})
    config = migration_config(Path(env[-1].kw['bind'].url.database))
    command.stamp(config, '0011')
    with pytest.raises(RuntimeError, match='page citation'):
        command.downgrade(config, '0010')
