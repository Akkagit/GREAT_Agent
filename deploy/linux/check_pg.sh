#!/usr/bin/env bash
# Entirely synthetic. No inherited PG connection, application credentials or network calls.
set -euo pipefail
umask 077
test "$(id -u)" != 0
export RELEASE="$PWD"
scripts=$(dirname "$(realpath "$0")")
test -f release.sha256 && test -x .venv/bin/python
export PATH="$RELEASE/.venv/bin:$PATH"
unset PGPASSWORD PGUSER PGSERVICE PGOPTIONS PGPASSFILE PYTHONPATH
work=$(mktemp -d /var/tmp/great-ci.XXXXXXXX)
export PGHOST="$work" PGPORT=55587 PGDATABASE=great_lab_ci
export MODEL="$work/model" CREDENTIALS_DIRECTORY="$work/keys" INSTANCE="$work/instance"
export GNUPGHOME="$work/gpg" PYTHONDONTWRITEBYTECODE=1
export GREAT_API_USER="$(id -un)" GREAT_BACKUP_READER=nobody
export EXPECTED_SITE=lab EXPECTED_BATCH=synthetic APP_KEY_VERSION=ci BACKUP_KEY_VERSION=ci
cleanup(){
  [[ "$work" =~ ^/var/tmp/great-ci\.[a-zA-Z0-9]{8}$ && -O "$work" ]] || return 1
  if pg_ctl -D "$work/cluster" status >/dev/null 2>&1; then
    pg_ctl -D "$work/cluster" -m fast -w stop >/dev/null
  fi
  rm -rf -- "$work"
}
trap cleanup EXIT
mkdir "$MODEL" "$CREDENTIALS_DIRECTORY" "$GNUPGHOME"
printf fixture > "$MODEL/tokenizer.json"
printf fixture > "$MODEL/model_qint8_avx512_vnni.onnx"
initdb -D "$work/cluster" --auth-local=peer --auth-host=reject --encoding=UTF8 --locale=C.UTF-8 > "$work/init.log"
sed -i '1ilocal all great_api,great_backup scram-sha-256' "$work/cluster/pg_hba.conf"
cat >>"$work/cluster/postgresql.conf" <<EOF
listen_addresses=''
unix_socket_permissions=0700
unix_socket_directories='$work'
port=$PGPORT
EOF
pg_ctl -D "$work/cluster" -l "$work/db.log" -w start >/dev/null
createdb "$PGDATABASE"
sql(){ psql -XqAt -v ON_ERROR_STOP=1 "$@"; }
(
  export PGDATABASE=great_lab_empty
  createdb "$PGDATABASE"
  sql -c 'CREATE EXTENSION vector'
  alembic -c backend/alembic_pg.ini -x database="$PGDATABASE" upgrade head
  test "$(sql -c 'SELECT version_num FROM ops.alembic_version')" = pg_0002
  test "$(sql -c 'SELECT generation FROM app.lexical_state')" = 1
)
sql -c 'CREATE EXTENSION vector'
sql -f backend/src/great_agent/pg/pg_0001.sql
python -I -B "$scripts/check_pg.py" seed
alembic -c backend/alembic_pg.ini -x database="$PGDATABASE" upgrade head
alembic -c backend/alembic_pg.ini -x database="$PGDATABASE" upgrade head
lexical() {
  python -I -B -m great_agent.pg.migrate "$@" --database "$PGDATABASE" \
    --site "$EXPECTED_SITE" --batch "$EXPECTED_BATCH"
}
test "$(sql -c 'SELECT count(*) FROM app.lexical_chunks WHERE generation=1')" = 30
sql -f "$scripts/roles.sql"
lexical verify-lexical
lexical reindex-lexical
python -I -B "$scripts/check_pg.py" lexical
sql -c "DELETE FROM app.knowledge_terms WHERE chunk_id='0'"
if lexical verify-lexical >"$work/missing.log" 2>&1; then exit 1; fi
lexical reindex-phrases
test "$(sql -c 'SELECT count(*) FROM app.knowledge_terms')" = 30
test "$(sql -c 'SELECT count(*) FROM app.knowledge_segment_vectors')" = 0
lexical reindex-lexical
lexical reindex-lexical
test "$(sql -c 'SELECT count(*) FROM app.lexical_generations')" = 4
sql -c "SELECT pg_total_relation_size('app.lexical_postings'), count(*) FROM app.lexical_postings"
lexical activate-lexical --generation 1
if lexical prune-lexical --generation 1 >"$work/prune.log" 2>&1; then exit 1; fi
lexical prune-lexical --generation 2
test "$(sql -c 'SELECT count(*) FROM app.lexical_generations')" = 2
sql -c "SELECT pg_total_relation_size('app.lexical_postings'), count(*) FROM app.lexical_postings"
test "$(sql -c 'SELECT generation FROM app.lexical_state')" = 1
reader_check(){
  if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
    # Only synthetic trees are traversable. Socket, database, model and keys stay private.
    chmod 0711 "$work"
    sudo -n -u nobody -- /usr/bin/python3 -I -B - "$INSTANCE" "$1" < "$scripts/check_reader.py"
    chmod 0700 "$work"
  fi
}
sql -c 'UPDATE ops.site SET writable=true'
if lexical reindex-lexical >/dev/null 2>&1; then exit 1; fi
python -I -B "$scripts/check_pg.py" verify
sql -c 'UPDATE ops.site SET writable=false'
install -m 0644 "$scripts/backup_manifest.py" "$work/backup_manifest.py"
reader_check published
chmod 0700 "$INSTANCE"
reader_check blocked
python -I -B -m great_agent.pg.file_access prepare
reader_check prepared

