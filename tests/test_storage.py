"""Storage and account behaviour against real, disposable databases."""

import base64
import threading
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest

from lab.simulator.oidc import SECRET
from lab.world import sign_in_secrets
from tests.conftest import BASE, needs_databases
from turul.accounts import Accounts
from turul.contracts import (
    Answer,
    BearerCredential,
    Citation,
    JobState,
    LookedUp,
    QuestionRequest,
    Statement,
)
from turul.errors import Conflict, Denied, Expired, Invalid, NotFound, Refused, Unavailable
from turul.identity import Principal
from turul.storage import Artifacts, Database, migrate
from turul.storage.database import MAX_ACTIVE, MIGRATIONS
from turul.vault import Vault, new_key
from turul.workspace import SignInFile

pytestmark = needs_databases
LEASE = timedelta(seconds=60)
WHO = "Who may cancel an order?"
ANSWER = Answer(
    statements=[Statement(text="Only staff may cancel.", evidence=["e1"])],
    citations=[Citation(id="e1", kind="ticket", source="tickets", title="Cancel", place="SHOP-12")],
    gaps=[],
    steps=1,
    shown=4,
    model="claude",
    usage_complete=True,
    asked=WHO,
)


def submit(database, text=WHO, owner="alice", **values):
    request = QuestionRequest(profile="company", question=text)
    return database.submit(owner, {"subject": owner}, request, "rev", **values)


def test_an_answer_is_published_once_with_what_it_was_derived_from(database):
    question = submit(database)
    claim = database.claim(LEASE)
    assert claim.id == question and claim.identity == {"subject": "alice"}
    assert database.claim(LEASE) is None
    looked_up = LookedUp(step=1, tool="search", about="order\0cancel", found=["e1"])
    database.report(claim, "search: order\0cancel", {"orders": "binding"}, [looked_up])
    waiting = database.question("alice", question)
    assert (waiting.state, waiting.progress) == ("running", "search: order\ufffdcancel")
    # PostgreSQL cannot store the character that a model or a source may have had there.
    kept = looked_up.model_copy(update={"about": "order\ufffdcancel"})
    assert waiting.looked_up == [kept]
    assert database.contributors("alice", [question]) == {question: {"orders": "binding"}}
    assert database.contributors("bob", [question]) == {}

    assert database.finish(claim, JobState.completed, ANSWER)
    assert not database.finish(claim, JobState.failed, failure="late")
    done = database.question("alice", question)
    assert (done.state, done.progress, done.statements) == ("completed", "", 1)
    assert (done.title, done.answer, done.looked_up) == (WHO, ANSWER, [kept])
    assert database.artifact("alice", question) == claim.token
    with pytest.raises(NotFound):
        database.artifact("bob", question)
    database.report(claim, "too late", {})
    assert database.contributors("alice", [question]) == {question: {"orders": "binding"}}
    assert database.question("alice", question).looked_up == [kept]


def test_a_question_without_an_answer_names_no_artifact(database):
    question = submit(database)
    with pytest.raises(Conflict):
        database.artifact("alice", question)
    database.finish(database.claim(LEASE), JobState.failed, failure="no")
    with pytest.raises(Conflict):
        database.artifact("alice", question)


def test_questions_are_invisible_to_other_owners(database):
    question = submit(database)
    with pytest.raises(NotFound):
        database.question("bob", question)
    with pytest.raises(NotFound):
        database.cancel("bob", question)
    assert database.questions("bob", 10) == []


def test_repeated_submissions_return_the_same_question(database):
    first = submit(database, submission="key-1")
    assert submit(database, submission="key-1") == first
    assert submit(database, owner="bob", submission="key-1") != first
    with pytest.raises(Conflict):
        submit(database, "What is broken now?", submission="key-1")


def test_a_long_question_has_a_short_title(database):
    asked = "Why?" * 1000
    question = submit(database, asked)
    assert len(database.question("alice", question).title) == 300
    assert database.claim(LEASE).request.question == asked


def test_one_person_cannot_fill_the_queue(database):
    first = submit(database, submission="key-0")
    for number in range(1, MAX_ACTIVE):
        submit(database, submission=f"key-{number}" if number % 2 else None)
    for key in (None, "one-more"):
        with pytest.raises(Conflict) as refused:
            submit(database, submission=key)
        assert refused.value.code == "too_many_jobs"
    assert len(database.questions("alice", 100)) == MAX_ACTIVE
    assert submit(database, submission="key-0") == first
    submit(database, owner="bob")
    database.cancel("alice", first)
    submit(database, submission="one-more")
    assert submit(database, submission="key-0") == first


