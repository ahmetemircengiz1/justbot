"""Typed application settings (ARC-040, ARC-041).

Every setting comes from the environment; `.env.example` is the canonical list.
Outside `local`, weak or placeholder secrets make startup fail.
"""

from __future__ import annotations

import re

import math
import posixpath
from collections import Counter
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


class Environment(StrEnum):
    LOCAL = "local"
    TEST = "test"
    STAGING = "staging"
    PROD = "prod"


TURNSTILE_HOST = "challenges.cloudflare.com"

SECRET_FIELDS = (
    "session_secret",
    "key_pepper",
    "totp_encryption_key",
    "widget_token_secret",
    "health_deep_token",
    "postgres_app_password",
    "redis_password",
)
PLACEHOLDER_MARKERS = ("change-me", "changeme", "secret", "password", "example", "placeholder", "dummy", "test")
MIN_SECRET_LENGTH = 32
MIN_SECRET_ENTROPY_BITS = 128.0


def check_origin(value: str) -> str:
    if not value.startswith(("https://", "http://")) or value.endswith("/"):
        raise ValueError("origin must be scheme://host[:port] without a trailing slash")
    return value


class WeakSecretError(ValueError):
    """A required secret is missing, a placeholder, or too weak for this environment."""


def secret_entropy_bits(value: str) -> float:
    """Shannon entropy of the value times its length: a crude lower bar, not a proof of strength."""
    if not value:
        return 0.0
    counts = Counter(value)
    n = len(value)
    per_char = -sum(c / n * math.log2(c / n) for c in counts.values())
    return per_char * n


def secret_problem(value: str) -> str | None:
    lowered = value.lower()
    if len(value) < MIN_SECRET_LENGTH:
        return f"shorter than {MIN_SECRET_LENGTH} characters"
    if any(marker in lowered for marker in PLACEHOLDER_MARKERS):
        return "looks like a placeholder"
    if secret_entropy_bits(value) < MIN_SECRET_ENTROPY_BITS:
        return "too little entropy"
    return None


# Cloudflare's documented test secrets (always pass, always fail, always "already spent").
TURNSTILE_TEST_SECRET_PREFIXES = ("1x0000000000000000000000000000000", "2x0000000000000000000000000000000", "3x0000000000000000000000000000000")


def turnstile_secret_problem(settings: Settings, field: str = "turnstile_secret_key") -> str | None:
    """Outside local/test the API needs a real Turnstile secret (SEC-064): not missing, not a
    placeholder, not one of Cloudflare's test secrets. The worker never gets it. `field` names
    the secret: the invisible widget's, or the interactive "always ask" widget's."""
    if settings.justbot_env in (Environment.LOCAL, Environment.TEST):
        return None
    value = getattr(settings, field).get_secret_value()
    if not value:
        return "missing"
    if any(marker in value.lower() for marker in PLACEHOLDER_MARKERS) or value.startswith(TURNSTILE_TEST_SECRET_PREFIXES):
        return "placeholder or test secret"
    return None


