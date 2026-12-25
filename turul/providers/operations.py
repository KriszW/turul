"""Logs and metrics from Azure Data Explorer and Prometheus.

The operator approves tables, metrics and prepared queries in the context file. Everything
else about a query is built here from checked parts, so that no text can become a query.
"""

from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any, Literal, Self

from pydantic import Field, field_validator, model_validator

from ..contracts import Contract, Fact, Slug
from ..errors import Invalid, Unavailable
from .sdk import (
    FactProvider,
    FactQuery,
    Filter,
    HttpOptions,
    RowQuery,
    Rows,
    Table,
    Tabular,
    iso,
    items,
    moment,
    number,
    pick,
    register,
    width,
)

MAX_ROWS = 50
COLUMN = r"^[A-Za-z0-9_][A-Za-z0-9_. -]{0,199}$"
NUMBERS = frozenset({"int", "long", "real", "decimal"})


class NamedQuery(Contract):
    title: str = Field(min_length=1, max_length=200)
    query: str = Field(min_length=1, max_length=4000)


def _table(columns: list[str], rows: list[list[Any]]) -> str:
    lines = ["\t".join(columns)]
    lines += ["\t".join("" if cell is None else str(cell) for cell in row) for row in rows]
    return "\n".join(lines)


class LogTable(Contract):
    title: str = Field(min_length=1, max_length=200)
    table: str = Field(pattern=COLUMN)
    time: str = Field(pattern=COLUMN, description="The column that says when a row was written")
    columns: list[str] = Field(
        default_factory=list, max_length=100, description="Leave out to allow every column"
    )


class AdxOptions(HttpOptions):
    database: str = Field(pattern=r"^[A-Za-z0-9_. -]{1,260}$")
    queries: dict[Slug, NamedQuery] = Field(default_factory=dict, max_length=20)
    tables: dict[Slug, LogTable] = Field(default_factory=dict, max_length=50)

    @field_validator("queries")
    @classmethod
    def _read_only(cls, queries: dict[str, NamedQuery]) -> dict[str, NamedQuery]:
        if any(item.query.lstrip().startswith(".") for item in queries.values()):
            raise ValueError("management commands are not allowed")
        return queries

    @model_validator(mode="after")
    def _something(self) -> Self:
        _distinct(self.queries, self.tables, "tables")
        return self


def _distinct(queries: dict[str, Any], others: dict[str, Any], what: str) -> None:
    if not queries and not others:
        raise ValueError(f"name at least one of {what} or queries")
    if both := sorted({*queries} & {*others}):
        raise ValueError(f"'{both[0]}' is used twice")


@register
class AzureDataExplorer(FactProvider, Tabular):
    kind = "adx"
    family = "operations"
    options_model = AdxOptions
    sensitive = True

    def _query(
        self, text: str, most: int = MAX_ROWS, values: dict[str, str] | None = None
    ) -> tuple[list[str], list[list[Any]]]:
        answer = self.http.post(
            "/v1/rest/query",
            {
                "db": self.options.database,
                "csl": text,
                "properties": {
                    "Options": {
                        "request_readonly_hardline": True,
                        "query_take_max_records": most,
                        "servertimeout": "00:00:30",
                    },
                    "Parameters": values or {},
                },
            },
        )
        columns = [
            str(pick(column, "ColumnName", default=""))
            for column in items(answer, "Tables", 0, "Columns")
        ]
        rows = items(answer, "Tables", 0, "Rows")
        if any(isinstance(row, dict) for row in rows):
            raise Unavailable("the telemetry query did not finish")
        return columns, rows[:most]

    def check(self) -> None:
        self._query("print ok=1")

    def facts(self, query: FactQuery) -> list[Fact]:
        found = []
        for name, item in self.options.queries.items():
            columns, rows = self._query(item.query)
            found.append(
                self.fact(
                    "telemetry",
                    item.title,
                    f"query {name}",
                    attributes={"rows": len(rows)},
                    text=_table(columns, rows),
                )
            )
        return found

    def _columns(self, spec: LogTable) -> dict[str, str]:
        """The type of each column that may be used, by name."""
        if spec.table not in self._types:
            text = f"['{spec.table}'] | getschema | project ColumnName, ColumnType"
            _, rows = self._query(text, 1000)
            self._types[spec.table] = {
                str(pick(row, 0)): str(pick(row, 1))
                for row in rows
                if re.fullmatch(COLUMN, str(pick(row, 0)))
            }
        types = self._types[spec.table]
        if missing := [name for name in [spec.time, *spec.columns] if name not in types]:
            raise Invalid(f"'{self.name}' has no column '{missing[0]}' in '{spec.table}'")
        allowed = [spec.time, *spec.columns] if spec.columns else [spec.time, *types]
        return {name: types[name] for name in allowed}

    def __init__(self, *arguments: Any):
        super().__init__(*arguments)
        self._types: dict[str, dict[str, str]] = {}

    def tables(self) -> list[Table]:
        prepared = [
            Table(name, item.title, (), timed=False) for name, item in self.options.queries.items()
        ]
        return [
            Table(name, spec.title, tuple(self._columns(spec)))
            for name, spec in self.options.tables.items()
        ] + prepared

    def rows(self, query: RowQuery) -> Rows:
        self.table(query)
        if prepared := self.options.queries.get(query.table):
            if query.group or query.text:
                raise Invalid(f"'{query.table}' is a prepared query and takes no conditions")
            columns, found = self._query(prepared.query, query.most + 1)
            title = prepared.title
        else:
            spec = self.options.tables[query.table]
            text, values = built(spec, self._columns(spec), query)
            columns, found = self._query(text, query.most + 1, values)
            title = spec.title
        rows = tuple(tuple(row) for row in found[: query.most])
        return Rows(title, tuple(columns), rows, len(found) > query.most)


