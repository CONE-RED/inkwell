#!/usr/bin/env bash
# Delete the Claude sign-in of users that no longer exist in Inkwell.
# Each user's Claude account lives in the bridge (~/.claude/users/<id>); deleting the user in
# Admin > Users does not touch it, so this runs daily from cron (installed by cr-deploy.yml).
#
# The user list is read on the host and piped into the bridge, so neither container gets access
# to the other's data. An empty/failed lookup aborts instead of wiping everyone.
#
#   bash cr/scripts/prune-claude-accounts.sh            # delete
#   bash cr/scripts/prune-claude-accounts.sh --dry-run  # only show what would go
set -euo pipefail

IDS=$(docker exec inkwell-webui python3 -c "
import json, sqlite3
db = sqlite3.connect('file:/app/backend/data/webui.db?mode=ro', uri=True)
print(json.dumps([r[0] for r in db.execute('select id from user')]))
")
N=$(printf '%s' "$IDS" | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))')
if [ "$N" -lt 1 ]; then
  echo "$(date -Is) no users read from webui, aborting" >&2
  exit 1
fi

echo "$(date -Is) inkwell users: $N"
printf '%s' "$IDS" | docker exec -i inkwell-bridge python claude_login.py prune "$@"
