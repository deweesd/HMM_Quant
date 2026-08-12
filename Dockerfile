# ── Build stage: compile wheels for the C-extension deps ─────────────────────
FROM python:3.11-slim AS build

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip wheel --no-cache-dir --wheel-dir /wheels -r requirements.txt


# ── Runtime stage: no compiler in the shipped image ──────────────────────────
FROM python:3.11-slim

WORKDIR /app

COPY --from=build /wheels /wheels
COPY requirements.txt .
RUN pip install --no-cache-dir --no-index --find-links=/wheels -r requirements.txt \
    && rm -rf /wheels

COPY . .

# Where the disk cache lives. Mount a volume here for warm restarts; without
# one the app falls back to ephemeral temp storage and still works.
ENV CACHE_DIR=/data/cache
RUN mkdir -p /data/cache && chown -R nobody:nogroup /data
USER nobody

# Hosts inject $PORT (Render, Fly, Cloud Run, Heroku); default to 8501 locally.
ENV PORT=8501
EXPOSE 8501

CMD ["sh", "-c", "streamlit run app/dashboard.py --server.port=${PORT:-8501} --server.address=0.0.0.0 --server.headless=true"]
