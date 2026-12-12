FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app ./app
COPY scripts ./scripts

ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    FASTMCP_HOME=/data/fastmcp

COPY --chmod=755 docker/entrypoint.sh /entrypoint.sh
# Starts as root only to chown /data, then runs as PUID:PGID (see entrypoint.sh).
ENV PUID=99 PGID=100
VOLUME /data
EXPOSE 8080 8081

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"UI_PORT\", \"8080\")}/api/health', timeout=4)"

ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "app.main"]
