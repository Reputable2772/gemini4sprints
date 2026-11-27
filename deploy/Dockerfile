# Multi-stage Cloud Run & Podman container for Karnataka Air-Quality Anomaly Investigator

# -----------------------------------------------------------------------------
# Stage 1: Build React + TypeScript + Tailwind SPA (`frontend/dist`)
# -----------------------------------------------------------------------------
FROM docker.io/library/node:22-slim AS frontend-builder

WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
ARG VITE_GOOGLE_MAPS_API_KEY=""
ENV VITE_GOOGLE_MAPS_API_KEY=${VITE_GOOGLE_MAPS_API_KEY}
RUN npm run build

# -----------------------------------------------------------------------------
# Stage 2: Python 3.12 + uv + yt-dlp + Seeded Parquet/SQLite + FastAPI Runtime
# -----------------------------------------------------------------------------
FROM docker.io/library/python:3.12-slim AS runtime

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

WORKDIR /app

# Install locked Python runtime dependencies (including google-genai>=3.5.0 & yt-dlp)
COPY backend/pyproject.toml backend/uv.lock ./backend/
COPY backend/app/__init__.py ./backend/app/__init__.py
RUN cd /app/backend && uv sync --frozen --no-dev

# Copy application source, regional station config, data seeders, and built SPA
COPY config/ ./config/
COPY scripts/ ./scripts/
COPY backend/app/ ./backend/app/
COPY --from=frontend-builder /build/frontend/dist ./frontend/dist

# Ensure yt-dlp and Python binaries from venv are on PATH for runtime & seeding
ENV PATH="/app/backend/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PORT=8080

# Pre-seed Karnataka Parquet telemetry, Golden Scenarios, and Curated Precedents at build time
# Automatically falls back to --offline if external weather APIs are unreachable in build network
RUN mkdir -p /app/data/parquet && \
    if [ -f /app/scripts/seed_karnataka_data.py ]; then \
        cd /app/backend && \
        (python ../scripts/seed_karnataka_data.py || python ../scripts/seed_karnataka_data.py --offline); \
    fi

WORKDIR /app/backend
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8080/api/health >/dev/null || exit 1

CMD ["sh", "-c", "if [ ! -f /app/data/parquet/telemetry.parquet ] && [ -f /app/scripts/seed_karnataka_data.py ]; then python ../scripts/seed_karnataka_data.py --if-missing || python ../scripts/seed_karnataka_data.py --offline --if-missing; fi && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
