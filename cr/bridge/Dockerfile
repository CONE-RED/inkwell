FROM node:22-bookworm-slim

ARG CLAUDE_CODE_VERSION=2.1.337

RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && npm install -g @anthropic-ai/claude-code@${CLAUDE_CODE_VERSION} \
 && npm cache clean --force

WORKDIR /app
COPY requirements.txt .
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt
COPY claude_bridge.py .

ENV BRIDGE_HOST=0.0.0.0 \
    BRIDGE_PORT=8765 \
    BRIDGE_WORKDIR=/home/node/workdir \
    DISABLE_AUTOUPDATER=1 \
    PYTHONUNBUFFERED=1

USER node
RUN mkdir -p /home/node/workdir

EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD ["/opt/venv/bin/python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=4).status == 200 else 1)"]

CMD ["/opt/venv/bin/python", "claude_bridge.py"]
