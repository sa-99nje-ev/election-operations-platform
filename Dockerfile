# syntax=docker/dockerfile:1

# Stage 1: Install locked production dependencies
FROM python:3.11-alpine3.23 AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

ENV UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1

COPY pyproject.toml uv.lock ./

RUN uv sync --locked --no-dev --no-install-project \
    --python /usr/local/bin/python3.11

# Stage 2: Minimal runtime image
FROM python:3.11-alpine3.23 AS runtime

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/app/.venv \
    PATH="/app/.venv/bin:$PATH"

RUN apk upgrade --no-cache

# Remove unnecessary base-image build tools and their vulnerable vendored packages.
# Application dependencies are supplied separately by the uv-managed virtualenv.
RUN python -m pip uninstall --yes setuptools wheel

COPY --from=builder /app/.venv /app/.venv

COPY app ./app
COPY migrations ./migrations
COPY scripts/postgres/grant-runtime-privileges.sql ./scripts/postgres/grant-runtime-privileges.sql
COPY scripts/postgres/apply_runtime_privileges.py ./scripts/postgres/apply_runtime_privileges.py
COPY alembic.ini .
COPY scripts/security/rotate_legacy_admin.py ./scripts/security/rotate_legacy_admin.py
COPY scripts/bootstrap_admin.py ./scripts/bootstrap_admin.py

RUN addgroup -S -g 10001 eop && adduser -S -D -H -u 10001 -G eop eop
USER 10001:10001

EXPOSE 8000

CMD ["gunicorn", "-k", "uvicorn.workers.UvicornWorker", "--bind", "0.0.0.0:8000", "--workers", "4", "app.main:app"]
