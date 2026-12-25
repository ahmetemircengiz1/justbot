# covers: ARC-020, ARC-021, ARC-022, ARC-023, ARC-024, SEC-002
"""Tenant isolation, end to end and in the database (Spec 01 ARC-020...024 acceptance).

Two institutions, each with marked canary data: members, open invites, signed-in sessions,
a support grant and audit entries. Then:

- HTTP: every operation of the OpenAPI schema is driven from institution A's owner (and from
  a staff member holding a grant on A only). Reads with A's identifiers, and with every
  string query parameter set to each of B's identifiers, never return any of B's markers;
  every operation whose path carries one of B's identifiers is a 404 and changes nothing of
  B's (full rows compared). New operations join by themselves; a new path parameter fails
  the scan until a canary of its kind is added to PATH_PARAMS.
  Scope: identifiers in the path and the query string. An operation that takes another
  object's identifier in its JSON body must carry its own isolation test for that field
  (decision record 2026-12-08-kiraci-izolasyon-testi).
- Database: every table with an `institution_id` column (found in the catalog, so new tables
  join too) has forced RLS, shows zero rows to a session without a tenant and none of B's
  rows to a session scoped to A.
- The scans themselves are mutation-checked: a leaking policy and a skipped membership check
  each turn them red.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import timedelta

import pytest
from sqlalchemy import text

from app.db import tenant_session, unscoped_session
from tests.content_seed import public, seed_content
from tests.openapi_strategies import operations
from tests.test_members import Member, join, req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    CSRF,
    FrozenClock,
    clock,
    cookies,
    http,
    panel_app,
)
from tests.test_platform_invites import Staff, gate_open, make_staff  # noqa: F401  (fixture)

pytestmark = [pytest.mark.db, pytest.mark.redis]

# Path parameter -> which canary identifier stands in for it.
PATH_PARAMS = {
    "institution_id": "institution",
    "member_id": "member",
    "invite_id": "invite",
    "grant_id": "grant",
    "session_id": "session",
    "bot_id": "bot",
    "job_id": "job",
    "document_id": "document",
    "widget_id": "widget",
    "conversation_id": "conversation",
    "gap_id": "gap",
    "run_id": "run",
    "key_id": "key",
    "domain_id": "domain",
    "target_id": "target",
    "conflict_id": "conflict",
    "collection_id": "collection",
    "source_id": "source",
    # Not secret on their own: the foreign bot and document around them make the path foreign.
    "version_no": "version",
    "ordinal": "ordinal",
}
STATE_CHANGING = ("POST", "PUT", "PATCH", "DELETE")
# Public by design, not tenant-scoped: a widget's config is meant for anyone holding its id, and
# sessions need the publishable key (test_widgets.py and test_widget_sessions.py cover them).
# The chat calls take a widget session token, not a member's: their rows are the session's own
# subject's (another subject's, widget's or institution's are 404 in test_chat_messages.py and
# test_chat_helpers.py). Their tables stay in the RLS catalog scan (forced RLS, no foreign rows);
# the HTTP snapshot below does not read them.
# The institution API (/v1/bots/, /v1/jobs/) takes a secret key, not a member's session: a key of
# another institution gets 404 in test_push.py and test_api_keys.py.
# The hosted page (/w/) is the same page for anyone holding a widget's id: it serves no data, only
# the widget's frame policy (test_hosted_page.py). widget.js and its button theme (/widget/) are
# the same file for all and a widget's color for its own allowed sites (test_widget_loader.py).
PUBLIC_PREFIXES = ("/v1/widget/", "/v1/chat/", "/v1/bots/", "/v1/jobs/", "/w/", "/widget/")
# The panel's static shell and its built files (/admin, /admin/{page}, /admin/assets/): the same
# page for everyone, no data; everything it shows comes from /admin/api (test_panel_page.py).
PUBLIC_PAGES = frozenset({"/admin", "/admin/{page}", "/admin/assets/{name}"})


@dataclass
class Tenant:
    iid: uuid.UUID
    ids: dict[str, str]  # canary identifiers by kind (public ids)
    owner: Member
    markers: set[str] = field(default_factory=set)  # strings that must never reach the other tenant
    data_markers: set[str] = field(default_factory=set)  # its data only (not its name, slug, id)
    target: str = ""


async def make_tenant(panel_app, http, clock, superuser_conn, label: str, grant_to: list[Staff]) -> Tenant:
    tag = f"canary{label}{uuid.uuid4().hex[:10]}"
    iid = uuid.uuid4()
    pid = "inst_" + uuid.uuid4().hex[:22]
    await superuser_conn.execute(
        "INSERT INTO institutions (id, public_id, name, slug, status, allowed_email_domains) VALUES ($1, $2, $3, $4, 'active', $5)",
        iid, pid, f"{tag} Universitesi", tag.lower(), [f"{tag.lower()}.edu.tr"],
    )
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    viewer = await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    invite_email = f"invitee-{tag.lower()}@{tag.lower()}.edu.tr"
    invited = await req(http, "POST", f"/{pid}/invites", owner, {"email": invite_email, "role": "editor"})
    assert invited.status_code == 201, invited.text
    # A second row in each list, so every list pages (and its cursors can be replayed).
    second_email = f"second-{tag.lower()}@{tag.lower()}.edu.tr"
    assert (await req(http, "POST", f"/{pid}/invites", owner, {"email": second_email, "role": "viewer"})).status_code == 201
    session = await superuser_conn.fetchval(
        "SELECT family_public_id FROM user_sessions WHERE user_id = $1 AND revoked_at IS NULL AND rotated_at IS NULL ORDER BY created_at DESC LIMIT 1",
        owner.user_id,
    )
    await superuser_conn.execute(
        "INSERT INTO audit_log (id, institution_id, actor_type, actor_id, action, target, metadata)"
        " VALUES ($1, $2, 'user', $3, 'member.role_changed', $4, $5::jsonb)",
        uuid.uuid4(), iid, viewer.public_id, f"{tag}-target", json.dumps({"marker": tag}),
    )
    content = await seed_content(superuser_conn, iid, tag)
    await seed_content(superuser_conn, iid, f"{tag}second")  # a second bot, so the bot lists page too
    # Two flagged chunks, so the review queue lists the tenant's text (it carries the tag) and pages.
    await superuser_conn.execute(
        "UPDATE chunks SET is_active = false, review_status = 'pending', flags = '{instruction}' WHERE id = $1", content.chunk
    )
    await superuser_conn.execute(
        "INSERT INTO chunks (id, institution_id, bot_id, document_version_id, ordinal, text, text_folded, token_count,"
        " content_sha, tier, flags, review_status) SELECT gen_random_uuid(), institution_id, bot_id, document_version_id, 1,"
        " text, text_folded, token_count, content_sha, tier, '{repetition}', 'pending' FROM chunks WHERE id = $1",
        content.chunk,
    )
    # A second document of the bot (carrying the tag), so the document list pages too.
    await superuser_conn.execute(
        "INSERT INTO documents (id, public_id, institution_id, source_id, bot_id, title, content_type)"
        " SELECT gen_random_uuid(), $2, institution_id, source_id, bot_id, title || ' 2', content_type FROM documents WHERE id = $1",
        content.document, public("doc"),
    )
    # A manual status change whose reason carries the tag (#107).
    await superuser_conn.execute(
        "INSERT INTO bot_status_changes (id, institution_id, bot_id, status, reason, content_version, actor_id)"
        " SELECT gen_random_uuid(), institution_id, id, 'paused', $2, 0, 'usr_canary' FROM bots WHERE public_id = $1",
        content.bot_public, f"reason {tag}",
    )
    # A publish gate run whose items carry the tag (#131), on its gate job.
    gate_job, gate_public = uuid.uuid4(), public("gate")
    await superuser_conn.execute(
        "INSERT INTO jobs (id, public_id, institution_id, bot_id, kind) SELECT $2, $3, institution_id, id, 'gate'"
        " FROM bots WHERE public_id = $1",
        content.bot_public, gate_job, public("job"),
    )
    await superuser_conn.execute(
        "INSERT INTO gate_runs (id, public_id, institution_id, bot_id, job_id, content_version, gate_version,"
        " estimate_tokens, items, created_by) SELECT gen_random_uuid(), $2, institution_id, id, $3, 0, 1, 0, $4::jsonb,"
        " 'usr_canary' FROM bots WHERE public_id = $1",
        content.bot_public, gate_public, gate_job, json.dumps([{"question": f"question {tag}"}]),
    )
    # Two widgets (the list pages), each offering the bot; names and origins carry the tag.
    widget_ids = []
    for n in range(2):
        widget_uuid, widget_public = uuid.uuid4(), public("wdg")
        await superuser_conn.execute(
            "INSERT INTO widgets (id, public_id, institution_id, name, allowed_origins, key_prefix, key_hash)"
            " VALUES ($1, $2, $3, $4, $5, 'pk_test_xxxx', $6)",
            widget_uuid, widget_public, iid, f"{tag} widget {n}", [f"https://{tag.lower()}-{n}.edu.tr"], uuid.uuid4().bytes * 2,
        )
        await superuser_conn.execute(
            "INSERT INTO widget_bots (widget_id, institution_id, bot_id, position)"
            " SELECT $1, $2, id, 0 FROM bots WHERE public_id = $3",
            widget_uuid, iid, content.bot_public,
        )
        widget_ids.append(widget_public)
    # Two secret API keys (the list pages), named with the tag (#149).
    key_ids = [public("key"), public("key")]
    for n, key_public in enumerate(key_ids):
        await superuser_conn.execute(
            "INSERT INTO api_keys (id, public_id, institution_id, name, key_prefix, key_hash, scopes, expires_at, created_by)"
            " VALUES ($1, $2, $3, $4, 'sk_test_xxxx', $5, '{chat}', $6, 'usr_canary')",
            uuid.uuid4(), key_public, iid, f"{tag} key {n}", uuid.uuid4().bytes * 2, FrozenClock().now + timedelta(days=365),
        )
    # A domain, its host named with the tag (#152).
    domain_public = public("dom")
    await superuser_conn.execute(
        "INSERT INTO domains (id, public_id, institution_id, hostname, verification_method, token)"
        " VALUES ($1, $2, $3, $4, 'dns_txt', $5)",
        uuid.uuid4(), domain_public, iid, re.sub("[^a-z0-9]", "-", tag.lower()) + ".edu.tr", f"{tag}-token",
    )
    # A crawl target of that domain, its name and start URL carrying the tag (#153).
    target_public, crawl_source = public("crw"), uuid.uuid4()
    await superuser_conn.execute(
        "INSERT INTO sources (id, public_id, institution_id, bot_id, kind, tier, title, status)"
        " VALUES ($1, $2, $3, $4, 'crawl_section', 3, $5, 'pending')",
        crawl_source, public("src"), iid, content.bot, f"{tag} crawl",
    )
    await superuser_conn.execute(
        "INSERT INTO crawl_targets (id, public_id, institution_id, bot_id, domain_id, source_id, name, start_urls, max_pages)"
        " SELECT $1, $2, $3, $4, id, $5, $6, $7, 10 FROM domains WHERE public_id = $8",
        uuid.uuid4(), target_public, iid, content.bot, crawl_source, f"{tag} target",
        [f"https://{re.sub('[^a-z0-9]', '-', tag.lower())}.edu.tr/{tag}"], domain_public,
    )
    await superuser_conn.execute(
        "INSERT INTO crawl_pages (id, institution_id, target_id, url, content_hash)"
        " SELECT $1, $2, id, $3, $4 FROM crawl_targets WHERE public_id = $5",
        uuid.uuid4(), iid, f"https://{tag.lower()}.edu.tr/{tag}/page", "0" * 64, target_public,
    )
    # Conflicts between two searchable chunks of the seed's version (#154); the seed's own chunk
    # waits for review, so it is not listed.
    pair = (uuid.uuid4(), uuid.uuid4())
    for ordinal, chunk_id in enumerate(pair, 1000):
        await superuser_conn.execute(
            "INSERT INTO chunks (id, institution_id, bot_id, document_version_id, ordinal, heading_path, context_header,"
            " text, text_folded, token_count, content_sha, tier, is_active)"
            " SELECT $1, institution_id, bot_id, document_version_id, $4, heading_path, context_header, $2, lower($2),"
            " token_count, content_sha, tier, true FROM chunks WHERE id = $3",
            chunk_id, f"{tag} passage {ordinal}", content.chunk, ordinal,
        )
    conflict_public = public("cfl")
    low, high = sorted(pair)
    await superuser_conn.execute(
        "INSERT INTO conflicts (id, public_id, institution_id, bot_id, chunk_a, chunk_b, kind, topic, value_a, value_b)"
        " VALUES ($1, $2, $3, $4, $5, $6, 'date', 'kayit', $7, $8)",
        uuid.uuid4(), conflict_public, iid, content.bot, low, high, f"{tag}-a"[:64], f"{tag}-b"[:64],
    )
    await superuser_conn.execute(  # a second one, so the list pages too
        "INSERT INTO conflicts (id, public_id, institution_id, bot_id, chunk_a, chunk_b, kind, topic, value_a, value_b)"
        " VALUES ($1, $2, $3, $4, $5, $6, 'amount', 'ucret', $7, $8)",
        uuid.uuid4(), public("cfl"), iid, content.bot, low, high, f"{tag}-c"[:64], f"{tag}-d"[:64],
    )
    # A platform collection the tenant's bot reads (#155): the platform's rows (the catalogue is
    # shared, so they carry no tenant marker), the tenant's switch.
    collection_source = uuid.uuid4()
    await superuser_conn.execute(
        "INSERT INTO sources (id, public_id, institution_id, bot_id, kind, tier, title, status)"
        " VALUES ($1, $2, '00000000-0000-7000-8000-000000000001', NULL, 'file', 1, $3, 'active')",
        collection_source, public("src"), "Shared collection",
    )
    collection_public = public("col")
    await superuser_conn.execute(
        "INSERT INTO collections (id, public_id, key, name, official_url, source_id) VALUES ($1, $2, $3, $4, $5, $6)",
        uuid.uuid4(), collection_public, f"c-{uuid.uuid4().hex[:20]}", "Shared collection", "https://example.org/law", collection_source,
    )
    await superuser_conn.execute(
        "INSERT INTO bot_collections (institution_id, bot_id, collection_id) SELECT $1, $2, id FROM collections WHERE public_id = $3",
        iid, content.bot, collection_public,
    )
    # Usage of the frozen clock's day (its bot's name carries the tag) and a month's summary marker.
    await superuser_conn.execute(
        "INSERT INTO usage_daily (institution_id, bot_id, day, questions, tokens_in, cost_micro_usd)"
        " VALUES ($1, $2, DATE '2026-12-07', 3, 30, 3)",
        iid, content.bot,
    )
    await superuser_conn.execute("INSERT INTO usage_reports (institution_id, period) VALUES ($1, '2026-11')", iid)
    # The seed's conversation (its question carries the tag) and a second one, so the list pages too.
    conversation = await superuser_conn.fetchval("SELECT public_id FROM conversations WHERE id = $1", content.conversation)
    await superuser_conn.execute(
        "INSERT INTO conversations (id, public_id, institution_id, bot_id, channel, anon_subject_hash, expires_at)"
        " SELECT gen_random_uuid(), $2, institution_id, bot_id, channel, anon_subject_hash, expires_at FROM conversations WHERE id = $1",
        content.conversation, public("cnv"),
    )
    # A second message (the answer, carrying the tag), so the conversation's messages page too.
    cited = f"{tag} canary title"
    # Dated on the app's frozen clock and citing a tagged title, so the dashboard counts it.
    answer = uuid.uuid4()
    await superuser_conn.execute(
        "INSERT INTO messages (id, public_id, conversation_id, institution_id, bot_id, role, text_masked, citations, created_at)"
        " SELECT $6, $2, conversation_id, institution_id, bot_id, 'assistant', $3, $4::jsonb, $5"
        " FROM messages WHERE id = $1",
        content.message, public("msg"), f"{tag} canary answer", json.dumps([{"title": cited}]),
        FrozenClock().now - timedelta(hours=1), answer,
    )
    # A knowledge gap (#114) holding that answer and the tagged question before it.
    gap_uuid, gap_public = uuid.uuid4(), public("gap")
    await superuser_conn.execute(
        "INSERT INTO knowledge_gaps (id, public_id, institution_id, bot_id, embedding_model)"
        " VALUES ($1, $2, $3, $4, 'fake-embedding-1')",
        gap_uuid, gap_public, iid, content.bot,
    )
    await superuser_conn.execute(
        "INSERT INTO knowledge_gap_members (answer_message_id, question_message_id, gap_id, institution_id, bot_id, embedding,"
        " created_at) VALUES ($1, $2, $3, $4, $5, $6::vector, $7)",
        answer, content.message, gap_uuid, iid, content.bot, "[" + ",".join(["1"] + ["0"] * 767) + "]",
        FrozenClock().now - timedelta(hours=1),
    )
    source_public = await superuser_conn.fetchval(
        "SELECT s.public_id FROM sources s JOIN documents d ON d.source_id = s.id WHERE d.id = $1", content.document
    )
    ids = {"conversation": conversation, "widget": widget_ids[0], "institution": pid, "member": viewer.public_id, "invite": invited.json()["id"], "session": session, "bot": content.bot_public, "job": content.job_public, "document": content.document_public, "version": "1", "ordinal": "0", "gap": gap_public, "run": gate_public, "key": key_ids[0], "domain": domain_public, "source": source_public, "target": target_public, "conflict": conflict_public, "collection": collection_public}
    tenant = Tenant(iid, ids, owner)
    for staff in grant_to:
        granted = await req(
            http, "POST", f"/{pid}/support-grants", owner,
            {"staff_email": staff.email, "scope": "metadata", "hours": 4, "reason": "Isolation canary grant."},
        )
        assert granted.status_code == 201, granted.text
        ids.setdefault("grant", granted.json()["id"])
    tenant.target = f"{tag}-target"
    # Data: what only members (or staff under a grant) may read.
    tenant.data_markers = {owner.email, viewer.email, invite_email, second_email, tenant.target, ids["member"], ids["invite"], ids["grant"], ids["session"], ids["bot"], ids["job"], ids["document"], ids["conversation"], ids["gap"], ids["run"], cited, *widget_ids, f"https://{tag.lower()}-0.edu.tr"}
    # Everything, including the name, slug, domains and id that platform staff see in their list.
    tenant.markers = tenant.data_markers | {tag, tag.lower(), pid}
    return tenant


def fill(template: str, ids: dict[str, str]) -> str:
    def one(match: re.Match) -> str:
        name = match.group(1)
        assert name in PATH_PARAMS, f"path parameter {{{name}}} has no canary: add one to PATH_PARAMS"
        return ids[PATH_PARAMS[name]]

    return re.sub(r"\{([^}]+)\}", one, template)


def string_query_params(op: dict) -> list[str]:
    return [
        p["name"]
        for p in op.get("parameters", [])
        if p["in"] == "query" and "string" in json.dumps(p.get("schema", {})) and p["name"] != "cursor"
    ]


async def call(http, method: str, path: str, access: str):
    headers = {**CSRF, **cookies(access=access)}
    body = {} if method in STATE_CHANGING else None
    return await http.request(method, path, json=body, headers=headers)


@dataclass
class ScanResult:
    leaks: list[str] = field(default_factory=list)  # "METHOD path -> marker"
    not_404: list[str] = field(default_factory=list)  # requests with a foreign id that were not 404
    own_markers_seen: set[str] = field(default_factory=set)
    reads: int = 0


async def scan(http, doc: dict, access: str, own: Tenant, foreign: Tenant, *, forbidden: set[str], foreign_ids_must_404) -> ScanResult:
    """Drive every operation as one caller. Reads use the caller's own ids (and every string
    query parameter set to each foreign id); every request with a foreign id must be a 404."""
    result = ScanResult()

    def check(method: str, path: str, response) -> None:
        blob = response.text + json.dumps(dict(response.headers))
        for marker in forbidden:
            if marker in blob:
                result.leaks.append(f"{method} {path} -> {marker}")
        result.own_markers_seen |= {m for m in own.markers if m in blob}

    for method, template, op in operations(doc):
        if method in ("HEAD", "OPTIONS") or template.startswith(PUBLIC_PREFIXES) or template in PUBLIC_PAGES:
            continue
        has_ids = "{" in template
        if method == "GET":
            path = fill(template, own.ids)
            response = await call(http, method, path, access)
            result.reads += 1
            check(method, path, response)
            for name in string_query_params(op):
                for value in foreign.ids.values():
                    probe = f"{path}?{name}={value}"
                    check(method, probe, await call(http, method, probe, access))
        if has_ids and foreign_ids_must_404(template):
            path = fill(template, foreign.ids)
            response = await call(http, method, path, access)
            check(method, path, response)
            if response.status_code != 404:
                result.not_404.append(f"{method} {path} -> {response.status_code}")
    return result


async def snapshot(superuser_conn, tenant: Tenant) -> list:
    """Everything of a tenant that a foreign request could change."""
    # Whole rows (every column), so a change in any column is seen.
    queries = [
        "SELECT to_jsonb(t)::text FROM memberships t WHERE institution_id = $1 ORDER BY id",
        "SELECT to_jsonb(t)::text FROM invites t WHERE institution_id = $1 ORDER BY id",
        "SELECT to_jsonb(t)::text FROM support_access_grants t WHERE institution_id = $1 ORDER BY id",
        "SELECT to_jsonb(t)::text FROM institutions t WHERE id = $1",
        "SELECT (to_jsonb(t) - 'embedding' - 'tsv' - 'tsv_folded')::text FROM chunks t WHERE institution_id = $1 ORDER BY id",
        "SELECT to_jsonb(t)::text FROM audit_log t WHERE institution_id = $1 ORDER BY chain_index",
        "SELECT to_jsonb(t)::text FROM widgets t WHERE institution_id = $1 ORDER BY id",
        "SELECT to_jsonb(t)::text FROM widget_bots t WHERE institution_id = $1 ORDER BY widget_id",
        "SELECT to_jsonb(t)::text FROM user_sessions t"
        " WHERE user_id IN (SELECT user_id FROM memberships WHERE institution_id = $1) ORDER BY id",
        "SELECT to_jsonb(t)::text FROM users t"
        " WHERE id IN (SELECT user_id FROM memberships WHERE institution_id = $1) ORDER BY id",
    ]
    return [[r[0] for r in await superuser_conn.fetch(q, tenant.iid)] for q in queries]


@pytest.fixture
async def tenants(panel_app, http, clock, superuser_conn, gate_open):
    staff = await make_staff(panel_app, http, clock, superuser_conn, role="support")  # a grant on A only
    both = await make_staff(panel_app, http, clock, superuser_conn, role="support")  # grants on A and B
    b_staff = await make_staff(panel_app, http, clock, superuser_conn, role="support")
    a = await make_tenant(panel_app, http, clock, superuser_conn, "a", grant_to=[staff, both])
    b = await make_tenant(panel_app, http, clock, superuser_conn, "b", grant_to=[b_staff, both])
    return a, b, staff, both


@pytest.fixture(autouse=True)
async def no_leftover_mutants(superuser_conn):
    """The mutation tests change the shared schema; whatever happened, put it back."""

    async def restore() -> None:
        await superuser_conn.execute("DROP POLICY IF EXISTS isolation_mutant ON memberships")
        await superuser_conn.execute("DROP POLICY IF EXISTS isolation_mutant_inst ON institutions")
        await superuser_conn.execute("ALTER TABLE invites FORCE ROW LEVEL SECURITY")

    await restore()
    yield
    await restore()


async def owner_scan(panel_app, http, a: Tenant, b: Tenant) -> ScanResult:
    doc = panel_app.openapi()
    return await scan(http, doc, a.owner.access, a, b, forbidden=b.markers, foreign_ids_must_404=lambda _t: True)


async def test_an_owner_never_sees_or_touches_another_institution(panel_app, http, superuser_conn, tenants) -> None:
    a, b, *_ = tenants
    before = await snapshot(superuser_conn, b)
    result = await owner_scan(panel_app, http, a, b)
    assert result.leaks == []
    assert result.not_404 == []
    assert await snapshot(superuser_conn, b) == before  # 404s that changed nothing
    # Not vacuous: the scan reached A's own data (institution, members, invites, audit, grant).
    assert {a.ids["institution"], a.owner.email, a.ids["invite"], a.ids["grant"], a.target} <= result.own_markers_seen
    assert any(m.endswith(" canary title") for m in result.own_markers_seen)  # a cited title was read (detail, dashboard)
    assert result.reads >= 8


async def test_a_staff_member_with_a_grant_on_one_institution_sees_nothing_of_another(panel_app, http, clock, superuser_conn, tenants) -> None:
    a, b, staff, _ = tenants
    staff_view = Tenant(a.iid, a.ids, Member(staff.user_id, "", staff.email, staff.secret, staff.access), a.markers)
    # Platform staff legitimately see every institution's name, slug and id in the platform
    # list; what they must never see without a grant is the institution's data.
    tenant_data = b.data_markers
    before = await snapshot(superuser_conn, b)
    result = await scan(
        http, panel_app.openapi(), staff.access, staff_view, b,
        # Every route with an id, except the platform admin routes (cross-tenant by design,
        # and closed to a support role with 403 anyway).
        forbidden=tenant_data, foreign_ids_must_404=lambda t: not t.startswith("/platform/api/institutions"),
    )
    assert result.leaks == []
    assert result.not_404 == []
    assert await snapshot(superuser_conn, b) == before
    assert a.owner.email in result.own_markers_seen  # the grant on A works


async def test_cursors_of_one_institution_never_page_another(panel_app, http, tenants) -> None:
    """Every paged list of an institution: a cursor taken from B's list is refused on A's.
    Each list must actually produce a cursor here, so the test cannot pass by skipping."""
    a, b, _, both = tenants
    doc = panel_app.openapi()
    paged = [
        template
        for method, template, op in operations(doc)
        if method == "GET" and "{institution_id}" in template and "cursor" in {p["name"] for p in op.get("parameters", [])}
    ]
    assert paged, "no paged institution list found"
    problems = []
    for template in paged:
        # Staff routes are read by the staff member holding grants on both; panel routes by each owner.
        reader_b, reader_a = (both.access, both.access) if template.startswith("/platform/") else (b.owner.access, a.owner.access)
        b_page = await call(http, "GET", fill(template, b.ids) + "?limit=1", reader_b)
        cursor = b_page.json().get("next_cursor") if b_page.status_code == 200 else None
        if cursor is None:
            problems.append(f"{template}: B's list gave no cursor ({b_page.status_code})")
            continue
        replay = await call(http, "GET", fill(template, a.ids) + f"?cursor={cursor}", reader_a)
        if replay.status_code != 400 or any(m in replay.text for m in b.data_markers):
            problems.append(f"{template}: replay -> {replay.status_code}")
    assert problems == []


# --- the database -------------------------------------------------------------------------------------------------

TENANT_TABLES_SQL = """
SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
   AND (c.relname = 'institutions'  -- the tenant table itself, keyed by id
        OR EXISTS (SELECT 1 FROM pg_attribute a
                    WHERE a.attrelid = c.oid AND a.attname = 'institution_id' AND NOT a.attisdropped))
 ORDER BY c.relname
