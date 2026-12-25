"""The HTTP API that every client uses.

Owning a review is not enough to read it: each read confirms that the person can still
reach every source it was derived from.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.security import HTTPBearer
from starlette.exceptions import HTTPException

from . import __version__
from .access import Gate
from .accounts import Accounts
from .boundary import Boundary, problem
from .contracts import (
    Account,
    AgentEvidence,
    ContextReport,
    Credential,
    Diff,
    ErrorResponse,
    GraphView,
    Health,
    Me,
    ModelSummary,
    ProfileSummary,
    Review,
    ReviewPage,
    ReviewRequest,
    SignIn,
    Slug,
    UsageReport,
)
from .errors import Denied, Invalid, NotFound, TurulError, Unauthenticated
from .identity import Authenticator, Grants, Principal
from .review.collect import Collector, Contents, validate
from .review.views import context_report, diff, graph_view
from .settings import Settings
from .storage import Artifacts, Database
from .workspace import Context, ProfileFile

ALIVE = timedelta(seconds=60)


@dataclass(frozen=True)
class Services:
    """Everything the endpoints need, opened once for the process."""

    settings: Settings
    context: Context
    database: Database
    store: Artifacts
    grants: Grants
    accounts: Accounts
    gate: Gate
    authenticate: Authenticator
    contents: Contents = field(default_factory=Contents)

    def review(self, person: Principal, review: UUID) -> Review:
        """A review the person owns and may still read."""
        found = self.database.get(person.owner, review)
        contributors = self.database.contributors(person.owner, [review]).get(review)
        if contributors is None:
            raise NotFound("no such review")
        self.gate.allow(person, self.context, found.profile, contributors)
        return found

    def collector(self, person: Principal) -> Collector:
        session = self.gate.session(person.owner, self.context)
        return Collector(session, self.context, person.owner, self.contents)

    def artifact(self, person: Principal, review: UUID, kind: str) -> tuple[list[dict], datetime]:
        named = self.database.artifact(person.owner, review)
        return self.store.read(person.owner, named, kind)

    def missing(self, person: Principal, names: list[str]) -> list[str]:
        """Accounts that must be linked, or linked again, before these can be used."""
        now = datetime.now().astimezone()
        return [
            account.name
            for account in self.accounts.describe(person, self.context, names)
            if not account.linked
            or (account.expires_at and account.expires_at <= now and not account.renewable)
        ]

    def needs(self, profile: str) -> list[str]:
        return [*self.context.profile_providers(profile), *self.context.profile_models(profile)]

    def ready(self) -> dict[str, bool]:
        checks: dict[str, Callable[[], Any]] = {
            "postgres": self.database.check,
            "mongo": self.store.check,
            "grants": self.grants.load,
        }
        found = {}
        for name, check in checks.items():
            found[name] = False
            with suppress(TurulError):
                check()
                found[name] = True
        found["worker"] = False
        with suppress(psycopg.Error):
            found["worker"] = self.database.workers_alive(ALIVE, self.context.revision)
        return found


def _services(request: Request) -> Services:
    return request.app.state.services


def _person(request: Request) -> Principal:
    """Set by the boundary. Without it nothing was authenticated, so nothing is allowed."""
    found = getattr(request.state, "principal", None)
    if not isinstance(found, Principal):
        raise Unauthenticated("sign in first")
    return found


Server = Annotated[Services, Depends(_services)]
Person = Annotated[Principal, Depends(_person)]
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=200)]
SubmissionKey = Annotated[str | None, Header(pattern=r"^[A-Za-z0-9_-]{8,100}$")]

public = APIRouter(tags=["service"])
private = APIRouter(
    prefix="/v1", dependencies=[Depends(HTTPBearer(auto_error=False)), Depends(_person)]
)


# --- the service ----------------------------------------------------------------------


@public.get("/health")
async def health() -> Health:
    """Whether the process answers. It says nothing about its dependencies."""
    return Health(status="ok")


@public.get("/ready", responses={503: {"model": Health}})
def ready(server: Server, response: Response) -> Health:
    """Whether reviews can be submitted, carried out and read."""
    checks = server.ready()
    if not all(checks.values()):
        response.status_code = 503
        return Health(status="unavailable", checks=checks)
    return Health(status="ok", checks=checks)


@public.get("/v1/auth")
async def sign_in(server: Server) -> SignIn:
    settings = server.settings
    if settings.oidc_issuer:
        return SignIn(
            method="oidc",
            issuer=settings.oidc_issuer,
            client_id=settings.oidc_client_id,
            scope=settings.oidc_scope,
        )
    return SignIn(method="token")


# --- the person -----------------------------------------------------------------------


def _usable(server: Services, person: Principal) -> list[str]:
    """The providers and models behind the profiles this person may run."""
    names = server.gate.profiles(person, server.context)
    return list(dict.fromkeys(item for name in names for item in server.needs(name)))


@private.get("/me", tags=["person"])
def me(server: Server, person: Person) -> Me:
    return Me(
        subject=person.subject,
        method=person.method,
        profiles=server.gate.profiles(person, server.context),
        workspace=server.context.workspace.name,
        workspace_revision=server.context.revision,
    )


@private.get("/profiles", tags=["person"])
def profiles(server: Server, person: Person) -> list[ProfileSummary]:
    """The profiles this person can run now, and the accounts they still have to link."""
    context = server.context

    def model(name: str) -> ModelSummary:
        found = context.models[name]
        return ModelSummary(name=name, sdk=found.sdk, model=found.model)

    missing = set(server.missing(person, _usable(server, person)))
    found = []
    for name in server.gate.profiles(person, context):
        profile = context.profiles[name]
        found.append(
            ProfileSummary(
                name=name,
                description=profile.description,
                source=profile.source,
                related=profile.related,
                context=profile.context,
                reviewers=[model(item) for item in profile.reviewers],
                verifier=model(profile.verifier) if profile.verifier else None,
                missing_accounts=[item for item in server.needs(name) if item in missing],
            )
        )
    return found


@private.get("/accounts", tags=["accounts"])
def accounts(server: Server, person: Person) -> list[Account]:
    return server.accounts.describe(person, server.context, _usable(server, person))


@private.put("/accounts/{name}", status_code=204, tags=["accounts"])
def link_account(server: Server, person: Person, name: Slug, credential: Credential) -> None:
    """Store the person's own credential, encrypted. It is never returned."""
    if name not in _usable(server, person):
        raise NotFound("no such account")
    server.accounts.link(person, server.context, name, credential)
    server.gate.forget(person.owner)


