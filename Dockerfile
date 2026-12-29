# ==============================================================================
# MyServer Native Backend - Dockerfile (ZimaOS / CasaOS Ready)
# 100% Native & Proprietary Backup Engine for Project Algitha
# ==============================================================================

FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    MALLOC_ARENA_MAX=2 \
    MYSERVER_PORT=8080 \
    MYSERVER_DATA_DIR=/app/data \
    MYSERVER_STORAGE_DIR=/app/storage

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    tzdata \
    samba \
    samba-common-bin \
    procps \
    ffmpeg \
    libheif-examples \
    tesseract-ocr \
    tesseract-ocr-eng \
    tesseract-ocr-ind \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY Dockerfile docker-compose.yml ./
COPY app/ ./app/

RUN mkdir -p /app/data /app/storage /run/samba

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://localhost:${MYSERVER_PORT}/health/ready || curl -fsS http://localhost:${MYSERVER_PORT}/health || exit 1

EXPOSE 8080

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${MYSERVER_PORT} --timeout-keep-alive 75 --limit-concurrency 512 --proxy-headers --forwarded-allow-ips=\"${MYSERVER_FORWARDED_ALLOW_IPS:-127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16}\" --timeout-graceful-shutdown 30"]
