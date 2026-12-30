#!/usr/bin/env bash
# Restore only into a new, separately provisioned database and an empty instance.
set -euo pipefail
umask 077
: "${PGDATABASE:?}" "${PGHOST:?}" "${INSTANCE:?}" "${CREDENTIALS_DIRECTORY:?}"
: "${RELEASE:?}" "${MODEL:?}" "${APP_KEY_VERSION:?}" "${BACKUP_KEY_VERSION:?}"
helper="$(dirname "$(realpath "$0")")/backup_manifest.py"
[[ "$PGHOST" == /* && "$INSTANCE" == /* ]]
test -d "$PGHOST"
(cd "$RELEASE" && sha256sum --check --quiet release.sha256)
: "${EXPECTED_SITE:?}" "${EXPECTED_BATCH:?}"
test ! -e "$INSTANCE" && test ! -L "$INSTANCE" || exit 1
test "$(realpath -m -- "$INSTANCE")" = "$INSTANCE"
test -d "$(dirname "$INSTANCE")"
: "${GREAT_API_USER:?}" "${GREAT_BACKUP_READER:?}"
export PYTHONDONTWRITEBYTECODE=1
runner="$RELEASE/.venv/bin/python"
"$runner" -I -B -c 'import os,sys; from great_agent.pg.file_access import identities; api,_=identities(); sys.exit(0 if os.geteuid() in (0,api.pw_uid) else 1)'
test "$(psql -XAt -v ON_ERROR_STOP=1 -c "SELECT count(*) FROM pg_roles WHERE rolname IN ('great_api','great_backup') AND rolcanlogin AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)")" = 2
test "$(psql -XAt -v ON_ERROR_STOP=1 -c "select count(*) from pg_namespace where nspname in ('app','authn','skill','ops')")" = 0
stage=$(mktemp -d /var/tmp/great-backup.XXXXXXXXXX)
cleanup(){ [[ "$stage" =~ ^/var/tmp/great-backup\.[a-zA-Z0-9]{10}$ && -O "$stage" ]] && rm -rf -- "$stage"; }
trap cleanup EXIT
gpg --batch --no-symkey-cache --pinentry-mode loopback --passphrase-file "$CREDENTIALS_DIRECTORY/backup_key" \
  --decrypt "$1" > "$stage/backup.tar"
python3 "$helper" unpack "$stage"
pg_restore --exit-on-error --single-transaction --no-owner --no-privileges \
    --dbname="$PGDATABASE" "$stage/database.dump"
psql -X -v ON_ERROR_STOP=1 -c 'UPDATE ops.site SET writable=false'
"$runner" -I -B -m great_agent.pg.migrate verify-archive \
    --database "$PGDATABASE" --site "$EXPECTED_SITE" --batch "$EXPECTED_BATCH"
mkdir -m 700 "$INSTANCE"
cp -a "$stage/files/." "$INSTANCE/"
python3 "$helper" compare "$stage"
"$runner" -I -B -m great_agent.pg.file_access handover
psql -X -v ON_ERROR_STOP=1 -f "$(dirname "$helper")/roles.sql"
echo "Verified database, files and restored grants. Site remains read-only."
