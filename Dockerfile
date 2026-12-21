FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    PORT=8000

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY static ./static

# The detector (YOLOX-s, Apache-2.0) is downloaded at build time and checked against its SHA-256.
# The sample clip (Pexels licence) is downloaded too, and analysed once so the sample shows results at once.
# Build with --build-arg SAMPLE=0 to leave it out.
ARG SAMPLE=1
RUN python -m app.get_model \
 && if [ "$SAMPLE" = "1" ]; then python -m app.get_sample && python -m app.precompute; fi

# Run as a normal user (uid 1000, which hosts such as Hugging Face Spaces expect). Uploads and results live in /data
# and are deleted after VIDEO_TTL_HOURS. Live camera addresses stay off unless LIVE_STREAMS=1.
RUN useradd --create-home --uid 1000 appuser && mkdir -p /data && chown appuser /data
USER appuser
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/api/health', timeout=4)"

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
