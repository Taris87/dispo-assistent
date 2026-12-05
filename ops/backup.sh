#!/usr/bin/env bash
# DRAFT: database backup of one environment (WP 1.9; SECURITY 4.10). Not in use before the
# open points below are settled; restore test and protocol come with stage 4 (S9).
#
# Usage: ops/backup.sh <test|prod>
#
# Daily pg_dump in custom format, encrypted with age for the owner's public key (the private key
# stays with the owner, never on the VPS), copied off the VPS with rclone; local copies older than
# BACKUP_KEEP_DAYS are removed. Meant for a daily systemd timer or cron job of the deploy user.
#
# Settings (environment, e.g. from /etc/dispo-assistent/backup-<env>.env, mode 600):
#   BACKUP_AGE_RECIPIENT  public age key of the owner (age1...)
#   BACKUP_REMOTE         rclone target, e.g. dispo-backup:dispo-assistent
#   BACKUP_DIR            local directory, default /var/backups/dispo-assistent/<env>
#   BACKUP_KEEP_DAYS      local copies kept, default 7
#
# Open before use (docs/OPERATIONS.md): backup target and key holder; how long copies may
# keep offer content past the loading day (SECURITY 4.10, OPEN_QUESTIONS A12) and archived orders
# (H10); retention at the remote; first restore test.

set -euo pipefail

fail() {
    echo "backup: $*" >&2
    exit 1
}

[ $# -eq 1 ] || fail "usage: $0 <test|prod>"
ENVIRONMENT=$1
case "$ENVIRONMENT" in
    test | prod) ;;
    *) fail "usage: $0 <test|prod>" ;;
esac
PROJECT="dispo-assistent-$ENVIRONMENT"
: "${BACKUP_AGE_RECIPIENT:?BACKUP_AGE_RECIPIENT missing}"
: "${BACKUP_REMOTE:?BACKUP_REMOTE missing}"
BACKUP_DIR=${BACKUP_DIR:-/var/backups/dispo-assistent/$ENVIRONMENT}
BACKUP_KEEP_DAYS=${BACKUP_KEEP_DAYS:-7}
command -v age >/dev/null || fail "age is not installed"
command -v rclone >/dev/null || fail "rclone is not installed"

cd "$(dirname "$0")/.."
umask 077
mkdir -p "$BACKUP_DIR"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
file="$BACKUP_DIR/dispo-assistent-$ENVIRONMENT-$stamp.dump.age"

# pg_dump runs inside the db container as the database owner; the dump never touches the disk
# unencrypted.
docker compose --project-name "$PROJECT" --env-file .env --file compose.yaml exec -T db \
    sh -c 'pg_dump --format=custom --no-owner --username "$POSTGRES_USER" "$POSTGRES_DB"' |
    age --recipient "$BACKUP_AGE_RECIPIENT" --output "$file.part"
mv "$file.part" "$file"

rclone copy --quiet "$file" "$BACKUP_REMOTE/$ENVIRONMENT/"
find "$BACKUP_DIR" -name "dispo-assistent-$ENVIRONMENT-*.dump.age" -mtime +"$BACKUP_KEEP_DAYS" -delete
echo "backup: $(basename "$file") written and copied"
