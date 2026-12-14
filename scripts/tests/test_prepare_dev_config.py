import tomllib
import pytest
from scripts.prepare_dev_config import isolated_config, to_toml


def test_development_paths_and_solver_are_isolated(tmp_path):
    source = dict(project_root=str(tmp_path), run_root=str(tmp_path/'runs'), database_path=str(tmp_path/'data/prod.db'),
                  host='127.0.0.1', port=8765, web_auth_enabled=True,
                  knowledge=dict(root=str(tmp_path/'data/knowledge')),
                  model=dict(api_key='secret', name='model'), research=dict(enabled=True),
                  pppflt=dict(executable='real-solver.exe'))
    dev = isolated_config(source, tmp_path, 8766)
    assert dev['database_path'] != source['database_path']
    assert dev['knowledge']['root'] != source['knowledge']['root']
    assert dev['run_root'] != source['run_root']
    from pathlib import Path
    assert not Path(dev['run_root']).is_relative_to(source['run_root'])
    assert not dev['research']['enabled'] and not dev['web_auth_enabled']
    assert dev['pppflt']['executable'] != source['pppflt']['executable']
    output = to_toml(dev)
    assert 'secret' not in output
    assert tomllib.loads(output) == dev
    assert source['model']['api_key'] == 'secret'


def test_development_cannot_reuse_live_port(tmp_path):
    with pytest.raises(ValueError):
        isolated_config({'port':8765}, tmp_path, 8765)
