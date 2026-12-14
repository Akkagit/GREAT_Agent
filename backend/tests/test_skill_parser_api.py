from uuid import uuid4

from fastapi.testclient import TestClient

from test_knowledge_api import knowledge_app, wait_job
from test_parser_adapters import library_with_parser


def test_skill_parser_can_be_selected_for_a_real_ingestion_job(knowledge_app, tmp_path):
    from great_agent.skills.parser_registry import SkillParserRegistry
    library, skill = library_with_parser(tmp_path)
    services = knowledge_app.state.services
    services.skill_library = library
    services.knowledge_service.parser_resolver = SkillParserRegistry(library).resolve
    selector = 'skill:' + skill['version_id']
    with TestClient(knowledge_app) as client:
        response = client.get('/api/v1/knowledge/parsers')
        assert response.status_code == 200
        assert any(x['id'] == selector and x['available'] for x in response.json()['items'])
        base = client.post('/api/v1/knowledge/bases', json={'name': 'reader'}).json()
        registered = client.post(f"/api/v1/knowledge/bases/{base['id']}/documents?filename=paper.txt",
                                 content=b'Observed satellite clock correction evidence.').json()
        assert wait_job(client, registered['job']['id'])['status'] == 'completed'
        document = registered['document']['id']
        request_body = {'parser': selector, 'request_id': str(uuid4())}
        response = client.post(f'/api/v1/knowledge/documents/{document}/reparse', json=request_body)
        assert response.status_code == 202, response.text
        assert wait_job(client, response.json()['job']['id'])['status'] == 'completed'
        library.set_enabled(skill['id'], False)
        replay = client.post(f'/api/v1/knowledge/documents/{document}/reparse', json=request_body)
        assert replay.status_code == 202
        assert replay.json()['job']['id'] == response.json()['job']['id']
        response = client.post(f'/api/v1/knowledge/documents/{document}/reparse',
                               json={'parser': selector, 'request_id': str(uuid4())})
        assert response.status_code == 422

