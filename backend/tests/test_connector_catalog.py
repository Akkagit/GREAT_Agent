"""The catalog describes the real SDK contract without widening local grants."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from great_agent.api.connectors import repository
from great_agent.api.service_instances import router
from great_agent.api.skills import Account, identity
from great_agent.connectors import catalog, providers
from great_agent.connectors.models import TOOLS
from great_agent.connectors.repository import ConnectorRepository
from test_connector_protocol import bind


@pytest.fixture(autouse=True)
def fresh_catalog():
    catalog._provider_catalog_json.cache_clear()
    yield
    catalog._provider_catalog_json.cache_clear()


def service(allowed=None):
    return {'provider_id': 'great-zotero', 'allowed_tools': list(TOOLS) if allowed is None else allowed,
            'grant_revision': 1}


def test_catalog_matches_actual_sdk_server_without_opening_zotero(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('Metadata discovery must not open Zotero or initialize a local provider.')

    server = providers.create_server({'instance_id': 'metadata-test', 'scope': {}, 'roots': [],
        'staging_dir': str(tmp_path.resolve() / 'staging')}, api_factory=forbidden)
    actual = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    monkeypatch.setattr(providers.LiteratureProvider, '__init__', forbidden)
    response = catalog.service_catalog(service())
    assert {item['name'] for item in response['items']} == set(TOOLS)
    for item in response['items']:
        sdk = actual[item['name']]
        assert item['inputSchema'] == sdk.input_schema
        assert item['outputSchema'] == sdk.output_schema
        assert item['annotations'] == sdk.annotations.model_dump(mode='json', by_alias=True, exclude_none=True)
        assert item['read_only'] is True
    assert len(response['catalog_hash']) == 64


@pytest.mark.parametrize('field', ['inputSchema', 'outputSchema', 'annotations'])
def test_catalog_hash_stable_across_order_and_changes_with_contract(field):
    original = catalog.service_catalog(service())
    reordered = [{key: item[key] for key in reversed(item)} for item in reversed(original['items'])]
    assert catalog.catalog_hash(reordered) == original['catalog_hash']
    assert catalog.service_catalog(service(list(reversed(TOOLS))))['catalog_hash'] == original['catalog_hash']
    changed = deepcopy(original['items'])
    changed[0][field]['description' if field != 'annotations' else 'title'] = 'Changed contract'
    assert catalog.catalog_hash(changed) != original['catalog_hash']


def test_catalog_cache_cannot_be_mutated_by_response_consumers():
    first = catalog.service_catalog(service())
    expected = first['catalog_hash']
    first['items'][0]['inputSchema']['properties']['injected'] = {'type': 'string'}
    second = catalog.service_catalog(service())
    assert second['catalog_hash'] == expected
    assert 'injected' not in second['items'][0]['inputSchema']['properties']


@pytest.mark.parametrize('change', ['extra_tool', 'parameters', 'read_only'])
def test_sdk_policy_drift_is_rejected(change):
    definitions = asyncio.run(providers.tool_definitions())
    altered = deepcopy(definitions)
    if change == 'extra_tool':
        altered[0].name = 'unreviewed_read_tool'
    elif change == 'parameters':
        altered[0].input_schema['properties']['unreviewed'] = {'type': 'string'}
    else:
        altered[0].annotations.read_only_hint = False
    with pytest.raises(ValueError):
        catalog.checked_tools(altered)


def test_catalog_api_filters_grants_and_rejects_other_accounts(tmp_path):
    repo = ConnectorRepository(tmp_path / 'app.db')
    device, _, _ = bind(repo, 'alice')
    instance = repo.create_service('alice', device_id=device['device_id'])
    app = FastAPI()
    app.state.settings = SimpleNamespace(web_auth_enabled=False)
    app.dependency_overrides[repository] = lambda: repo
    app.dependency_overrides[identity] = lambda: Account('alice', 'Alice', False)
    app.include_router(router)
    path = '/api/v1/service-instances/' + instance['id'] + '/tools'
    with TestClient(app) as client:
        pending = client.get(path)
        assert pending.status_code == 200 and pending.json()['items'] == []
        allowed = ['zotero_health', 'zotero_list_items']
        approved = repo.approve_service(device, instance['id'], scope=instance['scope'],
            allowed_tools=allowed, local_approval_digest='a' * 64)
        result = client.get(path)
        assert result.status_code == 200 and result.headers['cache-control'] == 'no-store'
        assert {item['name'] for item in result.json()['items']} == set(allowed)
        assert result.json()['catalog_hash'] != pending.json()['catalog_hash']
        assert result.json()['grant_revision'] == approved['grant_revision']
        unchanged = repo.service('alice', instance['id'])
        assert unchanged['allowed_tools'] == sorted(allowed)
        assert unchanged['grant_revision'] == approved['grant_revision']
        denied = client.post(path, json={'tool_name': 'zotero_get_item',
            'arguments': {'item_key': 'BOOK1234'}, 'request_id': str(uuid4())})
        assert denied.status_code == 403
        app.dependency_overrides[identity] = lambda: Account('bob', 'Bob', False)
        denied = client.get(path)
        assert denied.status_code == 404 and denied.json()['detail']['code'] == 'SERVICE_NOT_FOUND'
        assert 'items' not in denied.json()
