from fastapi.testclient import TestClient

from great_agent.cli import build_app
from great_agent.config import AppSettings


def test_build_app_exposes_shared_library_and_mounts_api(valid_config):
    settings = AppSettings.load(valid_config, {})
    app = build_app(settings)
    library = app.state.services.skill_library
    assert library.root == settings.database_path.parent / 'skills'
    with TestClient(app) as client:
        response = client.get('/api/v1/skills')
        assert response.status_code == 200
        assert response.json() == {'items': [], 'can_manage': True}
        missing = client.get('/api/v1/skills/does-not-exist')
        assert missing.status_code == 404
        assert missing.json()['error']['code']


def test_enabled_conversation_services_share_same_library(valid_config):
    settings = AppSettings.load(valid_config, {})
    settings = settings.model_copy(update={
        'conversation': settings.conversation.model_copy(update={'enabled': True}),
        'knowledge': settings.knowledge.model_copy(update={'enabled': True, 'chat_enabled': True}),
        'research': settings.research.model_copy(update={'enabled': True}),
    })
    app = build_app(settings)
    services = app.state.services
    assert services.conversation_service.skill_library is services.skill_library
    assert services.knowledge_chat_service.skill_library is services.skill_library
    assert services.research_service.skill_library is services.skill_library
