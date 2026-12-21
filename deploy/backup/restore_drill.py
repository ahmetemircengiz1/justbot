"""Monthly restore drill (OPS-052): the last backup restored into an empty volume, then checked.

    python deploy/backup/restore_drill.py            # on the server: the real backup store
    python deploy/backup/restore_drill.py --local    # a local proof: no store, nothing kept

Checks: the restore and recovery finish, `alembic_version` is there, every table is counted, and
20 random chunks are found again by their own embedding and by a word of their own text. The
result is printed as one line for docs/runbooks/restore-log.md. Standard library only; the drill
runs in its own compose project and removes only its own containers and volumes.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = ROOT / "deploy" / "backup"
PROJECT = "justbot-drill"
VOLUMES = (f"{PROJECT}_restore-data", f"{PROJECT}_source-data", f"{PROJECT}_repo")

# Exact row counts of every table, without knowing the tables (query_to_xml runs each count).
COUNTS = (
    "SELECT table_name, (xpath('/row/c/text()', query_to_xml("
    "format('SELECT count(*) AS c FROM public.%I', table_name), false, true, '')))[1]::text "
    "FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE' "
    "ORDER BY table_name"
)
# A chunk is searchable when its own embedding finds it (distance 0) and one of its own
# lexemes matches its text index. Exact search (no approximate index), so a sound restore never
# misses its own row; chunks without text in their index are not sampled.
CHUNKS = (
    "SET enable_indexscan = off; SET enable_bitmapscan = off; "
    "WITH s AS (SELECT id, embedding, tsv FROM chunks WHERE embedding IS NOT NULL "
    "AND length(tsv) > 0 ORDER BY random() LIMIT 20) "
    "SELECT count(*) FILTER (WHERE "
    "(SELECT c.embedding <=> s.embedding FROM chunks c WHERE c.embedding IS NOT NULL "
    "ORDER BY c.embedding <=> s.embedding LIMIT 1) < 1e-6 "
    "AND s.tsv @@ (SELECT quote_literal(w)::tsquery FROM unnest(tsvector_to_array(s.tsv)) w LIMIT 1)"
    "), count(*) FROM s"
)
# The local proof's data: chunks like the real table (an embedding and a generated text index).
SEED = """
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY);
INSERT INTO alembic_version VALUES ('drill_local');
CREATE TABLE chunks (
    id bigint PRIMARY KEY,
    text text NOT NULL,
    embedding vector(768),
    tsv tsvector GENERATED ALWAYS AS (to_tsvector('turkish'::regconfig, text)) STORED
);
CREATE INDEX ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX ON chunks USING gin (tsv);
INSERT INTO chunks (id, text, embedding)
SELECT n, 'yonetmelik madde ' || n || ' ogrenci sinav takvimi',
       (SELECT array_agg(random())::vector FROM generate_series(1, 768) WHERE n > 0)
FROM generate_series(1, {count}) AS n;
"""


def compose(files: list[str], *args: str, env: dict[str, str], check: bool = True, capture: bool = False) -> str:
    command = ["docker", "compose", "-p", PROJECT]
    # The server's settings (store, passphrase) are in the repo root's .env, not next to the files.
    if (ROOT / ".env").is_file() and "docker-compose.drill-s3.yml" in files:
        command += ["--env-file", str(ROOT / ".env")]
    for name in files:
        command += ["-f", str(HERE / name)]
    run = subprocess.run(  # noqa: S603 - fixed arguments
        [*command, *args], env=env, check=False, text=True, capture_output=capture
    )
    if check and run.returncode != 0:
        raise SystemExit(f"drill_failed step={args[0]} code={run.returncode}\n{run.stderr if capture else ''}")
    return run.stdout if capture else ""


def psql(files: list[str], service: str, sql: str, env: dict[str, str]) -> str:
    return compose(
        files, "exec", "-T", service, "psql", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "justbot",
        "-Atc", sql, env=env, capture=True,
    ).strip()


def wait_healthy(files: list[str], service: str, env: dict[str, str], timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = compose(files, "ps", "--format", "{{.Health}}", service, env=env, check=False, capture=True)
        if state.strip() == "healthy":
            return
        time.sleep(2)
    raise SystemExit(f"drill_failed step=wait service={service}")


def clean(files: list[str], env: dict[str, str]) -> None:
    """Only the drill's own containers and named volumes, by name."""
    compose(files, "--profile", "local", "down", "--remove-orphans", env=env, check=False)
    for volume in VOLUMES:
        subprocess.run(["docker", "volume", "rm", volume], check=False, capture_output=True)  # noqa: S603, S607


