# platform-training-server: one image, two processes
#   media-api    -> uvicorn app.main:app (default CMD)
#   media-worker -> python -m app.worker (ffmpeg transcoding)
FROM python:3.12-slim

LABEL maintainer=luis122448

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/data

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app

# Non-root; the uid owns the files written to the NFS volume (nginx reads them world-readable).
RUN groupadd --system --gid 10001 media \
    && useradd --system --uid 10001 --gid media --home-dir /app --shell /usr/sbin/nologin media \
    && mkdir -p /data && chown media:media /data
USER 10001:10001

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--timeout-keep-alive", "75", "--no-server-header"]
