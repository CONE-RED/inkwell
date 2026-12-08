# Inkwell web UI = official Open WebUI release image + our small UI defaults.
# The version is pinned in cr/docker-compose.yml (OWUI_VERSION); cr-upstream-bump.yml opens a PR
# when upstream ships a new release.
ARG OWUI_VERSION=v0.14.0
FROM ghcr.io/open-webui/open-webui:${OWUI_VERSION}

# Open WebUI wipes and re-copies its static dir from /app/build/static on every start,
# so customizations must live in the source folder. custom.css and loader.js are empty
# upstream hooks loaded by index.html.
COPY --chown=0:0 static/ /app/build/static/
