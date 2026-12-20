"""Domains an institution proves to control before they are crawled (ING-080).

An owner adds a host and publishes its token as a DNS TXT record (`justbot-verify=<token>`) or as a
meta tag on its home page. The API only records the request: the look-up runs in the worker
(`DomainVerifier`), because a URL that came from a user is never fetched by the API process. DNS is
asked over HTTPS through the ordinary outbound client, so the answer does not depend on the
worker's network and needs no resolver library.

A proof is checked again every 30 days. One that is gone lapses at once: crawling stops and the
owners are told. One that could not be checked (DNS or site down) is tried again every few hours
and lapses after about three days.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import secrets
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

import httpx
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session, unscoped_session
from app.errors import ProblemError
from app.i18n.mail import domain_lapsed_message
from app.ids import is_public_id, public_id, uuid7
from app.models import CrawlTarget, Domain, Institution, Membership, User
from app.models.domain import VERIFICATION_METHODS
from app.providers.mailer import Mailer
from app.services.audit.chain import record as audit_record
from app.services.content.bots import BotService
from app.services.crawl.fetcher import Fetcher, FetchFailed
from app.services.crawl.guard import FetchBlocked, normalize_hostname
from app.services.identity.members import TenantPrincipal

logger = logging.getLogger(__name__)

OWNER = ("owner",)
MAX_DOMAINS = 20
RECHECK_EVERY = timedelta(days=30)
RETRY_EVERY = timedelta(hours=6)
MAX_FAILURES = 12  # unreachable checks in a row before a proof lapses: three days
LOOK_EVERY = timedelta(seconds=10)
LOOK_BATCH = 20
LEASE = timedelta(minutes=5)
RECORD_PREFIX = "justbot-verify="
META_NAME = "justbot-verify"
DNS_HOST = "dns.google"
MAX_HEAD_CHARS = 200_000

Outcome = Literal["verified", "not_found", "unreachable"]
Lookup = Callable[[str, str], Awaitable[Outcome]]

_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_META = re.compile(r"<meta\b([^<>]{0,1000})>", re.IGNORECASE)
_ATTRIBUTE = re.compile(r"""([a-zA-Z-]{1,40})\s*=\s*(?:"([^"]{0,200})"|'([^']{0,200})'|([^\s"'>]{1,200}))""")
_HEAD_END = re.compile(r"</head\b|<body\b", re.IGNORECASE)


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


# --- looking at the proof -------------------------------------------------------------------


def txt_values(answer: object) -> list[str]:
    """The TXT strings of a DNS-over-HTTPS JSON answer; parts of one record are joined."""
    records = answer.get("Answer") if isinstance(answer, dict) else None
    values: list[str] = []
    for record in records if isinstance(records, list) else []:
        data = record.get("data") if isinstance(record, dict) and record.get("type") == 16 else None
        if isinstance(data, str):
            parts = re.findall(r'"([^"]*)"', data)
            values.append("".join(parts) if parts else data.strip())
    return values


def meta_tokens(page: str) -> list[str]:
    """The contents of the page's own `justbot-verify` tags: those in its head. Text a visitor can
    put on a page (a comment, a post) is in the body and proves nothing."""
    head = page[:MAX_HEAD_CHARS]
    end = _HEAD_END.search(head)
    head = _COMMENT.sub("", head[: end.start()] if end else head)
    found: list[str] = []
    for tag in _META.finditer(head):
        attributes = {m[1].lower(): html.unescape(m[2] or m[3] or m[4] or "") for m in _ATTRIBUTE.finditer(tag[1])}
        if attributes.get("name", "").strip().lower() == META_NAME:
            found.append(attributes.get("content", "").strip())
    return found


class ProofLookup:
    """Asks DNS or the home page for a token."""

    def __init__(self, client: httpx.AsyncClient, fetcher: Fetcher) -> None:
        self._client = client  # the shared outbound client; DNS_HOST is on its allowlist
        self._fetcher = fetcher

    async def __call__(self, method: str, hostname: str, token: str) -> Outcome:
        if method == "dns_txt":
            return await self._dns(hostname, token)
        return await self._meta(hostname, token)

    async def _dns(self, hostname: str, token: str) -> Outcome:
        try:
            response = await self._client.get(f"https://{DNS_HOST}/resolve", params={"name": hostname, "type": "TXT"})
            answer = response.json() if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return "unreachable"
        status = answer.get("Status") if isinstance(answer, dict) else None
        if status not in (0, 3):  # NOERROR, NXDOMAIN; anything else says nothing about the record
            return "unreachable"
        return _outcome(RECORD_PREFIX + token, txt_values(answer))

    async def _meta(self, hostname: str, token: str) -> Outcome:
        try:
            page = await self._fetcher.get(f"https://{hostname}/", hostname)
        except (FetchFailed, FetchBlocked):
            return "unreachable"
        if page.status != 200:
            return "unreachable"
        return _outcome(token, meta_tokens(page.body.decode("utf-8", "replace")))


