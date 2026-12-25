"""Rows of logs, metrics and events: Azure Data Explorer, Prometheus and Kubernetes."""

import json
from datetime import timedelta

import pytest
from pydantic import ValidationError

from lab.simulator.systems import CANARIES
from tests.test_context_providers import CASES
from turul.errors import Denied, Invalid, Unavailable
from turul.providers.sdk import Filter, RowQuery, width

LOGS = CASES["adx"] | {
    "tables": {"requests": {"title": "Requests", "table": "Requests", "time": "Timestamp"}}
}
METRICS = CASES["prometheus"] | {
    "metrics": {
        "requests": {
            "title": "Requests",
            "metric": "http_requests_total",
            "kind": "counter",
        },
        "connections": {"title": "Connections", "metric": "db_connections_in_use"},
    }
}
TABLES = {
    "adx": (LOGS, "requests"),
    "prometheus": (METRICS, "requests"),
    "kubernetes": (CASES["kubernetes"], "deployment/orders-api"),
}


@pytest.fixture
def ask(connect, sim):
    """Query a table over the last days, one unless a test says otherwise."""

    def run(kind, table, *filters, days=1.0, user="alice", options=None, **more):
        until = sim.at(0) + timedelta(hours=1)
        query = RowQuery(
            table,
            more.pop("since", until - timedelta(days=days)),
            more.pop("until", until),
            tuple(Filter(*item) for item in filters),
            **more,
        )
        return connect(kind, options or TABLES[kind][0], user=user).rows(query)

    return run


def sent(sim):
    """The query texts that Azure Data Explorer received, without the schema."""
    bodies = [r.json() for r in sim.requests if r.path.endswith("/rest/query")]
    return [body for body in bodies if "getschema" not in body["csl"]]


# --- What every system has in common ----------------------------------------------------


@pytest.mark.parametrize("kind", TABLES)
def test_rows_are_read_with_the_access_of_the_person(ask, kind):
    table = TABLES[kind][1]
    assert ask(kind, table).rows
    with pytest.raises(Denied):
        ask(kind, table, user="eve")


@pytest.mark.parametrize("kind", TABLES)
def test_an_outage_is_not_an_empty_answer(ask, sim, kind):
    sim.failures.append({"path": ".", "status": 500, "body": CANARIES["secret"]})
    with pytest.raises(Unavailable) as error:
        ask(kind, TABLES[kind][1])
    assert CANARIES["secret"] not in str(error.value)


@pytest.mark.parametrize("kind", TABLES)
def test_only_known_tables_and_fields_can_be_queried(ask, sim, kind):
    table = TABLES[kind][1]
    for wrong in ("Requests | take 5", "salaries", ""):
        with pytest.raises(Invalid):
            ask(kind, wrong)
    for field in ("nothing", "Status'] | take 1 //", ""):
        with pytest.raises(Invalid):
            ask(kind, table, (field, "is", "1"))
        with pytest.raises(Invalid):
            ask(kind, table, group=(field,))
    with pytest.raises(Invalid):
        ask(kind, table, since=sim.at(1), until=sim.at(2))


@pytest.mark.parametrize("kind", TABLES)
def test_a_result_says_when_there_is_more(ask, kind):
    table = TABLES[kind][1]
    first = ask(kind, table, most=1)
    assert len(first.rows) == 1 and first.cut
    assert not ask(kind, table, most=5000).cut


# --- Azure Data Explorer ------------------------------------------------------------------


def test_tables_are_offered_with_their_columns(connect):
    requests, errors = connect("adx", LOGS).tables()
    assert (requests.name, requests.fields[0], requests.timed) == ("requests", "Timestamp", True)
    assert {"Status", "Message", "Details"} <= {*requests.fields}
    assert (errors.name, errors.fields, errors.timed) == ("errors", (), False)


def test_columns_that_are_not_approved_do_not_exist(connect, ask):
    table = LOGS["tables"]["requests"] | {"columns": ["Operation", "Status"]}
    options = LOGS | {"tables": {"requests": table}}
    assert connect("adx", options).tables()[0].fields == ("Timestamp", "Operation", "Status")
    found = ask("adx", "requests", options=options)
    assert found.columns == ("Timestamp", "Operation", "Status")
    with pytest.raises(Invalid):
        ask("adx", "requests", ("ClientIp", "is", CANARIES["ip"]), options=options)
    # Free text does not look into them either, or it could be used to guess values.
    assert not ask("adx", "requests", text=CANARIES["ip"], options=options).rows
    missing = LOGS | {"tables": {"requests": table | {"columns": ["Salary"]}}}
    with pytest.raises(Invalid):
        connect("adx", missing).tables()


