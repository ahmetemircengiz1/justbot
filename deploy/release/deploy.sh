#!/bin/sh
# Deploy a release on the server (OPS-022, OPS-023), from the repo checkout at its tag:
#   deploy/release/deploy.sh release.env    the image digests of the release (GitHub release asset)
#   deploy/release/deploy.sh rollback       back to the previous release, one command
# Steps: backup checkpoint -> pull -> migrations (owner role, forward compatible) -> new
# containers -> /health/deep green; otherwise the previous digests come back on their own.
# The schema is never rolled back: migrations stay compatible with the previous release.
set -eu
cd "$(dirname "$0")/../.."
state="${JUSTBOT_RELEASES_DIR:-/var/lib/justbot/releases}"
mkdir -p "$state"

compose() {
    docker compose --env-file .env --env-file "$state/current.env" \
        -f docker-compose.yml -f deploy/docker-compose.prod.yml "$@"
}

# Only the four image lines, each pinned by digest: the file comes from outside the server.
valid() {
    test "$(grep -c '' "$1")" -eq 4 &&
        ! grep -Ev '^JUSTBOT_(BACKEND|PARSER|RERANKER|POSTGRES)_IMAGE=[a-z0-9.-]+(/[a-z0-9._-]+)+@sha256:[0-9a-f]{64}$' "$1" >/dev/null &&
        test "$(cut -d= -f1 "$1" | sort -u | wc -l)" -eq 4
}

healthy() {
    i=0
    while [ "$i" -lt 60 ]; do
        if compose exec -T api python -c "import os, urllib.request as u; u.urlopen(u.Request('http://127.0.0.1:8000/health/deep', headers={'X-Internal-Token': os.environ['HEALTH_DEEP_TOKEN']}), timeout=5)" 2>/dev/null; then
            return 0
        fi
        i=$((i + 1))
        sleep 5
    done
    return 1
}

start() {
    compose pull --quiet
    compose run --rm migrate
    compose up -d --no-build
}

case "${1:?usage: deploy.sh release.env | rollback}" in
    rollback)
        test -f "$state/previous.env" || { echo "deploy_failed reason=no_previous_release"; exit 1; }
        cp "$state/current.env" "$state/failed.env"
        cp "$state/previous.env" "$state/current.env"
        compose up -d --no-build
        healthy || { echo "deploy_failed reason=rollback_unhealthy"; exit 1; }
        echo "deploy_rolled_back"
        ;;
    *)
        valid "$1" || { echo "deploy_failed reason=invalid_release_file"; exit 1; }
        # A fresh server has no stanza yet: the first deploy sets JUSTBOT_FIRST_DEPLOY=1 (runbook).
        if [ "${JUSTBOT_FIRST_DEPLOY:-0}" != 1 ]; then
            compose exec -T postgres pgbackrest backup --type=incr
        fi
        [ -f "$state/current.env" ] && cp "$state/current.env" "$state/previous.env"
        cp "$1" "$state/current.env"
        if start && healthy; then
            echo "deploy_done"
        else
            echo "deploy_unhealthy action=rollback"
            if [ -f "$state/previous.env" ]; then
                cp "$state/current.env" "$state/failed.env"
                cp "$state/previous.env" "$state/current.env"
                compose up -d --no-build
                healthy && echo "deploy_rolled_back"
            fi
            exit 1
        fi
        ;;
esac