backup(){ PGUSER=great_backup PGPASSFILE="$work/keys/pgpass" bash "$scripts/offline-backup.sh" "$1"; }
reject(){
  if backup "$work/rejected.gpg" >"$work/rejected.log" 2>&1; then echo "unexpected backup success"; exit 1; fi
  test ! -e "$work/rejected.gpg"
}
pdf=$(find "$INSTANCE/data/knowledge" -name '*.pdf' -print -quit)
mv -- "$pdf" "$work/original"
reject
printf '%%PDF-1.4 incorrect' >"$pdf"
test "$(stat -c %s "$work/original")" = "$(stat -c %s "$pdf")"
reject
mv -- "$work/original" "$pdf"
ln -- "$pdf" "$INSTANCE/runs/hardlink"
reject
unlink "$INSTANCE/runs/hardlink"
ln -s "$work/keys/backup_key" "$INSTANCE/runs/link"
reject
unlink "$INSTANCE/runs/link"
mv -- "$INSTANCE/runs" "$work/removed"
if python -I -B -m great_agent.pg.file_access prepare 2>/dev/null; then exit 1; fi
reject
mv -- "$work/removed" "$INSTANCE/runs"
backup "$work/ok.gpg"
if backup "$work/ok.gpg" 2>/dev/null; then exit 1; fi
sha256sum "$work/ok.gpg" >"$work/previous.sha256"
sql -c "UPDATE app.lexical_df SET df=df+1 WHERE generation=1 AND (version_id,term)=
    (SELECT version_id,term FROM app.lexical_df WHERE generation=1 ORDER BY version_id,term LIMIT 1)"
reject
sql -c "UPDATE app.lexical_df SET df=df-1 WHERE generation=1 AND (version_id,term)=
    (SELECT version_id,term FROM app.lexical_df WHERE generation=1 ORDER BY version_id,term LIMIT 1)"
sql -c "UPDATE app.lexical_postings SET tf=tf+1 WHERE generation=2"
reject
sql -c "UPDATE app.lexical_postings SET tf=tf-1 WHERE generation=2"
sql -c "DELETE FROM app.knowledge_terms WHERE chunk_id='0'"
reject
lexical reindex-phrases
sql -c 'REVOKE SELECT ON app.lexical_df FROM great_backup'
reject
sql -f "$scripts/roles.sql"
lexical verify-archive
sha256sum --check "$work/previous.sha256"
printf 'missing files, same-length corruption, links, overwrite and missing root rejected\n'
export PGDATABASE=great_lab_recovered INSTANCE="$work/recovered"
createdb "$PGDATABASE"
if BACKUP_KEY_VERSION=wrong bash "$scripts/restore.sh" "$work/ok.gpg" >"$work/key.log" 2>&1; then exit 1; fi
if EXPECTED_BATCH=wrong bash "$scripts/restore.sh" "$work/ok.gpg" >"$work/refused.log" 2>&1; then exit 1; fi
test ! -e "$INSTANCE"
test "$(sql -c "SELECT count(*) FROM pg_namespace WHERE nspname='ops'")" = 0
bash "$scripts/restore.sh" "$work/ok.gpg"
reader_check restored
test "$(sql -c 'SELECT writable FROM ops.site')" = f
test "$(sql -c 'SET ROLE great_api; SELECT count(*) FROM app.knowledge_chunks')" = 30
test "$(sql -c 'SET ROLE great_api; SELECT generation FROM app.lexical_state')" = 1
test "$(sql -c 'SET ROLE great_backup; SELECT count(*) FROM app.lexical_chunks')" = 60
if sql -c 'SET ROLE great_api; UPDATE app.lexical_state SET generation=2' 2>/dev/null; then exit 1; fi
if sql -c 'SET ROLE great_api; DELETE FROM app.lexical_postings' 2>/dev/null; then exit 1; fi
if sql -c 'SET ROLE great_backup; DELETE FROM app.lexical_df' 2>/dev/null; then exit 1; fi
if sql -c 'SET ROLE great_api; UPDATE ops.site SET writable=true' 2>/dev/null; then exit 1; fi
if sql -c 'SET ROLE great_backup; DELETE FROM app.knowledge_chunks' 2>/dev/null; then exit 1; fi
test "$(sql -c 'SET ROLE great_backup; SELECT count(*) FROM app.knowledge_chunks')" = 30
test -O "$INSTANCE/runs/new.log"
cmp "$work/instance/runs/new.log" "$INSTANCE/runs/new.log"
echo "restore permissions, key references, site and file checks OK"
PGDATABASE=great_lab_ci python -I -B "$scripts/check_pg.py" lexical-race
