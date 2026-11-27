FROM python:3.12.12-slim-bookworm AS backend
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    ALEMBIC_CONFIG_PATH=/app/alembic.ini
WORKDIR /app
# Local CPU baseline; Russian weights/catalog remain explicit read-only mounted resources.
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*
COPY apps/api/requirements.lock ./
RUN python -m pip install -r requirements.lock
COPY apps/api/pyproject.toml apps/api/alembic.ini ./
COPY apps/api/migrations ./migrations
COPY apps/api/src ./src
COPY services/recognition /opt/genealogy-ocr
COPY services/extraction /opt/genealogy-extraction
COPY services/genealogy /opt/genealogy-matching
COPY services/search /opt/genealogy-search
COPY integrations/openlist /opt/genealogy-openlist
# Resolve the declared NLP/search dependencies with the pinned base runtime.
RUN python -m pip install --no-build-isolation -c requirements.lock \
        /opt/genealogy-ocr /opt/genealogy-extraction /opt/genealogy-matching /opt/genealogy-search '/opt/genealogy-openlist[mediawiki,parsing]' . \
    && python -m pip check \
    && python -c "from genealogy_api.main import create_app; from genealogy_api.pipeline import process" \
    && useradd --create-home --uid 10001 api \
    && mkdir -p /data/files /data/results && chown api:api /data/files /data/results \
    && chmod -R a+rX /app /opt/genealogy-ocr /opt/genealogy-extraction \
        /opt/genealogy-matching /opt/genealogy-search /opt/genealogy-openlist /usr/local/lib/python3.12/site-packages
USER api
EXPOSE 8000
CMD ["uvicorn", "genealogy_api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers"]

# Explicit opt-in target: the final/default image remains the Tesseract baseline.
FROM backend AS rapidocr
USER root
# OpenCV's regular wheel needs GL/GLib; ONNX Runtime CPU needs OpenMP.
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*
# Reuse pinned RapidOCR/ORT versions from the existing recognition extra.
# Base constraints prevent changes to the API's locked runtime dependencies.
RUN python -m pip install --no-build-isolation -c /app/requirements.lock \
        '/opt/genealogy-ocr[rapidocr]' \
    && python -m pip check \
    && chmod -R a+rX /usr/local/lib/python3.12/site-packages
USER api

FROM backend AS default
