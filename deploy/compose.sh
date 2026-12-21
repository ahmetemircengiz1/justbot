#!/bin/sh
# Docker Compose for the server (staging/prod): the repo's .env (settings and secrets) plus the
# running release's image digests (deploy/release/deploy.sh keeps them), the base and production
# files, and the monitoring layer when JUSTBOT_MONITORING=1. Every server-side command uses it:
#   deploy/compose.sh exec postgres pgbackrest info
set -eu
root="$(cd "$(dirname "$0")/.." && pwd)"
state="${JUSTBOT_RELEASES_DIR:-/var/lib/justbot/releases}"
set -- --project-directory "$root" --env-file "$root/.env" --env-file "$state/current.env" \
    -f "$root/docker-compose.yml" -f "$root/deploy/docker-compose.prod.yml" \
    ${JUSTBOT_MONITORING:+-f "$root/deploy/docker-compose.monitoring.yml"} "$@"
exec docker compose "$@"
