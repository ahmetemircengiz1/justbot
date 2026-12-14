"""Owners' notice when a token budget passes its warning share (SEC-063)."""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select

from app.db import Database, tenant_session
from app.i18n.mail import budget_message
from app.models import Bot, Institution, Membership, User
from app.providers.mailer import Mailer
from app.services.limits.quota import Budget, QuotaScope

logger = logging.getLogger(__name__)


class OwnerBudgetNotifier:
    """Mails the institution's owners for its own budgets; the platform's day is the operators'
    concern: it is logged (an alert), never mailed to an institution."""

    def __init__(self, db: Database, mailer: Mailer, warn_percent: int) -> None:
        self._db = db
        self._mailer = mailer
        self._percent = warn_percent

    async def _recipients(self, scope: QuotaScope) -> tuple[list[str], str, str | None]:
        """The institution's owners, its name and the bot's name (of that institution only)."""
        institution_id = uuid.UUID(scope.institution_id)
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
            name = (await s.execute(select(Institution.name).where(Institution.id == institution_id))).scalar_one()
            bot_name = (
                await s.execute(
                    select(Bot.name).where(Bot.id == uuid.UUID(scope.bot_id), Bot.institution_id == institution_id)
                )
            ).scalar_one_or_none()
        return owners, name, bot_name

    async def warn(self, scope: QuotaScope, budget: Budget) -> None:
        if budget.name == "platform":
            logger.error("quota_platform_warning percent=%d", self._percent)
            return
        owners, name, bot_name = await self._recipients(scope)
        # Each owner on their own: one failing address never keeps the notice from the others
        # (the period's flag is already set; it is not sent again).
        for owner in owners:
            try:
                await self._mailer.send(
                    budget_message(
                        to=owner, budget=budget.name, institution_name=name, bot_name=bot_name or "-", percent=self._percent
                    )
                )
            except Exception as exc:  # best effort per owner; logged without the address
                logger.error("quota_notice_failed budget=%s error=%s", budget.name, type(exc).__name__)
