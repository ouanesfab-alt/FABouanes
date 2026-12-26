FROM python:3.11-slim AS builder

WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.11-slim

RUN apt-get update && \
    apt-get install -y --no-install-recommends libpq5 curl && \
    rm -rf /var/lib/apt/lists/* && \
    groupadd -r fabouanes && useradd -r -g fabouanes -m fabouanes

WORKDIR /app
COPY --from=builder /install /usr/local
COPY alembic/ alembic/
COPY alembic.ini .
COPY pyproject.toml .
COPY app/ app/
COPY templates/ templates/
COPY static/ static/
COPY scripts/build_css.py scripts/build_css.py
COPY scripts/check_deployment.py scripts/check_deployment.py
COPY launcher.py .

RUN python scripts/build_css.py && \
    mkdir -p /home/fabouanes/FABOuanes && \
    chown -R fabouanes:fabouanes /app /home/fabouanes/FABOuanes

USER fabouanes

ENV FAB_DATA_DIR=/home/fabouanes/FABOuanes \
    WEB_CONCURRENCY=1 \
    PYTHONUNBUFFERED=1

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

CMD ["gunicorn", "-k", "uvicorn.workers.UvicornWorker", "-w", "1", "-b", "0.0.0.0:8000", "--timeout", "120", "--access-logfile", "-", "app.main:app"]
