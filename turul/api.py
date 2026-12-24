"""Authenticated human review surfaces and a separate projected evidence surface."""

import subprocess
import time
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field

from turul.config import Denied, DeploymentError, Name, Strict, production, settings
from turul.context import REF, resolve, source_digest
from turul.diff import Comparison, compare
from turul.privacy import Aliases
from turul.store import GraphUnavailable, Store
from turul.usage import summarize


class Request(Strict):
    profile: Name = "default"
    base: str = Field(default="HEAD~1", pattern=REF)
    head: str = Field(default="HEAD", pattern=REF)


class ProfileInfo(Strict):
    name: Name
    primary: Name
    kind: Name
    related: list[Name]
    context: list[Name]
    reviewers: list[Name]
    verifier: Name | None


def create_app(storage=None, load=settings):
    @asynccontextmanager
    async def lifecycle(app):
        nonlocal storage
        load()
        if storage is None:
            storage = Store.connect()
        storage.initialize()
        try:
            yield
        finally:
            storage.mongo.close()

    app = FastAPI(
        title="Turul", lifespan=lifecycle, openapi_url=None if production() else "/openapi.json"
    )

    @app.middleware("http")
    async def private_responses(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(Denied)
    async def forbidden(request, exc):
        return JSONResponse({"detail": "Access denied"}, status_code=403)

    @app.exception_handler(DeploymentError)
    async def unavailable(request, exc):
        return JSONResponse({"detail": "Configuration unavailable"}, status_code=503)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        return JSONResponse({"detail": "Invalid request"}, status_code=422)

    def identify(credentials: Annotated[HTTPAuthorizationCredentials, Depends(HTTPBearer())]):
        config, access = load()
        sub, exp = access.identify(credentials.credentials)
        return sub, exp, config, access

    Identity = Annotated[tuple, Depends(identify)]

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/ready")
    def ready():
        try:
            config, _ = load()
            available = storage.ready(config.revision)
        except Exception:  # noqa: BLE001 - never disclose dependency errors on a public probe
            available = False
        if not available:
            raise HTTPException(503, "Not ready")
        return {"status": "ready"}

    @app.get("/v1/me")
    def me(user: Identity):
        sub, _, _, access = user
        return {"sub": sub, "profile": access.accounts[sub].profiles[0]}

    @app.get("/v1/profiles")
    def profiles(user: Identity) -> list[ProfileInfo]:
        sub, _, config, access = user
        available = []
        for name in access.accounts[sub].profiles:
            try:
                access.authorize(sub, config, name)
            except Denied:
                continue
            profile = config.profiles[name]
            available.append(
                ProfileInfo(
                    name=name,
                    kind=config.providers[profile.primary].kind,
                    **profile.model_dump(),
                )
            )
        return available

    @app.post("/v1/reviews", status_code=202)
    def submit(request: Request, user: Identity):
        sub, exp, config, access = user
        access.authorize(sub, config, request.profile)
        return storage.submit(
            access.owner(sub), request.profile, request.base, request.head, config.revision, exp
        )

    @app.get("/v1/reviews")
    def history(user: Identity):
        sub, _, config, access = user
        visible = []
        for entry in storage.history(access.owner(sub)):
            if entry.pop("config") != config.revision:
                continue
            try:
                access.authorize(sub, config, entry["profile"])
            except Denied:
                continue
            visible.append(entry)
        return visible

    @app.get("/v1/usage")
    def usage(user: Identity, summary: bool = False, review: str | None = None):
        sub, _, _, access = user
        rows = storage.usage(access.owner(sub), review)
        return summarize(rows) if summary else rows

    async def authorized(id: str, user: Identity):
        sub, exp, config, access = user
        job = storage.get(access.owner(sub), id)
        if not job or config.revision != job["config"]:
            raise HTTPException(404)
        grant = access.authorize(sub, config, job["profile"])
        if job["status"] == "completed":
            try:
                before, after, _, facts = await resolve(config, grant, job)
                if (
                    not job["manifest"]
                    or source_digest(before, after) != job["manifest"]["sources"]
                ):
                    raise Denied
                latest, active = load()
                if (
                    (exp is not None and time.time() >= exp)
                    or active.owner(sub) != job["owner"]
                    or latest.revision != config.revision
                    or active.authorize(sub, latest, job["profile"]) != grant
                ):
                    raise Denied
                job["result"]["live_context"] = facts
                job["sources"] = (before, after)
            except (ValueError, KeyError, OSError, subprocess.SubprocessError):
                raise Denied from None
        return job

    @app.get("/v1/reviews/{id}")
    def review(job: Annotated[dict, Depends(authorized)]):
        return {k: job[k] for k in ("id", "status", "result", "error")}

    @app.get("/v1/diff/{id}")
    def diff(
        job: Annotated[dict, Depends(authorized)], file: Annotated[int, Query(ge=0)] = 0
    ) -> Comparison:
        if job["status"] != "completed":
            raise HTTPException(409)
        try:
            return compare(*job["sources"], job["result"]["findings"], file)
        except IndexError:
            raise HTTPException(404) from None

    @app.get("/v1/evidence/{id}")
    def evidence(job: Annotated[dict, Depends(authorized)]):
        if job["status"] != "completed":
            raise HTTPException(409)
        result = job["result"]
        return Aliases().project(result["changes"], result["findings"])

    @app.get("/v1/graph/{id}")
    def graph(job: Annotated[dict, Depends(authorized)]):
        if job["status"] != "completed":
            raise HTTPException(409)
        try:
            return storage.graph(job)
        except GraphUnavailable:
            raise HTTPException(410, "Review graph unavailable") from None

    @app.get("/v1/search/{id}")
    def search(
        q: Annotated[str, Query(min_length=1, max_length=200)],
        snapshot: Annotated[dict, Depends(graph)],
    ):
        return [n for n in snapshot["nodes"] if q.casefold() in n["name"].casefold()]

    @app.get("/v1/impact/{id}")
    def impact(
        matches: Annotated[list, Depends(search)], snapshot: Annotated[dict, Depends(graph)]
    ):
        affected = {n["id"] for n in matches}
        dependents = {}
        for edge in snapshot["edges"]:
            a, b = edge["source"], edge["target"]
            if edge["kind"] == "delivers":
                a, b = b, a
            dependents.setdefault(b, set()).add(a)
        pending = list(affected)
        while pending:
            new = dependents.get(pending.pop(), set()) - affected
            pending.extend(new)
            affected.update(new)
        return [n for n in snapshot["nodes"] if n["id"] in affected and n not in matches]

    return app


app = create_app()
