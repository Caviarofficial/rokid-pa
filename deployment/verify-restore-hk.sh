#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 3 ]]; then
    echo "Usage: bash verify-restore-hk.sh ABSOLUTE_BACKUP_DIR PREVIOUS_IMAGE CANDIDATE_IMAGE" >&2
    exit 2
fi
archive="$(realpath -e -- "$1")"
previous="$2"
candidate="$3"
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
test -s "$archive/database.dump"
test -s "$archive/conversation.key"
if [[ -s "$archive/SHA256SUMS" ]]; then
    (cd "$archive" && sha256sum --strict -c SHA256SUMS)
fi

umask 077
scratch="$(mktemp -d)"
name="pa-restore-${scratch##*.}"
cleanup() {
    sudo -n docker rm -f "$name-db" >/dev/null 2>&1 || true
    sudo -n docker network rm "$name" >/dev/null 2>&1 || true
    find "$scratch" -depth -delete
}
trap cleanup EXIT
mkdir "$scratch/keys"
install -m 600 "$archive/conversation.key" "$scratch/keys/conversation.key"
install -m 600 "$here/verify-restore.py" "$scratch/verify-restore.py"
sudo -n docker network create --internal "$name" >/dev/null
sudo -n docker run -d --name "$name-db" --network "$name" --network-alias restore-db --memory 256m \
    --tmpfs /var/lib/postgresql:size=192m -e POSTGRES_PASSWORD=isolated -e POSTGRES_DB=pa_restore_drill \
    pgvector/pgvector:pg18-trixie postgres -c shared_buffers=24MB >/dev/null
for attempt in $(seq 1 40); do
    if sudo -n docker exec "$name-db" pg_isready -h 127.0.0.1 -U postgres -d pa_restore_drill >/dev/null; then
        break
    fi
    sleep 1
done
sudo -n docker exec -i "$name-db" pg_restore --exit-on-error --no-owner --no-acl \
    -U postgres -d pa_restore_drill < "$archive/database.dump"

run_phase() {
    sudo -n docker run --rm --network "$name" --memory 300m --user "$(id -u):$(id -g)" \
        -e DATABASE_URL=postgresql+psycopg://postgres:isolated@restore-db:5432/pa_restore_drill \
        -e PA_STORAGE_ROOT=/drill -e PA_ENV_FILE=/dev/null -e PA_PROFILE=replay -e PYTHONPATH=/workspace \
        -v "$scratch:/drill:ro" "$1" python /drill/verify-restore.py "$2"
}
run_phase "$previous" baseline
run_phase "$candidate" upgrade
run_phase "$previous" rollback
