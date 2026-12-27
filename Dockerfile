FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=epg.docker_settings TZ=Asia/Shanghai
WORKDIR /app
COPY docker/requirements.lock /tmp/requirements.txt
RUN grep -vi '^Django==' /tmp/requirements.txt > /tmp/requirements-base.txt \
    && python -m pip install --no-cache-dir --disable-pip-version-check -r /tmp/requirements-base.txt \
    && python -m pip install --no-cache-dir --disable-pip-version-check 'Django>=5.2,<5.3' \
    && python -c "import django; assert django.VERSION[:2] == (5, 2), django.get_version(); print('Django', django.get_version())" \
    && groupadd -g 10001 epg && useradd -u 10001 -g epg -m epg \
    && mkdir -p /data /app/download && chown -R epg:epg /data /app
COPY --chown=epg:epg . /app
ARG APP_VERSION=
ARG APP_REVISION=unknown
RUN APP_VERSION="$APP_VERSION" APP_REVISION="$APP_REVISION" python -c "import datetime, json, os, pathlib; version=os.environ.get('APP_VERSION','').strip(); pathlib.Path('/app/VERSION').write_text(version+'\n', encoding='utf-8') if version else None; info={'revision': os.environ['APP_REVISION'], 'built_at': datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00', 'Z')}; info.update({'version': version} if version else {}); pathlib.Path('/app/build-info.json').write_text(json.dumps(info, ensure_ascii=False), encoding='utf-8')" \
    && chown epg:epg /app/build-info.json
RUN DJANGO_SECRET_KEY=build-only-not-used-at-runtime EPG_DATABASE_PATH=:memory: python manage.py makemigrations --check --dry-run \
    && DJANGO_SECRET_KEY=build-only-not-used-at-runtime EPG_DATABASE_PATH=:memory: python manage.py test web --noinput \
    && DJANGO_SECRET_KEY=build-only-not-used-at-runtime EPG_DATABASE_PATH=:memory: python manage.py collectstatic --noinput
# Entrypoint initializes bind-mount directories and drops to UID/GID 10001.
USER root
EXPOSE 8000
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz/', timeout=4)"
ENTRYPOINT ["python", "docker/entrypoint.py"]
CMD ["all"]