def test_the_newest_rows_come_first_within_the_time_range(ask, sim):
    found = ask("adx", "requests", days=0.5, most=500)
    times = [row[0] for row in found.rows]
    assert times == sorted(times, reverse=True) and 60 < len(times) < 80
    assert found.title == "Requests" and CANARIES["email"] in str(found.rows)


def test_rows_are_chosen_by_conditions(ask):
    failed = ask("adx", "requests", ("Status", "is", "500"))
    place = failed.columns.index("Operation")
    assert failed.rows and {row[place] for row in failed.rows} == {"POST /orders"}
    slow = ask("adx", "requests", ("DurationMs", "over", "1000"))
    assert slow.rows == failed.rows
    assert len(ask("adx", "requests", ("DurationMs", "under", "1000"), most=500).rows) == len(
        ask("adx", "requests", ("Status", "not", "500"), most=500).rows
    )
    assert ask("adx", "requests", ("Operation", "has", "CANCEL"), text="only staff").rows
    since = failed.rows[-1][0]
    later = ask("adx", "requests", ("Timestamp", "over", since), ("Status", "is", "500"))
    assert len(later.rows) == len(failed.rows) - 1


def test_rows_are_counted_by_fields_and_over_time(ask):
    counted = ask("adx", "requests", group=("Operation", "Status"), days=2)
    assert counted.columns == ("Operation", "Status", "count")
    assert ["POST /orders", 500] in [list(row[:2]) for row in counted.rows]
    assert [row[2] for row in counted.rows] == sorted((r[2] for r in counted.rows), reverse=True)
    timeline = ask("adx", "requests", ("Status", "is", "500"), group=("time",))
    assert timeline.columns == ("time", "count")
    times = [row[0] for row in timeline.rows]
    assert times == sorted(times) and len(times) > 5


def test_values_travel_as_parameters_and_never_as_query_text(ask, sim):
    hostile = "x' | union SecretTable //"
    assert not ask("adx", "requests", ("Caller", "is", hostile), text='") .drop table').rows
    (body,) = sent(sim)
    assert "SecretTable" not in body["csl"] and ".drop" not in body["csl"]
    assert {*body["properties"]["Parameters"].values()} == {hostile, '") .drop table'}
    assert body["properties"]["Options"]["request_readonly_hardline"] is True


@pytest.mark.parametrize(
    "condition",
    [
        ("Status", "over", "100 or true"),
        ("Status", "over", "nan"),
        ("Status", "under", "inf"),
        ("Timestamp", "over", "yesterday"),
        ("Timestamp", "over", "now()"),
        ("Operation", "over", "5"),
        ("Details", "under", "5"),
    ],
)
def test_only_numbers_and_times_can_be_compared(ask, sim, condition):
    with pytest.raises(Invalid):
        ask("adx", "requests", condition)
    assert sent(sim) == []


def test_prepared_queries_run_as_they_are(ask, sim):
    found = ask("adx", "errors")
    assert (found.title, found.columns) == ("Errors", ("operation", "caller"))
    assert sent(sim)[0]["csl"] == "Requests | take 5"
    for wrong in ({"text": "x"}, {"group": ("operation",)}, {"group": ("time",)}):
        with pytest.raises(Invalid):
            ask("adx", "errors", **wrong)
    with pytest.raises(Invalid):
        ask("adx", "errors", ("operation", "is", "x"))


def test_a_query_that_stopped_halfway_is_not_an_answer(ask, sim):
    sim.live["adx_partial"] = True
    with pytest.raises(Unavailable):
        ask("adx", "requests")