def built(spec: LogTable, types: dict[str, str], query: RowQuery) -> tuple[str, dict[str, str]]:
    """The query and its parameters. Values are only ever parameters, never query text."""
    values: dict[str, str] = {}

    def given(value: str) -> str:
        values[f"p{len(values)}"] = value
        return f"p{len(values) - 1}"

    def text(name: str) -> str:
        return f"['{name}']" if types[name] == "string" else f"tostring(['{name}'])"

    def condition(item: Filter) -> str:
        if item.op in ("over", "under"):
            sign = ">" if item.op == "over" else "<"
            if types[item.field] in NUMBERS:
                return f"todouble(['{item.field}']) {sign} {number(item)!r}"
            if types[item.field] == "datetime" and (at := moment(item.value)):
                return f"['{item.field}'] {sign} datetime({iso(at)})"
            raise Invalid(f"'{item.field}' cannot be compared with '{item.value}'")
        sign = {"is": "=~", "not": "!~", "has": "contains"}[item.op]
        return f"{text(item.field)} {sign} {given(item.value)}"

    time = f"['{spec.time}']"
    lines = [
        f"['{spec.table}']",
        f"| where {time} between (datetime({iso(query.since)}) .. datetime({iso(query.until)}))",
    ]
    if query.text:
        name = given(query.text)
        lines.append(
            "| where " + " or ".join(f"{text(column)} contains {name}" for column in types)
        )
    lines += [f"| where {condition(item)}" for item in query.filters]
    if query.group:
        step = int(width(query).total_seconds())
        keys = {
            name: f"['{name}'] = bin({time}, {step}s)" if name == "time" else f"['{name}']"
            for name in query.group
        }
        lines.append(f"| summarize ['count'] = count() by {', '.join(keys.values())}")
        lines.append(f"| top {query.most + 1} by ['count'] desc")
        if "time" in keys:
            lines.append("| order by ['time'] asc")
        columns = [*keys, "count"]
    else:
        lines.append(f"| top {query.most + 1} by {time} desc")
        columns = [*types]
    lines.append("| project " + ", ".join(f"['{name}']" for name in columns))
    names = ", ".join(f"{name}:string" for name in values)
    head = [f"declare query_parameters({names});"] if values else []
    return "\n".join([*head, *lines]), values


class Metric(Contract):
    title: str = Field(min_length=1, max_length=200)
    metric: str = Field(pattern=r"^[a-zA-Z_:][a-zA-Z0-9_:]{0,199}$")
    kind: Literal["counter", "gauge"] = Field(
        default="gauge", description="A counter only grows and is shown as a rate per second"
    )


class PrometheusOptions(HttpOptions):
    queries: dict[Slug, NamedQuery] = Field(default_factory=dict, max_length=20)
    metrics: dict[Slug, Metric] = Field(default_factory=dict, max_length=50)

    @model_validator(mode="after")
    def _something(self) -> Self:
        _distinct(self.queries, self.metrics, "metrics")
        return self


