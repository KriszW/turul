"""PostgreSQL: the text of repository files, by content, and what was parsed from them.

Nothing here knows who may read what. A caller passes the ids of files that it found in a
listing made with the person's own account, and only those are ever looked at.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import timedelta

from .database import Database

# Passages that are ranked for one search.
CANDIDATES = 200


@dataclass(frozen=True, slots=True)
class Found:
    file: int
    first: int
    last: int
    title: str
    score: float


class Files:
    def __init__(self, database: Database):
        self._database = database

    def known(self, binding: str, entries: Collection[tuple[str, str]]) -> dict[tuple, int]:
        """The ids of files that were stored before, by path and digest."""
        if not entries:
            return {}
        paths, digests = zip(*entries, strict=True)
        with self._database.connection() as connection:
            rows = connection.execute(
                """select f.id, f.path, f.digest
                   from unnest(%s::text[], %s::text[]) as wanted (path, digest)
                   join files f on f.binding = %s
                     and f.path = wanted.path and f.digest = wanted.digest""",
                ([*paths], [*digests], binding),
            ).fetchall()
            connection.execute(
                """update files set used_on = current_date
                   where id = any(%s) and used_on < current_date""",
                ([row["id"] for row in rows],),
            )
        return {(row["path"], row["digest"]): row["id"] for row in rows}

    def add(
        self,
        binding: str,
        path: str,
        digest: str,
        text: str | None,
        passages: Iterable[tuple[int, int, str, str]] = (),
    ) -> int:
        """Store a file once. ``text`` is None for content that cannot be searched."""
        with self._database.connection() as connection:
            row = connection.execute(
                """insert into files (binding, path, digest, body) values (%s, %s, %s, %s)
                   on conflict (binding, path, digest) do nothing returning id""",
                (binding, path, digest, text),
            ).fetchone()
            if row is None:
                # Another worker was faster and has stored the passages as well.
                row = connection.execute(
                    "select id from files where binding = %s and path = %s and digest = %s",
                    (binding, path, digest),
                ).fetchone()
                assert row
                return row["id"]
            with connection.cursor() as cursor:
                cursor.executemany(
                    "insert into passages values (%s, %s, %s, %s, %s::tsvector)",
                    [(row["id"], *passage) for passage in passages],
                )
        return row["id"]

    def search(self, files: Sequence[int], terms: Sequence[str]) -> list[Found]:
        """The best passages of these files. Rare terms count for more than common ones."""
        if not files or not terms:
            return []
        with self._database.connection() as connection:
            rows = connection.execute(
                """with terms as (
                     select term::tsquery as term from unnest(%(terms)s::text[]) as term
                   ), hits as materialized (
                     select p.file_id, p.first_line, p.last_line, p.title, p.words, t.term
                     from terms t join passages p on p.words @@ t.term
                     where p.file_id = any(%(files)s)
                   ), weights as (
                     select term, ln(1 + (select count(*) from passages
                                          where file_id = any(%(files)s))::float
                                       / count(*)) as weight
                     from hits group by term
                   )
                   select file_id as file, first_line as first, last_line as last, title,
                     sum(weight * (0.3 + ts_rank(words, term))) as score
                   from hits join weights using (term)
                   group by file_id, first_line, last_line, title
                   order by score desc, file_id, first_line limit %(most)s""",
                {"terms": [*terms], "files": [*files], "most": CANDIDATES},
            ).fetchall()
        return [Found(**row) for row in rows]

    def containing(self, files: Sequence[int], text: str, most: int = 50) -> list[int]:
        """Files with exactly this text in them, whatever its case."""
        pattern = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with self._database.connection() as connection:
            rows = connection.execute(
                """select id from files where id = any(%s) and body ilike %s
                   order by path, id limit %s""",
                ([*files], f"%{pattern}%", most),
            ).fetchall()
        return [row["id"] for row in rows]

    def bodies(self, files: Collection[int]) -> dict[int, str]:
        with self._database.connection() as connection:
            rows = connection.execute(
                "select id, body from files where id = any(%s) and body is not null", ([*files],)
            ).fetchall()
        return {row["id"]: row["body"] for row in rows}

    def graphs(self, files: Collection[int], scope: str) -> dict[int, bytes]:
        """What was parsed from these files with the same parser and settings."""
        with self._database.connection() as connection:
            rows = connection.execute(
                "select file_id, graph from graphs where file_id = any(%s) and scope = %s",
                ([*files], scope),
            ).fetchall()
        return {row["file_id"]: row["graph"] for row in rows}

    def add_graphs(self, scope: str, graphs: Iterable[tuple[int, bytes]]) -> None:
        with self._database.connection() as connection, connection.cursor() as cursor:
            cursor.executemany(
                """insert into graphs (file_id, scope, graph)
                   select id, %s, %s from files where id = %s
                   on conflict (file_id) do update
                     set scope = excluded.scope, graph = excluded.graph""",
                [(scope, graph, file) for file, graph in graphs],
            )

    def purge(self, unused: timedelta) -> int:
        """Remove files that no listing has contained for a while."""
        with self._database.connection() as connection:
            return connection.execute(
                "delete from files where used_on < current_date - %s::interval", (unused,)
            ).rowcount
