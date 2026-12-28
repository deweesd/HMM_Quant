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

# Disk cache location. On Railway a volume is mounted at /data.
#
# The container runs as root on purpose. Railway mounts volumes owned by root,
# and Streamlit writes a machine-id file under $HOME at session start. Running
# as `nobody` (HOME=/nonexistent) broke both: every session logged a
# PermissionError and every cache write failed, so the pipeline recomputed on
# each load. See the 2026-12-28 deploy logs.
ENV CACHE_DIR=/data/cache
RUN mkdir -p /data/cache

# One BLAS/OpenMP thread. The HMM works on 3x3 covariance matrices, where
# threading only adds overhead: locally 1 thread is ~22% faster than the
# default. On a shared host that reports many cores but grants a fraction of
# them, the default thread count oversubscribes the CPU far worse.
ENV OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 \
    PYTHONUNBUFFERED=1

# Port is hardcoded, not read from $PORT. Railway injects PORT=8080 by default
# while the custom domains target 8501; honouring $PORT took the site down on
# 2026-12-28 (and earlier, see commit 42b9cd9). If you ever change this, change
# the domain's target port in Railway -> Settings -> Networking to match.
EXPOSE 8501

CMD ["streamlit", "run", "app/dashboard.py", \
     "--server.port=8501", \
     "--server.address=0.0.0.0", \
     "--server.headless=true", \
     "--browser.gatherUsageStats=false"]
