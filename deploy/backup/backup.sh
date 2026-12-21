#!/bin/sh
# Daily backup (OPS-050), run on the server by the systemd timer in docs/runbooks/yedekleme.md:
# a differential Postgres backup (a full one on Sundays; the first is always full), then the
# uploaded files. On success it writes the time for the BackupStale alert (node-exporter's
# textfile collector); a failure leaves the old time, so the alert fires after 26 hours.
set -eu
cd "$(dirname "$0")/../.."
textfile_dir="${BACKUP_TEXTFILE_DIR:-/var/lib/node-exporter}"
set -- -f docker-compose.yml -f deploy/docker-compose.prod.yml

kind=diff
[ "$(date -u +%u)" = 7 ] && kind=full
docker compose "$@" exec -T postgres pgbackrest backup --type="$kind"
docker compose "$@" run --rm --no-deps backup-files

mkdir -p "$textfile_dir"
tmp="$textfile_dir/justbot_backup.prom.$$"
printf '# HELP justbot_backup_last_success_timestamp_seconds Last backup run that finished\n# TYPE justbot_backup_last_success_timestamp_seconds gauge\njustbot_backup_last_success_timestamp_seconds %s\n' "$(date -u +%s)" > "$tmp"
mv "$tmp" "$textfile_dir/justbot_backup.prom"
