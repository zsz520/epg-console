FROM python:3.11-slim-bookworm@sha256:ef56ae98435cc40d8a27020b0b32a9941515acd5840f0fba34858bb34dd362d1

LABEL org.opencontainers.image.title="mxdabc EPG original archive" \
      org.opencontainers.image.source="https://github.com/mxdabc/epg" \
      org.opencontainers.image.revision="28f18b5cd7337623a0b2b26a26ec8aef78f3bd6b" \
      org.opencontainers.image.version="original-28f18b5" \
      org.opencontainers.image.licenses="BSD-3-Clause"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=docker_archive.settings TZ=Asia/Shanghai
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 epg && useradd -u 10001 -g epg -m epg \
    && mkdir -p /data
COPY requirements.txt /tmp/requirements/upstream.txt
COPY docker_archive/requirements.txt /tmp/requirements/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements/requirements.txt
COPY . /app
RUN ln -s /data/download /app/download \
    && mkdir -p /mxdyeah && ln -s /app /mxdyeah/epg \
    && DJANGO_SECRET_KEY=build-only python manage.py makemigrations web --noinput \
    && DJANGO_SECRET_KEY=build-only python manage.py collectstatic --noinput
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz/',timeout=4)"
ENTRYPOINT ["python", "-m", "docker_archive.entrypoint"]
CMD ["all"]
