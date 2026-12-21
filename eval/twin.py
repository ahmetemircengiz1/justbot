"""Mark a draft bot as another bot's fixed 512-token twin, for a DOE run's chunking factor at
-1 (Spec 06 section 8, EVL-064; #168).

    python -m eval.twin --institution <uuid> --twin <slug> --of <slug>

The twin is a bot a person created in the panel and left in draft. Marking sets its settings
`chunking_strategy: fixed` and `eval_twin_of: <slug>`; only then are the same files uploaded to
it, so ingestion chunks them fixed (the strategy is read when a file is chunked). A run checks
that the twin is still a draft and holds the same files (eval/pipeline_wiring.py). Everything is
read and written in the institution's own scope (RLS), through `DATABASE_URL`.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, select, update

from app.models import Bot, Document
from app.services.content.ingest import STRATEGY_SETTING, strategy_of

from eval import levels
from eval.run import RunError

OK, REFUSED = 0, 2


async def mark(db: Any, institution_id: uuid.UUID, twin_slug: str, of_slug: str) -> uuid.UUID:
    """The twin's id, once marked. Refused: the same bot, a bot not found, a twin that is not a
    draft or already holds documents, or an original that is itself a twin or chunked fixed."""
    from app.db import tenant_session

    if twin_slug == of_slug:
        raise RunError("a bot cannot be its own twin")
    async with tenant_session(db, institution_id) as s:
        rows = (
            await s.execute(
                select(Bot.id, Bot.slug, Bot.status, Bot.settings).where(
                    Bot.institution_id == institution_id, Bot.slug.in_([twin_slug, of_slug])
                )
            )
        ).all()
        found = {row.slug: row for row in rows}
        if twin_slug not in found or of_slug not in found:
            raise RunError("both bots must exist in the institution")
        twin, original = found[twin_slug], found[of_slug]
        original_settings = original.settings if isinstance(original.settings, dict) else {}
        if levels.TWIN_SETTING in original_settings or strategy_of(original_settings) != levels.STRUCTURED:
            raise RunError(f"{of_slug!r} is not chunked by article: it cannot be a DOE run's +1 level")
        if twin.status != "draft":
            raise RunError(f"{twin_slug!r} is not a draft: a twin never answers anyone")
        held = (await s.execute(select(func.count()).select_from(Document).where(Document.bot_id == twin.id))).scalar_one()
        if held:
            raise RunError(f"{twin_slug!r} already holds documents: they were chunked without the twin's strategy")
        settings = dict(twin.settings) if isinstance(twin.settings, dict) else {}
        settings.update({STRATEGY_SETTING: levels.FIXED, levels.TWIN_SETTING: of_slug})
        await s.execute(
            update(Bot).where(Bot.id == twin.id, Bot.institution_id == institution_id).values(settings=settings)
        )
    return twin.id


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.twin", description=__doc__.split("\n\n")[0])
    parser.add_argument("--institution", type=uuid.UUID, required=True)
    parser.add_argument("--twin", required=True, help="the draft bot's slug")
    parser.add_argument("--of", required=True, help="the slug of the bot it copies")
    args = parser.parse_args(argv)

    async def run() -> uuid.UUID:
        from app.config import Settings
        from app.db import create_database

        db = create_database(Settings().database_url(), pool_size=1, max_overflow=0, application_name="justbot-eval-twin")
        try:
            return await mark(db, args.institution, args.twin, args.of)
        finally:
            await db.dispose()

    try:
        asyncio.run(run())
    except RunError as exc:
        print(exc, file=sys.stderr)
        return REFUSED
    print(f"{args.twin} is the fixed twin of {args.of}: upload the same files to it now")
    return OK


if __name__ == "__main__":
    raise SystemExit(main())
