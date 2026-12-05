# AskDB API. Build from the repository root:  docker build -f api/Dockerfile .
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /srv/askdb/api

# Dependencies first, for layer caching.
COPY api/pyproject.toml ./
RUN mkdir app && touch app/__init__.py && pip install -e . && rm -rf app

COPY api/ ./
COPY databases.yaml /srv/askdb/databases.yaml
COPY data/demo/ /srv/askdb/data/demo/
COPY demo/ /srv/askdb/demo/

RUN useradd --system --uid 10001 askdb && mkdir -p /srv/askdb/data/indexes && chown -R askdb /srv/askdb/data
USER askdb

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/healthz')"
# `index` applies migrations (alembic upgrade head) and indexes every configured database;
# a target that is down is reported but does not stop the API from starting.
CMD ["sh", "-c", "python -m app.cli index || echo 'indexing incomplete, see above'; exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers"]