def seed_local(files: list[str], env: dict[str, str]) -> int:
    """A source database, a full backup, then rows written after it: those can only come back
    through the archived WAL, so the drill proves point-in-time recovery too."""
    compose(files, "--profile", "local", "up", "-d", "source", env=env)
    wait_healthy(files, "source", env, 120)
    psql(files, "source", SEED.format(count=150), env)
    compose(files, "exec", "-T", "source", "pgbackrest", "stanza-create", env=env)
    compose(files, "exec", "-T", "source", "pgbackrest", "backup", "--type=full", env=env)
    psql(
        files, "source",
        "INSERT INTO chunks (id, text, embedding) SELECT n, 'sonradan eklenen duyuru ' || n, "
        "(SELECT array_agg(random())::vector FROM generate_series(1, 768) WHERE n > 0) "
        "FROM generate_series(151, 200) AS n",
        env,
    )
    psql(files, "source", "SELECT pg_switch_wal()", env)
    compose(files, "exec", "-T", "source", "pgbackrest", "check", env=env)  # waits for the archive
    compose(files, "--profile", "local", "stop", "source", env=env)
    return 200


def deployed_image() -> str | None:
    """The postgres image of the running release (deploy/release/deploy.sh keeps it)."""
    state = Path(os.environ.get("JUSTBOT_RELEASES_DIR", "/var/lib/justbot/releases")) / "current.env"
    if not state.is_file():
        return None
    for line in state.read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition("=")
        if name == "JUSTBOT_POSTGRES_IMAGE" and value:
            return value
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--local", action="store_true", help="prove the drill locally, without a store")
    parser.add_argument("--image", help="postgres image (default: the deployed release's)")
    args = parser.parse_args()

    image = args.image or os.environ.get("JUSTBOT_POSTGRES_IMAGE") or deployed_image()
    if not image:
        image = "justbot-postgres:dev" if args.local else ""
    if not image:
        raise SystemExit("drill_failed step=image reason=no_postgres_image")
    env = dict(os.environ, JUSTBOT_POSTGRES_IMAGE=image)
    files = ["docker-compose.drill.yml"]
    if args.local:
        files.append("docker-compose.drill-local.yml")
        env["DRILL_LOCAL_PASSWORD"] = secrets.token_urlsafe(24)
        env["DRILL_LOCAL_PASSPHRASE"] = secrets.token_urlsafe(32)
    else:
        files.append("docker-compose.drill-s3.yml")

    clean(files, env)
    try:
        expected = seed_local(files, env) if args.local else None
        started = time.monotonic()
        # Into the empty volume; recovery replays the archive to its end. --archive-mode=off: the
        # restored copy never archives into the store it came from.
        compose(files, "run", "--rm", "--no-deps", "restore", "pgbackrest", "restore", "--archive-mode=off", env=env)
        compose(files, "up", "-d", "--no-deps", "restore", env=env)
        wait_healthy(files, "restore", env, 4 * 3600)
        while psql(files, "restore", "SELECT pg_is_in_recovery()", env) == "t":
            time.sleep(2)
        seconds = round(time.monotonic() - started)

        version = psql(files, "restore", "SELECT string_agg(version_num, ',') FROM alembic_version", env)
        counts = dict(line.split("|", 1) for line in psql(files, "restore", COUNTS, env).splitlines() if line)
        rows = sum(int(value) for value in counts.values())
        found, sampled = (int(x) for x in psql(files, "restore", CHUNKS, env).splitlines()[-1].split("|"))
        ok = bool(version) and sampled > 0 and found == sampled
        if expected is not None:
            ok = ok and int(counts.get("chunks", "0")) == expected
        mode = "local" if args.local else "store"
        day = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        print(
            f"| {day} | {mode} | {version} | {len(counts)} tables, {rows} rows | "
            f"{found}/{sampled} chunks | {seconds} s | {'OK' if ok else 'FAILED'} |"
        )
        return 0 if ok else 1
    finally:
        clean(files, env)


if __name__ == "__main__":
    sys.exit(main())
