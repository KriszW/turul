"""Who may see what was derived from providers, and for how long an answer counts."""

import httpx
import pytest

from tests.world import World
from turul.errors import Denied, NotFound, Unavailable
from turul.web import http_client


@pytest.fixture
def world(sim, tmp_path):
    return World(sim, tmp_path)


def allow(world, person, *names, profile="backend"):
    world.gate.allow(person, world.context, profile, world.bindings(*names))


def test_access_is_confirmed_live_and_remembered_for_a_minute(world):
    alice = world.link()
    allow(world, alice, "orders", "shipping", "tickets")
    asked = len(world.sim.requests)
    assert asked >= 3
    world.time = 59
    allow(world, alice, "orders", "shipping", "tickets")
    assert len(world.sim.requests) == asked
    world.time = 61
    allow(world, alice, "orders")
    assert len(world.sim.requests) > asked


def test_access_lost_at_the_provider_is_noticed(world):
    alice = world.link()
    allow(world, alice, "orders")
    world.accounts.unlink(alice, "orders")
    world.gate.forget(alice.owner)
    with pytest.raises(Denied, match="orders") as refused:
        allow(world, alice, "orders")
    assert refused.value.code == "account_not_linked"


def test_a_revoked_grant_wins_over_a_remembered_answer(world):
    alice = world.link()
    allow(world, alice, "orders", "shipping")
    world.grant("alice", without=("shipping",))
    allow(world, alice, "orders")
    with pytest.raises(Denied, match="shipping"):
        allow(world, alice, "orders", "shipping")
    world.grant("alice", profiles=["frontend"])
    with pytest.raises(Denied) as refused:
        allow(world, alice)
    assert refused.value.code == "profile_denied"


def test_one_persons_answer_never_counts_for_another(world):
    world.grant("alice", "bob")
    allow(world, world.link("alice"), "storefront")
    with pytest.raises(Denied, match="storefront"):
        allow(world, world.link("bob"), "storefront")


def test_a_provider_that_points_elsewhere_no_longer_vouches(world):
    alice = world.link()
    before = world.bindings("orders", "shipping")
    world.gate.allow(alice, world.context, "backend", before)
    world.edit("providers/orders.yaml", "shop/orders", "shop/search")
    world.gate.allow(alice, world.context, "backend", {"shipping": before["shipping"]})
    with pytest.raises(Denied) as refused:
        world.gate.allow(alice, world.context, "backend", before)
    assert refused.value.code == "context_changed"


def test_editing_a_description_keeps_the_binding(world):
    before = world.context.binding("orders")
    world.edit("providers/orders.yaml", "Order intake service, C#", "Orders")
    assert world.context.binding("orders") == before


def test_an_unknown_answer_is_a_refusal_and_is_not_remembered(world):
    alice = world.link()
    world.sim.failures.append({"path": "/github", "status": 503, "times": 3})
    with pytest.raises(Unavailable, match="orders"):
        allow(world, alice, "orders")
    allow(world, alice, "orders")


def test_every_adapter_says_itself_what_can_be_read(world, monkeypatch):
    """A missing folder is a mistake in the setup, but does not hide what is in the others."""

    def missing(_):
        raise NotFound("this folder does not exist")

    alice = world.link()
    adapter = world.context.providers["orders"].adapter
    monkeypatch.setattr(adapter, "check", missing)
    monkeypatch.setattr(adapter, "reach", lambda _: None)
    allow(world, alice, "orders")
    with pytest.raises(Denied, match="orders"):
        world.gate.check(alice, world.context, "orders")
    monkeypatch.setattr(adapter, "reach", missing)
    with pytest.raises(Denied, match="orders"):
        allow(world, alice, "orders")


def test_many_results_ask_each_provider_once(world):
    alice = world.link()
    items = [("backend", world.bindings("orders", "shipping"))] * 20
    items += [("backend", world.bindings("orders")), ("rules-only", {})]
    world.sim.requests.clear()
    assert world.gate.readable(alice, world.context, items) == [True] * 22
    assert len(world.sim.requests) == 2


def test_only_the_results_behind_a_refusal_are_unreadable(world):
    world.grant("alice", without=("search",))
    alice = world.link()
    world.sim.denied.add(("alice", "shipping"))
    moved = {"orders": "somewhere else"}
    items = [
        ("backend", world.bindings("orders")),
        ("backend", world.bindings("orders", "shipping")),
        ("backend", world.bindings("search")),
        ("missing", {}),
        ("backend", moved),
        ("backend", {}),
    ]
    readable = world.gate.readable(alice, world.context, items)
    assert readable == [True, False, False, False, False, True]


def test_documents_need_the_repository_that_holds_them(world):
    world.grant("alice", "bob")
    allow(world, world.link(without=("docs",)), "docs")
    with pytest.raises(Denied, match="docs"):
        allow(world, world.person("bob"), "docs")


def test_shared_clients_do_not_carry_cookies_between_people():
    received = []

    def answer(request):
        received.append(request.headers.get("cookie"))
        return httpx.Response(200, headers={"set-cookie": "session=alice; Path=/"})

    client = http_client()
    client._transport = httpx.MockTransport(answer)
    client.get("https://sign-in.test/")
    client.get("https://sign-in.test/")
    assert received == [None, None] and not client.cookies
