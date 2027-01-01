# syntax=docker/dockerfile:1

# --- frontend build (glibc node so the runtime binary works on debian-slim) ---
FROM node:22-bookworm-slim AS frontend
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci --no-audit --no-fund || npm install --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# --- backend runtime ---
FROM python:3.13-slim AS backend
# Injected by the release workflow (tag → APP_VERSION, commit SHA → GIT_COMMIT);
# reported by /api/health and the API docs.
ARG APP_VERSION=dev
ARG GIT_COMMIT=unknown
ENV PYTHONUNBUFFERED=1 \
    APP_VERSION=${APP_VERSION} \
    GIT_COMMIT=${GIT_COMMIT} \
    PYTHONDONTWRITEBYTECODE=1 \
    DATABASE_URL=sqlite+aiosqlite:////data/newsgator.db \
    NEWSGATOR_BACKEND_DIR=/app
WORKDIR /app

RUN pip install --no-cache-dir uv
COPY backend/pyproject.toml ./
COPY backend/src ./src
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./
RUN uv pip install --system --no-cache .

# spaCy POS models for trending words (api/trending.py), baked in so the
# endpoint never downloads at runtime. ~15-50 MB each — drop the ones for
# languages you do not subscribe feeds in.
# Model packages are not on PyPI (spacy download → "No compatible package
# found"), so install the GitHub-release wheels directly; --no-deps skips the
# models' strict spaCy pin (meta allows >=3.8,<3.9). No en release exists —
# EN falls back to stopword-only filtering at runtime (trending.py tolerates it).
RUN set -e; for m in pl de fr es it pt nl; do \
      pip install --no-cache-dir --no-deps \
        "https://github.com/explosion/spacy-models/releases/download/${m}_core_news_sm-3.8.0/${m}_core_news_sm-3.8.0-py3-none-any.whl"; \
    done

# frontend bundle served by adapter-node
COPY --from=frontend /app/frontend/build ./frontend/build
COPY --from=frontend /app/frontend/package.json ./frontend/package.json

# Node runtime for adapter-node (python:3.13-slim ships no node)
COPY --from=frontend /usr/local/bin/node /usr/local/bin/node

COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

VOLUME /data
EXPOSE 8000 3000
ENTRYPOINT ["/entrypoint.sh"]