@private.delete("/accounts/{name}", status_code=204, tags=["accounts"])
def unlink_account(server: Server, person: Person, name: Slug) -> None:
    server.accounts.unlink(person, name)
    server.gate.forget(person.owner)


@private.post("/accounts/{name}/check", status_code=204, tags=["accounts"])
def check_account(server: Server, person: Person, name: Slug) -> None:
    """Ask the provider whether this account can read it. Models are not contacted."""
    if name not in _usable(server, person) or not server.accounts.describe(
        person, server.context, [name]
    ):
        raise NotFound("no such account")
    if name in server.context.providers:
        server.gate.check(person, server.context, name)
    else:
        server.accounts.open(person.owner, name)


# --- reviews --------------------------------------------------------------------------


@private.post("/reviews", status_code=202, tags=["reviews"])
def submit_review(
    server: Server, person: Person, body: ReviewRequest, idempotency_key: SubmissionKey = None
) -> Review:
    server.gate.authorize(person, server.context, body.profile)
    validate(server.context, body)
    if missing := server.missing(person, server.needs(body.profile)):
        raise Denied(f"link an account for {', '.join(missing)} first", "account_not_linked")
    review = server.database.submit(
        person.owner,
        person.model_dump(mode="json"),
        body,
        "",
        server.context.revision,
        idempotency_key,
    )
    return server.database.get(person.owner, review)


def _cursor(value: str) -> tuple[datetime, UUID]:
    try:
        created, review = base64.urlsafe_b64decode(value.encode()).decode().split("|")
        found = datetime.fromisoformat(created)
        if found.tzinfo is None:
            raise ValueError
        return found, UUID(review)
    except ValueError:
        raise Invalid("this page does not exist") from None


@private.get("/reviews", tags=["reviews"])
def list_reviews(
    server: Server, person: Person, limit: Limit = 30, before: Cursor = None
) -> ReviewPage:
    start = _cursor(before) if before else None
    rows = server.database.list(person.owner, limit + 1, start)
    following = None
    if len(rows) > limit:
        place = f"{rows[limit - 1].created_at.isoformat()}|{rows[limit - 1].id}"
        following = base64.urlsafe_b64encode(place.encode()).decode()
    contributors = server.database.contributors(person.owner, [row.id for row in rows[:limit]])
    # One that expired in between has no contributors left to check.
    page = [row for row in rows[:limit] if row.id in contributors]
    readable = server.gate.readable(
        person, server.context, [(row.profile, contributors[row.id]) for row in page]
    )
    hidden = {"title": "", "failure": None, "findings": None, "withheld": True}
    return ReviewPage(
        reviews=[
            row if good else row.model_copy(update=hidden)
            for row, good in zip(page, readable, strict=True)
        ],
        next=following,
    )


