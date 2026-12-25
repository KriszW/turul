import hashlib
import time
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from lab.simulator.oidc import access_token
from tests.conftest import BASE, basic
from turul.contracts import AwsCredential, BearerCredential
from turul.errors import Denied, Invalid, Unauthenticated, Unavailable
from turul.identity import Authenticator, Grants, Oidc, Principal, authorize
from turul.settings import Settings
from turul.vault import Vault, new_key

GRANTS = f"""
version: 1
grants:
  - subject: alice
    token_sha256: {hashlib.sha256(b"local-alice").hexdigest()}
    profiles: [backend]
    providers: [orders, shipping]
  - group: engineers
    profiles: [frontend]
    providers: [storefront]
"""


@pytest.fixture
def grants(tmp_path):
    path = tmp_path / "grants.yaml"
    path.write_text(GRANTS, "utf-8")
    return Grants(path)


def settings(**changes):
    return Settings.from_env(
        {
            "TURUL_POSTGRES": "x",
            "TURUL_MONGO": "x",
            "TURUL_CONTEXT": "x",
            "TURUL_GRANTS": "x",
            "TURUL_OIDC_ISSUER": f"{BASE}/oidc",
            "TURUL_OIDC_AUDIENCE": "turul",
        }
        | changes
    )


@pytest.fixture
def oidc(sim):
    return Oidc(settings(), True, client=sim.client())


def test_a_valid_token_identifies_the_subject_and_groups(sim, oidc, grants):
    authenticate = Authenticator(settings(), grants, oidc)
    alice = authenticate(f"Bearer {access_token(sim, 'alice')}")
    assert (alice.subject, alice.groups) == ("alice", {"engineers"})
    access = grants.access(alice)
    assert access.profiles == {"backend", "frontend"}
    assert access.providers == {"orders", "shipping", "storefront"}


@pytest.mark.parametrize(
    "changes",
    [
        {"aud": "another-app"},
        {"iss": "https://evil.example"},
        {"exp": int(time.time()) - 120},
        {"key": ec.generate_private_key(ec.SECP256R1())},
    ],
)
def test_tokens_from_the_wrong_place_or_time_are_refused(sim, oidc, changes):
    with pytest.raises(Unauthenticated):
        oidc.verify(access_token(sim, "alice", **changes))


def test_unsigned_malformed_and_unknown_key_tokens_are_refused(sim, oidc):
    import jwt

    forged = jwt.encode({"sub": "alice"}, "x" * 32, algorithm="HS256", headers={"kid": "lab-1"})
    unsigned = jwt.encode({"sub": "alice"}, None, algorithm="none", headers={"kid": "lab-1"})
    for token in (forged, unsigned, "not-a-token", ""):
        with pytest.raises(Unauthenticated):
            oidc.verify(token)
    good = access_token(sim, "alice")
    oidc.verify(good)
    unknown = jwt.encode(
        {"sub": "alice"},
        ec.generate_private_key(ec.SECP256R1()),
        algorithm="ES256",
        headers={"kid": "other"},
    )
    with pytest.raises(Unauthenticated):
        oidc.verify(unknown)


def test_an_unreachable_issuer_is_unavailable_not_a_rejection(sim, oidc):
    sim.failures.append({"path": "openid-configuration", "status": 500})
    with pytest.raises(Unavailable):
        oidc.verify(access_token(sim, "alice"))


def test_static_tokens_work_only_without_oidc(grants, oidc):
    local = settings(TURUL_OIDC_ISSUER="", TURUL_OIDC_AUDIENCE="")
    authenticate = Authenticator(local, grants, None)
    assert authenticate("Bearer local-alice").subject == "alice"
    for header in (None, "Bearer wrong", "Basic local-alice", "Bearer "):
        with pytest.raises(Unauthenticated):
            authenticate(header)
    with pytest.raises(Unauthenticated):
        Authenticator(settings(), grants, oidc)("Bearer local-alice")


def test_revoking_a_grant_takes_effect_immediately(grants):
    alice = grants.local("local-alice")
    authorize(grants.access(alice), "backend", ["orders", "shipping"])
    with pytest.raises(Denied):
        authorize(grants.access(alice), "backend", ["orders", "storefront"])
    grants._path.write_text("version: 1\ngrants: []\n", "utf-8")
    with pytest.raises(Denied):
        authorize(grants.access(alice), "backend", ["orders"])
    assert grants.local("local-alice") is None
    grants._path.unlink()
    with pytest.raises(Unavailable):
        grants.access(alice)


def test_equal_subjects_from_different_issuers_have_different_owners():
    def owner(issuer, audience="turul"):
        return Principal(issuer=issuer, audience=audience, subject="alice", method="oidc").owner

    assert len({owner("https://a"), owner("https://b"), owner("https://a", "other")}) == 3


def test_sealed_accounts_open_only_for_their_owner_and_name(tmp_path):
    path = tmp_path / "vault.key"
    old, new = new_key(), new_key()
    path.write_text(old, "ascii")
    vault = Vault.from_file(path)
    moment = datetime(2030, 1, 1, tzinfo=UTC)
    credentials = [
        BearerCredential(token="t0ken", refresh_token="again", expires_at=moment),
        basic("alice", "pa55"),
        AwsCredential(access_key_id="A" * 16, secret_access_key="s3", session_token="x"),
    ]
    for credential in credentials:
        sealed = vault.seal("owner", "orders", credential)
        assert vault.open("owner", "orders", sealed) == credential
        assert b"t0ken" not in sealed and b"pa55" not in sealed
        for owner, name in (("other", "orders"), ("owner", "shipping")):
            with pytest.raises(Denied):
                vault.open(owner, name, sealed)
        with pytest.raises(Denied):
            vault.open("owner", "orders", sealed[:-1] + bytes([sealed[-1] ^ 1]))

    path.write_text(f"{new}\n{old}\n", "ascii")
    rotated = Vault.from_file(path)
    assert rotated.open("owner", "orders", sealed) == credentials[-1]
    path.write_text(new, "ascii")
    with pytest.raises(Denied):
        Vault.from_file(path).open("owner", "orders", sealed)
    path.write_text("c2hvcnQ=", "ascii")
    with pytest.raises(Invalid):
        Vault.from_file(path)
