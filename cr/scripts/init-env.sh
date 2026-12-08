#!/usr/bin/env bash
# Creates cr/.env with random secrets if it does not exist yet. Run on the box:
#   ADMIN_EMAIL=you@cone.red bash cr/scripts/init-env.sh
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f .env ]; then echo ".env already exists, not touching it"; exit 0; fi
: "${ADMIN_EMAIL:?set ADMIN_EMAIL=...}"
umask 077
rnd() { openssl rand -base64 "$1" | tr -d '\n/+=' ; }
sed -e "s|^WEBUI_SECRET_KEY=.*|WEBUI_SECRET_KEY=$(rnd 48)|" \
    -e "s|^BRIDGE_API_KEY=.*|BRIDGE_API_KEY=$(rnd 32)|" \
    -e "s|^WEBUI_ADMIN_EMAIL=.*|WEBUI_ADMIN_EMAIL=${ADMIN_EMAIL}|" \
    -e "s|^WEBUI_ADMIN_PASSWORD=.*|WEBUI_ADMIN_PASSWORD=$(rnd 18)|" \
    .env.example > .env
chmod 600 .env
echo "cr/.env created. Admin password: grep WEBUI_ADMIN_PASSWORD $(pwd)/.env"
echo "Claude: each user connects their own account at /claude-auth/ after start."
