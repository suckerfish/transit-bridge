# Multi-arch (linux/amd64, linux/arm64): pure-Python deps, no compile step.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY bridge/ bridge/
COPY config.toml ./

RUN useradd --system --uid 10001 bridge
USER bridge

ENV PORT=8086 BRIDGE_CONFIG=/app/config.toml FORWARDED_ALLOW_IPS=127.0.0.1
EXPOSE 8086
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import os,urllib.request;urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/health',timeout=4)"

# --proxy-headers: take the client IP from NPM's X-Forwarded-For (used for per-IP limits).
CMD ["sh", "-c", "exec uvicorn bridge.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --no-access-log --no-server-header"]
