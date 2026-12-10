# Backend image: api, worker and migrate all run this image with different commands (OPS-001).
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt .
# Every wheel is verified against the hashes pinned in requirements.txt (supply chain, SEC-111).
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --require-hashes --no-deps --only-binary=:all: -r requirements.txt

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
RUN groupadd --system --gid 10001 justbot \
    && useradd --system --uid 10001 --gid justbot --no-create-home --shell /usr/sbin/nologin justbot
COPY --from=build /opt/venv /opt/venv
WORKDIR /app
COPY alembic.ini manage.py migration_helpers.py ./
COPY alembic ./alembic
COPY app ./app
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
# Uploaded files live on a dedicated volume mounted here; the runtime user owns only this
# directory (a fresh named volume copies its owner and mode).
RUN mkdir -p /var/lib/justbot/objects \n    && chown 10001:10001 /var/lib/justbot/objects \n    && chmod 700 /var/lib/justbot/objects
# Code is owned by root and read-only for the runtime user.
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "--factory", "app.main:create_app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--no-access-log"]
