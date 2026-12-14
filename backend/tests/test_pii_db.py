# covers: SEC-030
"""The institution's student-number format (migration 016): the table refuses what the service would."""

from __future__ import annotations

import asyncpg
import pytest

from app.ids import public_id, uuid7
from app.services.privacy.pii import compile_student_format

pytestmark = pytest.mark.db

GOOD = ["########", "AA####-##", "20##.####", "#" * 32]
BAD = ["###", "####", "AA####", "(#+)+", "#" * 33, "####\\d", "####*", "AAAAAAAA", "#### ####", ""]


@pytest.mark.parametrize("spec", GOOD + BAD)
async def test_the_table_and_the_service_agree(superuser_conn, spec: str) -> None:
    try:
        compile_student_format(spec)
        service_ok = True
    except ValueError:
        service_ok = False
    iid = uuid7()
    insert = "INSERT INTO institutions (id, public_id, name, slug, student_number_format) VALUES ($1, $2, 'U', $3, $4)"
    try:
        await superuser_conn.execute(insert, iid, public_id("inst"), f"u-{iid.hex[-12:]}", spec)
        table_ok = True
    except asyncpg.CheckViolationError:
        table_ok = False
    finally:
        await superuser_conn.execute("DELETE FROM institutions WHERE id = $1", iid)
    assert service_ok == table_ok == (spec in GOOD)


async def test_no_format_is_allowed(superuser_conn) -> None:
    iid = uuid7()
    await superuser_conn.execute(
        "INSERT INTO institutions (id, public_id, name, slug) VALUES ($1, $2, 'U', $3)", iid, public_id("inst"), f"u-{iid.hex[-12:]}"
    )
    assert await superuser_conn.fetchval("SELECT student_number_format FROM institutions WHERE id = $1", iid) is None
    await superuser_conn.execute("DELETE FROM institutions WHERE id = $1", iid)