# Upper bound for concurrent Argon2 memory, half of the API container's 768 MiB limit.
ARGON2_MEMORY_BUDGET_KIB = 384 * 1024


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    # No default: an unset JUSTBOT_ENV must not silently mean `local` (weak-secret check skipped).
    justbot_env: Environment

    public_api_origin: str = "http://localhost:8080"
    public_chat_origin: str = "http://localhost:8081"
    public_panel_origin: str = "http://localhost:8082"

    session_secret: SecretStr = SecretStr("")
    key_pepper: SecretStr = SecretStr("")
    totp_encryption_key: SecretStr = SecretStr("")
    widget_token_secret: SecretStr = SecretStr("")
    health_deep_token: SecretStr = SecretStr("")

    # Turnstile's verify host is added only when its secret is set (`_turnstile_host_allowed`).
    outbound_allowed_hosts: list[str] = Field(default_factory=lambda: ["generativelanguage.googleapis.com"])
    outbound_timeout_seconds: float = 20.0
    outbound_max_response_bytes: int = 10 * 1024 * 1024

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    # The API and workers connect only as the RLS-bound app role (ARC-021). Owner and
    # maintenance credentials are read by migration/maintenance entry points, never here.
    postgres_host: str = "127.0.0.1"
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str = "justbot"
    postgres_app_password: SecretStr = SecretStr("")
    postgres_pool_size: int = Field(default=10, ge=1, le=200)
    postgres_max_overflow: int = Field(default=10, ge=0, le=200)
    postgres_statement_timeout_ms: int = Field(default=15_000, ge=100)

    # Redis: rate limits, quota ledger, task queue (SEC-062, SEC-065). Internal network only.
    redis_host: str = "127.0.0.1"
    redis_port: int = Field(default=6379, ge=1, le=65535)
    redis_db: int = Field(default=0, ge=0, le=15)
    redis_password: SecretStr = SecretStr("")
    redis_tls: bool = False

    # Panel login throttles (SEC-043, SEC-062). Per IP, sliding one-minute window.
    login_ip_limit_per_minute: int = Field(default=10, ge=1, le=1000)
    refresh_ip_limit_per_minute: int = Field(default=30, ge=1, le=1000)
    # Invite preview/acceptance (SEC-040): per IP, sliding one-minute window.
    invite_ip_limit_per_minute: int = Field(default=10, ge=1, le=1000)
    # Public widget config reads per client address (Spec 05 §3). Every page view of an
    # embedding site reads it, and a campus leaves through a few NAT addresses, so the bound is
    # loose: it stops a flood, not a busy campus. A shared cache in front (M11) carries the rest.
    widget_config_ip_limit_per_minute: int = Field(default=1200, ge=1, le=100_000)
    # widget.js's button theme is read on every page view of an embedding site (not on a click),
    # so a busy campus behind one NAT address reaches far more of it; its own, looser bound.
    # Over it the loader falls back to the default look rather than hide the button.
    widget_theme_ip_limit_per_minute: int = Field(default=6000, ge=1, le=100_000)
    # Widget sessions opened per client address (SEC-092). A page opens one on the visitor's
    # first click and renews it silently, so far fewer than config reads; NAT still shares it.
    widget_session_ip_limit_per_minute: int = Field(default=300, ge=1, le=100_000)
    # Chat request tiers (SEC-062): requests per sliding minute. A request is checked against
    # every tier it has an id for, widest first; the first full tier answers 429.
    # The whole platform: far above one institution's tier, so a few clients that fill their own
    # tiers cannot shut every institution out.
    # Each shared tier holds ten of the next narrower one, so one client (or one campus address)
    # filling its own tier leaves room for the others.
    rate_global_per_minute: int = Field(default=300_000, ge=1, le=10_000_000)
    rate_institution_per_minute: int = Field(default=30_000, ge=1, le=1_000_000)
    rate_bot_per_minute: int = Field(default=3000, ge=1, le=1_000_000)
    rate_widget_per_minute: int = Field(default=3000, ge=1, le=1_000_000)
    rate_api_key_per_minute: int = Field(default=120, ge=1, le=100_000)
    rate_session_per_minute: int = Field(default=10, ge=1, le=1000)
    # Per IP: a campus NAT puts many students behind one address, so 30 sessions' worth.
    rate_ip_per_minute: int = Field(default=300, ge=1, le=100_000)
    # Test console questions per panel member (Spec 05 section 6.1): each runs the full pipeline.
    rate_console_per_minute: int = Field(default=10, ge=1, le=1000)
    # End-user question allowance (SEC-060): questions per anonymous subject per sliding window.
    # The defaults are temporary until OPEN-2 is decided; a bot may set its own numbers, never
    # above the platform caps. The IP gets 20 times the subject's allowance (SEC-061).
    question_allowance: int = Field(default=10, ge=1, le=1000)
    question_window_hours: int = Field(default=6, ge=1, le=168)
    question_allowance_max: int = Field(default=50, ge=1, le=1000)
    question_window_hours_max: int = Field(default=24, ge=1, le=168)
    question_ip_factor: int = Field(default=20, ge=1, le=10_000)

    # Platform staff API (/platform/api, Spec 05 section 1): client networks allowed to reach it.
    # Empty means the gate is closed for everyone (every request answers 404).
    platform_allowed_cidrs: list[str] = Field(default_factory=list)

    # Transactional mail (Mailer port). Unset SMTP_HOST: FakeMailer in local/test,
    # no mailer elsewhere (mail-sending endpoints answer 503).
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_security: Literal["tls", "starttls", "none"] = "starttls"
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    mail_from: str = ""

    # Object store for uploaded files (SEC-070): an absolute path on a dedicated volume.
    # Unset: an in-memory store in local/test with fake providers, none elsewhere
    # (upload endpoints answer 503).
    object_store_root: str = ""

    # Ingestion jobs (ARC-011; decision record 2026-12-10-is-durumu-ve-kuyruk). A claim holds a
    # job for `job_lease_seconds` (renewed while a stage works); a job is tried at most
    # `job_max_attempts` times, retries wait `job_retry_base_seconds` doubled per attempt. The
    # worker re-enqueues jobs whose lease ran out, or that sat queued for
    # `job_idle_requeue_seconds`, every `job_recovery_interval_seconds`.
    job_lease_seconds: int = Field(default=300, ge=30, le=3600)
    job_max_attempts: int = Field(default=3, ge=1, le=10)
    job_retry_base_seconds: int = Field(default=30, ge=1, le=3600)
    job_recovery_interval_seconds: int = Field(default=30, ge=5, le=3600)
    job_idle_requeue_seconds: int = Field(default=120, ge=10, le=86_400)

    # Uploads (ING-010; decision record 2026-12-10-yukleme-ve-notlar). Per-file cap enforced while
    # the body streams; a total per institution (every stored version counts); a deadline for
    # the whole body (a slow sender cannot hold a connection open); uploads and notes per
    # user and minute.
    upload_max_file_bytes: int = Field(default=25 * 1024 * 1024, ge=1024, le=100 * 1024 * 1024)
    institution_storage_quota_bytes: int = Field(default=2 * 1024**3, ge=1024 * 1024, le=1024**4)
    upload_timeout_seconds: int = Field(default=300, ge=10, le=3600)
    upload_rate_per_minute: int = Field(default=30, ge=1, le=1000)

    # parser-sandbox (ARC-010, ING-012; decision record 2026-12-11-parser-sandbox). The worker
    # sends one document at a time over the internal `sandbox` network. The timeout is the
    # sandbox's own per-job limit (compose passes the same value to both); the worker allows a
    # transfer margin on top before it gives up on the sandbox.
    parser_host: str = "parser"
    parser_port: int = Field(default=8700, ge=1, le=65535)
    parser_timeout_seconds: int = Field(default=120, ge=1, le=3600)
    parser_max_output_bytes: int = Field(default=64 * 1024 * 1024, ge=1024, le=1024**3)
    # The sandbox refuses bigger input; an upload cap above it would accept files no job can parse.
    parser_max_input_bytes: int = Field(default=25 * 1024 * 1024, ge=1024, le=1024**3)

    @field_validator("platform_allowed_cidrs")
    @classmethod
    def _cidrs_valid(cls, value: list[str]) -> list[str]:
        import ipaddress

        networks = []
        for raw in value:
            raw = raw.strip()
            if not raw:
                continue
            networks.append(str(ipaddress.ip_network(raw, strict=True)))
        return networks

    @field_validator("object_store_root")
    @classmethod
    def _object_store_root_absolute(cls, value: str) -> str:
        value = value.strip()
        if value and not (posixpath.isabs(value) or Path(value).is_absolute()):
            raise ValueError("OBJECT_STORE_ROOT must be an absolute path")
        return value

    @model_validator(mode="after")
    def _mail_settings(self) -> Settings:
        if not self.smtp_host:
            return self
        if self.smtp_security == "none" and self.justbot_env not in (Environment.LOCAL, Environment.TEST):
            raise ValueError("SMTP_SECURITY=none is only allowed in local/test")
        sender = self.mail_from
        if not sender or "@" not in sender or len(sender) > 254 or any(
            c.isspace() or not c.isprintable() or c in '<>"' for c in sender
        ):
            raise ValueError("MAIL_FROM must be a plain address when SMTP_HOST is set")
        if any(c.isspace() or not c.isprintable() for c in self.smtp_host):
            raise ValueError("SMTP_HOST must be a hostname")
        return self

    # Argon2id (SEC-042). Floors follow the OWASP minimum (m >= 19 MiB, t >= 2). The
    # defaults were measured in the dev stack's API container; target hardware is OPEN
    # until hosting is decided (OPEN-1), see docs/perf/2026-12-07-argon2-parametreleri.md. Concurrent
    # hashes are capped so their memory stays inside the API container budget.
    argon2_time_cost: int = Field(default=3, ge=2, le=10)
    argon2_memory_kib: int = Field(default=65_536, ge=19_456, le=1_048_576)
    argon2_parallelism: int = Field(default=1, ge=1, le=8)
    argon2_max_concurrency: int = Field(default=2, ge=1, le=64)

    @model_validator(mode="after")
    def _uploads_fit_the_parser(self) -> Settings:
        if self.upload_max_file_bytes > self.parser_max_input_bytes:
            raise ValueError("UPLOAD_MAX_FILE_BYTES must not exceed PARSER_MAX_INPUT_BYTES")
        return self

    @model_validator(mode="after")
    def _argon2_memory_budget(self) -> Settings:
        if self.argon2_memory_kib * self.argon2_max_concurrency > ARGON2_MEMORY_BUDGET_KIB:
            raise ValueError("ARGON2_MEMORY_KIB * ARGON2_MAX_CONCURRENCY exceeds the API memory budget (384 MiB)")
        return self

    def redis_url(self) -> str:
        """Built from parts so the password is URL-quoted; never log the result."""
        from urllib.parse import quote

        scheme = "rediss" if self.redis_tls else "redis"
        password = self.redis_password.get_secret_value()
        auth = f":{quote(password, safe='')}@" if password else ""
        host = f"[{self.redis_host}]" if ":" in self.redis_host else self.redis_host
        return f"{scheme}://{auth}{host}:{self.redis_port}/{self.redis_db}"

    @field_validator("redis_password")
    @classmethod
    def _redis_password_charset(cls, value: SecretStr) -> SecretStr:
        """The compose/CI Redis reads the password from a redis.conf line, where whitespace,
        quotes and backslashes are syntax; refuse them instead of silently mismatching."""
        raw = value.get_secret_value()
        if any(c.isspace() or c in "\"'" or not c.isprintable() for c in raw):
            raise ValueError("REDIS_PASSWORD must not contain whitespace, quotes, backslashes or control characters")
        return value

    @field_validator("redis_host")
    @classmethod
    def _redis_host_shape(cls, value: str) -> str:
        import ipaddress
        import re as _re

        try:
            ipaddress.ip_address(value)
            return value
        except ValueError:
            pass
        if not _re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", value):
            raise ValueError("REDIS_HOST must be a hostname or an IP address")
        return value

    # Providers (ARC-001). `fake` is for local/test only; staging/prod must use real adapters.
    provider_mode: Literal["fake", "real"] = "fake"
    # `load`: the fakes for the load test (EVL-080): a paced LLM, no per-call history. Fake mode only.
    fake_profile: Literal["scripted", "load"] = "scripted"
    llm_model_id: str = ""
    embedding_model_id: str = "gemini-embedding-001"
    gemini_api_key: SecretStr = SecretStr("")
    # Cloudflare Turnstile (SEC-064): the secret verifies widget session tokens server-side;
    # without it outside local/test, widget sessions cannot open (fail closed).
    turnstile_site_key: str = ""
    turnstile_secret_key: SecretStr = SecretStr("")
    # A second Turnstile widget, interactive, for widgets a platform admin switched to "always
    # ask": its own site key and secret, so a token of the invisible widget cannot pass there.
    # Unset: such widgets open no session (fail closed).
    turnstile_always_site_key: str = ""
    turnstile_always_secret_key: SecretStr = SecretStr("")
    # ING-051: each worker's share of the provider limits (token buckets are per process).
    embedding_requests_per_minute: int = Field(default=60, ge=1, le=100_000)
    embedding_tokens_per_minute: int = Field(default=30_000, ge=1, le=100_000_000)
    embedding_batch_tokens: int = Field(default=20_000, ge=1, le=1_000_000)
    # RAG-030...RAG-034: starting values, calibrated by evaluation (Spec 06) and changed by decision record.
    search_arm_limit: int = Field(default=40, ge=5, le=200)
    search_fused_limit: int = Field(default=20, ge=1, le=100)
    search_rrf_k: int = Field(default=60, ge=1, le=1000)
    search_ef_search: int = Field(default=80, ge=10, le=1000)
    search_typo_similarity: float = Field(default=0.45, ge=0.1, le=0.95)
    search_query_embeddings_per_minute: int = Field(default=120, ge=1, le=100_000)
    search_query_embeddings_per_bot_per_minute: int = Field(default=30, ge=1, le=100_000)
    search_embedding_timeout_ms: int = Field(default=1000, ge=50, le=30_000)

    # Reranker (RAG-040...RAG-042): the internal cross-encoder service. Empty URL = no reranker,
    # the fusion order is used (rerank_skipped). The secret is checked like the others outside
    # local/test whenever a URL is set.
    reranker_url: str = ""
    reranker_secret: SecretStr = SecretStr("")
    rerank_timeout_ms: int = Field(default=400, ge=50, le=5000)
    rerank_top_k: int = Field(default=6, ge=4, le=10)

    # Answerability gate (RAG-050): below these the LLM is not called. Starting values, not yet
    # calibrated (M8 dev golden set; decision record 2026-12-13-cevaplanabilirlik). A bot may
    # override them (ARC-042).
    answerable_rerank_threshold: float = Field(default=0.1, ge=0.0, le=1.0)
    answerable_vector_threshold: float = Field(default=0.6, ge=0.0, le=1.0)

    # Question class -> pipeline (RAG-080, RAG-081): the versions of the files in
    # app/services/rag/policies. No classifier (the default until one is trained, #132): j2.
    routing_policy: str = Field(default="default-v1", pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    question_classifier: str = Field(default="", pattern=r"^([a-z0-9][a-z0-9-]{0,39})?$")

    # Routing among a widget's bots (RAG-111, RAG-112): cosine similarity of the question to a bot's
    # profile. Starting values, not yet calibrated (golden set, #132; decision record
    # 2026-12-20-coklu-bot-yonlendirme); `RouteSettings` refuses a floor above the threshold.
    route_threshold: float = Field(default=0.65, ge=0.0, le=1.0)  # tau_route
    route_margin: float = Field(default=0.05, gt=0.0, le=1.0)  # delta_route
    route_floor: float = Field(default=0.45, ge=0.0, le=1.0)  # tau_min
    route_switch_margin: float = Field(default=0.10, gt=0.0, le=1.0)  # delta_switch

    # Input guard, semantic arm (SEC-011b): cosine similarity of the question to the known attack
    # corpus. At `guard_attack_threshold` (tau_attack) a high signal (j5), from
    # `guard_attack_near` a medium one (j2 + trace flag). Starting values, calibrated on the
    # attack set in M8 (decision record 2026-12-14-giris-muhafizi).
    guard_attack_threshold: float = Field(default=0.88, ge=0.5, le=1.0)
    guard_attack_near: float = Field(default=0.8, ge=0.5, le=1.0)

    # Generation (RAG-092, RAG-093): temperature starts at the provider's recommendation (1.0).
    # Thinking starts at "minimal": thinking tokens count against max_output_tokens, so the model's
    # default level could spend the whole 300/700 budget before any answer text (decision record
    # 2026-12-13-prompt-v1-ve-gemini-llm). Fixed by evaluation (OPEN-calibration); stored in traces.
    llm_temperature: float = Field(default=1.0, ge=0.0, le=2.0)
    llm_max_output_tokens: int = Field(default=700, ge=50, le=8192)
    llm_max_output_tokens_short: int = Field(default=300, ge=50, le=8192)  # pipeline j1
    llm_thinking_level: Literal["", "minimal", "low", "medium", "high"] = "minimal"
    llm_stream_timeout_seconds: float = Field(default=30.0, ge=1.0, le=600.0)  # the whole answer stream
    # OPS-042: the provider's per-minute limits for the LLM, shared by every process through Redis
    # (services/limits/provider_rate.py). Set below the account's limits in the provider console,
    # with headroom; the routing LP reads the same values as its capacity (eval/lp).
    llm_requests_per_minute: int = Field(default=1_000, ge=1, le=1_000_000)
    llm_tokens_per_minute: int = Field(default=1_000_000, ge=1, le=1_000_000_000)
    condense_timeout_ms: int = Field(default=2000, ge=100, le=30_000)  # RAG-022: past it, the original question
    # Dates shown to users and to the model (RAG-063) are calendar days in this zone.
    # RAG-070, RAG-072: a cached answer is reused above this cosine similarity, for this long.
    semantic_cache_threshold: float = Field(default=0.95, ge=0.8, le=1.0)
    semantic_cache_ttl_days: int = Field(default=7, ge=1, le=30)
    content_timezone: str = "Europe/Istanbul"

    # Token quota ledger (SEC-063): every paid call reserves its estimate on the platform's day,
    # the institution's month (its row's monthly_token_budget, or this default when the row
    # sets none) and the bot's day (its own daily_token_budget setting, capped). Owners are
    # told once a period when a budget passes quota_warn_percent. Starting values (decision
    # record 2026-12-14-kota-defteri), set from the Gemini price list and expected traffic.
    quota_platform_daily_tokens: int = Field(default=50_000_000, ge=1, le=10_000_000_000)
    quota_institution_monthly_tokens: int = Field(default=30_000_000, ge=1, le=10_000_000_000)
    quota_bot_daily_tokens: int = Field(default=1_000_000, ge=1, le=1_000_000_000)
    quota_bot_daily_tokens_max: int = Field(default=10_000_000, ge=1, le=1_000_000_000)
    quota_warn_percent: int = Field(default=80, ge=1, le=100)
    # The panel dashboard's cost (#112): the LLM's list price, micro-dollars per million tokens.
    # 0 = not set: the dashboard shows no cost rather than a false zero.
    llm_price_input_micro_usd_per_mtok: int = Field(default=0, ge=0, le=1_000_000_000)
    llm_price_output_micro_usd_per_mtok: int = Field(default=0, ge=0, le=1_000_000_000)

    @field_validator("content_timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("CONTENT_TIMEZONE must be an IANA zone name such as Europe/Istanbul") from None
        return value

    @model_validator(mode="after")
    def _providers_match_environment(self) -> Settings:
        if self.provider_mode == "fake" and self.justbot_env not in (Environment.LOCAL, Environment.TEST):
            raise ValueError("PROVIDER_MODE=fake is only allowed in local/test")
        if self.fake_profile != "scripted" and self.provider_mode != "fake":
            raise ValueError("FAKE_PROFILE applies to PROVIDER_MODE=fake only")
        if self.provider_mode == "real":
            from app.providers.base import check_model_id

            check_model_id(self.llm_model_id)
            check_model_id(self.embedding_model_id)
            if not self.gemini_api_key.get_secret_value():
                raise ValueError("PROVIDER_MODE=real needs GEMINI_API_KEY")
        return self

    def database_url(self) -> URL:
        from app.db_roles import APP_ROLE

        return postgres_url(
            APP_ROLE,
            self.postgres_app_password.get_secret_value(),
            self.postgres_host,
            self.postgres_port,
            self.postgres_db,
        )

    @field_validator("public_api_origin", "public_chat_origin", "public_panel_origin")
    @classmethod
    def _origin_shape(cls, value: str) -> str:
        return check_origin(value)

    @field_validator("reranker_url")
    @classmethod
    def _reranker_url_is_a_bare_origin(cls, value: str) -> str:
        value = value.strip()
        if value and not re.fullmatch(r"https?://[a-z0-9][a-z0-9.-]*(:\d{1,5})?", value):
            raise ValueError("RERANKER_URL must be scheme://host[:port], nothing else")
        return value

    @field_validator("outbound_allowed_hosts")
    @classmethod
    def _hosts_lowercase(cls, value: list[str]) -> list[str]:
        return [h.strip().lower() for h in value if h.strip()]

    @field_validator("turnstile_secret_key", "turnstile_always_secret_key")
    @classmethod
    def _turnstile_secret_stripped(cls, value: SecretStr) -> SecretStr:
        """A secret read from a file or a store often ends in a newline: stripped once here, so
        the check, the allowlist and the adapter all see the same value."""
        return SecretStr(value.get_secret_value().strip())

    @model_validator(mode="after")
    def _chat_origin_canonical(self) -> Settings:
        """The session gate and CORS compare browsers' `Origin` with the chat origin's canonical
        form: a value that form refuses (a path, an underscore in the host) fails here, named,
        not later inside the app factory."""
        from app.errors import ProblemError
        from app.services.widgets.fields import canonical_origin

        outside_prod = self.justbot_env != Environment.PROD
        try:
            canonical_origin(self.public_chat_origin, allow_local_http=outside_prod, allow_any_http=outside_prod)
        except ProblemError:
            raise ValueError("PUBLIC_CHAT_ORIGIN must be a plain origin: scheme://host[:port], a DNS name or IP") from None
        return self

    @model_validator(mode="after")
    def _turnstile_widgets_distinct(self) -> Settings:
        """The "always ask" widget is a second Turnstile widget: with the invisible widget's
        key or secret, an invisible token would pass where an interactive one is required."""
        secret = self.turnstile_secret_key.get_secret_value()
        if secret and secret == self.turnstile_always_secret_key.get_secret_value():
            raise ValueError("TURNSTILE_ALWAYS_SECRET_KEY must differ from TURNSTILE_SECRET_KEY")
        if self.turnstile_site_key and self.turnstile_site_key == self.turnstile_always_site_key:
            raise ValueError("TURNSTILE_ALWAYS_SITE_KEY must differ from TURNSTILE_SITE_KEY")
        return self

    @model_validator(mode="after")
    def _turnstile_host_allowed(self) -> Settings:
        """With a Turnstile secret its verify host is always allowed, even when an older .env
        lists the outbound hosts without it (SEC-064)."""
        secrets_set = self.turnstile_secret_key.get_secret_value() or self.turnstile_always_secret_key.get_secret_value()
        if secrets_set and TURNSTILE_HOST not in self.outbound_allowed_hosts:
            self.outbound_allowed_hosts = [*self.outbound_allowed_hosts, TURNSTILE_HOST]
        return self

    @model_validator(mode="after")
    def _refuse_weak_secrets(self) -> Settings:
        if self.justbot_env in (Environment.LOCAL, Environment.TEST):
            return self
        problems = []
        for name in SECRET_FIELDS:
            problem = secret_problem(getattr(self, name).get_secret_value())
            if problem:
                problems.append(f"{name.upper()}: {problem}")
        values = [getattr(self, name).get_secret_value() for name in SECRET_FIELDS]
        if self.reranker_url:
            problem = secret_problem(self.reranker_secret.get_secret_value())
            if problem:
                problems.append(f"RERANKER_SECRET: {problem}")
            values.append(self.reranker_secret.get_secret_value())
        if len(set(values)) != len(values):
            problems.append("secrets must all be different")
        if self.justbot_env is Environment.PROD:
            for name in ("public_api_origin", "public_chat_origin", "public_panel_origin"):
                if not getattr(self, name).startswith("https://"):
                    problems.append(f"{name.upper()}: must be https in prod")
        if problems:
            raise WeakSecretError("refusing to start: " + "; ".join(problems))
        return self

    @property
    def is_production(self) -> bool:
        return self.justbot_env is Environment.PROD

    @property
    def expose_api_docs(self) -> bool:
        return self.justbot_env in (Environment.LOCAL, Environment.TEST)


class DatabaseAdminSettings(BaseSettings):
    """Credentials for migration and maintenance entry points only (manage.py, alembic/env.py).

    The API process never loads this class, so a compromised API cannot run DDL
    or cross tenants (ARC-021). Role names are fixed (app.db_roles) because the
    migrations' policies name them. Each entry point checks only the passwords
    it actually uses (`require`), so the migration job needs no runtime secrets.
    """

    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    justbot_env: Environment
    postgres_host: str = "127.0.0.1"
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str = "justbot"
    postgres_superuser: str = "postgres"
    postgres_superuser_password: SecretStr = SecretStr("")
    postgres_owner_password: SecretStr = SecretStr("")
    postgres_app_password: SecretStr = SecretStr("")
    postgres_maint_password: SecretStr = SecretStr("")
    # For links printed by operator commands (manage.py invite).
    public_panel_origin: str = "http://localhost:8082"

    @field_validator("public_panel_origin")
    @classmethod
    def _panel_origin_shape(cls, value: str) -> str:
        return check_origin(value)

    def panel_origin_for_links(self) -> str:
        """An invite link is a credential: outside local/test it must point at the real https
        panel. Checked only by the command that prints links, so the migration job needs no origin."""
        if self.justbot_env not in (Environment.LOCAL, Environment.TEST) and not self.public_panel_origin.startswith(
            "https://"
        ):
            raise WeakSecretError("PUBLIC_PANEL_ORIGIN must be set to the https panel origin outside local/test")
        return self.public_panel_origin

    def require(self, *names: str) -> DatabaseAdminSettings:
        """Fail unless the named passwords are present (and strong outside local/test)."""
        strict = self.justbot_env not in (Environment.LOCAL, Environment.TEST)
        problems = []
        for name in names:
            value = getattr(self, name).get_secret_value()
            problem = secret_problem(value) if strict else (None if value else "missing")
            if problem:
                problems.append(f"{name.upper()}: {problem}")
        if problems:
            raise WeakSecretError("refusing to run: " + "; ".join(problems))
        return self

    def maint_url(self) -> URL:
        from app.db_roles import MAINT_ROLE

        return postgres_url(
            MAINT_ROLE,
            self.postgres_maint_password.get_secret_value(),
            self.postgres_host,
            self.postgres_port,
            self.postgres_db,
        )

    def owner_url(self, database: str | None = None) -> URL:
        from app.db_roles import OWNER_ROLE

        return postgres_url(
            OWNER_ROLE,
            self.postgres_owner_password.get_secret_value(),
            self.postgres_host,
            self.postgres_port,
            database or self.postgres_db,
        )


def postgres_url(user: str, password: str, host: str, port: int, database: str) -> URL:
    """Build an asyncpg URL without string formatting, so odd characters in passwords are safe."""
    return URL.create("postgresql+asyncpg", username=user, password=password, host=host, port=port, database=database)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
