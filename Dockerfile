# MALAMO web workspace: adaptive Gemini investigations over live SEC filings.
FROM python:3.13-slim

# The base image can lag behind Debian's security fixes, so apply pending ones.
# Build releases with --pull --no-cache, or this layer is reused as it was.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

# Dependencies first, so code changes reuse this layer.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --extra gemini --extra web --extra a2a --extra compare

COPY src ./src
# The small SEC snapshot backs /api/config and the starter examples.
COPY tests/fixtures/sec ./tests/fixtures/sec
RUN uv sync --locked --no-dev --extra gemini --extra web --extra a2a --extra compare

# The app runs unprivileged and can write only to its data directory.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin malamo \
    && mkdir /data && chown malamo:malamo /data
USER malamo

ENV PATH=/app/.venv/bin:$PATH \
    MALAMO_HOST=0.0.0.0 \
    PORT=8080 \
    MALAMO_DATA_DIR=/data

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4)"]
CMD ["malamo-web"]
