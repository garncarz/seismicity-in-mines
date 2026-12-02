#!/bin/sh
set -eu

if [ "$#" -gt 1 ]; then
    echo "Usage: $0 [backup-directory]" >&2
    exit 2
fi

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
backup_dir=${1:-"$script_dir/backups"}
umask 077
mkdir -p -- "$backup_dir"
backup_dir=$(CDPATH= cd -- "$backup_dir" && pwd)
backup_file="$backup_dir/seismicity-$(date -u +%Y%m%dT%H%M%SZ).dump"

if ! (set -C; : > "$backup_file"); then
    echo "Cannot create backup: $backup_file" >&2
    exit 1
fi
trap 'rm -f -- "$backup_file"' EXIT
trap 'exit 1' HUP INT TERM

cd "$script_dir"
if ! docker compose exec -T db sh -c \
    'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$backup_file"; then
    echo "Database backup failed: $backup_file" >&2
    exit 1
fi

trap - EXIT
echo "Database backup created: $backup_file"
