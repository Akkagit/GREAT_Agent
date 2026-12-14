"""Hand-labelled metadata exercises the real workflow; only external tools are faked."""
import copy
import json

import pytest


def paper(key, title='Clock constraints', abstract='PPP-B2b achieves WL ambiguity-ﬁxed solutions.', doi=''):
    return {'key': key, 'version': 1, 'title': title, 'abstract': abstract,
        'abstract_truncated': False, 'item_type': 'journalArticle', 'parent_key': '',
        'authors': 'Zhao', 'date': '2026', 'doi': doi, 'tags': [], 'collections': []}


class Library:
    owner = 'alice'
    def __init__(self, rows, *, queries=None, legacy=False):
        self.rows = rows
        self.queries = queries or {}
        self.legacy = legacy
        self.version = '7'
        self.calls = []
        self.enabled = True

    def catalog(self):
        return {'items': [{'id': 'library-a', 'name': 'Personal library', 'backend': 'bridge',
            'library_type': 'users', 'library_id': '0', 'collection_key': ''}] if self.enabled else [], 'total': 1}

    def topic_capabilities(self, identifier):
        assert identifier == 'library-a'
        return {'server_id': 'device-a', 'source_version': self.version,
            'capabilities': {'topic_metadata_v1': not self.legacy, 'semantic': False, 'fulltext': False}}

    def topic_page(self, identifier, *, query='', start=0, collection='', capabilities=None):
        assert identifier == 'library-a' and collection == ''
        self.calls.append({'query': query, 'start': start})
        rows = self.queries.get(query, []) if query else self.rows
        page = copy.deepcopy(rows[start:start + 25])
        if self.legacy:
            for row in page:
                row.pop('abstract', None)
        return {'items': page, 'total': len(rows), 'total_known': True,
            'next_start': start + len(page) if start + len(page) < len(rows) else None,
            'source_version': self.version, 'server_id': 'device-a', 'query_applied': not self.legacy or not query}

    def metadata(self, identifier, item_key):
        return copy.deepcopy(next(row for row in self.rows if row['key'] == item_key))

    def collections(self, identifier, start=0):
        return {'items': [{'key': 'COLL0001', 'name': 'B2b', 'parent': ''}] if start == 0 else [],
                'total': 1, 'start': start}


class Judge:
    def __init__(self, labels=None, *, bad_quote=False, fail_batch=False):
        self.labels = labels or {}
        self.bad_quote = bad_quote
        self.fail_batch = fail_batch
        self.seen = []

    async def plan(self, question, catalog):
        return {'title': 'B2b固定解文献', 'queries': ['b2b fixed solution'],
            'criteria': 'PPP-B2b service ambiguity resolution; distinguish frequency-only methods.',
            'collection_name': ''}

    async def screen(self, question, plan, papers):
        if self.fail_batch:
            raise TimeoutError('external model timed out')
        self.seen.extend(item['id'] for item in papers)
        return {'items': [{'paper_id': item['id'],
            'relation': self.labels.get(item['title'], 'direct'), 'reason': '库内摘要提供此研究关系。',
            'evidence': [{'field': 'abstract' if item['abstract'] else 'title',
                'quote': 'invented evidence' if self.bad_quote else item['abstract'] or item['title']}],
            'subtype': 'WL'} for item in papers]}


async def run(library, judge=None, **options):
    from great_agent.tools.zotero_research import ZoteroResearchService
    return await ZoteroResearchService(library, judge or Judge(), **options).run(
        '我想知道文献库当中与b2b固定解相关的论文有多少篇，分别是哪些？')


