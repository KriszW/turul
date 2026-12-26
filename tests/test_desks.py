"""How long somebody waits for a lookup, and what happens when they do not."""

import threading

import pytest

from turul.ask import desks
from turul.ask.desks import EACH, Desks
from turul.errors import Conflict, NotFound, Unavailable


class Gate:
    def session(self, owner, context):
        return owner


class Room(Desks):
    """``open`` is what happens when a desk is opened."""

    def __init__(self, **options):
        self.time, self.opened = 0.0, []
        self.open = lambda: None
        super().__init__(Gate(), None, None, clock=lambda: self.time, **options)

    def _open(self, owner, profile):
        self.open()
        self.opened.append((owner, profile))
        return f"{owner} {profile} {len(self.opened)}"

    def at(self, owner="alice", profile="company"):
        return self.run(owner, profile, lambda desk: desk)


@pytest.fixture
def room():
    room = Room()
    yield room
    room.close()


@pytest.fixture
def blocked():
    release = threading.Event()
    yield release
    release.set()


def until(condition):
    limit = threading.Event()
    for _ in range(500):
        if condition():
            return
        limit.wait(0.02)
    raise AssertionError("it did not happen")


def test_a_desk_is_used_again_for_a_minute(room):
    assert room.at() == room.at() == "alice company 1"
    assert room.at(profile="backend") == "alice backend 2" and room.at("bob") == "bob company 3"
    room.time = 59
    assert room.at() == "alice company 1"
    room.time = 60
    assert room.at() == "alice company 4"


def test_a_desk_that_could_not_be_opened_is_tried_again(room):
    def fail():
        raise NotFound("not today")

    room.open = fail
    for _ in range(2):
        with pytest.raises(NotFound, match="not today"):
            room.at()
    room.open = lambda: None
    assert room.at() == "alice company 1"


def test_only_the_desks_of_who_changed_an_account_are_dropped(room):
    room.at()
    room.at("bob")
    room.forget("alice")
    assert room.at("bob") == "bob company 2" and room.at() == "alice company 3"


def test_opening_goes_on_when_nobody_waits_anymore(blocked):
    room = Room(patience=0.05)
    room.open = blocked.wait
    for _ in range(2):
        with pytest.raises(Unavailable, match="still reading") as error:
            room.at()
        assert error.value.code == "still_reading"
    blocked.set()
    until(lambda: room.opened)
    assert room.at() == "alice company 1"
    room.close()


def test_one_person_cannot_take_all_the_threads(blocked):
    room = Room(patience=0.05)
    room.at()
    for _ in range(EACH):
        with pytest.raises(Unavailable):
            room.run("alice", "company", lambda _: blocked.wait())
    with pytest.raises(Conflict) as error:
        room.at()
    assert error.value.code == "too_many_lookups"
    assert room.at("bob") == "bob company 2"
    blocked.set()
    until(lambda: not room._busy)
    assert room.at() == "alice company 1"
    room.close()


def test_a_busy_server_says_so(room, monkeypatch):
    monkeypatch.setattr(desks, "ALL", 0)
    with pytest.raises(Unavailable, match="busy"):
        room.at()


def test_the_oldest_desks_make_room(room, monkeypatch):
    monkeypatch.setattr(desks, "DESKS", 2)
    for name in ("alice", "bob", "carol"):
        room.at(name)
    assert room.at("carol") == "carol company 3" and room.at("bob") == "bob company 2"
    assert room.at("alice") == "alice company 4"
    assert len(room._kept) == 2


def test_failed_work_is_reported_and_does_not_count_anymore(room):
    def fail(_):
        raise NotFound("nothing here")

    for _ in range(EACH + 1):
        with pytest.raises(NotFound):
            room.run("alice", "company", fail)
    assert room.at() == "alice company 1"


def test_a_server_that_stops_takes_no_more_work(room):
    room.at()
    room.close()
    with pytest.raises(Unavailable, match="stopping"):
        room.at()
    with pytest.raises(Unavailable, match="stopping"):
        room.at("bob")
