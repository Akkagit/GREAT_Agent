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
test ! -e "$INSTANCE"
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
python3 "$helper" compare "$stage"
mkdir -m 700 "$INSTANCE"
cp -a "$stage/files/." "$INSTANCE/"
