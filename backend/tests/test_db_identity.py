# covers: ARC-020, ARC-021, ARC-022, SEC-002, SEC-040, SEC-044, SEC-046, SEC-050, SEC-051
"""Identity tables (migration 003): tenant and user scoping, column grants, lookups."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError

from app.db import Database, tenant_session, unscoped_session, user_session
from app.ids import public_id, uuid7
from app.models import (
    Institution,
    Invite,
    Membership,
    PlatformStaff,
    RecoveryCode,
    SupportAccessGrant,
    User,
    UserSession,
)
from app.models.identity import lifetime

pytestmark = pytest.mark.db

NOW = datetime.now(UTC)


def _window(duration: timedelta) -> dict[str, datetime]:
    created_at, expires_at = lifetime(duration)
    return {"created_at": created_at, "expires_at": expires_at}


def _digest() -> bytes:
    return hashlib.sha256(secrets.token_bytes(32)).digest()


async def make_institution(db: Database, hint: str = "uni") -> uuid.UUID:
    iid = uuid7()
    async with tenant_session(db, iid) as s:
        s.add(Institution(id=iid, public_id=public_id("inst"), name=f"{hint} university", slug=f"{hint}-{iid.hex[-12:]}"))
    return iid


async def make_user(db: Database, hint: str = "user") -> tuple[uuid.UUID, str]:
    uid = uuid7()
    email = f"{hint}-{uid.hex[-12:]}@example.edu.tr"
    async with user_session(db, uid) as s:
        s.add(User(id=uid, public_id=public_id("usr"), email=email, password_hash="$argon2id$placeholder"))
    return uid, email


async def add_member(db: Database, institution: uuid.UUID, user: uuid.UUID, role: str = "viewer") -> None:
    async with tenant_session(db, institution) as s:
        s.add(Membership(id=uuid7(), institution_id=institution, user_id=user, role=role))


async def test_users_are_invisible_without_scope(app_db: Database) -> None:
    await make_user(app_db)
    async with unscoped_session(app_db) as s:
        assert (await s.execute(select(User))).all() == []


async def test_user_sees_self_and_members_of_current_institution_only(app_db: Database) -> None:
    a = await make_institution(app_db, "a")
    b = await make_institution(app_db, "b")
    me, _ = await make_user(app_db, "me")
    colleague, _ = await make_user(app_db, "colleague")
    stranger, _ = await make_user(app_db, "stranger")
    await add_member(app_db, a, me, "owner")
    await add_member(app_db, a, colleague)
    await add_member(app_db, b, stranger)

    async with user_session(app_db, me) as s:
        assert set((await s.scalars(select(User.id))).all()) == {me}
    async with tenant_session(app_db, a, user_id=me) as s:
        assert set((await s.scalars(select(User.id))).all()) == {me, colleague}
    async with tenant_session(app_db, b, user_id=me) as s:
        # Not a member of b, but still sees own row; b's member list is b's business.
        assert set((await s.scalars(select(User.id))).all()) == {me, stranger}


async def test_user_insert_must_match_session_user(app_db: Database) -> None:
    me = uuid7()
    with pytest.raises(DBAPIError, match="row-level security"):
        async with user_session(app_db, me) as s:
            s.add(User(id=uuid7(), public_id=public_id("usr"), email=f"x-{me.hex[-8:]}@example.edu.tr", password_hash="h"))


async def test_user_cannot_update_identity_columns_or_other_users(app_db: Database) -> None:
    me, _ = await make_user(app_db, "me")
    other, _ = await make_user(app_db, "other")
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with user_session(app_db, me) as s:
            await s.execute(update(User).where(User.id == me).values(email="new@example.edu.tr"))
    async with user_session(app_db, me) as s:
        result = await s.execute(update(User).where(User.id == other).values(password_hash="pwned"))
        assert result.rowcount == 0
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with user_session(app_db, me) as s:
            await s.execute(text("DELETE FROM users WHERE id = :id"), {"id": me})


async def test_memberships_are_tenant_scoped_but_users_list_their_own(app_db: Database) -> None:
    a = await make_institution(app_db, "a")
    b = await make_institution(app_db, "b")
    me, _ = await make_user(app_db, "me")
    other, _ = await make_user(app_db, "other")
    await add_member(app_db, a, me, "owner")
    await add_member(app_db, b, me, "viewer")
    await add_member(app_db, b, other, "owner")

    async with unscoped_session(app_db) as s:
        assert (await s.execute(select(Membership))).all() == []
    async with user_session(app_db, me) as s:
        rows = (await s.execute(select(Membership.institution_id, Membership.user_id))).all()
        assert set(rows) == {(a, me), (b, me)}
    async with tenant_session(app_db, a) as s:
        assert {m.user_id for m in (await s.scalars(select(Membership))).all()} == {me}


async def test_membership_cannot_be_written_into_another_tenant(app_db: Database) -> None:
    a = await make_institution(app_db, "a")
    b = await make_institution(app_db, "b")
    me, _ = await make_user(app_db)
    with pytest.raises(DBAPIError, match="row-level security"):
        async with tenant_session(app_db, a) as s:
            s.add(Membership(id=uuid7(), institution_id=b, user_id=me, role="owner"))
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with tenant_session(app_db, a) as s:
            await s.execute(text("UPDATE memberships SET user_id = gen_random_uuid()"))


async def test_invites_scoped_lifetime_and_single_open_invite(app_db: Database) -> None:
    a = await make_institution(app_db, "a")
    b = await make_institution(app_db, "b")
    email = f"new-{a.hex[-8:]}@example.edu.tr"

    def invite(inst: uuid.UUID, hours: float = 72) -> Invite:
        return Invite(
            id=uuid7(), public_id=public_id("inv"), institution_id=inst, email=email, role="editor",
            token_hash=_digest(), **_window(timedelta(hours=hours)),
        )

    async with tenant_session(app_db, a) as s:
        s.add(invite(a))
    async with tenant_session(app_db, b) as s:
        assert (await s.execute(select(Invite))).all() == []
        s.add(invite(b))  # the same e-mail may be invited by another institution
    with pytest.raises(IntegrityError, match="uq_invites_open_per_email"):
        async with tenant_session(app_db, a) as s:
            s.add(invite(a))
    with pytest.raises(IntegrityError, match="ck_invites_lifetime"):
        async with tenant_session(app_db, a) as s:
            s.add(invite(a, hours=72.01))


async def test_sessions_and_recovery_codes_belong_to_their_user(app_db: Database) -> None:
    me, _ = await make_user(app_db, "me")
    other, _ = await make_user(app_db, "other")
    family = uuid7()
    async with user_session(app_db, me) as s:
        s.add(UserSession(
            id=uuid7(), user_id=me, family_id=family, family_public_id=public_id("ses"),
            refresh_token_hash=_digest(), **_window(timedelta(days=14)),
        ))
        s.add(RecoveryCode(id=uuid7(), user_id=me, code_hash=_digest()))
    async with user_session(app_db, other) as s:
        assert (await s.execute(select(UserSession))).all() == []
        assert (await s.execute(select(RecoveryCode))).all() == []
    with pytest.raises(DBAPIError, match="row-level security"):
        async with user_session(app_db, other) as s:
            s.add(RecoveryCode(id=uuid7(), user_id=me, code_hash=_digest()))
    with pytest.raises(IntegrityError, match="ck_user_sessions_absolute_lifetime"):
        async with user_session(app_db, me) as s:
            s.add(UserSession(
                id=uuid7(), user_id=me, family_id=family, family_public_id=public_id("ses"),
                refresh_token_hash=_digest(), **_window(timedelta(days=15)),
            ))
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with user_session(app_db, me) as s:
            await s.execute(text("UPDATE user_sessions SET refresh_token_hash = refresh_token_hash"))


async def test_platform_staff_is_read_only_and_self_only_for_app(app_db: Database, maint_db: Database) -> None:
    me, _ = await make_user(app_db, "staff")
    other, _ = await make_user(app_db, "staff2")
    async with unscoped_session(maint_db) as s:
        s.add(PlatformStaff(user_id=me, role="support"))
        s.add(PlatformStaff(user_id=other, role="admin"))
    async with user_session(app_db, me) as s:
        assert [(r.user_id, r.role) for r in (await s.scalars(select(PlatformStaff))).all()] == [(me, "support")]
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with user_session(app_db, me) as s:
            await s.execute(text("UPDATE platform_staff SET role = 'admin'"))
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with user_session(app_db, me) as s:
            s.add(PlatformStaff(user_id=uuid7(), role="admin"))


async def test_support_grants_are_tenant_scoped_and_at_most_72_hours(app_db: Database) -> None:
    a = await make_institution(app_db, "a")
    b = await make_institution(app_db, "b")
    owner, _ = await make_user(app_db, "owner")
    staff, _ = await make_user(app_db, "staff")

    def grant(hours: float) -> SupportAccessGrant:
        return SupportAccessGrant(
            id=uuid7(), public_id=public_id("sag"), institution_id=a, staff_user_id=staff, granted_by=owner,
            scope="metadata", reason="investigating a reported answer", **_window(timedelta(hours=hours)),
        )

    async with tenant_session(app_db, a) as s:
        s.add(grant(72))
    async with tenant_session(app_db, b) as s:
        assert (await s.execute(select(SupportAccessGrant))).all() == []
    with pytest.raises(IntegrityError, match="ck_support_access_grants_lifetime"):
        async with tenant_session(app_db, a) as s:
            s.add(grant(73))
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with tenant_session(app_db, a) as s:
            await s.execute(text("UPDATE support_access_grants SET expires_at = expires_at + interval '1 day'"))


async def test_auth_lookup_user_returns_only_login_fields(app_db: Database) -> None:
    uid, email = await make_user(app_db, "Login")
    async with unscoped_session(app_db) as s:
        result = await s.execute(text("SELECT * FROM auth_lookup_user(:e)"), {"e": email.upper()})
        rows = result.mappings().all()
        missing = (await s.execute(text("SELECT * FROM auth_lookup_user(:e)"), {"e": "nobody@example.edu.tr"})).all()
    assert len(rows) == 1 and rows[0]["user_id"] == uid
    assert set(rows[0].keys()) == {"user_id", "password_hash", "status", "email_verified", "locked_until", "totp_enabled"}
    assert missing == []


async def test_public_functions_pin_search_path_and_definers_are_known(app_db: Database) -> None:
    """Every function we own pins search_path; the SECURITY DEFINER set is an explicit allowlist."""
    async with unscoped_session(app_db) as s:
        rows = (
            await s.execute(
                text(
                    """
                    SELECT p.proname, p.proconfig, p.prosecdef
                      FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                     WHERE n.nspname = 'public'
                       AND NOT EXISTS (SELECT 1 FROM pg_depend d
                                        WHERE d.objid = p.oid AND d.deptype = 'e')
                    """
                )
            )
        ).all()
    assert rows
    for name, config, _ in rows:
        assert config == ["search_path=pg_catalog, public, pg_temp"], name
    assert {name for name, _, definer in rows if definer} == {
        "auth_lookup_user",
        "auth_user_secrets",
        "auth_lookup_refresh",
        "auth_lookup_invite",
        "auth_consume_totp_step",
        "support_staff_lookup",
        "support_staff_email",
        "jobs_due",
        "api_key_lookup",  # ids of an unrevoked key of an active institution by key hash (migration 025)
        "domains_due",  # ids of domains whose check is due (migration 026)
        "collection_changed",  # content versions of bots reading a collection, platform tenant only (029)
        "crawl_due",  # ids of crawl targets that are due (migration 027)
        "expired_announcements",  # ids of bots with announcements past their date (migration 027)
        "stale_bot_profiles",
        "usage_institutions",  # ids of active and suspended institutions, no tenant only (migration 031)
        "stale_vocabularies",
        "purge_answer_cache",  # deletes expired cache rows only (migration 014)
        "purge_expired_identity",  # sessions and invites 30 days past expiry, no tenant only (migration 032)
        "ended_institutions_due",  # ids of ended institutions past their export window, no tenant only (033)
        "widget_lookup_public",  # active widget of an active institution by public id (migration 017)
        "widget_lookup_key",  # the same by publishable key hash (migration 017)
        "cap_conversation_retention",  # lowers the tenant's expiries to its stored period (migration 021)
        "knowledge_gap_backlog",  # names institutions with unclustered gap answers, ids only (migration 022)
    }


def test_api_schemas_never_name_secret_columns() -> None:
    from app.config import Environment, Settings
    from app.main import create_app
    from app.models.identity import SECRET_COLUMNS
    from tests.conftest import make_strong_secrets

    doc = create_app(Settings(justbot_env=Environment.TEST, **make_strong_secrets())).openapi()
    names: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            props = node.get("properties")
            if isinstance(props, dict):
                names.update(props)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(doc)
    walk([p for item in doc.get("paths", {}).values() for op in item.values() for p in op.get("parameters", [])])
    params = {p.get("name") for item in doc.get("paths", {}).values() for op in item.values() for p in op.get("parameters", [])}
    assert not (names | params) & SECRET_COLUMNS


async def test_co_members_are_visible_but_their_secrets_are_not(app_db: Database) -> None:
    a = await make_institution(app_db, "a")
    me, _ = await make_user(app_db, "me")
    colleague, _ = await make_user(app_db, "colleague")
    await add_member(app_db, a, me, "owner")
    await add_member(app_db, a, colleague)
    async with tenant_session(app_db, a, user_id=me) as s:
        assert len((await s.scalars(select(User))).all()) == 2  # deferred secrets: entity select works
    for column in ("password_hash", "totp_secret_enc", "totp_last_step"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with tenant_session(app_db, a, user_id=me) as s:
                await s.execute(text(f"SELECT {column} FROM users WHERE id = :id"), {"id": colleague})
    async with tenant_session(app_db, a, user_id=me) as s:
        rows = (await s.execute(text("SELECT * FROM auth_user_secrets()"))).mappings().all()
    assert len(rows) == 1 and rows[0]["password_hash"] == "$argon2id$placeholder"
    async with unscoped_session(app_db) as s:
        assert (await s.execute(text("SELECT * FROM auth_user_secrets()"))).all() == []


async def test_tenant_session_never_mixes_in_own_memberships_elsewhere(app_db: Database) -> None:
    """Regression: a user owning A and viewing B must not count as an owner inside B."""
    a = await make_institution(app_db, "a")
    b = await make_institution(app_db, "b")
    me, _ = await make_user(app_db, "me")
    real_owner, _ = await make_user(app_db, "owner")
    await add_member(app_db, a, me, "owner")
    await add_member(app_db, b, me, "viewer")
    await add_member(app_db, b, real_owner, "owner")
    async with tenant_session(app_db, b, user_id=me) as s:
        owners = (await s.scalars(select(Membership.user_id).where(Membership.role == "owner"))).all()
        institutions = set((await s.scalars(select(Membership.institution_id))).all())
    assert owners == [real_owner]
    assert institutions == {b}


async def test_token_lookups_work_before_any_scope_is_known(app_db: Database) -> None:
    a = await make_institution(app_db, "a")
    me, _ = await make_user(app_db, "me")
    refresh, invite_hash, family = _digest(), _digest(), uuid7()
    async with user_session(app_db, me) as s:
        s.add(UserSession(
            id=uuid7(), user_id=me, family_id=family, family_public_id=public_id("ses"),
            refresh_token_hash=refresh, **_window(timedelta(days=14)),
        ))
    async with tenant_session(app_db, a) as s:
        s.add(Invite(
            id=uuid7(), public_id=public_id("inv"), institution_id=a, email=f"n-{a.hex[-8:]}@example.edu.tr",
            role="viewer", token_hash=invite_hash, **_window(timedelta(hours=72)),
        ))
    async with unscoped_session(app_db) as s:
        found = (await s.execute(text("SELECT * FROM auth_lookup_refresh(:h)"), {"h": refresh})).mappings().one()
        inv = (await s.execute(text("SELECT * FROM auth_lookup_invite(:h)"), {"h": invite_hash})).mappings().one()
        none = (await s.execute(text("SELECT * FROM auth_lookup_refresh(:h)"), {"h": _digest()})).all()
    assert (found["user_id"], found["family_id"]) == (me, family)
    assert inv["institution_id"] == a and inv["role"] == "viewer"
    assert none == []


async def test_full_lifetime_from_one_clock_is_accepted_and_db_default_is_not_relied_on(app_db: Database) -> None:
    me, _ = await make_user(app_db, "me")
    async with user_session(app_db, me) as s:
        s.add(UserSession(
            id=uuid7(), user_id=me, family_id=uuid7(), family_public_id=public_id("ses"),
            refresh_token_hash=_digest(), **_window(timedelta(days=14)),
        ))


async def test_expired_invite_is_deleted_before_reinviting(app_db: Database) -> None:
    a = await make_institution(app_db, "a")
    email = f"again-{a.hex[-8:]}@example.edu.tr"
    old = datetime.now(UTC) - timedelta(hours=80)
    async with tenant_session(app_db, a) as s:
        s.add(Invite(
            id=uuid7(), public_id=public_id("inv"), institution_id=a, email=email, role="viewer",
            token_hash=_digest(), created_at=old, expires_at=old + timedelta(hours=72),
        ))
    async with tenant_session(app_db, a) as s:
        await s.execute(
            text("DELETE FROM invites WHERE email = :e AND used_at IS NULL AND expires_at < now()"), {"e": email}
        )
        s.add(Invite(
            id=uuid7(), public_id=public_id("inv"), institution_id=a, email=email, role="viewer",
            token_hash=_digest(), **_window(timedelta(hours=72)),
        ))


async def test_user_with_support_grant_history_can_be_erased(app_db: Database, maint_db: Database) -> None:
    a = await make_institution(app_db, "a")
    owner, _ = await make_user(app_db, "owner")
    staff, _ = await make_user(app_db, "staff")
    async with tenant_session(app_db, a) as s:
        s.add(SupportAccessGrant(
            id=uuid7(), public_id=public_id("sag"), institution_id=a, staff_user_id=staff, granted_by=owner,
            scope="metadata", reason="investigating a reported answer", **_window(timedelta(hours=24)),
        ))
    async with unscoped_session(maint_db) as s:
        await s.execute(text("DELETE FROM users WHERE id = :id"), {"id": owner})
    async with tenant_session(app_db, a) as s:
        grant = (await s.scalars(select(SupportAccessGrant))).one()
    assert grant.granted_by is None and grant.staff_user_id == staff