async def test_inventory_reads_abstracts_deduplicates_doi_and_separates_frequency_methods():
    rows = [paper('PAPER001', doi='https://doi.org/10.1234/ABC'),
        paper('PAPER002', doi='10.1234/abc'),
        paper('PAPER003', title='B2b frequency PPP', abstract='B2b signal and IGS clocks; ambiguity resolution.'),
        paper('PAPER004', title='Atmospheric augmentation', abstract='PPP-B2b convergence is improved.'),
        paper('PAPER005', title='LEO wide-lane PPP-B2b', abstract='')]
    result = await run(Library(rows), Judge({'B2b frequency PPP': 'related', 'Atmospheric augmentation': 'uncertain'}))
    assert result['summary']['unique_papers'] == 4
    assert result['summary']['direct_count'] == 1
    assert result['summary']['related_count'] == 1
    assert result['summary']['uncertain_count'] == 2
    assert result['summary']['scan_complete'] is True
    assert result['summary']['exact_count'] is False
    assert len(next(p for p in result['papers'] if p['relation'] == 'direct')['source_item_keys']) == 2
    assert '目前已确认' in result['text'] and 'Clock constraints' in result['text']


async def test_attachment_parent_is_counted_once_and_notes_are_excluded():
    attachment = {**paper('ATTACH01'), 'item_type': 'attachment', 'parent_key': 'PAPER001'}
    note = {**paper('NOTES001'), 'item_type': 'note'}
    result = await run(Library([attachment, paper('PAPER001'), note]))
    assert result['summary']['raw_records_seen'] == 3
    assert result['summary']['unique_papers'] == 1
    assert result['summary']['direct_count'] == 1


async def test_partial_pages_resume_without_rescreening_prior_papers():
    from great_agent.tools.zotero_research import ZoteroResearchService
    library = Library([paper(f'P{i:07d}', title=f'Study {i}', doi=f'10.1234/{i}') for i in range(26)])
    judge = Judge()
    first = await run(library, judge, max_pages=1)
    assert first['summary']['scan_complete'] is False
    assert first['summary']['can_resume'] is True
    previous = set(judge.seen)
    assert len(previous) == 25
    second = await ZoteroResearchService(library, judge).run(first['state']['question'], state=first['state'])
    assert second['summary']['scan_complete'] is True
    assert second['summary']['direct_count'] == 26
    assert len(judge.seen) == 26
    assert second['summary']['exact_count'] is True


async def test_empty_narrow_discovery_query_broadens_and_records_fallback():
    from great_agent.tools.zotero_research import ZoteroResearchService
    library = Library([], queries={'b2b': [paper('PAPER001')]})
    result = await ZoteroResearchService(library, Judge()).run('帮我检索 Zotero 中的 B2b 固定解论文')
    assert result['summary']['direct_count'] == 1
    assert result['summary']['purpose'] == 'discover'
    assert any(q['query'] == 'b2b' and q.get('fallback_reason') for q in result['state']['queries'])
    assert result['summary']['exact_count'] is False


async def test_model_cannot_invent_evidence_or_confirm_title_only_papers():
    result = await run(Library([paper('PAPER001')]), Judge(bad_quote=True))
    assert result['summary']['direct_count'] == 0
    assert result['summary']['uncertain_count'] == 1
    assert result['summary']['exact_count'] is False
    assert 'invented evidence' not in result['text']


async def test_model_timeout_preserves_unjudged_records_and_checkpoint():
    saved = []
    async def save(state): saved.append(copy.deepcopy(state))
    result = await run(Library([paper('PAPER001')]), Judge(fail_batch=True), checkpoint=save)
    assert saved and result['summary']['unique_papers'] == 1
    assert result['summary']['screened_papers'] == 0
    assert result['summary']['can_resume'] is True
    assert '检索结果：0 篇' not in result['text']


async def test_changed_library_discards_prior_count_and_requests_fresh_scan():
    from great_agent.tools.zotero_research import ZoteroResearchService
    library = Library([paper(f'P{i:07d}', title=f'Study {i}') for i in range(26)])
    first = await run(library, max_pages=1)
    library.version = '8'
    library.rows = [paper('NEW00001', title='Replacement paper')]
    second = await ZoteroResearchService(library, Judge()).run(first['state']['question'], state=first['state'])
    assert second['summary']['unique_papers'] == 1
    assert second['summary']['direct_count'] == 1
    assert 'source_changed' in second['state']['warnings']


