# reranker image (RAG-040, Spec 01 section 2): local cross-encoder, internal network only.
# Stages: `deps` (runtime wheels), `test` (code + tests, no model: CI), `convert` (official weights
# -> ONNX int8, build time only, needs the network once) and `runtime` (deps + code + model).
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS deps
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt .
# Every wheel is checked against the hashes in requirements.txt (supply chain, SEC-111).
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --require-hashes --no-deps --only-binary=:all: -r requirements.txt

FROM deps AS test
COPY requirements-dev.txt .
RUN /opt/venv/bin/pip install --require-hashes --no-deps --only-binary=:all: -r requirements-dev.txt
WORKDIR /app
COPY app ./app
COPY tests ./tests
COPY pytest.ini .
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS convert
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 HF_HUB_DISABLE_TELEMETRY=1
WORKDIR /build
COPY requirements-convert.txt .
# torch "+cpu" wheels live only on the PyTorch index; every file is still pinned by its hash.
RUN python -m venv /opt/convert \
    && /opt/convert/bin/pip install --require-hashes --no-deps --only-binary=:all: \
        --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple \
        -r requirements-convert.txt
COPY convert/convert.py .
# Downloads the pinned revision, verifies the hashes, exports, quantizes and checks int8 vs fp32.
RUN /opt/convert/bin/python convert.py /build/out

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS runtime
RUN groupadd --system --gid 10003 reranker \
    && useradd --system --uid 10003 --gid reranker --no-create-home --shell /usr/sbin/nologin reranker
COPY --from=deps /opt/venv /opt/venv
# Model and code are owned by root and read-only for the runtime user.
COPY --from=convert /build/out/model /opt/model
WORKDIR /app
COPY app ./app
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10003:10003
# The shipped libraries must reproduce the conversion's scores, or there is no image.
RUN python -E -s -B -m app.selfcheck /opt/model
EXPOSE 8800
CMD ["python", "-E", "-s", "-B", "-m", "app.server"]
