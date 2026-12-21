#!/bin/sh
# WAL archive status every 5 minutes (systemd timer, docs/runbooks/yedekleme.md): Postgres's own
# pg_stat_archiver, written for node-exporter's textfile collector. The WalArchiveFailing alert
# fires when the last failure is newer than the last success; WalArchiveUnchecked when this
# script itself stops running. Only counts and times: no data leaves the database.
set -eu
cd "$(dirname "$0")/../.."
textfile_dir="${BACKUP_TEXTFILE_DIR:-/var/lib/node-exporter}"
row="$(docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml exec -T postgres \
    psql -U postgres -d postgres -Atc "SELECT coalesce(extract(epoch FROM last_archived_time), 0)::bigint, coalesce(extract(epoch FROM last_failed_time), 0)::bigint, failed_count FROM pg_stat_archiver")"
archived="$(echo "$row" | cut -d'|' -f1)"
failed="$(echo "$row" | cut -d'|' -f2)"
count="$(echo "$row" | cut -d'|' -f3)"
mkdir -p "$textfile_dir"
tmp="$textfile_dir/justbot_wal.prom.$$"
{
    echo "# TYPE justbot_wal_last_archived_timestamp_seconds gauge"
    echo "justbot_wal_last_archived_timestamp_seconds $archived"
    echo "# TYPE justbot_wal_last_failed_timestamp_seconds gauge"
    echo "justbot_wal_last_failed_timestamp_seconds $failed"
    echo "# TYPE justbot_wal_failed_total counter"
    echo "justbot_wal_failed_total $count"
    echo "# TYPE justbot_wal_checked_timestamp_seconds gauge"
    echo "justbot_wal_checked_timestamp_seconds $(date -u +%s)"
} > "$tmp"
mv "$tmp" "$textfile_dir/justbot_wal.prom"