async def test_legacy_client_falls_back_to_catalog_and_item_metadata():
    result = await run(Library([paper('PAPER001')], legacy=True))
    assert result['summary']['direct_count'] == 1
    assert 'legacy_metadata' in result['state']['warnings']
    assert result['summary']['semantic'] is False


async def test_same_title_conflicting_identifiers_never_silently_merge():
    result = await run(Library([paper('PAPER001', doi='10.1234/a'), paper('PAPER002', doi='10.1234/b')]))
    assert result['summary']['unique_papers'] == 2
    assert result['summary']['unresolved_duplicate_groups'] == 1
    assert result['summary']['exact_count'] is False


async def test_repeated_nonempty_page_never_counts_as_complete():
    class Repeating(Library):
        def topic_page(self, *args, **kwargs):
            result = super().topic_page(*args, **{**kwargs, 'start': 0})
            return {**result, 'next_start': kwargs.get('start', 0) + 1}
    result = await run(Repeating([paper('PAPER001')]))
    assert result['summary']['unique_papers'] == 1
    assert result['summary']['scan_complete'] is False
    assert result['summary']['exact_count'] is False
    assert 'repeated_page' in result['state']['warnings']


async def test_empty_page_before_reported_total_never_means_zero_papers():
    class EmptyPage(Library):
        def topic_page(self, *args, **kwargs):
            return {'items': [], 'total': 10, 'total_known': True, 'next_start': None,
                    'source_version': self.version, 'server_id': 'device-a'}
    result = await run(EmptyPage([]))
    assert result['summary']['scan_complete'] is False
    assert result['summary']['exact_count'] is False


async def test_partially_overlapping_pages_cannot_hide_missing_papers_in_exact_count():
    class Overlap(Library):
        def topic_page(self, identifier, *, start=0, **kwargs):
            begin = 0 if start == 0 else 20
            return {'items': self.rows[begin:begin + 25], 'total': 50, 'total_known': True,
                'next_start': 25 if start == 0 else None, 'source_version': self.version, 'server_id': 'device-a'}
    result = await run(Overlap([paper(f'P{i:07d}', title=f'Study {i}', doi=f'10.1234/{i}') for i in range(50)]))
    assert result['summary']['scan_complete'] is False
    assert result['summary']['exact_count'] is False


async def test_topic_word_matching_a_connection_name_does_not_silently_narrow_the_library():
    class Multiple(Library):
        def catalog(self):
            first = super().catalog()['items'][0]
            return {'items': [{**first, 'name': 'B2b'}, {**first, 'id': 'library-b', 'name': 'Other'}], 'total': 2}
        def topic_capabilities(self, identifier):
            return super().topic_capabilities('library-a')
        def topic_page(self, identifier, **kwargs):
            rows = [paper('PAPER001' if identifier == 'library-a' else 'PAPER002', title=identifier)]
            return {'items': rows, 'total': 1, 'total_known': True, 'next_start': None,
                'source_version': self.version, 'server_id': 'device-a'}
    result = await run(Multiple([]))
    assert result['summary']['scope_names'] == ['B2b', 'Other']
    assert result['summary']['direct_count'] == 2


def test_request_for_papers_in_a_collection_does_not_become_a_directory_listing():
    from great_agent.tools.zotero_research import topic_requested
    from great_agent.tools.live_zotero import directory_requested
    question = 'Zotero 的 B2b 分类里有哪些固定解论文？'
    assert topic_requested(question)
    assert not directory_requested(question)


def test_excluding_a_method_does_not_disable_the_requested_library_search():
    from great_agent.tools.zotero_research import topic_requested
    assert topic_requested('检索文献库的固定解论文，不要包括只讨论浮点解的研究')


