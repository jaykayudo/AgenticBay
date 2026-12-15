# syntax=docker/dockerfile:1
# Backend image, two targets:
#   production  docker-compose.prod.yml: the locked dependencies only, the code baked in,
#               a non-root user. Build: docker build --target production backend
#   dev         the default (last stage), for docker-compose.yml: dev dependencies and uv,
#               with the code bind-mounted over /app.
# One image serves every role: docker-entrypoint.sh takes api | worker | beat |
# indexers | migrate, or runs any other command as given.
ARG PYTHON_VERSION=3.13.12

# ── Base: Python and a pinned uv ──────────────────────────────────────────────
FROM python:${PYTHON_VERSION}-slim AS base
COPY --from=ghcr.io/astral-sh/uv:0.10.11 /uv /usr/local/bin/uv
# The virtualenv lives outside /app, so a bind mount over /app (dev) doesn't hide it.
ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH
WORKDIR /app

# ── Builder: the production virtualenv ───────────────────────────────────────
FROM base AS builder
# Dependencies first, cached until uv.lock changes; then the project itself (installed
# so /api/chains/meta can read its version).
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=.python-version,target=.python-version \
    uv sync --frozen --no-dev --no-install-project
COPY pyproject.toml uv.lock .python-version alembic.ini docker-entrypoint.sh ./
COPY alembic ./alembic
COPY app ./app
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev \
    && python -m compileall -q app alembic

# ── Production ────────────────────────────────────────────────────────────────
FROM python:${PYTHON_VERSION}-slim AS production
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH=/opt/venv/bin:$PATH
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --create-home --home-dir /home/app app
WORKDIR /app
# Owned by root and read-only to the app user; it writes only to /tmp and its home.
COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /app /app
USER app
EXPOSE 8080
ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["api"]

# ── Dev (default target) ──────────────────────────────────────────────────────
FROM base AS dev
# curl for docker-compose.yml's health checks.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=.python-version,target=.python-version \
    uv sync --frozen --no-install-project
COPY . .
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen
EXPOSE 8080
ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["api"]
