"""All models, imported so Alembic and tests see the full metadata."""

from app.models.api_key import ApiKey
from app.models.audit import AuditLog
from app.models.base import Base
from app.models.chat import (
    AnswerCache,
    BotVocabulary,
    Conversation,
    Feedback,
    KnowledgeGap,
    KnowledgeGapMember,
    Message,
    QueryTrace,
)
from app.models.content import Bot, BotStatusChange, Chunk, Document, DocumentVersion, GateRun, Job, Source
from app.models.collection import BotCollection, Collection
from app.models.conflict import Conflict
from app.models.crawl import CrawlPage, CrawlTarget
from app.models.domain import Domain
from app.models.identity import (
    Invite,
    Membership,
    PlatformStaff,
    RecoveryCode,
    SupportAccessGrant,
    User,
    UserSession,
)
from app.models.institution import Institution
from app.models.platform import PlatformSwitch
from app.models.schedule import ScheduledJob
from app.models.usage import UsageDaily, UsageReport
from app.models.usage import UsageDaily, UsageReport
from app.models.widget import Widget, WidgetBot

__all__ = [
    "AnswerCache",
    "ApiKey",
    "AuditLog",
    "Base",
    "Bot",
    "BotStatusChange",
    "GateRun",
    "BotVocabulary",
    "Chunk",
    "Conversation",
    "Document",
    "DocumentVersion",
    "BotCollection",
    "Collection",
    "Conflict",
    "CrawlPage",
    "CrawlTarget",
    "Domain",
    "Feedback",
    "Institution",
    "KnowledgeGap",
    "KnowledgeGapMember",
    "Invite",
    "Job",
    "Membership",
    "Message",
    "PlatformStaff",
    "PlatformSwitch",
    "QueryTrace",
    "ScheduledJob",
    "RecoveryCode",
    "Source",
    "SupportAccessGrant",
    "User",
    "UsageDaily",
    "UsageReport",
    "UserSession",
    "Widget",
    "WidgetBot",
]
