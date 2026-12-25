# covers: ING-080, SEC-002
"""Domain verification: the owner's endpoints and the worker's look-up (#152)."""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.providers.fakes import FakeMailer
from app.services import http as outbound
from app.services.crawl.domains import META_NAME, DomainVerifier, ProofLookup, meta_tokens, txt_values
from app.services.crawl.fetcher import Fetcher
from tests.test_members import join, new_institution, req
from tests.test_ssrf_guard import streamed
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    assert_problem,
    clock,
    http,
    panel_app,
)

pytestmark = [pytest.mark.db, pytest.mark.redis]


async def setup(panel_app, http, clock, conn):
    iid, pid = await new_institution(conn)
    return iid, pid, await join(panel_app, http, clock, conn, iid, "owner")


async def add(http, pid, owner, host="okul.edu.tr", method="dns_txt"):
    return await req(http, "POST", f"/{pid}/domains", owner, {"hostname": host, "method": method})


def verifier(panel_app, outcomes: list[str], mailer=None):
    async def lookup(method: str, host: str, token: str) -> str:
        return outcomes.pop(0)

    return DomainVerifier(panel_app.state.db, lookup, panel_app.state.clock, mailer)


async def listed(http, pid, owner) -> dict:
    return (await req(http, "GET", f"/{pid}/domains", owner)).json()["items"][0]


