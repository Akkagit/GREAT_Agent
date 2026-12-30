#!/usr/bin/env bash
# Build in a new, unprivileged release directory on the target filesystem.
set -euo pipefail
umask 022
test -r uv.lock && test -f config/connector-release-keys.json
test ! -e data && test ! -e runs && test ! -e release.sha256
test -s deploy/linux/Caddyfile && test -s scripts/pg_rehearsal.py
uv sync --frozen --no-dev --python 3.11 --no-editable
(cd frontend && npm ci --no-audit --no-fund && npm run build)
test -s frontend/dist/index.html
test -s frontend/dist/home/release.json
.venv/bin/python -c "from great_agent.pg.migrate import TABLES; assert len(TABLES)==108; import psycopg,pypdfium2,PIL"
package=$(.venv/bin/python -c 'import great_agent,pathlib;print(pathlib.Path(great_agent.__file__).resolve().parent.relative_to(pathlib.Path.cwd()))')
[[ "$package" == .venv/*/great_agent ]]
export LC_ALL=C
find "$package" backend/alembic_pg.ini backend/alembic_pg deploy/linux scripts/pg_rehearsal.py scripts/pg_gateway_rehearsal.py \
  config/agent config/connector-release-keys.json frontend/dist frontend/package-lock.json uv.lock pyproject.toml backend/src/great_agent \
  -type f ! -name '*.pyc' -print0 | sort -z | xargs -0 sha256sum > release.sha256
sha256sum --quiet -c release.sha256
