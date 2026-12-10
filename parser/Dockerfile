# parser-sandbox image (ARC-010, ING-012, SEC-110). Its own image and its own user (uid 10002):
# nothing of the backend is in here, and per-user process limits count only sandbox processes.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt .
# Every wheel is verified against the hashes pinned in requirements.txt (supply chain, SEC-111).
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --require-hashes --no-deps --only-binary=:all: -r requirements.txt

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
RUN groupadd --system --gid 10002 parser \
    && useradd --system --uid 10002 --gid parser --no-create-home --shell /usr/sbin/nologin parser
COPY --from=build /opt/venv /opt/venv
WORKDIR /app
# Code is owned by root and read-only for the runtime user.
COPY app ./app
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER 10002:10002
EXPOSE 8700
CMD ["python", "-E", "-s", "-B", "-m", "app.server"]
