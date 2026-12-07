# covers: ARC-021

from __future__ import annotations

import base64
import hashlib
import hmac

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.db_roles import ROLE_ATTRIBUTES, scram_sha256_verifier


def test_scram_verifier_matches_rfc_7677_derivation() -> None:
    salt = b"0123456789abcdef"
    verifier = scram_sha256_verifier("pencil", salt=salt, iterations=4096)
    head, keys = verifier.split("$", 1)[1].split("$")
    iterations, salt_b64 = head.split(":")
    stored_b64, server_b64 = keys.split(":")
    salted = hashlib.pbkdf2_hmac("sha256", b"pencil", salt, 4096)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    assert verifier.startswith("SCRAM-SHA-256$4096:")
    assert base64.b64decode(salt_b64) == salt and iterations == "4096"
    assert base64.b64decode(stored_b64) == hashlib.sha256(client_key).digest()
    assert base64.b64decode(server_b64) == hmac.new(salted, b"Server Key", hashlib.sha256).digest()


def test_plain_password_never_in_verifier() -> None:
    assert "hunter" not in scram_sha256_verifier("hunter" + "2" * 30)


@pytest.mark.parametrize("bad", ["", "şifre-çok-gizli"])
def test_non_ascii_or_empty_password_rejected(bad: str) -> None:
    with pytest.raises(ValueError):
        scram_sha256_verifier(bad)


def test_roles_never_get_privileged_attributes() -> None:
    for attr in ("NOSUPERUSER", "NOBYPASSRLS", "NOCREATEROLE", "NOCREATEDB"):
        assert attr in ROLE_ATTRIBUTES


@given(st.text(max_size=40))
def test_verifier_only_raises_value_error(password: str) -> None:
    try:
        assert scram_sha256_verifier(password, iterations=1).startswith("SCRAM-SHA-256$1:")
    except ValueError:
        pass


async def test_ensure_roles_validates_every_password_before_changing_anything() -> None:
    from app.db_roles import RolePasswords, ensure_roles

    class Recorder:
        def __init__(self) -> None:
            self.calls = 0

        async def fetchval(self, *args):
            self.calls += 1

        async def execute(self, *args):
            self.calls += 1

    conn = Recorder()
    with pytest.raises(ValueError):
        await ensure_roles(conn, RolePasswords(owner="a" * 40, app="b" * 40, maint=""))  # type: ignore[arg-type]
    assert conn.calls == 0
