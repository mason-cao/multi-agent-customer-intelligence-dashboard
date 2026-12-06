FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies come from the hash-pinned lock, in their own layer so code-only
# changes reuse it instead of reinstalling the scientific stack.
COPY backend/requirements.lock ./backend/requirements.lock
RUN pip install --require-hashes -r backend/requirements.lock

COPY backend/ ./backend/
COPY scripts/ ./scripts/
RUN pip install --no-deps ./backend

RUN useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin app \
    && mkdir -p /app/data/workspaces \
    && chown -R app:app /app/data \
    && install -m 0755 backend/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

WORKDIR /app/backend

# The entrypoint fixes ownership of the mounted volume, then runs the command
# as the app user. Shell form so $PORT (set by the platform) is expanded; exec
# makes uvicorn the process that receives SIGTERM.
ENTRYPOINT ["docker-entrypoint.sh"]
CMD exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}
