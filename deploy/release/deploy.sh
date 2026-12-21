#!/bin/sh
# Deploy a release on the server (OPS-022, OPS-023), from the repo checkout at its tag:
#   deploy/release/deploy.sh release.env    the image digests of the release (GitHub release asset)
#   deploy/release/deploy.sh rollback       back to the previous release, one command
# Steps: backup checkpoint -> pull -> migrations (owner role, forward compatible) -> new
# containers -> /health/deep green; otherwise the previous release comes back on its own: its
# digests and its commit (compose files, Caddyfile). The schema is never rolled back:
# migrations stay compatible with the previous release.
set -eu

# Runs from a copy: a rollback checks out the previous commit, this file included.
if [ -z "${JUSTBOT_DEPLOY_ROOT:-}" ]; then
    JUSTBOT_DEPLOY_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
    export JUSTBOT_DEPLOY_ROOT
    copy="$(mktemp)"
    cp "$0" "$copy"
    exec sh "$copy" "$@"
fi
root="$JUSTBOT_DEPLOY_ROOT"
cd "$root"
state="${JUSTBOT_RELEASES_DIR:-/var/lib/justbot/releases}"
export JUSTBOT_RELEASES_DIR="$state"
mkdir -p "$state"

compose() {
    sh "$root/deploy/compose.sh" "$@"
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

# Each step must succeed: a failed pull or migration never reaches `up`.
start() {
    compose pull --quiet &&
        compose run --rm migrate &&
        compose up -d --no-build
}

# The previous release: its commit first (compose files, Caddyfile), then its digests.
back() {
    cp "$state/current.env" "$state/failed.env"
    cp "$state/previous.env" "$state/current.env"
    cp "$state/previous.ref" "$state/current.ref"
    git -c advice.detachedHead=false checkout -q "$(cat "$state/current.ref")"
    compose up -d --no-build && healthy
}

case "${1:?usage: deploy.sh release.env | rollback}" in
    rollback)
        test -f "$state/previous.env" && test -f "$state/previous.ref" || { echo "deploy_failed reason=no_previous_release"; exit 1; }
        back || { echo "deploy_failed reason=rollback_unhealthy"; exit 1; }
        echo "deploy_rolled_back"
        ;;
    *)
        valid "$1" || { echo "deploy_failed reason=invalid_release_file"; exit 1; }
        if [ -f "$state/current.env" ]; then
            # Not on the first deploy: there is no database to back up yet.
            compose exec -T postgres pgbackrest backup --type=incr
            cp "$state/current.env" "$state/previous.env"
            cp "$state/current.ref" "$state/previous.ref"
        fi
        cp "$1" "$state/current.env"
        git rev-parse HEAD > "$state/current.ref"
        if start && healthy; then
            echo "deploy_done"
        else
            echo "deploy_unhealthy action=rollback"
            if [ -f "$state/previous.env" ] && back; then
                echo "deploy_rolled_back"
            fi
            exit 1
        fi
        ;;
esac
