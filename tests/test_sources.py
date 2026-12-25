import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from tests.conftest import BASE
from turul.contracts import BearerCredential
from turul.errors import Denied, Invalid, NotFound, Refused, Unavailable
from turul.providers.sdk import FactProvider, Transport, match_any, register

HOSTS = [
    ("github", {"endpoint": f"{BASE}/github", "repository": "shop/orders"}),
    ("gitlab", {"endpoint": f"{BASE}/gitlab", "project": "shop/orders"}),
    (
        "azure-repos",
        {"endpoint": f"{BASE}/azure-devops", "project": "shop", "repository": "orders"},
    ),
]


@pytest.mark.parametrize(("kind", "options"), HOSTS)
def test_hosts_pin_changes_and_read_exact_content(connect, sim, kind, options):
    source = connect(kind, options)
    source.check()
    repository = sim.shop["orders"]
    change = source.change(101)
    assert (change.base, change.head) == (
        repository.changes[101].base,
        repository.changes[101].head,
    )
    assert change.title == "Rename the customer field on OrderPlaced"
    head = source.resolve("change/101")
    assert head == change.head and source.common(source.resolve("main"), head) == change.base

    files = {entry.path: entry for entry in source.files(head)}
    assert set(files) == set(repository.commits[head])
    contract = files["src/Contracts/OrderPlaced.cs"]
    assert b"BuyerId" in source.read(head, contract)
    before = {entry.path: entry for entry in source.files(change.base)}
    changed = [path for path in files if files[path].digest != before[path].digest]
    assert changed == ["src/Contracts/OrderPlaced.cs"]


@pytest.mark.parametrize(("kind", "options"), HOSTS)
def test_hosts_report_missing_and_denied_without_upstream_detail(connect, sim, kind, options):
    with pytest.raises(NotFound):
        connect(kind, options).change(999)
    with pytest.raises(NotFound):
        connect(kind, options).resolve("no-such-branch")
    with pytest.raises(Denied) as denied:
        connect(kind, options, user="eve").check()
    assert "simulated upstream detail" not in str(denied.value)
    expired = BearerCredential(token="expired")
    with pytest.raises(Denied):
        connect(kind, options, credential=expired).check()


def test_github_lists_very_large_repositories_by_directory(connect, sim):
    source = connect(*HOSTS[0])
    head = sim.shop["orders"].branches["main"]
    whole = {(entry.path, entry.digest) for entry in source.files(head)}
    sim.live["truncate_trees"] = True
    assert {(entry.path, entry.digest) for entry in source.files(head)} == whole


def test_azure_devops_sends_personal_tokens_as_basic_and_entra_tokens_as_bearer(connect):
    kind, options = HOSTS[2]
    assert connect(kind, options)._headers()["Authorization"].startswith("Basic ")
    entra = BearerCredential(token="aaa.bbb.ccc")
    assert connect(kind, options, credential=entra)._headers()["Authorization"].startswith("Bearer")


def test_a_provider_needs_a_linked_account_of_the_right_kind(connect):
    from tests.conftest import basic

    with pytest.raises(Denied) as missing:
        connect(*HOSTS[0], credential=None)
    assert missing.value.code == "account_not_linked"
    with pytest.raises(Denied):
        connect(*HOSTS[0], credential=basic("alice", "x"))


def test_local_git_reads_committed_content_only(tmp_path, connect):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Test")
    (tmp_path / "a b.py").write_bytes(b"x = 1\n")
    git("add", ".")
    git("commit", "-qm", "one")
    (tmp_path / "a b.py").write_bytes(b"x = 2\n")
    source = connect("git", {"path": str(tmp_path), "default_ref": "main"})
    head = source.resolve("main")
    (entry,) = source.files(head)
    assert entry.path == "a b.py" and source.read(head, entry) == b"x = 1\n"
    assert source.common(head, head) == head
    for ref in ("missing", "--help"):
        with pytest.raises(NotFound):
            source.resolve(ref)
    with pytest.raises(NotFound):
        source.change(1)