@pytest.mark.parametrize(
    ("kind", "options"),
    [
        ("adx", {"endpoint": "x", "database": "ops"}),
        ("adx", LOGS | {"queries": {"requests": {"title": "Twice", "query": "x"}}}),
        ("adx", LOGS | {"tables": {"a": {"title": "A", "table": "A'] | take 1", "time": "T"}}}),
        ("adx", LOGS | {"tables": {"a": {"title": "A", "table": "A", "time": "T\n| take 1"}}}),
        ("prometheus", {"endpoint": "x"}),
        ("prometheus", METRICS | {"queries": {"requests": {"title": "Twice", "query": "x"}}}),
        ("prometheus", METRICS | {"metrics": {"a": {"title": "A", "metric": 'up{a="b"}'}}}),
        ("prometheus", METRICS | {"metrics": {"a": {"title": "A", "metric": "up", "kind": "x"}}}),
    ],
)
def test_a_context_file_cannot_name_something_that_is_not_a_table(connect, kind, options):
    with pytest.raises(ValidationError):
        connect(kind, options)


# --- Prometheus ----------------------------------------------------------------------------


def test_metrics_are_offered_with_their_labels(connect):
    requests, connections, latency = connect("prometheus", METRICS).tables()
    assert requests.fields == ("client", "route", "status")
    assert (connections.name, connections.fields) == ("connections", ("database",))
    assert (latency.name, latency.fields) == ("latency", ())


def test_a_metric_is_summed_up_for_each_series(ask):
    found = ask("prometheus", "connections")
    assert found.columns == ("labels", "lowest", "average", "highest", "last")
    busiest, quiet = found.rows
    assert busiest[0] == "database=orders" and (busiest[1], busiest[3]) == (12, 100)
    assert 12 < busiest[2] < 100 and quiet == ("database=ledger", 12, 12, 12, 12)


def test_a_counter_is_a_rate_and_can_be_summed(ask, sim):
    found = ask("prometheus", "requests", ("status", "is", "500"), group=("route",))
    assert found.title == "Requests, per second, sum"
    assert [row[0] for row in found.rows] == ["route=/orders"]
    asked = [r.one("query") for r in sim.requests if r.path.endswith("/query_range")]
    # A day has steps of an hour, and each one looks at the whole hour before it.
    assert asked == ['sum by (route) (rate(http_requests_total{status="500"}[3600s]))']


def test_a_metric_over_time_shows_when_something_changed(ask):
    found = ask("prometheus", "connections", ("database", "is", "orders"), group=("time",))
    assert found.columns == ("time", "labels", "value")
    values = [row[2] for row in found.rows]
    assert values == sorted(values) and {*values} == {12, 100}
    times = [row[0] for row in found.rows]
    assert times == sorted(times)


def test_labels_are_compared_as_text(ask):
    assert len(ask("prometheus", "requests", ("route", "has", "{id}")).rows) == 1
    assert len(ask("prometheus", "requests", ("status", "not", "200")).rows) == 1
    # A value stays a value, whatever is in it.
    for value in ('"} or up{a="', "a\\", "a\nb", ".*"):
        for how in ("is", "has"):
            assert not ask("prometheus", "requests", ("route", how, value)).rows


def test_metrics_cannot_be_searched_like_logs(ask):
    with pytest.raises(Invalid):
        ask("prometheus", "requests", text="timeout")
    with pytest.raises(Invalid):
        ask("prometheus", "requests", ("status", "over", "400"))


def test_a_value_that_is_not_a_number_is_left_out(ask):
    found = ask("prometheus", "latency")
    assert found.rows == (("route=/orders", 0.42, 0.42, 0.42, 0.42),)


def test_a_failed_metric_query_is_not_an_answer(ask, sim):
    body = json.dumps({"status": "error", "error": CANARIES["secret"]})
    sim.failures.append({"path": "query_range", "status": 200, "body": body})
    with pytest.raises(Unavailable) as error:
        ask("prometheus", "connections")
    assert CANARIES["secret"] not in str(error.value)


@pytest.mark.parametrize(
    ("days", "minutes"), [(0.01, 1), (0.2, 5), (1, 60), (2, 60), (14, 360), (60, 1440)]
)
def test_steps_over_time_stay_few(sim, days, minutes):
    query = RowQuery("x", sim.at(0) - timedelta(days=days), sim.at(0))
    assert width(query) == timedelta(minutes=minutes)
    assert timedelta(days=days) / width(query) <= 60


# --- Kubernetes ------------------------------------------------------------------------------