@private.get("/reviews/{review}", tags=["reviews"])
def get_review(server: Server, person: Person, review: UUID) -> Review:
    return server.review(person, review)


@private.post("/reviews/{review}/cancel", status_code=204, tags=["reviews"])
def cancel_review(server: Server, person: Person, review: UUID) -> None:
    """Stop a review. Requests that a model already received may still be charged."""
    server.database.cancel(person.owner, review)


def _profile(server: Services, person: Principal, name: str) -> ProfileFile:
    server.gate.authorize(person, server.context, name)
    return server.context.profiles[name]


@private.get("/reviews/{review}/context", tags=["detail"])
def get_context(server: Server, person: Person, review: UUID) -> ContextReport:
    """Tickets, builds, releases and telemetry as they are now, read as this person."""
    found = server.review(person, review)
    profile = _profile(server, person, found.profile)
    return context_report(found, profile, server.collector(person))


@private.get("/reviews/{review}/diff", tags=["detail"])
def get_diff(
    server: Server,
    person: Person,
    review: UUID,
    source: Annotated[Slug | None, Query()] = None,
    path: Annotated[str | None, Query(max_length=1024)] = None,
) -> Diff:
    found = server.review(person, review)
    changes, _ = server.artifact(person, review, "changes")
    return diff(found, changes, server.collector(person), source, path)


@private.get("/reviews/{review}/graph", tags=["detail"])
def get_graph(
    server: Server,
    person: Person,
    review: UUID,
    focus: Annotated[str | None, Query(max_length=64)] = None,
    depth: Annotated[int, Query(ge=1, le=6)] = 2,
) -> GraphView:
    server.review(person, review)
    nodes, expires = server.artifact(person, review, "nodes")
    edges, _ = server.artifact(person, review, "edges")
    return graph_view(nodes, edges, expires, focus, depth)


@private.get("/reviews/{review}/evidence", tags=["agents"])
def get_evidence(server: Server, person: Person, review: UUID) -> AgentEvidence:
    """What a coding agent may know: findings and facts without names, paths or text."""
    server.review(person, review)
    found, _ = server.artifact(person, review, "evidence")
    return AgentEvidence.model_validate(found[0])


@private.get("/usage", tags=["usage"])
def usage(
    server: Server, person: Person, review: UUID | None = None, limit: Limit = 100
) -> UsageReport:
    """What models used. It is recorded only and changes nothing about any review."""
    return UsageReport(
        calls=server.database.usage(person.owner, review, limit),
        totals=server.database.usage_totals(person.owner, review),
    )


# --- the application ------------------------------------------------------------------


async def _known(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, TurulError)
    return problem(error.status, error.code, error.message)


async def _malformed(_: Request, error: Exception) -> JSONResponse:
    """Say what is wrong and where, without repeating what was sent."""
    assert isinstance(error, RequestValidationError)
    first = error.errors()[0]
    place = first["loc"][1:]
    if first["type"] == "extra_forbidden" or "[key]" in place:
        # The caller chose this name, so it is input as well.
        place = place[: place.index("[key]") - 1 if "[key]" in place else -1]
    where = ".".join(str(part) for part in place)[:100]
    message = "unknown kind" if first["type"] == "union_tag_invalid" else first["msg"]
    return problem(422, "invalid", f"{where}: {message}" if where else message)


async def _http(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, HTTPException)
    codes = {404: "not_found", 405: "method_not_allowed"}
    return problem(error.status_code, codes.get(error.status_code, "invalid"), str(error.detail))


async def _database(_: Request, error: Exception) -> JSONResponse:
    return problem(503, "unavailable", "PostgreSQL is not ready")


def create_app(services: Services | None = None) -> FastAPI:
    """Without services the application only describes itself, for the exported schema."""

    def name(route: APIRoute) -> str:
        return route.name

    app = FastAPI(
        title="Turul",
        version=__version__,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        generate_unique_id_function=name,
        responses={"default": {"model": ErrorResponse, "description": "The request failed"}},
        exception_handlers={
            TurulError: _known,
            RequestValidationError: _malformed,
            HTTPException: _http,
            psycopg.OperationalError: _database,
        },
    )
    app.include_router(public)
    app.include_router(private)
    if services:
        app.state.services = services
        app.add_middleware(Boundary, authenticate=services.authenticate)
    return app


__all__ = ["Services", "create_app"]
