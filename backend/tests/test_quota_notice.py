# covers: SEC-063
"""The owners' budget notice reads the institution's owners and names the bot."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.db import Database, tenant_session
from app.ids import public_id, uuid7
from app.models import Bot
from app.providers.fakes import FakeMailer
from app.services.limits.quota import Budget, QuotaScope
from app.services.limits.quota_notice import OwnerBudgetNotifier
from tests.test_db_identity import add_member, make_institution, make_user

pytestmark = pytest.mark.db

END = datetime(2026, 12, 15, tzinfo=UTC)


async def make_bot(db: Database, institution, name: str):
    bot = uuid7()
    async with tenant_session(db, institution) as s:
        s.add(Bot(id=bot, public_id=public_id("bot"), institution_id=institution, name=name, slug=f"b-{bot.hex[-10:]}"))
    return bot


async def test_owners_alone_are_told_about_their_budgets(app_db: Database) -> None:
    institution = await make_institution(app_db, "quota")
    owner, owner_email = await make_user(app_db, "owner")
    viewer, _ = await make_user(app_db, "viewer")
    await add_member(app_db, institution, owner, "owner")
    await add_member(app_db, institution, viewer, "viewer")
    bot = await make_bot(app_db, institution, "Öğrenci İşleri")
    mailer = FakeMailer()
    notifier = OwnerBudgetNotifier(app_db, mailer, 80)
    scope = QuotaScope(str(institution), str(bot))
    await notifier.warn(scope, Budget("bot", "k", 100, END, 80))
    await notifier.warn(scope, Budget("institution", "k2", 100, END, 80))
    assert [m.to for m in mailer.outbox] == [owner_email, owner_email]
    assert "Öğrenci İşleri" in mailer.outbox[0].text and "%80" in mailer.outbox[0].text
    assert mailer.outbox[0].tag == "budget_bot" and mailer.outbox[1].tag == "budget_institution"


async def test_the_platform_budget_is_never_mailed_to_an_institution(app_db: Database) -> None:
    institution = await make_institution(app_db, "quota")
    owner, _ = await make_user(app_db, "owner")
    await add_member(app_db, institution, owner, "owner")
    mailer = FakeMailer()
    await OwnerBudgetNotifier(app_db, mailer, 80).warn(
        QuotaScope(str(institution), str(uuid7())), Budget("platform", "k", 100, END, 80)
    )
    assert mailer.outbox == []


async def test_another_institutions_bot_is_never_named(app_db: Database) -> None:
    mine, theirs = await make_institution(app_db, "mine"), await make_institution(app_db, "theirs")
    owner, _ = await make_user(app_db, "owner")
    await add_member(app_db, mine, owner, "owner")
    foreign = await make_bot(app_db, theirs, "Gizli Bot")
    mailer = FakeMailer()
    await OwnerBudgetNotifier(app_db, mailer, 80).warn(QuotaScope(str(mine), str(foreign)), Budget("bot", "k", 1, END, 1))
    assert "Gizli Bot" not in mailer.outbox[0].text
