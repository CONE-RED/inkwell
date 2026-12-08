#!/usr/bin/env bash
# Consistent backup of Inkwell data (SQLite via the online-backup API + uploads/knowledge files).
# Usage on the box: bash cr/scripts/backup.sh [label]     -> ~/backups/inkwell/<ts>_<label>.tgz
# Keeps the 14 newest archives.
set -euo pipefail
umask 077                      # backups contain users' chats
C=inkwell-webui
DIR="${BACKUP_DIR:-$HOME/backups/inkwell}"
LABEL="${1:-manual}"
mkdir -p "$DIR"
if ! docker ps --format '{{.Names}}' | grep -qx "$C"; then echo "no running $C, nothing to back up"; exit 0; fi
TS=$(date +%Y%m%d_%H%M%S)
OUT="$DIR/${TS}_${LABEL}.tgz"
docker exec "$C" python3 -c "
import sqlite3
s = sqlite3.connect('/app/backend/data/webui.db')
d = sqlite3.connect('/tmp/webui-backup.db')
s.backup(d); d.close(); s.close()
"
docker exec "$C" sh -c 'cd /app/backend/data && tar czf - --exclude=./webui.db --exclude=./cache . -C /tmp webui-backup.db; rm -f /tmp/webui-backup.db' > "$OUT"
ls -la "$OUT"
ls -1t "$DIR"/*.tgz | tail -n +15 | xargs -r rm --
