# MALAMO web workspace: adaptive Gemini investigations over live SEC filings.
FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

# Dependencies first, so code changes reuse this layer.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --extra gemini --extra web

COPY src ./src
# The small SEC snapshot backs /api/config and the starter examples.
COPY tests/fixtures/sec ./tests/fixtures/sec
RUN uv sync --locked --no-dev --extra gemini --extra web

ENV PATH=/app/.venv/bin:$PATH \
    MALAMO_HOST=0.0.0.0 \
    PORT=8080 \
    MALAMO_DATA_DIR=/data

EXPOSE 8080
CMD ["malamo-web"]
