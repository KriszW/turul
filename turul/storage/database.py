"""PostgreSQL: jobs, results, linked accounts and the usage ledger."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import AbstractContextManager
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from ..contracts import (
    Answer,
    Pin,
    Question,
    QuestionRequest,
    QuestionSummary,
    Review,
    ReviewRequest,
    ReviewResult,
    ReviewState,
    ReviewSummary,
    UsageRow,
    UsageTotal,
)
from ..errors import Conflict, Invalid, NotFound, Unavailable

Kind = Literal["review", "question"]

MIGRATIONS = [
    """
    create table reviews (
        id uuid primary key,
        owner text not null,
        profile text not null,
        title text not null default '',
        state text not null default 'queued',
        request jsonb not null,
        submission text,
        workspace_revision text not null,
        pins jsonb not null default '[]',
        contributors jsonb not null default '{}',
        result jsonb,
        failure text,
        findings integer,
        created_at timestamptz not null default now(),
        finished_at timestamptz,
        expires_at timestamptz not null,
        artifact uuid,
        claim uuid,
        claimed_until timestamptz,
        inference_started boolean not null default false,
        cancel_requested boolean not null default false,
        attempts integer not null default 0
    );
    create index reviews_queue on reviews (created_at) where state = 'queued';
    create index reviews_claims on reviews (claimed_until) where state = 'running';
    create index reviews_owner on reviews (owner, created_at desc, id desc);
    create unique index reviews_submission on reviews (owner, submission);

    create table principals (
        review_id uuid primary key references reviews on delete cascade,
        identity jsonb not null
    );

    create table accounts (
        owner text not null,
        name text not null,
        sealed bytea not null,
        expires_at timestamptz,
        renewable boolean not null default false,
        updated_at timestamptz not null default now(),
        primary key (owner, name)
    );

    create table calls (
        id uuid primary key,
        owner text not null,
        review_id uuid not null,
        phase text not null,
        sdk text not null,
        model text not null,
        started_at timestamptz not null default now(),
        status text not null default 'started',
        input_tokens bigint,
        output_tokens bigint,
        cache_read_tokens bigint,
        cache_write_tokens bigint,
        ai_credits double precision,
        estimated_usd double precision
    );
    create index calls_owner on calls (owner, started_at desc);

    create table heartbeats (
        worker text primary key,
        workspace_revision text not null,
        seen_at timestamptz not null default now()
    );
    """,
    """
    create extension if not exists pg_trgm;

    create table files (
        id bigint generated always as identity primary key,
        binding text not null,
        path text not null,
        digest text not null,
        body text,
        used_on date not null default current_date,
        unique (binding, path, digest)
    );
    create index files_used on files (used_on);
    create index files_body on files using gin (body gin_trgm_ops);

    create table passages (
        file_id bigint not null references files on delete cascade,
        first_line integer not null,
        last_line integer not null,
        title text not null,
        words tsvector not null,
        primary key (file_id, first_line)
    );
    create index passages_words on passages using gin (words);

    create table graphs (
        file_id bigint primary key references files on delete cascade,
        scope text not null,
        graph bytea not null
    );
    """,
    """
    alter table reviews rename to jobs;
    alter table jobs rename column findings to found;
    alter table jobs add column kind text not null default 'review';
    alter table jobs add column conversation uuid;
    alter table jobs add column progress text not null default '';
    alter index reviews_queue rename to jobs_queue;
    alter index reviews_claims rename to jobs_claims;
    alter index reviews_owner rename to jobs_owner;
    alter index reviews_submission rename to jobs_submission;
    create index jobs_conversation on jobs (conversation, created_at desc);
    alter table principals rename column review_id to job_id;
    alter table calls rename column review_id to job_id;
    """,
]
# What one person can have waiting or running, so nobody can fill the queue alone.
MAX_ACTIVE = 20
RUNTIME_TABLES = (
    "jobs",
    "principals",
    "accounts",
    "heartbeats",
    "files",
    "passages",
    "graphs",
)
# What a finished call reports. The rest of a call never changes and no call is deleted.
CALL_RESULT = (
    "status",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "ai_credits",
    "estimated_usd",
)


def migrate(dsn: str, runtime_role: str | None = None, runtime_password: str = "") -> None:
    """Apply pending migrations and grant the runtime role data access only."""
    with psycopg.connect(dsn) as connection:
        connection.execute("select pg_advisory_xact_lock(7281)")
        connection.execute("create table if not exists schema_version (version integer not null)")
        row = connection.execute("select max(version) from schema_version").fetchone()
        done = row[0] if row and row[0] is not None else 0
        if done > len(MIGRATIONS):
            raise Invalid("the database was created by a newer Turul")
        for number, statements in enumerate(MIGRATIONS[done:], done + 1):
            connection.execute(statements)
            connection.execute("insert into schema_version values (%s)", (number,))
        if runtime_role:
            role = sql.Identifier(runtime_role)
            exists = connection.execute(
                "select 1 from pg_roles where rolname = %s", (runtime_role,)
            ).fetchone()
            verb = sql.SQL("alter" if exists else "create")
            connection.execute(
                sql.SQL("{} role {} login password {}").format(
                    verb, role, sql.Literal(runtime_password)
                )
            )
            tables = sql.SQL(", ").join(map(sql.Identifier, RUNTIME_TABLES))
            result = sql.SQL(", ").join(map(sql.Identifier, CALL_RESULT))
            for statement in (
                sql.SQL("revoke all on {}, calls from {}").format(tables, role),
                sql.SQL("grant select, insert, update, delete on {} to {}").format(tables, role),
                sql.SQL("grant select, insert, update ({}) on calls to {}").format(result, role),
                sql.SQL("grant select on schema_version to {}").format(role),
            ):
                connection.execute(statement)


REQUESTS: dict[Kind, type[ReviewRequest] | type[QuestionRequest]] = {
    "review": ReviewRequest,
    "question": QuestionRequest,
}


def storable(value: Any) -> Any:
    """The same value without null characters, which PostgreSQL cannot store in any text."""
    if isinstance(value, str):
        return value.replace("\0", "\ufffd")
    if isinstance(value, dict):
        return {storable(name): storable(item) for name, item in value.items()}
    if isinstance(value, list | tuple):
        return [storable(item) for item in value]
    return value


class Claim:
    """A leased job. ``token`` fences every later write by this worker."""

    def __init__(self, row: dict[str, Any]):
        self.id: UUID = row["id"]
        self.owner: str = row["owner"]
        self.token: UUID = row["claim"]
        self.kind: Kind = row["kind"]
        self.conversation: UUID | None = row["conversation"]
        self.request = REQUESTS[self.kind].model_validate(row["request"])
        self.workspace_revision: str = row["workspace_revision"]
        self.identity: dict[str, Any] = row["identity"]


class Database:
    def __init__(self, dsn: str, retention: timedelta = timedelta(days=14), size: int = 8):
        self._retention = retention
        self._pool = ConnectionPool(
            dsn,
            min_size=1,
            max_size=size,
            kwargs={"row_factory": dict_row, "connect_timeout": 5},
            open=False,
            timeout=10,
        )

    def open(self) -> Database:
        self._pool.open()
        return self

    def close(self) -> None:
        self._pool.close()

    def connection(self) -> AbstractContextManager[psycopg.Connection]:
        return self._pool.connection()

    def _one(self, query: str, values: Any = ()) -> dict[str, Any] | None:
        with self.connection() as connection:
            return connection.execute(query, values).fetchone()

    def _run(self, query: str, values: Any = ()) -> int:
        with self.connection() as connection:
            return connection.execute(query, values).rowcount

    def check(self) -> None:
        try:
            row = self._one("select max(version) as version from schema_version")
        except (psycopg.Error, TimeoutError):
            raise Unavailable("PostgreSQL is not ready") from None
        if not row or row["version"] != len(MIGRATIONS):
            raise Unavailable("the PostgreSQL schema has not been migrated")

    def check_role(self) -> None:
        """A production service must not be able to change the schema it runs on."""
        row = self._one(
            """select rolsuper or rolcreaterole or exists(
                 select 1 from pg_tables where tablename = 'jobs' and tableowner = current_user
               ) as owner from pg_roles where rolname = current_user"""
        )
        if not row or row["owner"]:
            raise Invalid("production services need the runtime database role, not the owner")

    # --- jobs -----------------------------------------------------------------

    def submit(
        self,
        owner: str,
        identity: dict[str, Any],
        request: ReviewRequest | QuestionRequest,
        title: str,
        workspace_revision: str,
        submission: str | None = None,
        conversation: UUID | None = None,
    ) -> UUID:
        """Queue a job. Repeating a submission key returns the original one.

        A question without a ``conversation`` starts one.
        """
        job = uuid4()
        kind: Kind = "question" if isinstance(request, QuestionRequest) else "review"
        body = request.model_dump(mode="json")
        if storable(body) != body:
            raise Invalid("the request has a null character, which cannot be stored")
        with self.connection() as connection:
            connection.execute("select pg_advisory_xact_lock(hashtext(%s))", (owner,))
            row = connection.execute(
                """insert into jobs
                   (id, owner, kind, conversation, profile, title, request, submission,
                    workspace_revision, expires_at)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s, now() + %s)
                   on conflict (owner, submission) do nothing returning id""",
                (
                    job,
                    owner,
                    kind,
                    (conversation or job) if kind == "question" else None,
                    request.profile,
                    title[:300],
                    Jsonb(body),
                    submission,
                    workspace_revision,
                    self._retention,
                ),
            ).fetchone()
            if row is None:
                row = connection.execute(
                    "select id, kind, request from jobs where owner = %s and submission = %s",
                    (owner, submission),
                ).fetchone()
                assert row
                if row["kind"] != kind or row["request"] != body:
                    raise Conflict("this submission key was used for a different request")
                return row["id"]
            active = connection.execute(
                """select count(*) as count from jobs
                   where owner = %s and state in ('queued', 'running')""",
                (owner,),
            ).fetchone()
            if active and active["count"] > MAX_ACTIVE:
                raise Conflict(
                    f"you already have {MAX_ACTIVE} unfinished questions and reviews",
                    "too_many_jobs",
                )
            connection.execute("insert into principals values (%s, %s)", (job, Jsonb(identity)))
        return job

    def _job(self, owner: str, job: UUID, kind: Kind) -> dict[str, Any]:
        row = self._one(
            """select * from jobs
               where owner = %s and id = %s and kind = %s and expires_at > now()""",
            (owner, job, kind),
        )
        if row is None:
            raise NotFound(f"no such {kind}")
        return row

    def get(self, owner: str, review: UUID) -> Review:
        row = self._job(owner, review, "review")
        return Review(
            **_summary(row),
            request=ReviewRequest.model_validate(row["request"]),
            workspace_revision=row["workspace_revision"],
            pins=[Pin.model_validate(pin) for pin in row["pins"]],
            result=ReviewResult.model_validate(row["result"]) if row["result"] else None,
        )

    def question(self, owner: str, question: UUID) -> Question:
        row = self._job(owner, question, "question")
        return Question(
            **_question(row),
            request=QuestionRequest.model_validate(row["request"]),
            workspace_revision=row["workspace_revision"],
            progress=row["progress"] if row["state"] in ("queued", "running") else "",
            answer=Answer.model_validate(row["result"]) if row["result"] else None,
        )

    def list(
        self, owner: str, limit: int, before: tuple[datetime, UUID] | None = None
    ) -> list[ReviewSummary]:
        return [
            ReviewSummary(**_summary(row)) for row in self._page(owner, "review", limit, before)
        ]

    def questions(
        self,
        owner: str,
        limit: int,
        before: tuple[datetime, UUID] | None = None,
        conversation: UUID | None = None,
    ) -> Sequence[QuestionSummary]:
        """The newest first, of one conversation or of all."""
        rows = self._page(owner, "question", limit, before, conversation)
        return [QuestionSummary(**_question(row)) for row in rows]

    def _page(
        self,
        owner: str,
        kind: Kind,
        limit: int,
        before: tuple[datetime, UUID] | None,
        conversation: UUID | None = None,
    ) -> Sequence[dict[str, Any]]:
        created, last = before or (None, None)
        with self.connection() as connection:
            return connection.execute(
                """select id, conversation, profile, title, state, created_at, finished_at,
                     failure, found
                   from jobs
                   where owner = %(owner)s and kind = %(kind)s and expires_at > now()
                     and (%(conversation)s::uuid is null or conversation = %(conversation)s)
                     and (%(created)s::timestamptz is null
                          or (created_at, id) < (%(created)s, %(last)s::uuid))
                   order by created_at desc, id desc limit %(limit)s""",
                {
                    "owner": owner,
                    "kind": kind,
                    "conversation": conversation,
                    "created": created,
                    "last": last,
                    "limit": limit,
                },
            ).fetchall()

    def contributors(self, owner: str, jobs: Sequence[UUID]) -> dict[UUID, dict[str, str]]:
        """The providers each result was derived from. Whoever reads one needs all of them."""
        with self.connection() as connection:
            rows = connection.execute(
                "select id, contributors from jobs where owner = %s and id = any(%s)",
                (owner, [*jobs]),
            ).fetchall()
        return {row["id"]: row["contributors"] for row in rows}

    def artifact(self, owner: str, job: UUID, kind: Kind = "review") -> UUID:
        """The one attempt whose artifacts belong to the published result."""
        found = self._job(owner, job, kind)["artifact"]
        if found is None:
            raise Conflict(f"this {kind} has no result to look at", "no_result")
        return found

    def cancel(self, owner: str, job: UUID, kind: Kind = "review") -> None:
        row = self._one(
            """update jobs set
                 cancel_requested = true,
                 state = case when state = 'queued' then 'cancelled' else state end,
                 finished_at = case when state = 'queued' then now() else finished_at end
               where owner = %s and id = %s and kind = %s and state in ('queued', 'running')
               returning id""",
            (owner, job, kind),
        )
        if row is None:
            self._job(owner, job, kind)
            raise Conflict(f"this {kind} has already finished")

    # --- worker ---------------------------------------------------------------

    def claim(self, lease: timedelta) -> Claim | None:
        """Lease a queued job, after settling abandoned ones.

        The oldest one of whoever has the fewest running, so that nobody waits for all the
        jobs of somebody else.
        """
        with self.connection() as connection:
            connection.execute(
                """update jobs set
                     state = case
                       when cancel_requested then 'cancelled'
                       when inference_started then 'interrupted'
                       when attempts >= 3 then 'failed'
                       else 'queued' end,
                     failure = case
                       when cancel_requested then null
                       when inference_started then
                         'The worker stopped after contacting a model. Submit again to retry.'
                       when attempts >= 3 then 'The worker stopped repeatedly.' end,
                     finished_at = case
                       when cancel_requested or inference_started or attempts >= 3 then now() end,
                     claim = null, claimed_until = null
                   where id in (select id from jobs
                                where state = 'running' and claimed_until < now()
                                for update skip locked)"""
            )
            row = connection.execute(
                """update jobs set state = 'running', claim = gen_random_uuid(),
                     claimed_until = now() + %s, attempts = attempts + 1
                   from principals
                   where principals.job_id = jobs.id and jobs.id =
                     (select id from jobs where state = 'queued' and expires_at > now()
                      order by (select count(*) from jobs as others
                                where others.owner = jobs.owner and others.state = 'running'),
                               created_at
                      limit 1 for update skip locked)
                   returning jobs.*, principals.identity""",
                (lease,),
            ).fetchone()
        return Claim(row) if row else None

    def renew(self, claim: Claim, lease: timedelta) -> bool:
        """Extend a lease. False means the job was cancelled or taken away."""
        row = self._one(
            """update jobs set claimed_until = now() + %s
               where id = %s and claim = %s and state = 'running' returning cancel_requested""",
            (lease, claim.id, claim.token),
        )
        return row is not None and not row["cancel_requested"]

    def mark_inference(self, claim: Claim) -> bool:
        """Record that a paid call may follow, unless the job was cancelled."""
        return (
            self._run(
                """update jobs set inference_started = true
                   where id = %s and claim = %s and state = 'running' and not cancel_requested""",
                (claim.id, claim.token),
            )
            == 1
        )

    def pin(
        self, claim: Claim, pins: Sequence[Pin], title: str, contributors: dict[str, str]
    ) -> None:
        """Record what is reviewed, together with the providers needed to read about it."""
        self._run(
            """update jobs set pins = %s, title = coalesce(nullif(%s, ''), title),
                 contributors = %s where id = %s and claim = %s""",
            (
                Jsonb([pin.model_dump(mode="json") for pin in pins]),
                title[:300],
                Jsonb(contributors),
                claim.id,
                claim.token,
            ),
        )

    def report(self, claim: Claim, progress: str, contributors: dict[str, str]) -> None:
        """Say what is happening now. Only who can read ``contributors`` may see it."""
        self._run(
            """update jobs set progress = %s, contributors = %s
               where id = %s and claim = %s and state = 'running'""",
            (progress, Jsonb(contributors), claim.id, claim.token),
        )

    def release(self, claim: Claim) -> None:
        """Give a job back when the worker shuts down. ``claim`` decides what happens to it."""
        self._run(
            """update jobs set claimed_until = now() - interval '1 second',
                 attempts = attempts - 1 where id = %s and claim = %s and state = 'running'""",
            (claim.id, claim.token),
        )

    def finish(
        self,
        claim: Claim,
        state: ReviewState,
        result: ReviewResult | Answer | None = None,
        failure: str | None = None,
    ) -> bool:
        """Publish an outcome once, only while the lease is still ours."""
        found = None
        if result:
            found = len(result.statements if isinstance(result, Answer) else result.findings)
        with self.connection() as connection:
            done = connection.execute(
                """update jobs set state = %s, result = %s, failure = %s, found = %s,
                     finished_at = now(), claimed_until = null, claim = null,
                     artifact = case when %s = 'completed' then claim end
                   where id = %s and claim = %s and state = 'running'
                     and (%s <> 'completed' or not cancel_requested)
                     and (%s <> 'cancelled' or cancel_requested)""",
                (
                    state,
                    Jsonb(storable(result.model_dump(mode="json"))) if result else None,
                    failure,
                    found,
                    state,
                    claim.id,
                    claim.token,
                    state,
                    state,
                ),
            ).rowcount
        return done == 1

    def heartbeat(self, worker: str, workspace_revision: str) -> None:
        self._run(
            """insert into heartbeats values (%s, %s, now())
               on conflict (worker) do update
                 set seen_at = now(), workspace_revision = excluded.workspace_revision""",
            (worker, workspace_revision),
        )

    def workers_alive(self, within: timedelta, workspace_revision: str) -> bool:
        """Whether a worker that uses the same context was seen recently."""
        row = self._one(
            """select exists(select 1 from heartbeats
                 where seen_at > now() - %s and workspace_revision = %s) as ok""",
            (within, workspace_revision),
        )
        return bool(row and row["ok"])

    def purge(self) -> None:
        self._run("delete from jobs where expires_at < now() and state <> 'running'")
        self._run(
            """delete from principals using jobs
               where jobs.id = job_id and state not in ('queued', 'running')"""
        )
        self._run("delete from heartbeats where seen_at < now() - interval '1 day'")
        self._run(
            """delete from accounts
               where not renewable and expires_at < now() - interval '1 day'"""
        )

    def forget(self, owner: str) -> tuple[int, int]:
        """Remove a person's accounts, questions and reviews. Usage stays, without who it was."""
        with self.connection() as connection:
            accounts = connection.execute("delete from accounts where owner = %s", (owner,))
            jobs = connection.execute("delete from jobs where owner = %s", (owner,))
            return accounts.rowcount, jobs.rowcount

    # --- accounts -------------------------------------------------------------

    def put_account(
        self, owner: str, name: str, sealed: bytes, expires: datetime | None, renewable: bool
    ) -> None:
        self._run(
            """insert into accounts (owner, name, sealed, expires_at, renewable)
               values (%s, %s, %s, %s, %s)
               on conflict (owner, name) do update set sealed = excluded.sealed,
                 expires_at = excluded.expires_at, renewable = excluded.renewable,
                 updated_at = now()""",
            (owner, name, sealed, expires, renewable),
        )

    def account(self, owner: str, name: str) -> dict[str, Any] | None:
        return self._one("select * from accounts where owner = %s and name = %s", (owner, name))

    def accounts(self, owner: str) -> dict[str, dict[str, Any]]:
        with self.connection() as connection:
            rows = connection.execute(
                "select name, expires_at, renewable from accounts where owner = %s", (owner,)
            ).fetchall()
        return {row["name"]: row for row in rows}

    def drop_account(self, owner: str, name: str) -> bool:
        return self._run("delete from accounts where owner = %s and name = %s", (owner, name)) == 1

    def locked_accounts(self, owner: str) -> _LockedAccounts:
        """Serialize a person's renewals, because refresh tokens are often single use."""
        return _LockedAccounts(self._pool, owner)

    # --- usage ----------------------------------------------------------------

    def start_call(
        self, call: UUID, owner: str, job: UUID, phase: str, sdk: str, model: str
    ) -> None:
        self._run(
            """insert into calls (id, owner, job_id, phase, sdk, model)
               values (%s, %s, %s, %s, %s, %s) on conflict (id) do nothing""",
            (call, owner, job, phase, sdk, model),
        )

    def finish_call(self, call: UUID, status: str, usage: dict[str, Any]) -> None:
        """Settle a call once. A repeated delivery of the same event changes nothing."""
        self._run(
            """update calls set status = %s, input_tokens = %s, output_tokens = %s,
                 cache_read_tokens = %s, cache_write_tokens = %s, ai_credits = %s,
                 estimated_usd = %s
               where id = %s and status = 'started'""",
            (status, *(usage.get(name) for name in CALL_RESULT[1:]), call),
        )

    def usage(self, owner: str, job: UUID | None, limit: int) -> list[UsageRow]:
        with self.connection() as connection:
            rows = connection.execute(
                """select id as call_id, job_id as review_id, phase, sdk, model, started_at, status,
                     input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
                     ai_credits, estimated_usd
                   from calls where owner = %s and (%s::uuid is null or job_id = %s)
                   order by started_at desc, id limit %s""",
                (owner, job, job, limit),
            ).fetchall()
        return [UsageRow.model_validate(row) for row in rows]

    def usage_totals(self, owner: str, job: UUID | None) -> list[UsageTotal]:
        with self.connection() as connection:
            rows = connection.execute(
                """select sdk, model, count(*) as calls,
                     count(*) filter (where input_tokens is null or output_tokens is null)
                       as calls_without_usage,
                     coalesce(sum(input_tokens), 0)::bigint as input_tokens,
                     coalesce(sum(output_tokens), 0)::bigint as output_tokens,
                     coalesce(sum(cache_read_tokens), 0)::bigint as cache_read_tokens,
                     coalesce(sum(cache_write_tokens), 0)::bigint as cache_write_tokens,
                     sum(ai_credits) as ai_credits, sum(estimated_usd) as estimated_usd,
                     count(*) filter (where estimated_usd is null) as calls_without_estimate
                   from calls where owner = %s and (%s::uuid is null or job_id = %s)
                   group by sdk, model order by sdk, model""",
                (owner, job, job),
            ).fetchall()
        return [UsageTotal.model_validate(row) for row in rows]