def _outcome(expected: str, values: list[str]) -> Outcome:
    wanted = expected.encode()
    return "verified" if any(secrets.compare_digest(v.encode(), wanted) for v in values) else "not_found"


# --- the panel ------------------------------------------------------------------------------


@dataclass(frozen=True)
class DomainView:
    public_id: str
    hostname: str
    method: str
    token: str
    status: Literal["pending", "verified", "failed"]
    checking: bool
    last_error: str | None
    verified_at: datetime | None
    last_checked_at: datetime | None
    created_at: datetime


def _view(row: Domain, now: datetime) -> DomainView:
    return DomainView(
        public_id=row.public_id,
        hostname=row.hostname,
        method=row.verification_method,
        token=row.token,
        status="verified" if row.verified_at else ("failed" if row.last_error else "pending"),
        checking=row.next_check_at is not None and row.next_check_at <= now,
        last_error=row.last_error,
        verified_at=row.verified_at,
        last_checked_at=row.last_checked_at,
        created_at=row.created_at,
    )


class DomainService:
    def __init__(self, db: Database, clock: Clock) -> None:
        self._db = db
        self._clock = clock

    async def list(self, ctx: TenantPrincipal) -> list[DomainView]:
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            query = select(Domain).where(Domain.institution_id == ctx.institution_id).order_by(Domain.hostname)
            return [_view(row, self._clock()) for row in (await s.execute(query)).scalars()]

    async def add(self, ctx: TenantPrincipal, hostname: str, method: str, *, ip_hash: str | None) -> DomainView:
        host = normalize_hostname(hostname)
        if host is None or method not in VERIFICATION_METHODS:
            raise ProblemError(400, "invalid_request")
        now = self._clock()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, OWNER)
            mine = Domain.institution_id == ctx.institution_id
            count = await s.scalar(select(func.count()).select_from(Domain).where(mine))
            known = await s.scalar(select(Domain.id).where(mine, Domain.hostname == host))
            if known is not None or (count or 0) >= MAX_DOMAINS:
                raise ProblemError(409, "conflict")
            domain_id, domain_public_id = uuid7(), public_id("dom")
            await s.execute(
                insert(Domain).values(
                    id=domain_id,
                    public_id=domain_public_id,
                    institution_id=ctx.institution_id,
                    hostname=host,
                    verification_method=method,
                    token=secrets.token_urlsafe(24),
                    created_at=now,
                )
            )
            await self._audit(s, ctx, "domain.added", domain_public_id, {"hostname": host, "method": method}, ip_hash)
            row = (await s.execute(select(Domain).where(Domain.id == domain_id))).scalar_one()
            return _view(row, now)

    async def check(self, ctx: TenantPrincipal, domain: str, method: str | None) -> DomainView:
        """Ask the worker to look now; another method may be chosen while the domain is not verified."""
        now = self._clock()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, OWNER)
            row = await self._row(s, ctx, domain)
            values: dict[str, object] = {"next_check_at": now}
            if method is not None and method != row.verification_method:
                if method not in VERIFICATION_METHODS or row.verified_at is not None:
                    raise ProblemError(409, "conflict")
                values["verification_method"] = method
            await s.execute(
                update(Domain)
                .where(Domain.id == row.id, Domain.institution_id == ctx.institution_id)
                .values(**values)
                .execution_options(synchronize_session=False)
            )
            await s.refresh(row)
            return _view(row, now)

    async def remove(self, ctx: TenantPrincipal, domain: str, *, ip_hash: str | None) -> None:
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, OWNER)
            row = await self._row(s, ctx, domain)
            hostname = row.hostname
            # What it brought is removed with its targets, by an editor who sees what goes.
            used = select(CrawlTarget.id).where(
                CrawlTarget.domain_id == row.id, CrawlTarget.institution_id == ctx.institution_id
            )
            if await s.scalar(used.limit(1)) is not None:
                raise ProblemError(409, "domain_in_use")
            await s.execute(delete(Domain).where(Domain.id == row.id, Domain.institution_id == ctx.institution_id))
            await self._audit(s, ctx, "domain.removed", domain, {"hostname": hostname}, ip_hash)

    @staticmethod
    async def _row(s: AsyncSession, ctx: TenantPrincipal, domain: str) -> Domain:
        if not is_public_id(domain, "dom"):
            raise _not_found()
        query = select(Domain).where(Domain.public_id == domain, Domain.institution_id == ctx.institution_id)
        row = (await s.execute(query.with_for_update())).scalar_one_or_none()
        if row is None:
            raise _not_found()
        return row

    async def _audit(
        self, s: AsyncSession, ctx: TenantPrincipal, action: str, target: str, meta: dict[str, str], ip_hash: str | None
    ) -> None:
        await audit_record(
            s,
            institution_id=ctx.institution_id,
            actor_type="user",
            actor_id=ctx.user_public_id,
            action=action,
            target=target,
            metadata=meta,
            ip_hash=ip_hash,
        )


