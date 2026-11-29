FROM python:3.11-slim-bookworm@sha256:ef56ae98435cc40d8a27020b0b32a9941515acd5840f0fba34858bb34dd362d1

LABEL org.opencontainers.image.title="supzhang EPG laozhang archive" \
      org.opencontainers.image.source="https://github.com/supzhang/epg" \
      org.opencontainers.image.revision="66a0fd430394258d70d3522e3427af0a0e5b7eeb" \
      org.opencontainers.image.version="laozhang-66a0fd4" \
      org.opencontainers.image.description="Upstream snapshot with Docker adapter; upstream repository has no LICENSE file"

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
    && DJANGO_SECRET_KEY=build-only python manage.py makemigrations web --noinput \
    && DJANGO_SECRET_KEY=build-only python manage.py collectstatic --noinput
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz/',timeout=4)"
ENTRYPOINT ["python", "-m", "docker_archive.entrypoint"]
CMD ["all"]
