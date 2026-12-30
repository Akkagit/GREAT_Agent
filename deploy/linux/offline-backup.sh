#!/usr/bin/env bash
# Run as the read-only backup account after stopping the API and draining writers.
set -euo pipefail
umask 077
: "${PGDATABASE:?}" "${PGHOST:?}" "${INSTANCE:?}" "${CREDENTIALS_DIRECTORY:?}"
: "${RELEASE:?}" "${MODEL:?}" "${APP_KEY_VERSION:?}" "${BACKUP_KEY_VERSION:?}"
helper="$(dirname "$(realpath "$0")")/backup_manifest.py"
[[ "$PGHOST" == /* && "$INSTANCE" == /* ]]
test -d "$PGHOST"
(cd "$RELEASE" && sha256sum --check --quiet release.sha256)
test -r "$CREDENTIALS_DIRECTORY/backup_key" && test -s "$CREDENTIALS_DIRECTORY/backup_key" || exit 1
test -d "$INSTANCE"
dest=$1
[[ "$dest" == /* ]]
case "$(realpath -m -- "$dest")" in "$(realpath "$INSTANCE")"/*) exit 1;; esac
test ! -e "$dest" && test ! -L "$dest" || exit 1
test "$(psql -XAt -v ON_ERROR_STOP=1 -c 'SELECT current_user')" = great_backup
stage=$(mktemp -d /var/tmp/great-backup.XXXXXXXXXX)
partial=
cleanup(){ if [[ -n "$partial" ]]; then rm -f -- "$partial"; fi; [[ "$stage" =~ ^/var/tmp/great-backup\.[a-zA-Z0-9]{10}$ && -O "$stage" ]] && rm -rf -- "$stage"; }
trap cleanup EXIT
test "$(psql -XAt -v ON_ERROR_STOP=1 -c "select count(*) from ops.site where not writable")" = 1
test "$(psql -XAt -v ON_ERROR_STOP=1 -c "select count(*) from pg_stat_activity where datname=current_database() and pid<>pg_backend_pid() and (backend_type='client backend' or backend_type is null)")" = 0
python3 "$helper" stage "$stage"
pg_dump --format=custom --no-owner --no-privileges -f "$stage/database.dump"
python3 "$helper" write "$stage"
partial=$(mktemp -- "$dest.partial.XXXXXXXX")
tar -C "$stage" -cf - database.dump files manifest.json | gpg --batch --no-symkey-cache --pinentry-mode loopback \
 --passphrase-file "$CREDENTIALS_DIRECTORY/backup_key" --symmetric --cipher-algo AES256 -o - > "$partial"
# Publish only a completed archive. A competing backup cannot be overwritten.
ln -T -- "$partial" "$dest"
