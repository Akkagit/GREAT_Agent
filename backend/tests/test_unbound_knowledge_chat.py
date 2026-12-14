import json
import sqlite3
from uuid import uuid4

from alembic import command
from fastapi.testclient import TestClient
import pytest

from test_knowledge_api import knowledge_app
from test_knowledge_chat_migration import migration_config

K='/api/v1/knowledge'
CHATS=K+'/conversations'


def test_general_turn_without_libraries_and_replay(knowledge_app,monkeypatch):
    service=knowledge_app.state.services.knowledge_chat_service
    calls=[]
    async def general(message,*,allow_general,on_request,**kwargs):
        assert allow_general
        calls.append(message)
        await on_request([{'role':'user','content':message}],{'physical_model_requests':1})
        return {'text':'Ordinary answer.','source_ids':[],'answerable':True,'metrics':{}}
    monkeypatch.setattr(service.engine,'reply',general)
    with TestClient(knowledge_app) as client:
        assert client.get(K+'/bases').json()['items']==[]
        response=client.post(CHATS,json={})
        assert response.status_code==201,response.text
        chat=response.json()
        assert chat['binding']['base_id'] is None and chat['visibility']=='private'
        url=CHATS+'/'+chat['id']
        payload={'message':'Hello there','request_id':str(uuid4())}
        first=client.post(url+'/messages',json=payload)
        assert first.status_code==200,first.text
        assert client.post(url+'/messages',json=payload).json()==first.json()
        assert calls==['Hello there']
        assert first.json()['timings']['retrieval_mode']=='general'
        summary=first.json()['retrieval_summary']
        assert summary['base_id'] is None and summary['base_name']=='' and summary['document_count']==0
        with sqlite3.connect(knowledge_app.state.settings.database_path) as db:
            snapshot=json.loads(db.execute('SELECT snapshot_json FROM knowledge_retrieval_traces').fetchone()[0])
        assert snapshot['document_versions']==[] and snapshot['base_name']==''
        from great_agent.db.knowledge_chat_repository import KnowledgeChatScopeChanged
        for forged in ({'scope_mode':'all_enabled'},{'document_versions':[{'document_id':str(uuid4())}]}):
            with pytest.raises(KnowledgeChatScopeChanged):
                service.repository.revalidate_snapshot({**snapshot,**forged})
        assert client.get(K+'/bases').json()['items']==[]


def test_unbound_history_owner_and_binding_validation(knowledge_app):
    actor=[1,'user']
    knowledge_app.state.settings.web_auth_enabled=True
    @knowledge_app.middleware('http')
    async def identity(request,call_next):
        request.state.web_auth_user_id=actor[0]
        request.state.web_auth_role=actor[1]
        return await call_next(request)
    with TestClient(knowledge_app) as client:
        for binding in ({'scope_mode':'all_enabled'},{'document_ids':[str(uuid4())]}):
            assert client.post(CHATS,json={'base_id':None,**binding}).status_code==422
        response=client.post(CHATS,json={'base_id':None})
        assert response.status_code==201,response.text
        general=response.json()['id']
        url=f'{CHATS}/{general}'
        assert client.patch(url+'/title',json={'title':'个人文献会话'}).json()['custom_title']=='个人文献会话'
        assert client.patch(url+'/binding',json={'expected_revision':1,'scope_mode':'all_enabled'}).status_code==422
        assert client.patch(url+'/binding',json={'expected_revision':1,'document_ids':[str(uuid4())]}).status_code==422
        assert client.patch(url+'/binding',json={'expected_revision':1,'document_ids':[]}).json()['binding']['binding_revision']==2
        base=client.post(K+'/bases',json={'name':'Bound'}).json()['id']
        bound=client.post(CHATS,json={'base_id':base}).json()['id']
        assert [c['id'] for c in client.get(CHATS,params={'unbound':True}).json()['items']]==[general]
        assert [c['id'] for c in client.get(CHATS,params={'base_id':base}).json()['items']]==[bound]
        assert client.get(CHATS,params={'base_id':base,'unbound':True}).status_code==422
        for role in ('user','admin'):
            actor[:]=[2,role]
            assert client.get(CHATS,params={'unbound':True}).json()['items']==[]
            assert client.get(url).status_code==404 and client.get(url+'/events').status_code==404
            assert client.patch(url+'/title',json={'title':'修改他人的会话'}).status_code==404
            assert client.patch(url+'/binding',json={'expected_revision':2}).status_code==404
            assert client.post(url+'/messages',json={'message':'read','request_id':str(uuid4())}).status_code==404
        actor[:]=[None,'user']
        assert client.post(CHATS,json={}).status_code==403
        # Even malformed or missing access metadata must not expose a general chat.
        actor[:]=[2,'admin']
        with sqlite3.connect(knowledge_app.state.settings.database_path) as db:
            db.execute("UPDATE knowledge_conversation_access SET visibility='shared' WHERE conversation_id=?",(general,))
        assert client.get(url).status_code==404
        with sqlite3.connect(knowledge_app.state.settings.database_path) as db:
            db.execute('DELETE FROM knowledge_conversation_access WHERE conversation_id=?',(general,))
        assert client.get(url).status_code==404


def test_migrate_0012_binding_and_guard_against_lossy_downgrade(tmp_path):
    from great_agent.db.schema import upgrade_runtime_database
    path=tmp_path/'upgrade.db'
    config=migration_config(path)
    command.upgrade(config,'0012')
    def binding_required(db):
        return next(row[3] for row in db.execute('PRAGMA table_info(knowledge_conversation_bindings)') if row[1]=='base_id')
    with sqlite3.connect(path) as db:
        assert binding_required(db)
        db.execute("INSERT INTO knowledge_bases VALUES ('b','Papers',CURRENT_TIMESTAMP)")
        db.execute("INSERT INTO conversations(id,scope,title,state_json) VALUES ('c','knowledge:c','Saved','{}')")
        db.execute("INSERT INTO knowledge_conversation_bindings VALUES ('c','b','selected','[]','default',3)")
    backup=upgrade_runtime_database(path)
    assert backup and backup.exists()
    with sqlite3.connect(path) as db:
        assert not binding_required(db)
        assert db.execute('SELECT * FROM knowledge_conversation_bindings').fetchone()==('c','b','selected','[]','default',3)
        assert db.execute('PRAGMA foreign_key_check').fetchall()==[]
    command.downgrade(config,'0012')
    with sqlite3.connect(path) as db:
        assert binding_required(db)
    command.upgrade(config,'head')
    with sqlite3.connect(path) as db:
        db.execute('UPDATE knowledge_conversation_bindings SET base_id=NULL')
    with pytest.raises(RuntimeError,match='unbound'):
        command.downgrade(config,'0012')


def test_incorrect_head_stamp_cannot_mask_required_binding(tmp_path):
    from great_agent.db.engine import create_engine_and_session_factory
    from great_agent.db.schema import RUNTIME_SCHEMA_REVISION, require_runtime_schema
    path=tmp_path/'old-shape.db'
    command.upgrade(migration_config(path),'0012')
    command.stamp(migration_config(path),RUNTIME_SCHEMA_REVISION)
    engine,_=create_engine_and_session_factory(path)
    try:
        with pytest.raises(RuntimeError,match='knowledge_conversation_bindings.base_id nullability'):
            require_runtime_schema(engine)
    finally:
        engine.dispose()
