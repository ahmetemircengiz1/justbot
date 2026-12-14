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

    async def warn(self, scope: QuotaScope, budget: Budget) -> None:
        if budget.name == "platform":
            logger.error("quota_platform_warning percent=%d", self._percent)
            return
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
        for owner in owners:
            await self._mailer.send(
                budget_message(
                    to=owner, budget=budget.name, institution_name=name, bot_name=bot_name or "-", percent=self._percent
                )
            )