# --- transport -------------------------------------------------------------


def transport(handler, **kwargs):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return Transport("https://host.example/api", client=client, sleep=lambda s: None, **kwargs)


def test_transport_retries_reads_but_never_writes():
    calls = []

    def flaky(request):
        calls.append(request.method)
        return httpx.Response(
            200 if request.method == "GET" and len(calls) == 3 else 503, json={"ok": 1}
        )

    http = transport(flaky)
    assert http.json("/x") == {"ok": 1}
    with pytest.raises(Unavailable):
        http.post("/x", {})
    assert calls == ["GET", "GET", "GET", "POST"]


def test_transport_does_not_follow_redirects_or_leave_its_origin():
    seen = []

    def redirect(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://evil.example/"})

    http = transport(redirect, headers={"Authorization": "Bearer secret"})
    with pytest.raises(Unavailable):
        http.json("/x")
    with pytest.raises(Invalid):
        http.json("https://evil.example/steal")
    assert seen == ["https://host.example/api/x"]


def test_transport_bounds_responses_and_hides_upstream_text():
    http = transport(lambda r: httpx.Response(200, content=b"x" * 100), max_bytes=10)
    with pytest.raises(Unavailable):
        http.bytes("/x")

    def broken(request):
        raise httpx.ConnectError("https://host.example/?token=secret")

    with pytest.raises(Unavailable) as error:
        transport(broken).json("/x")
    assert "secret" not in str(error.value) and error.value.__cause__ is None
    with pytest.raises(Unavailable):
        transport(lambda r: httpx.Response(200, content=b"<html>")).json("/x")


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_a_refused_sign_in_is_renewed_once_and_the_request_repeated():
    seen, renewals = [], []

    def host(request):
        seen.append((request.method, request.headers["Authorization"]))
        fresh = request.headers["Authorization"] == "Bearer new"
        return httpx.Response(200 if fresh else 401, json={"ok": 1})

    def renew():
        renewals.append(1)
        return bearer("new")

    http = transport(host, headers=bearer("old"), renew=renew)
    assert http.post("/x", {}) == {"ok": 1} and http.json("/x") == {"ok": 1}
    assert seen == [("POST", "Bearer old"), ("POST", "Bearer new"), ("GET", "Bearer new")]
    assert len(renewals) == 1


def test_requests_refused_together_share_one_renewal():
    together, renewals = threading.Barrier(4, timeout=10), []

    def host(request):
        if request.headers["Authorization"] == "Bearer new":
            return httpx.Response(200, json={"ok": 1})
        together.wait()
        return httpx.Response(401)

    def renew():
        renewals.append(1)
        return bearer("new")

    http = transport(host, headers=bearer("old"), renew=renew)
    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(http.json, ["/x"] * 4)) == [{"ok": 1}] * 4
    assert len(renewals) == 1


def test_a_refused_account_is_told_apart_from_a_missing_permission():
    calls = []

    def answer(status):
        def host(request):
            calls.append(status)
            return httpx.Response(status)

        return host

    with pytest.raises(Refused) as error:
        transport(answer(401)).json("/x")
    assert error.value.code == "account_refused"
    with pytest.raises(Refused):
        transport(answer(401), renew=lambda: bearer("new")).json("/x")
    with pytest.raises(Denied) as error:
        transport(answer(403), renew=lambda: pytest.fail("renewed")).json("/x")
    assert error.value.code == "upstream_denied"
    assert calls == [401, 401, 401, 403]


def test_registration_rejects_incomplete_and_duplicate_adapters():
    with pytest.raises(TypeError):
        register(type("Broken", (FactProvider,), {}))
    from turul.providers.source import GitHub

    with pytest.raises(TypeError):
        register(GitHub)


def test_globs_match_zero_or_more_directories():
    assert match_any("docs/a.md", ["docs/**/*.md"])
    assert match_any("docs/x/y/a.md", ["docs/**/*.md"])
    assert not match_any("src/a.md", ["docs/**/*.md"])
