# Postgres with pgBackRest (OPS-050): the same pgvector image the base file runs, plus the backup
# tool, installed from the PGDG apt repository the base image already trusts (signed). The version
# is pinned: an update that moves it fails the build on purpose.
FROM pgvector/pgvector@sha256:cf134a767f474095eeba57e0117be8e568e011a63f33fbf252f14c9b760f8e6f
RUN apt-get update \
    && apt-get install -y --no-install-recommends pgbackrest=2.60.1-1.pgdg12+1 \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /etc/pgbackrest.conf /etc/pgbackrest/pgbackrest.conf \
    && mkdir -p /var/lib/pgbackrest && chown 999:999 /var/lib/pgbackrest && chmod 700 /var/lib/pgbackrest
# Every repository setting (type, bucket, cipher, retention) comes from PGBACKREST_* variables;
# lock and log files live in the tmpfs, and the file log is off (logs go to stderr).
ENV PGBACKREST_STANZA=justbot \
    PGBACKREST_PG1_PATH=/var/lib/postgresql/data/pgdata \
    PGBACKREST_PG1_SOCKET_PATH=/var/run/postgresql \
    PGBACKREST_LOCK_PATH=/tmp/pgbackrest \
    PGBACKREST_LOG_LEVEL_FILE=off \
    PGBACKREST_LOG_LEVEL_CONSOLE=info \
    PGBACKREST_LOG_LEVEL_STDERR=warn \
    PGBACKREST_REPO1_CIPHER_TYPE=aes-256-cbc \
    PGBACKREST_REPO1_RETENTION_FULL=4 \
    PGBACKREST_REPO1_RETENTION_DIFF=7 \
    PGBACKREST_START_FAST=y \
    PGBACKREST_COMPRESS_TYPE=zst
USER 999:999
