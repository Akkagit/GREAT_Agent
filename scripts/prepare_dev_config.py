"""Create an isolated development configuration; never copy the live database."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def isolated_config(source, root, port):
    if port in (source.get('port', 8765), 8767) or not 1024 <= port <= 65535:
        raise ValueError('Choose a separate development port (1024..65535, not live API/status).')
    config = deepcopy(source)
    config.update(project_root=str(root), host='127.0.0.1', port=port, web_auth_enabled=False,
                  database_path=str(root/'data/dev/great_agent.db'), run_root=str(root/'data/dev/runs'))
    config.setdefault('knowledge', {})['root'] = str(root/'data/dev/knowledge')
    config.setdefault('research', {})['enabled'] = False
    config.setdefault('pppflt', {})['executable'] = str(root/'data/dev/solver-disabled.exe')
    def scrub(table):
        table.pop('api_key', None)
        for value in table.values():
            if isinstance(value, dict):
                scrub(value)
    scrub(config)
    return config


def to_toml(config):
    """Serialize this application's nested scalar settings without extra dependencies."""
    lines = []
    def emit(table, path=()):
        if path:
            lines.append('[' + '.'.join(json.dumps(p) for p in path) + ']')
        for key, value in table.items():
            if not isinstance(value, dict) and value is not None:
                lines.append(json.dumps(key) + ' = ' + json.dumps(value, ensure_ascii=False))
        lines.append('')
        for key, value in table.items():
            if isinstance(value, dict):
                emit(value, (*path, key))
    emit(config)
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8766)
    args = parser.parse_args()
    target = ROOT/'config/local-dev.toml'
    config = isolated_config(tomllib.loads((ROOT/'config/local.toml').read_text(encoding='utf-8')), ROOT, args.port)
    # Validate before creation, and never overwrite a developer's existing file.
    from great_agent.config import AppSettings
    settings = AppSettings.model_validate(config)
    settings.assert_safe_paths()
    with target.open('x', encoding='utf-8') as file:
        file.write('# Isolated development: no production DB, no research worker, no solver.\n' + to_toml(config))
    print(f'Created {target}; initialize its empty database explicitly before starting the dev API.')


if __name__ == '__main__':
    main()
