#!/bin/sh
# Logical Postgres backups for docker-compose.prod.yml.
#
#   loop (default)  every 10 minutes, take a backup when the newest one is older than
#                   BACKUP_INTERVAL_HOURS (default 24). Restarts don't double up.
#   now             take one backup immediately and exit.
#
# Each backup is `pg_dump --format=custom`, checked with `pg_restore --list` before it
# is kept, written to /backups as agentic_bay-<UTC timestamp>.dump. Local copies older
# than BACKUP_KEEP_DAYS (default 7) are deleted. When BACKUP_S3_BUCKET is set, new
# dumps are copied off-site with rclone to the "offsite" remote (an S3-compatible bucket
# such as Cloudflare R2, configured by the RCLONE_CONFIG_OFFSITE_* variables). Off-site
# copies are never deleted from here: set a lifecycle rule on the bucket instead.
#
# Connection: the standard PGHOST, PGUSER, PGPASSWORD and PGDATABASE variables.
set -eu

DIR=/backups
INTERVAL_HOURS="${BACKUP_INTERVAL_HOURS:-24}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-7}"

log() { echo "[backup] $(date -u +%Y-%m-%dT%H:%M:%SZ) $*"; }

backup() {
  name="agentic_bay-$(date -u +%Y%m%dT%H%M%SZ).dump"
  partial="$DIR/.$name.partial"
  log "dumping $PGDATABASE"
  if ! pg_dump --format=custom --compress=6 --no-owner --file="$partial"; then
    rm -f "$partial"
    return 1
  fi
  # A dump that pg_restore can't list is useless: don't keep it.
  if ! pg_restore --list "$partial" >/dev/null; then
    rm -f "$partial"
    return 1
  fi
  mv "$partial" "$DIR/$name"
  log "wrote $name ($(du -h "$DIR/$name" | cut -f1))"

  find "$DIR" -name 'agentic_bay-*.dump' -mtime +"$KEEP_DAYS" -exec rm -f {} \;

  if [ -n "${BACKUP_S3_BUCKET:-}" ]; then
    log "copying to offsite:$BACKUP_S3_BUCKET/postgres"
    rclone copy "$DIR" "offsite:$BACKUP_S3_BUCKET/postgres" \
      --include 'agentic_bay-*.dump' --s3-no-check-bucket || return 1
  fi
  log "done"
}

mkdir -p "$DIR"

case "${1:-loop}" in
  now)
    backup
    ;;
  loop)
    until pg_isready -q; do
      log "waiting for Postgres"
      sleep 5
    done
    log "every ${INTERVAL_HOURS}h, keeping ${KEEP_DAYS} days locally" \
      "$([ -n "${BACKUP_S3_BUCKET:-}" ] && echo "and copying to $BACKUP_S3_BUCKET" || echo "(no off-site copy)")"
    while true; do
      recent="$(find "$DIR" -name 'agentic_bay-*.dump' -mmin -"$((INTERVAL_HOURS * 60))" | head -n 1)"
      if [ -z "$recent" ]; then
        backup || log "FAILED: retrying in 10 minutes"
      fi
      sleep 600
    done
    ;;
  *)
    exec "$@"
    ;;
esac