class _LockedAccounts:
    def __init__(self, pool: ConnectionPool, owner: str):
        self._context = pool.connection()
        self._owner = owner

    def __enter__(self) -> _LockedAccounts:
        self._connection = self._context.__enter__()
        rows = self._connection.execute(
            "select * from accounts where owner = %s order by name for update", (self._owner,)
        ).fetchall()
        self.rows: dict[str, dict[str, Any]] = {row["name"]: row for row in rows}
        return self

    def __exit__(self, *details: Any) -> None:
        self._context.__exit__(*details)

    def replace(self, name: str, sealed: bytes, expires: datetime | None, renewable: bool) -> None:
        self._connection.execute(
            """update accounts set sealed = %s, expires_at = %s, renewable = %s, updated_at = now()
               where owner = %s and name = %s""",
            (sealed, expires, renewable, self._owner, name),
        )

    def end(self, name: str) -> None:
        """Keep the account as expired, so that its owner is asked to link it again."""
        self._connection.execute(
            """update accounts set expires_at = least(expires_at, now()), renewable = false,
                 updated_at = now()
               where owner = %s and name = %s""",
            (self._owner, name),
        )


def _common(row: dict[str, Any]) -> dict[str, Any]:
    names = ("id", "profile", "title", "state", "created_at", "finished_at", "failure")
    return {name: row[name] for name in names}


def _summary(row: dict[str, Any]) -> dict[str, Any]:
    return _common(row) | {"findings": row["found"]}


def _question(row: dict[str, Any]) -> dict[str, Any]:
    return _common(row) | {"conversation": row["conversation"], "statements": row["found"]}
