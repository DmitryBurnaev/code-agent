# syntax=docker/dockerfile:1
FROM --platform=$BUILDPLATFORM buildpack-deps:trixie-curl AS cursor-cli
ARG TARGETARCH
ARG CURSOR_CLI_VERSION=2026.11.19-f005e9d

RUN set -eu; \
    case "$TARGETARCH" in \
        amd64) cursor_arch=x64 ;; \
        arm64) cursor_arch=arm64 ;; \
        *) echo "Unsupported Cursor CLI architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
        "https://downloads.cursor.com/lab/${CURSOR_CLI_VERSION}/linux/${cursor_arch}/agent-cli-package.tar.gz" \
        --output /tmp/cursor-cli.tar.gz; \
    mkdir -p /opt/cursor; \
    tar -xzf /tmp/cursor-cli.tar.gz -C /opt/cursor --no-same-owner; \
    test -x /opt/cursor/dist-package/cursor-agent; \
    rm /tmp/cursor-cli.tar.gz

FROM python:3.14-slim-trixie
WORKDIR /app

COPY requirements.txt .
# Pull security updates for the shadow packages inherited from the base image.
RUN apt-get update \
    && apt-get install -y --no-install-recommends bubblewrap login.defs passwd \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir --only-binary=:all: --require-hashes -r requirements.txt \
    && groupadd --gid 1008 cursor-agent \
    && useradd --uid 1008 --gid 1008 --no-create-home cursor-agent \
    && groupadd --gid 1009 cursor-http \
    && useradd --uid 1009 --gid 1009 --no-create-home cursor-http \
    && install -d -m 0700 /var/lib/cursor-agent

COPY --from=cursor-cli /opt/cursor /opt/cursor
COPY __init__.py app.py protocol.py mcp_bridge.py acp.py ipc.py runtime.py ./agents/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app
RUN python -c 'import agents.runtime' \
    && /opt/cursor/dist-package/cursor-agent --version
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import http.client, os; c = http.client.HTTPConnection('127.0.0.1', 8080, timeout=3); c.request('GET', '/health', headers={'Authorization': 'Bearer ' + os.environ.get('CURSOR_AGENTS_SECRET', '')}); raise SystemExit(0 if c.getresponse().status == 200 else 1)"
CMD ["python", "-m", "agents.runtime"]
