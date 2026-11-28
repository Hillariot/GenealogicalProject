FROM python:3.12.12-slim-bookworm AS ocr-runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    ALEMBIC_CONFIG_PATH=/app/alembic.ini
COPY apps/api/requirements.lock apps/api/requirements-rapidocr.lock /opt/locks/
COPY apps/api/install-ocr.sh /opt/install-ocr.sh
COPY services/recognition /opt/genealogy-ocr
ARG OCR_COMPONENTS=none
RUN python -m pip install --only-binary=:all: -c /opt/locks/requirements.lock setuptools wheel \
    && sh /opt/install-ocr.sh "$OCR_COMPONENTS"
ENTRYPOINT ["python", "-m", "genealogy_ocr"]
CMD ["--help"]

FROM ocr-runtime AS backend
WORKDIR /app
# Install the API runtime separately from OCR-only Python dependencies.
RUN python -m pip install --only-binary=:all: -r /opt/locks/requirements.lock
COPY apps/api/pyproject.toml apps/api/alembic.ini ./
COPY apps/api/migrations ./migrations
COPY apps/api/src ./src
COPY services/extraction /opt/genealogy-extraction
COPY services/genealogy /opt/genealogy-matching
COPY services/search /opt/genealogy-search
COPY integrations/openlist /opt/genealogy-openlist
# The extraction package installs only its lightweight client and DTOs.
RUN python -m pip install --no-build-isolation --only-binary=:all: -c /opt/locks/requirements.lock \
        /opt/genealogy-extraction /opt/genealogy-matching /opt/genealogy-search '/opt/genealogy-openlist[mediawiki,parsing]' . \
    && python -m pip check \
    && python -c "from genealogy_api.main import create_app; from genealogy_api.pipeline import process" \
    && useradd --create-home --uid 10001 api \
    && mkdir -p /data/files /data/results && chown api:api /data/files /data/results \
    && chmod -R a+rX /app /opt/genealogy-ocr /opt/genealogy-extraction \
        /opt/genealogy-matching /opt/genealogy-search /opt/genealogy-openlist /usr/local/lib/python3.12/site-packages
USER api
EXPOSE 8000
ENTRYPOINT []
CMD ["uvicorn", "genealogy_api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers"]

# Compatibility for releases using BACKEND_TARGET=rapidocr and either CPU profile.
FROM backend AS rapidocr
USER root
RUN sh /opt/install-ocr.sh rapidocr,tesseract
USER api

FROM backend AS default
