# Stage 1: fetch the Claude Code CLI via npm (npm itself does not ship in the final image).
FROM node:22-bookworm-slim AS claude
ARG CLAUDE_CODE_VERSION=2.1.337
RUN npm install -g @anthropic-ai/claude-code@${CLAUDE_CODE_VERSION} \
 && cp "$(readlink -f "$(command -v claude)")" /claude \
 && /claude --version

# Stage 2: Python + the self-contained claude binary only.
FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# build tooling is not needed at runtime (and carries its own CVEs)
RUN pip uninstall -y pip setuptools wheel 2>/dev/null; true
COPY --from=claude /claude /usr/local/bin/claude
COPY claude_bridge.py claude_login.py ./

RUN useradd --create-home --uid 1000 app && install -d -o app -g app /home/app/.claude
# Each user's Claude sign-in lives in ~/.claude/users/<id> (claude-sessions volume); the bridge sets
# CLAUDE_CONFIG_DIR per process. The default below only covers stray CLI calls.
ENV BRIDGE_HOST=0.0.0.0 \
    BRIDGE_PORT=8765 \
    BRIDGE_WORKDIR=/home/app/workdir \
    CLAUDE_CONFIG_DIR=/home/app/.claude \
    DISABLE_AUTOUPDATER=1 \
    PYTHONUNBUFFERED=1
USER app

EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=4).status == 200 else 1)"]

CMD ["python", "claude_bridge.py"]