def test_two_workers_never_claim_the_same_question(database):
    expected = {submit(database) for _ in range(12)}
    claimed, lock = [], threading.Lock()

    def work():
        while claim := database.claim(LEASE):
            with lock:
                claimed.append(claim.id)

    threads = [threading.Thread(target=work) for _ in range(6)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert sorted(claimed) == sorted(expected)


def test_an_abandoned_question_is_retried_only_before_inference(database):
    safe = submit(database)
    first = database.claim(timedelta(seconds=-1))
    second = database.claim(LEASE)
    assert second.id == safe and second.token != first.token
    assert not database.renew(first, LEASE)
    assert not database.finish(first, JobState.completed, ANSWER)
    assert database.finish(second, JobState.completed, ANSWER)

    paid = submit(database)
    claim = database.claim(timedelta(seconds=-1))
    assert database.mark_inference(claim)
    assert database.claim(LEASE) is None
    stopped = database.question("alice", paid)
    assert stopped.state == "interrupted" and "Submit again" in stopped.failure


def test_a_worker_that_shuts_down_gives_its_question_back(database):
    review = submit(database)
    for _ in range(5):
        claim = database.claim(LEASE)
        assert claim.id == review
        database.release(claim)
    claim = database.claim(LEASE)
    database.mark_inference(claim)
    database.release(claim)
    assert database.claim(LEASE) is None
    assert database.question("alice", review).state == "interrupted"


def test_a_job_is_cancelled_only_when_someone_asked(database):
    submit(database)
    claim = database.claim(LEASE)
    assert not database.finish(claim, JobState.cancelled)
    assert database.finish(claim, JobState.failed, failure="stopped")


def test_the_requesters_identity_is_dropped_once_it_is_no_longer_needed(database, postgres):
    submit(database)
    waiting = submit(database)
    database.finish(database.claim(LEASE), JobState.failed, failure="stopped")
    database.purge()
    with psycopg.connect(postgres) as connection:
        rows = connection.execute("select job_id from principals").fetchall()
    assert rows == [(waiting,)]


def test_accounts_that_can_never_work_again_are_removed(database):
    now = datetime.now(UTC)
    for name, expires, renewable in (
        ("lasting", None, False),
        ("expired-today", now - timedelta(hours=1), False),
        ("renewable", now - timedelta(days=9), True),
        ("useless", now - timedelta(days=2), False),
    ):
        database.put_account("alice", name, b"sealed", expires, renewable)
    database.purge()
    assert database.accounts("alice").keys() == {"lasting", "expired-today", "renewable"}


def test_a_question_that_keeps_crashing_workers_is_given_up(database):
    review = submit(database)
    for _ in range(3):
        assert database.claim(timedelta(seconds=-1)).id == review
    assert database.claim(LEASE) is None
    assert database.question("alice", review).state == "failed"


def test_cancelling_stops_queued_and_running_questions(database):
    queued = submit(database)
    database.cancel("alice", queued)
    assert database.question("alice", queued).state == "cancelled"
    assert database.claim(LEASE) is None
    with pytest.raises(Conflict):
        database.cancel("alice", queued)

    submit(database)
    claim = database.claim(LEASE)
    database.cancel("alice", claim.id)
    assert not database.renew(claim, LEASE)
    assert not database.mark_inference(claim)
    assert not database.finish(claim, JobState.completed, ANSWER)
    assert database.finish(claim, JobState.cancelled)


def test_history_pages_without_gaps_or_repeats(database):
    expected = [submit(database) for _ in range(5)][::-1]
    seen, before = [], None
    while page := database.questions("alice", 2, before):
        seen += [item.id for item in page]
        before = (page[-1].created_at, page[-1].id)
    assert seen == expected


def test_nobody_waits_for_all_the_questions_of_somebody_else(database):
    many = [submit(database) for _ in range(3)]
    one = submit(database, owner="bob")
    order = [database.claim(LEASE).id for _ in range(4)]
    # Whoever has the fewest running is next, and the oldest question among equals.
    assert order == [many[0], one, many[1], many[2]]


def test_null_characters_never_reach_the_database(database):
    with pytest.raises(Invalid, match="null character"):
        submit(database, "Who may\0cancel?")
    assert database.questions("alice", 10) == []
    # An answer is worth keeping whatever a model or a source wrote.
    question = submit(database)
    said = Statement(text="Only\0staff.", evidence=["e1"])
    answer = ANSWER.model_copy(update={"statements": [said]})
    assert database.finish(database.claim(LEASE), JobState.completed, answer)
    assert database.question("alice", question).answer.statements[0].text == "Only\ufffdstaff."


def test_a_conversation_is_all_questions_since_its_first(database):
    first, other = submit(database), submit(database, "What is broken now?")
    later = [submit(database, f"And then {n}?", conversation=first) for n in range(2)]
    assert database.question("alice", first).conversation == first
    assert [item.id for item in database.questions("alice", 10, None, first)] == [
        *later[::-1],
        first,
    ]
    assert [item.id for item in database.questions("alice", 10, None, other)] == [other]
    assert len(database.questions("alice", 10)) == 4
    assert database.questions("bob", 10, None, first) == []


def test_reviews_of_an_older_version_are_removed_and_questions_and_usage_stay(empty_postgres):
    """From the version that knew both kinds. Its reviews cannot be read any more."""
    review, asked = uuid4(), uuid4()
    with psycopg.connect(empty_postgres) as connection:
        connection.execute("create table schema_version (version integer not null)")
        for number, statements in enumerate(MIGRATIONS[:3], 1):
            connection.execute(statements)
            connection.execute("insert into schema_version values (%s)", (number,))
        request = QuestionRequest(profile="company", question=WHO).model_dump_json()
        for job, kind, conversation, body, result in (
            (review, "review", None, '{"selection": {"change": 101}}', '{"findings": []}'),
            (asked, "question", asked, request, ANSWER.model_dump_json()),
        ):
            connection.execute(
                """insert into jobs (id, owner, kind, conversation, profile, title, state,
                     request, workspace_revision, result, found, expires_at)
                   values (%s, 'alice', %s, %s, 'company', %s, 'completed', %s, 'rev', %s, 1,
                     now() + interval '1 day')""",
                (job, kind, conversation, WHO, body, result),
            )
            connection.execute("insert into principals values (%s, '{}')", (job,))
            connection.execute(
                """insert into calls (id, owner, job_id, phase, sdk, model)
                   values (%s, 'alice', %s, 'ask', 'anthropic', 'm')""",
                (uuid4(), job),
            )
    migrate(empty_postgres)
    database = Database(empty_postgres).open()
    try:
        database.check()
        [kept] = database.questions("alice", 5)
        assert (kept.id, kept.title, kept.statements) == (asked, WHO, 1)
        old = database.question("alice", asked)
        assert (old.answer, old.looked_up) == (ANSWER, [])
        with pytest.raises(NotFound):
            database.question("alice", review)
        # What was spent is never forgotten.
        assert [row.question_id for row in database.usage("alice", review, 5)] == [review]
        assert database.question("alice", submit(database)).state == "queued"
    finally:
        database.close()


def test_usage_is_settled_once_and_unknown_stays_unknown(database):
    question, known, unknown = uuid4(), uuid4(), uuid4()
    for call in (known, unknown, known):
        database.start_call(call, "alice", question, "ask:1", "anthropic", "m")
    usage = {"input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 0, "estimated_usd": 0.5}
    database.finish_call(known, "completed", usage)
    database.finish_call(known, "completed", usage | {"input_tokens": 999})
    database.finish_call(unknown, "unknown", {})
    rows = {row.call_id: row for row in database.usage("alice", question, 10)}
    assert rows[known].input_tokens == 10 and rows[known].cache_write_tokens is None
    assert rows[unknown].input_tokens is None and rows[unknown].estimated_usd is None
    (total,) = database.usage_totals("alice", None)
    assert (total.calls, total.input_tokens, total.estimated_usd) == (2, 10, 0.5)
    assert (total.calls_without_usage, total.calls_without_estimate) == (1, 1)
    assert total.ai_credits is None
    assert database.usage("bob", None, 10) == [] and database.usage_totals("bob", None) == []


def test_the_runtime_role_cannot_change_the_schema(postgres):
    migrate(postgres, "turul_app", "app-password")
    migrate(postgres, "turul_app", "app-password")
    parts = psycopg.conninfo.conninfo_to_dict(postgres)
    runtime = psycopg.conninfo.make_conninfo(
        **parts | {"user": "turul_app", "password": "app-password"}
    )
    database = Database(runtime).open()
    try:
        database.check()
        database.check_role()
        database.heartbeat("w1", "old")
        assert not database.workers_alive(LEASE, "new")
        database.heartbeat("w1", "new")
        assert database.workers_alive(LEASE, "new")
        call = uuid4()
        database.start_call(call, "alice", uuid4(), "ask:1", "anthropic", "m")
        database.finish_call(call, "completed", {"input_tokens": 3})
        assert database.usage("alice", None, 1)[0].input_tokens == 3
    finally:
        database.close()
    for forbidden in (
        "drop table jobs",
        "delete from calls",
        "update calls set owner = 'bob'",
        "truncate calls",
        "insert into schema_version values (99)",
    ):
        with (
            psycopg.connect(runtime) as connection,
            pytest.raises(psycopg.errors.InsufficientPrivilege),
        ):
            connection.execute(forbidden)


def test_migrating_again_takes_back_rights_an_older_version_gave(postgres):
    migrate(postgres, "turul_app", "app-password")
    with psycopg.connect(postgres) as connection:
        connection.execute("grant all on calls to turul_app")
    migrate(postgres, "turul_app", "app-password")
    with psycopg.connect(postgres) as connection:
        row = connection.execute(
            "select has_table_privilege('turul_app', 'calls', 'delete, truncate')"
        ).fetchone()
    assert row == (False,)


def test_the_artifact_user_reaches_only_its_own_database(mongo):
    from pymongo import MongoClient
    from pymongo.errors import OperationFailure
    from pymongo.uri_parser import parse_uri

    found = Artifacts(mongo)
    try:
        for password in ("first", "second"):
            found.migrate("turul_app", password)
        name = parse_uri(mongo)["database"]
        user = found._db.command("usersInfo", "turul_app")["users"]
        assert [role for item in user for role in item["roles"]] == [
            {"role": "readWrite", "db": name}
        ]
        address = mongo.replace("mongodb://", "mongodb://turul_app:{}@")
        with MongoClient(address.format("second")) as client:
            client.get_default_database().command("ping")
        with MongoClient(address.format("first")) as client, pytest.raises(OperationFailure):
            client.get_default_database().command("ping")
        found._db.command("dropUser", "turul_app")
    finally:
        found.close()


def test_a_service_running_as_the_owner_is_noticed(database):
    with pytest.raises(Invalid, match="runtime"):
        database.check_role()


def test_an_unmigrated_database_is_not_ready(empty_postgres):
    database = Database(empty_postgres).open()
    try:
        with pytest.raises(Unavailable):
            database.check()
    finally:
        database.close()


# --- artifacts ----------------------------------------------------------------


def test_artifacts_are_owner_scoped_and_hidden_until_complete(artifacts):
    artifact = uuid4()
    items = [{"id": str(number)} for number in range(2500)]
    with pytest.raises(Expired):
        artifacts.read("alice", artifact, "shown")
    artifacts.write("alice", artifact, {"shown": items})
    values, _ = artifacts.read("alice", artifact, "shown")
    assert values == items and artifacts.read("alice", artifact, "sent")[0] == []
    with pytest.raises(Expired):
        artifacts.read("bob", artifact, "shown")


def test_an_interrupted_or_partly_expired_artifact_is_refused(artifacts, monkeypatch):
    artifact = uuid4()
    monkeypatch.setattr(
        type(artifacts._db.manifests), "replace_one", lambda *a, **k: (_ for _ in ()).throw(OSError)
    )
    with pytest.raises(OSError):
        artifacts.write("alice", artifact, {"shown": [{"id": "1"}]})
    monkeypatch.undo()
    with pytest.raises(Expired):
        artifacts.read("alice", artifact, "shown")
    artifact = uuid4()
    artifacts.write("alice", artifact, {"shown": [{"id": "2"}, {"id": "3"}]})
    assert artifacts.read("alice", artifact, "shown")[0] == [{"id": "2"}, {"id": "3"}]
    artifacts._db.shown.delete_one({"value.id": "3"})
    with pytest.raises(Expired):
        artifacts.read("alice", artifact, "shown")


# --- accounts -----------------------------------------------------------------

SIGN_IN = SignInFile(
    device_url=f"{BASE}/accounts/github/device",
    token_url=f"{BASE}/accounts/github/token",
    client_id="turul-lab",
)
ON_A_PAGE = SignInFile(
    page_url=f"{BASE}/accounts/gmail/page",
    token_url=f"{BASE}/accounts/gmail/token",
    client_id="turul-lab",
    needs_secret=True,
)


@pytest.fixture
def people():
    def person(name):
        return Principal(issuer="i", audience="a", subject=name, method="oidc")

    return person("alice"), person("bob")


@pytest.fixture
def accounts(database, sim):
    from tests.test_workspace import LAB
    from turul.workspace import load_context

    vault = Vault([base64.b64decode(new_key())])
    assert vault.derive("names") == vault.derive("names") != vault.derive("other")
    context = load_context(LAB, lambda url: url, production=True)
    secrets = sign_in_secrets(context)
    service = Accounts(database, vault, lambda url: url, client=sim.client(), secrets=secrets)
    service.context = context
    return service


def test_accounts_belong_to_the_person_who_linked_them(accounts, people):
    alice, bob = people
    accounts.link(alice, accounts.context, "orders", BearerCredential(token="t"))
    assert accounts.open(alice.owner, "orders").token.get_secret_value() == "t"
    with pytest.raises(Denied) as error:
        accounts.open(bob.owner, "orders")
    assert error.value.code == "account_not_linked"
    names = ["orders", "docs", "aws", "primary", "personal"]
    listed = {item.name: item for item in accounts.describe(alice, accounts.context, names)}
    assert set(listed) == {"orders", "aws", "personal"}
    assert listed["orders"].linked and not listed["aws"].linked
    accounts.unlink(alice, "orders")
    with pytest.raises(NotFound):
        accounts.unlink(alice, "orders")


def test_unsuitable_credentials_are_refused_when_linking(accounts, people):
    alice, _ = people
    past = datetime.now(UTC) - timedelta(minutes=1)
    for name, credential in (
        ("aws", BearerCredential(token="t")),
        ("orders", BearerCredential(token="t", expires_at=past)),
    ):
        with pytest.raises(Invalid):
            accounts.link(alice, accounts.context, name, credential)
    for name in ("primary", "missing"):
        with pytest.raises(NotFound):
            accounts.link(alice, accounts.context, name, BearerCredential(token="t"))


def signed_in(sim, user="alice", service="github"):
    """What a person's client holds after signing in, shortly before it expires."""
    sim.renewals["first"] = {"user": user, "service": service, "token": "old"}
    soon = datetime.now(UTC) + timedelta(seconds=5)
    return BearerCredential(token="old", refresh_token="first", expires_at=soon)


def test_expiring_accounts_renew_once_even_under_concurrency(accounts, people, sim):
    alice, _ = people
    accounts.link(alice, accounts.context, "orders", signed_in(sim))
    seen = []

    def use():
        seen.append(accounts.open(alice.owner, "orders", SIGN_IN).token.get_secret_value())

    threads = [threading.Thread(target=use) for _ in range(5)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert len(set(seen)) == 1 and len(seen) == 5 and seen[0].startswith("sim-alice-github")
    assert len([r for r in sim.requests if r.path == "/accounts/github/token"]) == 1


def test_accounts_from_one_sign_in_are_renewed_together(accounts, people, sim):
    alice, bob = people
    shared = signed_in(sim)
    for name in ("orders", "search"):
        accounts.link(alice, accounts.context, name, shared)
    accounts.link(alice, accounts.context, "shipping", BearerCredential(token="other"))
    accounts.link(bob, accounts.context, "orders", BearerCredential(token="of bob"))
    # Stored before the vault key was replaced. It must not stop the others.
    accounts._database.put_account(alice.owner, "tickets", b"unreadable", None, True)

    first = accounts.open(alice.owner, "orders", SIGN_IN)
    second = accounts.open(alice.owner, "search", SIGN_IN)
    assert first == second and first.token.get_secret_value() in sim.sessions
    assert len([r for r in sim.requests if r.path == "/accounts/github/token"]) == 1
    assert accounts.open(alice.owner, "shipping").token.get_secret_value() == "other"
    assert accounts.open(bob.owner, "orders").token.get_secret_value() == "of bob"


def listed(accounts, person, *names):
    return accounts.describe(person, accounts.context, list(names))


def test_a_sign_in_that_ended_has_to_be_linked_again(accounts, people, sim):
    alice, _ = people
    ended = signed_in(sim)
    sim.renewals.clear()
    for name in ("orders", "search"):
        accounts.link(alice, accounts.context, name, ended)
    accounts.link(alice, accounts.context, "shipping", BearerCredential(token="other"))
    assert all(account.renewable for account in listed(accounts, alice, "orders", "search"))
    for _ in range(2):
        with pytest.raises(Denied) as error:
            accounts.open(alice.owner, "orders", SIGN_IN)
        assert error.value.code == "account_expired"
    # Otherwise its owner would never be offered to repair it.
    for account in listed(accounts, alice, "orders", "search"):
        assert not account.renewable and account.expires_at <= datetime.now(UTC)
    assert len([r for r in sim.requests if r.path == "/accounts/github/token"]) == 1
    assert accounts.open(alice.owner, "shipping").token.get_secret_value() == "other"


@pytest.mark.parametrize(
    "failure",
    [
        {"status": 503},
        {"status": 429},
        {"status": 401, "body": '{"error": "invalid_client"}'},
        {"status": 400, "body": '["not", "an", "object"]'},
        {"status": 200, "body": "<html>"},
    ],
)
def test_a_sign_in_service_that_fails_does_not_end_an_account(accounts, people, sim, failure):
    alice, _ = people
    accounts.link(alice, accounts.context, "orders", signed_in(sim))
    sim.failures.append({"path": "/accounts/", **failure})
    with pytest.raises(Unavailable):
        accounts.open(alice.owner, "orders", SIGN_IN)
    sim.failures.clear()
    assert accounts.open(alice.owner, "orders", SIGN_IN).token.get_secret_value() in sim.sessions


def test_clients_get_the_secret_of_a_sign_in_that_needs_one(accounts, people):
    orders, campaigns = listed(accounts, people[0], "orders", "campaigns")
    assert campaigns.sign_in.page_url.endswith("/accounts/gmail/page")
    assert (campaigns.sign_in.device_url, campaigns.sign_in.client_secret) == (None, SECRET)
    assert orders.sign_in.device_url and orders.sign_in.client_secret is None


def test_an_account_from_a_page_is_renewed_with_the_secret_and_stays_renewable(
    accounts, people, sim
):
    alice, _ = people
    accounts.link(alice, accounts.context, "campaigns", signed_in(sim, service="gmail"))
    sim.live["token_lifetime"] = 5
    seen = {
        accounts.open(alice.owner, "campaigns", ON_A_PAGE).token.get_secret_value()
        for _ in range(2)
    }
    # The answer had no new refresh token, so the first one has to work again.
    assert len(seen) == 2 and seen <= {*sim.sessions}


@pytest.mark.parametrize("secrets", [{}, {"campaigns": "of-another-application"}])
def test_a_wrong_client_secret_does_not_end_an_account(accounts, people, sim, secrets):
    alice, _ = people
    accounts.link(alice, accounts.context, "campaigns", signed_in(sim, service="gmail"))
    accounts._secrets, right = secrets, accounts._secrets
    with pytest.raises(Unavailable) as error:
        accounts.open(alice.owner, "campaigns", ON_A_PAGE)
    assert not any(secret in error.value.message for secret in secrets.values())
    accounts._secrets = right
    assert accounts.open(alice.owner, "campaigns", ON_A_PAGE).token.get_secret_value()


def test_a_refused_credential_is_replaced_once(accounts, people, sim):
    alice, _ = people
    later = datetime.now(UTC) + timedelta(hours=1)
    refused = signed_in(sim).model_copy(update={"expires_at": later})
    accounts.link(alice, accounts.context, "orders", refused)
    first = accounts.replace(alice.owner, "orders", SIGN_IN, refused)
    assert first.token.get_secret_value() in sim.sessions
    # Whoever still holds the old one gets the new one, without ending it.
    assert accounts.replace(alice.owner, "orders", SIGN_IN, refused) == first
    assert len([r for r in sim.requests if r.path == "/accounts/github/token"]) == 1


def test_a_typed_credential_survives_being_refused(accounts, people):
    alice, _ = people
    typed = BearerCredential(token="t")
    accounts.link(alice, accounts.context, "orders", typed)
    with pytest.raises(Refused):
        accounts.replace(alice.owner, "orders", SIGN_IN, typed)
    assert accounts.open(alice.owner, "orders") == typed