async def test_missing_local_source_identity_cannot_prove_an_exact_inventory():
    class NoIdentity(Library):
        def topic_capabilities(self, identifier):
            return {**super().topic_capabilities(identifier), 'server_id': ''}
        def topic_page(self, *args, **kwargs):
            return {**super().topic_page(*args, **kwargs), 'server_id': ''}
    result = await run(NoIdentity([paper('PAPER001')]))
    assert result['summary']['exact_count'] is False


async def test_explicit_recursive_collection_request_never_silently_uses_direct_members_only():
    from great_agent.tools.zotero import ToolError
    from great_agent.tools.zotero_research import ZoteroResearchService
    class CollectionPlan(Judge):
        async def plan(self, *args):
            return {**await super().plan(*args), 'collection_name': 'B2b'}
    class CollectionLibrary(Library):
        def topic_page(self, identifier, **kwargs):
            return super().topic_page(identifier, **{**kwargs, 'collection': ''})
    with pytest.raises(ToolError, match='子分类'):
        await ZoteroResearchService(CollectionLibrary([]), CollectionPlan()).run('检索 Zotero 的 B2b 分类及子分类中的全部论文')


async def test_read_exceeding_run_deadline_is_not_committed_as_a_finished_page():
    import time
    class SlowRead(Library):
        def topic_page(self, *args, **kwargs):
            time.sleep(.3)
            return super().topic_page(*args, **kwargs)
    result = await run(SlowRead([paper('PAPER001')]), seconds=.1)
    assert result['summary']['raw_records_seen'] == 0
    assert result['summary']['can_resume'] is True


async def test_missing_version_prevents_exact_total_even_when_scanned():
    library = Library([paper('PAPER001')]); library.version = ''
    result = await run(library)
    assert result['summary']['scan_complete'] is True
    assert result['summary']['exact_count'] is False


async def test_failed_final_freshness_check_cannot_publish_an_exact_total():
    from great_agent.tools.zotero import ToolError
    class LostConnection(Library):
        probes = 0
        def topic_capabilities(self, identifier):
            self.probes += 1
            if self.probes > 1:
                raise ToolError('offline', 504)
            return super().topic_capabilities(identifier)
    result = await run(LostConnection([paper('PAPER001')]))
    assert result['summary']['exact_count'] is False
    assert result['summary']['can_resume'] is True


async def test_revoked_connection_cannot_resume_cached_metadata():
    from great_agent.tools.zotero_research import ZoteroResearchService
    from great_agent.tools.zotero import ToolError
    library = Library([paper(f'P{i:07d}', title=f'Study {i}') for i in range(26)])
    first = await run(library, max_pages=1)
    library.enabled = False
    with pytest.raises(ToolError):
        await ZoteroResearchService(library, Judge()).run(first['state']['question'], state=first['state'])


@pytest.mark.parametrize('question', ['如何配置 Zotero？', '不要检索文献库，解释 PPP', '查看 Zotero 目录结构', '分析所选论文的固定解公式'])
def test_topic_routing_preserves_help_directory_and_selected_document_analysis(question):
    from great_agent.tools.zotero_research import topic_requested
    assert not topic_requested(question)


def test_checkpoint_owner_isolation_and_new_store_can_resume(tmp_path):
    from great_agent.tools.zotero_research_store import ZoteroResearchStore
    store = ZoteroResearchStore(tmp_path / 'state.db')
    state = {'question': 'private question', 'records': {'key': {'abstract': 'private abstract'}}}
    store.save('alice', 'chat-a', 'run-a', state)
    assert store.latest('bob', 'chat-a') is None
    assert store.latest('alice', 'chat-b') is None
    restored = ZoteroResearchStore(tmp_path / 'state.db').latest('alice', 'chat-a')
    assert restored['state'] == state and restored['run_id'] == 'run-a'