"""


async def tenant_tables(superuser_conn) -> list:
    return await superuser_conn.fetch(TENANT_TABLES_SQL)


async def foreign_rows(app_db, a: uuid.UUID, b: uuid.UUID, tables: list[str]) -> dict[str, int]:
    """Rows of B visible to a session scoped to A, and any rows visible without a tenant."""
    seen: dict[str, int] = {}
    for table in tables:
        key = "id" if table == "institutions" else "institution_id"
        async with tenant_session(app_db, a) as s:
            count = (await s.execute(text(f"SELECT count(*) FROM {table} WHERE {key} = :b"), {"b": b})).scalar_one()  # noqa: S608 - catalog name
        if count:
            seen[f"{table} (tenant A)"] = count
        async with unscoped_session(app_db) as s:
            count = (await s.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one()  # noqa: S608 - catalog name
        if count:
            seen[f"{table} (no tenant)"] = count
    return seen


async def test_every_tenant_table_is_fenced_by_forced_rls(app_db, superuser_conn, tenants) -> None:
    a, b, *_ = tenants
    tables = await tenant_tables(superuser_conn)
    assert {"institutions", "memberships", "invites", "support_access_grants", "audit_log"} <= {t["relname"] for t in tables}
    assert [t["relname"] for t in tables if not (t["relrowsecurity"] and t["relforcerowsecurity"])] == []
    # B really has rows in every tenant table, so "0 rows" means fenced, not empty. A new tenant
    # table fails here until make_tenant seeds canary rows into it.
    empty = []
    for t in tables:
        key = "id" if t["relname"] == "institutions" else "institution_id"
        if not await superuser_conn.fetchval(f"SELECT count(*) FROM {t['relname']} WHERE {key} = $1", b.iid):  # noqa: S608
            empty.append(t["relname"])
    assert empty == [], f"no canary rows of tenant B in {empty}: seed them in make_tenant"
    assert await foreign_rows(app_db, a.iid, b.iid, [t["relname"] for t in tables]) == {}


async def test_no_tenant_session_sees_no_institution_either(app_db, tenants) -> None:
    async with unscoped_session(app_db) as s:
        assert (await s.execute(text("SELECT count(*) FROM institutions"))).scalar_one() == 0
        assert (await s.execute(text("SELECT count(*) FROM users"))).scalar_one() == 0


# --- the scans are mutation-checked ---------------------------------------------------------------------------------


async def test_a_leaking_policy_turns_the_database_scan_red(app_db, superuser_conn, tenants) -> None:
    a, b, *_ = tenants
    await superuser_conn.execute("CREATE POLICY isolation_mutant ON memberships FOR SELECT TO justbot_app USING (true)")
    try:
        leaked = await foreign_rows(app_db, a.iid, b.iid, ["memberships"])
    finally:
        await superuser_conn.execute("DROP POLICY isolation_mutant ON memberships")
    assert set(leaked) == {"memberships (tenant A)", "memberships (no tenant)"}


async def test_disabled_rls_turns_the_catalog_check_red(superuser_conn, tenants) -> None:
    await superuser_conn.execute("ALTER TABLE invites NO FORCE ROW LEVEL SECURITY")
    try:
        tables = await tenant_tables(superuser_conn)
    finally:
        await superuser_conn.execute("ALTER TABLE invites FORCE ROW LEVEL SECURITY")
    assert [t["relname"] for t in tables if not (t["relrowsecurity"] and t["relforcerowsecurity"])] == ["invites"]


async def test_a_skipped_membership_check_turns_the_http_scan_red(panel_app, http, tenants, monkeypatch) -> None:
    """If tenant resolution stopped reading the caller's membership, the scan must catch it."""
    from app.services.identity.members import MemberService, TenantPrincipal

    a, b, *_ = tenants
    real = MemberService.resolve

    async def any_institution(self, principal, institution_public_id):
        if institution_public_id == b.ids["institution"]:  # the mutant: no membership read
            return TenantPrincipal(principal, principal.user_id, a.owner.public_id, b.iid, b.ids["institution"], "owner")
        return await real(self, principal, institution_public_id)

    monkeypatch.setattr(MemberService, "resolve", any_institution)
    result = await owner_scan(panel_app, http, a, b)
    assert result.leaks and result.not_404


async def test_a_leaking_institutions_policy_turns_the_database_scan_red(app_db, superuser_conn, tenants) -> None:
    """Regression from review: the institutions table itself was outside the scan."""
    a, b, *_ = tenants
    await superuser_conn.execute("CREATE POLICY isolation_mutant_inst ON institutions FOR SELECT TO justbot_app USING (status = 'active')")
    try:
        leaked = await foreign_rows(app_db, a.iid, b.iid, ["institutions"])
    finally:
        await superuser_conn.execute("DROP POLICY isolation_mutant_inst ON institutions")
    assert "institutions (tenant A)" in leaked
