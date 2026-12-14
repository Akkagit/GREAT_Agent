"""Metadata must remain usable for topic evidence and honest pagination."""
import httpx
import pytest

from test_zotero_tools import adapter


def record(key='PAPER001', **data):
    return {'key': key, 'version': 7, 'data': {'itemType': 'journalArticle',
        'title': 'Clock constraints', 'abstractNote': 'We obtain ambiguity-ﬁxed solutions.',
        'collections': ['COLL0001'], **data}}


def test_topic_page_includes_abstract_and_authoritative_pagination():
    def serve(request):
        assert request.url.params['qmode'] == 'everything'
        return httpx.Response(200, json=[record()], headers={
            'Total-Results': '26', 'Last-Modified-Version': '41', 'Zotero-Server-ID': 'instance-a'})
    with adapter(serve) as api:
        result = api.items(query='fixed', qmode='everything')
    assert result['items'][0]['abstract'] == 'We obtain ambiguity-ﬁxed solutions.'
    assert result['items'][0]['collections'] == ['COLL0001']
    assert result['total_known'] is True
    assert result['next_start'] == 1
    assert result['source_version'] == '41'
    assert result['server_id'] == 'instance-a'


def test_unknown_total_requires_an_empty_page_to_establish_exhaustion():
    with adapter(lambda _: httpx.Response(200, json=[record()])) as api:
        result = api.items()
    assert result['total_known'] is False
    assert result['next_start'] == 1
    with adapter(lambda _: httpx.Response(200, json=[])) as api:
        assert api.items(start=1)['next_start'] is None


def test_metadata_identifies_attachments_and_truncation():
    from great_agent.tools.zotero import summary
    item = summary(record('ATTACH01', itemType='attachment', parentItem='PAPER001', abstractNote='a' * 13000))
    assert item['parent_key'] == 'PAPER001'
    assert len(item['abstract']) <= 12000
    assert item['abstract_truncated'] is True


@pytest.mark.parametrize('mode', ['fulltext', '', None, ['everything']])
def test_invalid_query_mode_rejected_before_external_request(mode):
    from great_agent.tools.zotero import ToolError
    def forbidden(_):
        raise AssertionError('invalid query mode reached upstream')
    with adapter(forbidden) as api, pytest.raises(ToolError):
        api.items(query='clock', qmode=mode)


def test_updated_bridge_advertises_and_preserves_metadata_contract(tmp_path, monkeypatch):
    from great_agent.tools.bridge_client import execute
    import great_agent.tools.zotero as module
    config = {'library_type': 'users', 'library_id': '0', 'collection_key': ''}
    actual_api = module.ZoteroAPI
    monkeypatch.setattr(module, 'ZoteroAPI', lambda connection: actual_api(connection,
        transport=httpx.MockTransport(lambda request: httpx.Response(200,
            json=[record()], headers={'Total-Results': '1'}))))
    result, _ = execute({**config, 'operation': 'test', 'arguments': {}}, config, tmp_path)
    assert result['capabilities']['topic_metadata_v1'] is True
    result, _ = execute({**config, 'operation': 'items', 'arguments': {'query': 'fixed', 'qmode': 'everything'}}, config, tmp_path)
    assert result['items'][0]['abstract'].endswith('solutions.')
