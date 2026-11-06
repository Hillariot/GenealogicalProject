FROM python:3.12.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.lock ./
RUN python -m pip install -r requirements.lock
COPY pyproject.toml alembic.ini ./
COPY migrations ./migrations
COPY src ./src
RUN python -m pip install --no-deps --no-build-isolation . \
    && useradd --create-home --uid 10001 api \
    && mkdir -p /data/files && chown api:api /data/files
USER api
EXPOSE 8000
CMD ["uvicorn", "genealogy_api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers"]
