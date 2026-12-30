#!/usr/bin/env bash
# Run as the offline owner after stopping the API and draining writers.
set -euo pipefail
umask 077
: "${PGDATABASE:?}" "${PGHOST:?}" "${INSTANCE:?}" "${CREDENTIALS_DIRECTORY:?}"
: "${RELEASE:?}" "${MODEL:?}" "${APP_KEY_VERSION:?}" "${BACKUP_KEY_VERSION:?}"
helper="$(dirname "$(realpath "$0")")/backup_manifest.py"
[[ "$PGHOST" == /* && "$INSTANCE" == /* ]]
test -d "$PGHOST"
(cd "$RELEASE" && sha256sum --check --quiet release.sha256)
test -r "$CREDENTIALS_DIRECTORY/backup_key"
test -d "$INSTANCE"
dest=$1
[[ "$dest" == /* ]]
test ! -e "$dest" && test ! -e "$dest.partial" || exit 1
stage=$(mktemp -d /var/tmp/great-backup.XXXXXXXXXX)
cleanup(){ [[ "$stage" =~ ^/var/tmp/great-backup\.[a-zA-Z0-9]{10}$ && -O "$stage" ]] && rm -rf -- "$stage"; }
trap cleanup EXIT
test "$(psql -XAt -v ON_ERROR_STOP=1 -c "select count(*) from ops.site where not writable")" = 1
test "$(psql -XAt -v ON_ERROR_STOP=1 -c "select count(*) from pg_stat_activity where datname=current_database() and pid<>pg_backend_pid() and (backend_type='client backend' or backend_type is null)")" = 0
pg_dump --format=custom --no-owner --no-privileges -f "$stage/database.dump"
mkdir "$stage/files"
for path in runs data/skills data/knowledge data/releases data/distributions; do
  if test -d "$INSTANCE/$path"; then
    test "$(realpath "$INSTANCE/$path")" = "$(realpath "$INSTANCE")/$path"
    test -z "$(find "$INSTANCE/$path" -type l -print -quit)"
    mkdir -p "$stage/files/$path"
    cp -a "$INSTANCE/$path/." "$stage/files/$path/"
  fi
done
test -z "$(find "$stage/files" \( -name '*.db' -o -name '*.sqlite3' -o -type l \) -print -quit)"
python3 "$helper" write "$stage"
tar -C "$stage" -cf - database.dump files manifest.json | gpg --batch --no-symkey-cache --pinentry-mode loopback \
 --passphrase-file "$CREDENTIALS_DIRECTORY/backup_key" --symmetric --cipher-algo AES256 -o "$dest.partial"
mv -n -- "$dest.partial" "$dest"
test ! -e "$dest.partial"
