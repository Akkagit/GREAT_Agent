import json
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

import pytest


def library_with_parser(tmp_path, adapter='pdfplumber', manifest=None):
    from great_agent.skills.library import SkillLibrary
    library = SkillLibrary(tmp_path / 'skills')
    stream = BytesIO()
    with ZipFile(stream, 'w') as archive:
        archive.writestr('SKILL.md', '---\nname: reader\ndescription: read paper\n---\nRead paper.')
        archive.writestr('great-assistant.json', json.dumps(manifest or {
            'schema_version': 1, 'document_parser': {'adapter': adapter}}))
    package = SimpleNamespace(archive=stream.getvalue(), selected_path=None, source='zip',
                              identity='reader.zip', origin_url='', version='1', revision='')
    preview = library.prepare(package, 'tester')
    return library, library.install(preview['preview_id'], preview['candidates'][0]['entry_path'], actor='tester')


def test_descriptor_changes_with_configuration_and_rejects_unknown_parser():
    from great_agent.knowledge.parser_adapters import parser_cache_descriptor
    first = parser_cache_descriptor('pdfplumber', 'application/pdf', max_pages=100)
    assert first == parser_cache_descriptor('pdfplumber', 'application/pdf', max_pages=100)
    assert first != parser_cache_descriptor('pdfplumber', 'application/pdf', max_pages=200)
    assert first['adapter_version'] and first['config']['chunker_version']
    with pytest.raises(ValueError):
        parser_cache_descriptor('shell:execute', 'application/pdf', max_pages=100)


def test_skill_parser_is_version_bound_and_disabled_cannot_be_newly_selected(tmp_path):
    from great_agent.skills.parser_registry import SkillParserRegistry
    library, skill = library_with_parser(tmp_path)
    registry = SkillParserRegistry(library)
    selector = 'skill:' + skill['version_id']
    item = next(x for x in registry.list_parsers() if x['id'] == selector)
    assert item['available'] and item['skill_id'] == skill['id']
    registry.validate_selection(selector)
    plan = registry.resolve(selector, 'application/pdf', max_pages=300)
    assert plan['host_parser'] == 'pdfplumber'
    assert plan['descriptor']['config']['skill_sha256'] == skill['sha256']
    library.set_enabled(skill['id'], False)
    with pytest.raises(ValueError):
        registry.validate_selection(selector)
    # An accepted job still resolves its immutable version after disable/uninstall.
    library.uninstall(skill['id'])
    assert registry.resolve(selector, 'application/pdf', max_pages=300) == plan


@pytest.mark.parametrize('manifest', [
    {'schema_version': 1, 'document_parser': {'adapter': 'unknown-python'}},
    {'schema_version': 1, 'document_parser': {'adapter': 'pdfplumber', 'command': 'evil.py'}},
    {'schema_version': 2, 'document_parser': {'adapter': 'pdfplumber'}},
])
def test_unregistered_or_command_manifests_are_never_executable(tmp_path, manifest):
    from great_agent.skills.parser_registry import SkillParserRegistry
    library, skill = library_with_parser(tmp_path, manifest=manifest)
    registry = SkillParserRegistry(library)
    selector = 'skill:' + skill['version_id']
    assert not next(x for x in registry.list_parsers() if x['id'] == selector)['available']
    with pytest.raises(ValueError):
        registry.resolve(selector, 'application/pdf', max_pages=300)