async def test_an_owner_adds_a_domain_and_gets_the_record_to_publish(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner = await setup(panel_app, http, clock, superuser_conn)
    added = await add(http, pid, owner, " OKUL.edu.tr. ")
    assert added.status_code == 201
    body = added.json()
    assert (body["hostname"], body["status"], body["checking"]) == ("okul.edu.tr", "pending", False)
    assert body["record"].startswith("justbot-verify=")
    assert_problem(await add(http, pid, owner), 409)
    for bad in ("127.0.0.1", "localhost", "https://okul.edu.tr", "okul", "okul.edu.tr/yol", "okul.local", "a b.com", "*.okul.edu.tr"):
        assert_problem(await add(http, pid, owner, bad), 400)
    meta = (await add(http, pid, owner, "www.okul.edu.tr", "meta")).json()
    assert meta["record"].startswith(f'<meta name="{META_NAME}" content="')
    editor = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    assert_problem(await add(http, pid, editor, "x.edu.tr"), 403)


async def test_the_worker_verifies_what_was_asked_and_looks_again_in_thirty_days(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner = await setup(panel_app, http, clock, superuser_conn)
    domain = (await add(http, pid, owner)).json()["id"]
    work = verifier(panel_app, ["not_found", "verified"])
    assert await work.run_once() == 0  # nothing asked yet
    assert (await req(http, "POST", f"/{pid}/domains/{domain}/check", owner, {})).json()["checking"] is True
    await work.run_once()
    seen = await listed(http, pid, owner)
    assert (seen["status"], seen["last_error"], seen["checking"]) == ("failed", "not_found", False)
    await req(http, "POST", f"/{pid}/domains/{domain}/check", owner, {"method": "meta"})
    await work.run_once()
    seen = await listed(http, pid, owner)
    assert (seen["status"], seen["method"], seen["last_error"]) == ("verified", "meta", None)
    due = await superuser_conn.fetchval("SELECT next_check_at FROM domains WHERE institution_id = $1", iid)
    assert due == clock() + timedelta(days=30)
    assert_problem(await req(http, "POST", f"/{pid}/domains/{domain}/check", owner, {"method": "dns_txt"}), 409)


async def test_a_proof_that_is_gone_lapses_at_once_and_owners_are_told(panel_app, http, clock, superuser_conn) -> None:
    _, pid, owner = await setup(panel_app, http, clock, superuser_conn)
    domain = (await add(http, pid, owner)).json()["id"]
    mailer = FakeMailer()
    work = verifier(panel_app, ["verified", "not_found"], mailer)
    for _ in range(2):
        await req(http, "POST", f"/{pid}/domains/{domain}/check", owner, {})
        await work.run_once()
    assert (await listed(http, pid, owner))["status"] == "failed"
    assert len(mailer.outbox) == 1 and "okul.edu.tr" in mailer.outbox[0].text


async def test_an_unreachable_site_keeps_its_proof_for_three_days(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner = await setup(panel_app, http, clock, superuser_conn)
    await add(http, pid, owner)
    domain_id = await superuser_conn.fetchval("SELECT id FROM domains WHERE institution_id = $1", iid)
    mailer = FakeMailer()
    work = verifier(panel_app, ["verified"] + ["unreachable"] * 12, mailer)
    for n in range(13):
        await superuser_conn.execute("UPDATE domains SET next_check_at = $2 WHERE id = $1", domain_id, clock())
        await work.verify(iid, domain_id)
        assert (await listed(http, pid, owner))["status"] == ("verified" if n < 12 else "failed")
    assert len(mailer.outbox) == 1


async def test_a_request_made_during_the_look_up_is_not_lost(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner = await setup(panel_app, http, clock, superuser_conn)
    domain = (await add(http, pid, owner)).json()["id"]
    domain_id = await superuser_conn.fetchval("SELECT id FROM domains WHERE institution_id = $1", iid)

    async def lookup(method: str, host: str, token: str) -> str:
        await req(http, "POST", f"/{pid}/domains/{domain}/check", owner, {"method": "meta"})
        return "not_found"

    await req(http, "POST", f"/{pid}/domains/{domain}/check", owner, {})
    work = DomainVerifier(panel_app.state.db, lookup, panel_app.state.clock, None)
    assert await work.verify(iid, domain_id) is None
    seen = await listed(http, pid, owner)
    assert (seen["checking"], seen["method"]) == (True, "meta")


async def test_removing_a_domain_is_the_owners(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner = await setup(panel_app, http, clock, superuser_conn)
    domain = (await add(http, pid, owner)).json()["id"]
    editor = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    assert_problem(await req(http, "DELETE", f"/{pid}/domains/{domain}", editor), 403)
    assert (await req(http, "DELETE", f"/{pid}/domains/{domain}", owner)).status_code == 204
    assert_problem(await req(http, "DELETE", f"/{pid}/domains/{domain}", owner), 404)


# --- the look-up itself ----------------------------------------------------------------------


def lookup_over(dns=None, page=None) -> ProofLookup:
    async def resolve(host: str, port: int) -> list[str]:
        return ["93.184.216.34"]

    client = outbound.build_client(["dns.google"], 5, 100_000, httpx.MockTransport(dns or (lambda r: httpx.Response(500))))
    fetcher = Fetcher(outbound.build_crawl_client(httpx.MockTransport(lambda r: streamed(page(r) if page else httpx.Response(500)))), resolve)
    return ProofLookup(client, fetcher)


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, {"Status": 0, "Answer": [{"type": 16, "data": '"v=spf1 -all"'}, {"type": 16, "data": '"justbot-ver" "ify=tok"'}]}, "verified"),
        (200, {"Status": 0, "Answer": [{"type": 16, "data": "justbot-verify=tok2"}]}, "not_found"),
        (200, {"Status": 0, "Answer": [{"type": 5, "data": "justbot-verify=tok"}]}, "not_found"),
        (200, {"Status": 3}, "not_found"),
        (200, {"Status": 2}, "unreachable"),
        (200, [], "unreachable"),
        (503, {}, "unreachable"),
    ],
)
async def test_dns_answers(status, body, expected) -> None:
    assert await lookup_over(dns=lambda r: httpx.Response(status, json=body))("dns_txt", "okul.edu.tr", "tok") == expected


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        ('<head><meta name="justbot-verify" content="tok"></head>', "verified"),
        ("<head><META content='tok' NAME='justbot-verify' /></head>", "verified"),
        ('<head><!-- <meta name="justbot-verify" content="tok"> --></head>', "not_found"),
        ('<head></head><body><meta name="justbot-verify" content="tok"></body>', "not_found"),
        ('<head><meta name="description" content="tok"></head>', "not_found"),
    ],
)
async def test_only_the_heads_own_tag_counts(page, expected) -> None:
    assert await lookup_over(page=lambda r: httpx.Response(200, html=page))("meta", "okul.edu.tr", "tok") == expected


@given(st.recursive(st.none() | st.integers() | st.text(max_size=20), lambda c: st.lists(c, max_size=4) | st.dictionaries(st.sampled_from(["Answer", "type", "data"]), c, max_size=3), max_leaves=12))
def test_any_dns_json_is_read_without_an_error(answer) -> None:
    assert all(isinstance(v, str) for v in txt_values(answer))


@given(st.text(max_size=300), st.text(alphabet=st.characters(categories=("L", "N")), min_size=1, max_size=40))
def test_a_page_never_breaks_the_reader_and_a_body_proves_nothing(noise, token) -> None:
    meta_tokens(noise)
    assert token not in meta_tokens(f'<head></head><body>{noise}<meta name="{META_NAME}" content="{token}">')