# --- the worker -----------------------------------------------------------------------------


class DomainVerifier:
    def __init__(self, db: Database, lookup: Callable[[str, str, str], Awaitable[Outcome]], clock: Clock, mailer: Mailer | None) -> None:
        self._db = db
        self._lookup = lookup
        self._clock = clock
        self._mailer = mailer

    async def run_once(self, limit: int = LOOK_BATCH) -> int:
        async with unscoped_session(self._db) as s:
            due = (
                await s.execute(text("SELECT institution_id, domain_id FROM domains_due(:limit)"), {"limit": limit})
            ).all()
        for institution_id, domain_id in due:
            try:
                await self.verify(institution_id, domain_id)
            except Exception as error:  # noqa: BLE001 - one domain must not stop the others
                logger.warning("domain_check_failed error=%s", type(error).__name__)
        return len(due)

    async def verify(self, institution_id: uuid.UUID, domain_id: uuid.UUID) -> Outcome | None:
        """Look at one due domain. The due time moves ahead before the look-up, so another worker
        (or a crash) does not repeat it at once; the result is written only if nothing asked for
        another look meanwhile."""
        mine = (Domain.id == domain_id, Domain.institution_id == institution_id)
        taken = self._clock() + LEASE
        async with tenant_session(self._db, institution_id) as s:
            row = (
                await s.execute(
                    select(Domain.hostname, Domain.token, Domain.verification_method, Domain.next_check_at)
                    .where(*mine)
                    .with_for_update(skip_locked=True)
                )
            ).one_or_none()
            if row is None or row.next_check_at is None or row.next_check_at > self._clock():
                return None
            await s.execute(update(Domain).where(*mine).values(next_check_at=taken))
        outcome = await self._lookup(row.verification_method, row.hostname, row.token)
        now = self._clock()
        lapsed = False
        async with tenant_session(self._db, institution_id) as s:
            state = (
                await s.execute(
                    select(Domain.verified_at, Domain.failures, Domain.next_check_at, Domain.public_id)
                    .where(*mine)
                    .with_for_update()
                )
            ).one_or_none()
            if state is None or state.next_check_at != taken:
                return None  # removed, or asked again since
            values: dict[str, object] = {"last_checked_at": now, "next_check_at": None}
            if outcome == "verified":
                values |= {"verified_at": state.verified_at or now, "last_error": None, "failures": 0, "next_check_at": now + RECHECK_EVERY}
            else:
                failures = state.failures + 1 if outcome == "unreachable" else 0
                values |= {"last_error": outcome, "failures": failures}
                if state.verified_at is not None:
                    lapsed = outcome == "not_found" or failures >= MAX_FAILURES
                    values |= {"verified_at": None, "failures": 0} if lapsed else {"next_check_at": now + RETRY_EVERY}
            await s.execute(update(Domain).where(*mine).values(**values))
            if lapsed or (outcome == "verified" and state.verified_at is None):
                await audit_record(
                    s,
                    institution_id=institution_id,
                    actor_type="system",
                    actor_id=None,
                    action="domain.lapsed" if lapsed else "domain.verified",
                    target=state.public_id,
                    metadata={"hostname": row.hostname},
                    ip_hash=None,
                )
        logger.info("domain_checked outcome=%s lapsed=%s", outcome, lapsed)
        if lapsed:
            await self._tell_owners(institution_id, row.hostname)
        return outcome

    async def _tell_owners(self, institution_id: uuid.UUID, hostname: str) -> None:
        if self._mailer is None:
            logger.warning("domain_notice_skipped reason=no_mailer")
            return
        async with tenant_session(self._db, institution_id) as s:
            owners = list(
                (
                    await s.execute(
                        select(User.email)
                        .join(Membership, Membership.user_id == User.id)
                        .where(Membership.institution_id == institution_id, Membership.role == "owner")
                    )
                ).scalars()
            )
            name = await s.scalar(select(Institution.name).where(Institution.id == institution_id))
        for owner in owners:
            try:
                await self._mailer.send(domain_lapsed_message(to=owner, institution_name=name or "-", hostname=hostname))
            except Exception as error:  # noqa: BLE001 - best effort per owner, logged without the address
                logger.error("domain_notice_failed error=%s", type(error).__name__)


async def domain_loop(verifier: DomainVerifier, *, every: timedelta = LOOK_EVERY) -> None:
    while True:
        try:
            await verifier.run_once()
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - the loop must outlive a database hiccup
            logger.warning("domain_loop_failed error=%s", type(error).__name__)
        await asyncio.sleep(every.total_seconds())
