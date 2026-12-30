#!/usr/bin/env bash
set -euo pipefail
cd /opt/rokid-pa
umask 077
target="backup/$(date -u +%Y%m%dT%H%M%SZ)"
temp="$(mktemp -d backup/.incomplete.XXXXXXXX)"
trap 'rm -rf -- "$temp"' EXIT
sudo -n docker compose exec -T db pg_dump -U pa -d pa -Fc > "$temp/database.dump"
sudo -n docker compose exec -T db pg_restore -l < "$temp/database.dump" > "$temp/database.contents"
install -m 600 state/keys/conversation.key "$temp/conversation.key"
test -s "$temp/conversation.key"
(cd "$temp" && sha256sum database.dump conversation.key > SHA256SUMS)
mv -T "$temp" "$target"