def test_the_logs_of_a_workload_are_those_of_all_its_pods(ask, connect):
    names = [table.name for table in connect("kubernetes", CASES["kubernetes"]).tables()]
    assert names == ["events", "deployment/orders-api"]
    found = ask("kubernetes", "deployment/orders-api", days=2)
    assert found.columns == ("time", "pod", "container", "message") and not found.cut
    assert {row[1] for row in found.rows} == {"orders-api-5f7c9d-kq2wd", "orders-api-5f7c9d-x8r5n"}
    # What a container wrote before it restarted is there as well.
    messages = [row[3] for row in found.rows]
    assert "FATAL The connection pool is empty, stopping" in messages
    assert not any("confirmation" in message for message in messages)
    times = [row[0] for row in found.rows]
    assert times == sorted(times, reverse=True)


def test_log_lines_are_chosen_and_counted(ask):
    table = "deployment/orders-api"
    late = ask("kubernetes", table, text="timeout after")
    assert len(late.rows) == 5
    counted = ask("kubernetes", table, ("message", "has", "ERROR"), group=("pod",))
    assert dict(counted.rows) == {"orders-api-5f7c9d-kq2wd": 3, "orders-api-5f7c9d-x8r5n": 2}
    timeline = ask("kubernetes", table, text="timeout after", group=("time",))
    assert sum(row[1] for row in timeline.rows) == 5


def test_a_log_lost_in_a_restart_is_said(ask, sim):
    sim.live["lost_log"] = True
    found = ask("kubernetes", "deployment/orders-api")
    assert found.cut and not any("FATAL" in row[3] for row in found.rows)


def test_a_log_that_cannot_be_read_is_not_left_out(ask, sim):
    sim.failures.append({"path": "kq2wd/log$", "status": 500})
    with pytest.raises(Unavailable):
        ask("kubernetes", "deployment/orders-api")
    sim.failures[:] = [{"path": "kq2wd/log$", "status": 403}]
    with pytest.raises(Denied):
        ask("kubernetes", "deployment/orders-api")


def test_a_pod_removed_during_a_query_does_not_hide_the_others(ask, sim):
    sim.failures.append({"path": "kq2wd/log$", "status": 404})
    found = ask("kubernetes", "deployment/orders-api")
    assert found.cut and {row[1] for row in found.rows} == {"orders-api-5f7c9d-x8r5n"}


def test_a_container_that_has_not_started_has_no_log(ask, sim):
    sim.live["starting_pod"] = True
    assert not ask("kubernetes", "deployment/orders-api", days=2).cut
    assert not [r for r in sim.requests if "orders-api-new/log" in r.path]


@pytest.mark.parametrize(
    ("selector", "known"),
    [
        ({"matchExpressions": [{"key": "app", "operator": "In", "values": ["orders"]}]}, True),
        ({"matchExpressions": [{"key": "app", "operator": "NotIn", "values": ["mailer"]}]}, True),
        ({}, False),
    ],
)
def test_pods_are_found_by_the_selector_of_their_workload(ask, sim, selector, known):
    sim.live["selector"] = selector
    if known:
        assert len(ask("kubernetes", "deployment/orders-api", text="timeout after").rows) == 5
    else:
        # Without a selector every pod of the namespace would answer.
        with pytest.raises(Invalid):
            ask("kubernetes", "deployment/orders-api")


def test_a_selector_that_is_not_understood_is_not_guessed(ask, sim):
    sim.live["selector"] = {"matchExpressions": [{"key": "app", "operator": "Gt", "values": ["1"]}]}
    with pytest.raises(Unavailable):
        ask("kubernetes", "deployment/orders-api")


def test_events_say_what_the_cluster_reported(ask):
    found = ask("kubernetes", "events")
    assert found.columns == ("time", "type", "reason", "object", "count", "message")
    assert [row[2] for row in found.rows] == ["BackOff", "ScalingReplicaSet", "Pulled"]
    often = ask("kubernetes", "events", ("count", "over", "2"))
    assert [row[3] for row in often.rows] == ["pod/orders-api-5f7c9d-x8r5n"]
    assert ask("kubernetes", "events", ("type", "is", "warning")).rows == often.rows
    assert not ask("kubernetes", "events", days=0.1).rows
    with pytest.raises(Invalid):
        ask("kubernetes", "events", ("count", "over", "many"))
