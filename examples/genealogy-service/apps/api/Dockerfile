FROM python:3.12.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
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
RUN python -m pip install --no-deps --no-build-isolation /opt/genealogy-ocr /opt/genealogy-extraction /opt/genealogy-matching
RUN python -m pip install --no-deps --no-build-isolation . \
    && useradd --create-home --uid 10001 api \
    && mkdir -p /data/files /data/results && chown api:api /data/files /data/results
USER api
EXPOSE 8000
CMD ["uvicorn", "genealogy_api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers"]
