"""Resolve the requested ref once, then read only at the immutable revision."""

import base64
import re
from collections.abc import Awaitable, Callable
from typing import Annotated
from urllib.parse import quote

from pydantic import Field

from .sdk import (
    MAX_FILE_BYTES,
    MAX_FILES,
    MIB,
    Options,
    ProviderError,
    Reader,
    Snapshot,
    register,
    segment,
)

Paths = Annotated[list[str], Field(min_length=1, max_length=MAX_FILES)]
SHA = re.compile(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?")


class Git(Options):
    paths: Paths | None = None


class GitHub(Git):
    owner: str
    repo: str


class GitLab(Git):
    project: str | int


class AzureRepos(Git):
    project: str
    repo: str


class Perforce(Options):
    depot: str = Field(pattern=r"^//[^/].*[^/]$")
    paths: Paths


def _sha(value: str) -> str:
    if not SHA.fullmatch(value):
        raise ProviderError("Provider did not resolve a commit")
    return value


def _path(path: str) -> str:
    if (
        not path
        or any(part in {"", ".", ".."} for part in path.split("/"))
        or re.search(r"[:\\\x00-\x1f]", path)
    ):
        raise ProviderError("Unsafe source path")
    return path


async def _snapshot(
    revision: str, paths: list[str], read: Callable[[str], Awaitable[bytes]]
) -> Snapshot:
    if len(paths) > MAX_FILES or len(set(paths)) != len(paths):
        raise ProviderError("Too many or duplicate files; configure explicit paths")
    files = {}
    total = 0
    for path in sorted(map(_path, paths)):
        data = await read(path)
        if b"\0" in data:
            continue
        try:
            files[path] = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            continue
        total += len(data)
        if total > 8 * MIB:
            raise ProviderError("Source snapshot too large")
    return Snapshot(files=files, revision=revision)


@register("github", GitHub, result=Snapshot)
async def github(reader: Reader, options: GitHub, revision: str | None):
    base = f"/repos/{segment(options.owner)}/{segment(options.repo)}"
    params = {"sha": revision or "HEAD", "per_page": 1}
    commit = (await reader.json(base + "/commits", params=params))[0]
    sha = _sha(commit["sha"])
    paths = options.paths
    if paths is None:
        tree = _sha(commit["commit"]["tree"]["sha"])
        listing = await reader.json(base + "/git/trees/" + tree, params={"recursive": 1})
        if listing["truncated"]:
            raise ProviderError("Truncated source tree; configure explicit paths")
        paths = [
            entry["path"]
            for entry in listing["tree"]
            if entry["type"] == "blob" and entry["mode"] != "120000"
        ]

    async def read(path):
        return await reader.read(
            base + "/contents/" + quote(path),
            params={"ref": sha},
            headers={"Accept": "application/vnd.github.raw+json"},
            limit=MAX_FILE_BYTES,
        )

    return await _snapshot(sha, paths, read)


@register("gitlab", GitLab, result=Snapshot)
async def gitlab(reader: Reader, options: GitLab, revision: str | None):
    base = f"/api/v4/projects/{segment(str(options.project))}/repository"
    commit = await reader.json(base + "/commits/" + segment(revision or "HEAD"))
    sha = _sha(commit["id"])
    paths = options.paths
    if paths is None:
        paths = []
        for page in range(1, 11):
            items = await reader.json(
                base + "/tree",
                params={"ref": sha, "recursive": True, "page": page, "per_page": 100},
            )
            paths.extend(
                item["path"]
                for item in items
                if item["type"] == "blob" and item["mode"] != "120000"
            )
            if len(items) < 100:
                break
        else:
            raise ProviderError("Source tree too large; configure explicit paths")

    async def read(path):
        return await reader.read(
            base + "/files/" + segment(path) + "/raw", params={"ref": sha}, limit=MAX_FILE_BYTES
        )

    return await _snapshot(sha, paths, read)


@register("azure-repos", AzureRepos, result=Snapshot)
async def azure_repos(reader: Reader, options: AzureRepos, revision: str | None):
    base = f"/{segment(options.project)}/_apis/git/repositories/{segment(options.repo)}/items"
    version = {"api-version": "7.1"}
    if revision and revision != "HEAD":
        version["versionDescriptor.version"] = revision.removeprefix("refs/heads/").removeprefix(
            "refs/tags/"
        )
        version["versionDescriptor.versionType"] = (
            "commit"
            if SHA.fullmatch(revision)
            else "tag"
            if revision.startswith("refs/tags/")
            else "branch"
        )
    root = await reader.json(base, params={**version, "path": "/", "$format": "json"})
    sha = _sha(root["commitId"])
    version.update({"versionDescriptor.version": sha, "versionDescriptor.versionType": "commit"})
    paths = options.paths
    if paths is None:
        listing = await reader.json(
            base, params={**version, "scopePath": "/", "recursionLevel": "Full", "$format": "json"}
        )
        paths = [
            item["path"].removeprefix("/")
            for item in listing["value"]
            if item["gitObjectType"] == "blob" and not item.get("isSymLink")
        ]

    async def read(path):
        return await reader.read(
            base,
            params={**version, "path": "/" + path},
            headers={"Accept": "application/octet-stream"},
            limit=MAX_FILE_BYTES,
        )

    return await _snapshot(sha, paths, read)


def _swarm_id(path: str):
    return base64.urlsafe_b64encode(path.encode()).decode().rstrip("=")


@register("perforce", Perforce, result=Snapshot)
async def perforce(reader: Reader, options: Perforce, revision: str | None):
    # A Swarm ticket is tied to a Perforce user, not to shared operator config.
    user, sep, ticket = reader.token.partition(":")
    if not user or not sep or not ticket.strip():
        raise ProviderError("Perforce requires a user and ticket")
    auth = {"Authorization": "Basic " + base64.b64encode(reader.token.encode()).decode()}
    depot = _path(options.depot[2:])
    if not revision or revision == "HEAD":
        latest = await reader.json(
            "/api/v11/changes",
            params={"rootPath": _swarm_id(options.depot), "pending": False},
            auth=auth,
        )
        revision = str(latest["data"]["changes"][0]["id"])
    if not re.fullmatch(r"[1-9][0-9]*", revision):
        raise ProviderError("Perforce requires a submitted changelist number")

    async def read(path):
        filename = f"//{depot}/{path}"
        metadata = await reader.json(
            "/api/v11/files/" + _swarm_id(filename),
            params={"fileRevision": "@" + revision},
            auth=auth,
        )
        data = metadata["data"]
        version = data["fileRevision"]
        if (
            data["filename"] != filename
            or not re.fullmatch(r"#[1-9][0-9]*", version)
            or int(data["changeId"]) > int(revision)
        ):
            raise ProviderError("Unexpected Perforce file revision")
        # Ignore contentLink: it may point outside the configured origin.
        return await reader.read(
            "/view/" + quote(filename[2:]),
            params={"v": version[1:]},
            auth=auth,
            limit=MAX_FILE_BYTES,
        )

    return await _snapshot(revision, options.paths, read)
