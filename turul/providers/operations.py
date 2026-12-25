"""Approved, bounded telemetry queries. Reviews can select none but these."""

from __future__ import annotations

import math
from typing import Any

from pydantic import Field, field_validator

from ..contracts import Contract, Fact, Slug
from ..errors import Unavailable
from .sdk import FactProvider, FactQuery, HttpOptions, items, pick, register

MAX_ROWS = 50


class NamedQuery(Contract):
    title: str = Field(min_length=1, max_length=200)
    query: str = Field(min_length=1, max_length=4000)


def _table(columns: list[str], rows: list[list[Any]]) -> str:
    lines = ["\t".join(columns)]
    lines += ["\t".join("" if cell is None else str(cell)[:200] for cell in row) for row in rows]
    return "\n".join(lines)


class AdxOptions(HttpOptions):
    database: str = Field(pattern=r"^[A-Za-z0-9_. -]{1,260}$")
    queries: dict[Slug, NamedQuery] = Field(min_length=1, max_length=20)

    @field_validator("queries")
    @classmethod
    def _read_only(cls, queries: dict[str, NamedQuery]) -> dict[str, NamedQuery]:
        if any(item.query.lstrip().startswith(".") for item in queries.values()):
            raise ValueError("management commands are not allowed")
        return queries


@register
class AzureDataExplorer(FactProvider):
    kind = "adx"
    family = "operations"
    options_model = AdxOptions
    sensitive = True

    def _query(self, text: str) -> tuple[list[str], list[list[Any]]]:
        answer = self.http.post(
            "/v1/rest/query",
            {
                "db": self.options.database,
                "csl": text,
                "properties": {
                    "Options": {
                        "request_readonly_hardline": True,
                        "query_take_max_records": MAX_ROWS,
                        "servertimeout": "00:00:15",
                    }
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
        return columns, rows[:MAX_ROWS]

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


class PrometheusOptions(HttpOptions):
    queries: dict[Slug, NamedQuery] = Field(min_length=1, max_length=20)


@register
class Prometheus(FactProvider):
    kind = "prometheus"
    family = "operations"
    accepts = ("bearer", "basic")
    options_model = PrometheusOptions
    sensitive = True

    def _query(self, text: str) -> list[Any]:
        answer = self.http.json(
            "/api/v1/query", params={"query": text, "timeout": "15s", "limit": MAX_ROWS}
        )
        if pick(answer, "status") != "success":
            raise Unavailable("the telemetry query did not finish")
        result = pick(answer, "data", "result", default=[])
        if pick(answer, "data", "resultType") == "scalar":
            return [{"metric": {}, "value": result}]
        return result[:MAX_ROWS]

    def check(self) -> None:
        self._query("vector(1)")

    def facts(self, query: FactQuery) -> list[Fact]:
        found = []
        for name, item in self.options.queries.items():
            series = self._query(item.query)
            rows, values = [], []
            for entry in series:
                labels = pick(entry, "metric", default={})
                value = pick(entry, "value", 1, default="")
                rows.append([", ".join(f"{k}={v}" for k, v in sorted(labels.items())), value])
                try:
                    values.append(float(value))
                except ValueError:
                    continue
            finite = [value for value in values if math.isfinite(value)]
            found.append(
                self.fact(
                    "telemetry",
                    item.title,
                    f"query {name}",
                    attributes={"series": len(rows), "maximum": max(finite, default=None)},
                    text=_table(["labels", "value"], rows),
                )
            )
        return found
