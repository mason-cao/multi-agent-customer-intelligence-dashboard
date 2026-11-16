FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Install dependencies against a stub package first, so code-only changes
# reuse this layer instead of reinstalling the scientific stack.
COPY backend/pyproject.toml ./backend/pyproject.toml
RUN mkdir -p backend/app && touch backend/app/__init__.py \
    && pip install ./backend

COPY backend/ ./backend/
COPY scripts/ ./scripts/

RUN mkdir -p /app/data/workspaces

WORKDIR /app/backend

# Shell form so $PORT (set by the platform) is expanded; exec makes uvicorn
# PID 1 so it receives SIGTERM directly and shuts down cleanly.
CMD exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}
