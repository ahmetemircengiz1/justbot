"""Identity models (Spec 01 §5.1). Mirrors migration 003; RLS and grants live there.

Secret-bearing columns (password_hash, totp_secret_enc, refresh_token_hash,
code_hash, token_hash) never leave the service layer: API schemas are explicit
Pydantic models, and a test fails if any schema names one of these fields.

`users.password_hash`, `totp_secret_enc` and `totp_last_step` are not even
SELECT-able by the app role (co-members are visible, their secrets are not);
they are deferred here so `select(User)` works, and the owner reads them via
`auth_user_secrets()`.

Lifetime checks (invites and support grants <= 72 h, sessions <= 14 days)
compare `expires_at` with `created_at`; always set both from one clock with
`lifetime(...)`, never rely on the `now()` default for `created_at`.

At most one open (unused) invite per e-mail per institution: the service
deletes an expired unused invite before inviting the same address again.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import CITEXT, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

USER_STATUSES = ("active", "disabled")
MEMBER_ROLES = ("owner", "editor", "viewer")
STAFF_ROLES = ("support", "admin")
SUPPORT_SCOPES = ("metadata", "content")
SESSION_REVOKE_REASONS = ("logout", "logout_all", "reuse_detected", "admin", "password_change", "member_removed")
SECRET_COLUMNS = frozenset({"password_hash", "totp_secret_enc", "refresh_token_hash", "code_hash", "token_hash"})


def lifetime(duration: timedelta, *, now: datetime | None = None) -> tuple[datetime, datetime]:
    """(created_at, expires_at) from one clock, for rows with a lifetime check."""
    start = now or datetime.now(UTC)
    return start, start + duration


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(_in("status", USER_STATUSES), name="status"),
        CheckConstraint(r"length(email) <= 254 AND email ~ '^[^@\s]+@[^@\s]+$'", name="email_shape"),
        CheckConstraint("failed_login_count >= 0", name="failed_login_non_negative"),
        CheckConstraint("lock_level BETWEEN 0 AND 4", name="lock_level_range"),
        CheckConstraint("totp_enabled_at IS NULL OR totp_secret_enc IS NOT NULL", name="totp_pair"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)
    email: Mapped[str] = mapped_column(CITEXT, unique=True)
    password_hash: Mapped[str] = mapped_column(Text, deferred=True, deferred_raiseload=True)
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    totp_secret_enc: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True, deferred_raiseload=True)
    totp_enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger, deferred=True, deferred_raiseload=True)
    status: Mapped[str] = mapped_column(String(16), server_default=text("'active'"))
    failed_login_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    lock_level: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("user_id", "institution_id"),
        CheckConstraint(_in("role", MEMBER_ROLES), name="role"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    institution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Invite(Base):
    __tablename__ = "invites"
    __table_args__ = (
        CheckConstraint(_in("role", MEMBER_ROLES), name="role"),
        CheckConstraint("octet_length(token_hash) = 32", name="token_hash_length"),
        CheckConstraint(
            "expires_at > created_at AND expires_at <= created_at + interval '72 hours'", name="lifetime"
        ),
        Index("uq_invites_open_per_email", "institution_id", "email", unique=True, postgresql_where=text("used_at IS NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)
    institution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="CASCADE"), index=True
    )
    email: Mapped[str] = mapped_column(CITEXT)
    role: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    invited_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserSession(Base):
    __tablename__ = "user_sessions"
    __table_args__ = (
        CheckConstraint("octet_length(refresh_token_hash) = 32", name="token_hash_length"),
        CheckConstraint(
            "expires_at > created_at AND expires_at <= created_at + interval '14 days'", name="absolute_lifetime"
        ),
        CheckConstraint(
            "revoked_reason IS NULL OR " + _in("revoked_reason", SESSION_REVOKE_REASONS), name="revoked_reason"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    family_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    family_public_id: Mapped[str] = mapped_column(String(40))
    refresh_token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_reason: Mapped[str | None] = mapped_column(String(32))
    mfa_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ip_hash: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(256))


class RecoveryCode(Base):
    __tablename__ = "recovery_codes"
    __table_args__ = (
        UniqueConstraint("user_id", "code_hash"),
        CheckConstraint("octet_length(code_hash) = 32", name="code_hash_length"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    code_hash: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PlatformStaff(Base):
    __tablename__ = "platform_staff"
    __table_args__ = (CheckConstraint(_in("role", STAFF_ROLES), name="role"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SupportAccessGrant(Base):
    __tablename__ = "support_access_grants"
    __table_args__ = (
        CheckConstraint(_in("scope", SUPPORT_SCOPES), name="scope"),
        CheckConstraint("length(reason) BETWEEN 10 AND 1000", name="reason_length"),
        CheckConstraint(
            "expires_at > created_at AND expires_at <= created_at + interval '72 hours'", name="lifetime"
        ),
        Index("ix_support_access_grants_institution_id_staff_user_id", "institution_id", "staff_user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)
    institution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="CASCADE")
    )
    # SET NULL keeps grant history when an account is erased (KVKK); the audit log keeps who/when.
    staff_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    granted_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    scope: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
