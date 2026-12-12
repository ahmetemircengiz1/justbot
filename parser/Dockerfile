# parser-sandbox image (ARC-010, ING-012, SEC-110). Its own image and its own user (uid 10002):
# nothing of the backend is in here, and per-user process limits count only sandbox processes.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt .
# Every wheel is verified against the hashes pinned in requirements.txt (supply chain, SEC-111).
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --require-hashes --no-deps --only-binary=:all: -r requirements.txt

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS runtime
# OCR for scanned pages (ING-021): Tesseract (Apache-2.0) with Turkish and English models,
# versions pinned; a Debian security update that moves them fails the build on purpose.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tesseract-ocr=5.3.0-2 libtesseract5=5.3.0-2 \
        tesseract-ocr-tur=1:4.1.0-2 tesseract-ocr-eng=1:4.1.0-2 tesseract-ocr-osd=1:4.1.0-2 \
    && rm -rf /var/lib/apt/lists/*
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

# Test image: the runtime image plus the test tools, so the parser suite (OCR included) runs
# against exactly the Tesseract and libraries that ship. Never deployed; compose builds `runtime`.
FROM runtime AS test
USER root
# A font with Turkish glyphs, to draw the "scanned" test pages (test image only).
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-dejavu-core=2.37-6 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements-dev.txt /tmp/requirements-dev.txt
RUN python -m venv /opt/testvenv \
    && /opt/testvenv/bin/pip install --no-cache-dir --disable-pip-version-check --require-hashes --only-binary=:all: \
        -r /tmp/requirements-dev.txt
COPY tests ./tests
COPY pytest.ini ./
USER 10002:10002
ENV PATH=/opt/testvenv/bin:$PATH
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]