@register
class Prometheus(FactProvider, Tabular):
    kind = "prometheus"
    family = "operations"
    accepts = ("bearer", "basic")
    options_model = PrometheusOptions
    sensitive = True

    def _get(self, path: str, **params: Any) -> Any:
        answer = self.http.json(f"/api/v1/{path}", params=params)
        if pick(answer, "status") != "success":
            raise Unavailable("the telemetry query did not finish")
        return pick(answer, "data", default=[])

    def _query(self, text: str) -> list[Any]:
        data = self._get("query", query=text, timeout="15s", limit=MAX_ROWS)
        result = pick(data, "result", default=[])
        if pick(data, "resultType") == "scalar":
            return [{"metric": {}, "value": result}]
        return result[:MAX_ROWS]

    def check(self) -> None:
        self._query("vector(1)")

    def facts(self, query: FactQuery) -> list[Fact]:
        found = []
        for name, item in self.options.queries.items():
            series = self._query(item.query)
            rows = [[_labels(row), pick(row, "value", 1, default="")] for row in series]
            values = [value for _, text in rows if (value := _finite(text)) is not None]
            found.append(
                self.fact(
                    "telemetry",
                    item.title,
                    f"query {name}",
                    attributes={"series": len(rows), "maximum": max(values, default=None)},
                    text=_table(["labels", "value"], rows),
                )
            )
        return found

    def tables(self) -> list[Table]:
        prepared = [Table(name, item.title, ()) for name, item in self.options.queries.items()]
        found = []
        for name, item in self.options.metrics.items():
            if name not in self._names:
                labels = self._get("labels", **{"match[]": item.metric})
                self._names[name] = tuple(str(label) for label in labels if label != "__name__")
            found.append(Table(name, item.title, self._names[name]))
        return found + prepared

    def __init__(self, *arguments: Any):
        super().__init__(*arguments)
        self._names: dict[str, tuple[str, ...]] = {}

    def rows(self, query: RowQuery) -> Rows:
        """The lowest, average, highest and last value of each series, or values over time."""
        self.table(query)
        if query.text:
            raise Invalid("metrics have no text to search. Use a filter on a label")
        step = int(width(query).total_seconds())
        prepared = self.options.queries.get(query.table)
        names = [name for name in query.group if name != "time"]
        if prepared:
            text, title = prepared.query, prepared.title
        else:
            item = self.options.metrics[query.table]
            text = item.metric + "{" + ",".join(map(_matcher, query.filters)) + "}"
            title = item.title
            if item.kind == "counter":
                text, title = f"rate({text}[{max(step, 300)}s])", f"{title}, per second"
            if names:
                how = "sum" if item.kind == "counter" else "avg"
                text, title = f"{how} by ({', '.join(names)}) ({text})", f"{title}, {how}"
        data = self._get(
            "query_range",
            query=text,
            start=iso(query.since),
            end=iso(query.until),
            step=step,
            timeout="30s",
        )
        found: list[tuple[Any, ...]] = []
        for series in pick(data, "result", default=[]):
            points = [
                (pick(point, 0), value)
                for point in pick(series, "values", default=[])
                if (value := _finite(pick(point, 1))) is not None
            ]
            if "time" in query.group:
                found += [(_when(at), _labels(series), value) for at, value in points]
            elif points:
                values = [value for _, value in points]
                average = sum(values) / len(values)
                spread = (min(values), average, max(values), values[-1])
                found.append((_labels(series), *(float(f"{value:.6g}") for value in spread)))
        if "time" in query.group:
            columns = ("time", "labels", "value")
            found.sort(key=lambda row: row[0])
        else:
            columns = ("labels", "lowest", "average", "highest", "last")
            found.sort(key=lambda row: -row[3])
        return Rows(title, columns, tuple(found[: query.most]), len(found) > query.most)


def _matcher(item: Filter) -> str:
    if item.op in ("over", "under"):
        raise Invalid("a label of a metric can only be compared as text")
    value = re.escape(item.value) if item.op == "has" else item.value
    quoted = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    if item.op == "has":
        return f'{item.field}=~".*{quoted}.*"'
    return f'{item.field}{"=" if item.op == "is" else "!="}"{quoted}"'


def _labels(series: Any) -> str:
    labels = pick(series, "metric", default={})
    return ", ".join(f"{key}={value}" for key, value in sorted(labels.items()))


def _when(value: Any) -> str:
    at = moment(value)
    return iso(at) if isinstance(at, datetime) else ""


def _finite(value: Any) -> float | None:
    try:
        found = float(value)
    except (TypeError, ValueError):
        return None
    return found if math.isfinite(found) else None
