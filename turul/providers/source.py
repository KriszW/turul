"""Repository hosts: GitHub, GitLab, Azure Repos and, for development, a local clone."""

from __future__ import annotations

import base64
import os
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from pydantic import Field

from ..contracts import Fact, Party
from ..errors import NotFound, Unavailable
from .sdk import (
    BearerCredential,
    Change,
    FileEntry,
    History,
    HttpOptions,
    Options,
    Remark,
    SourceProvider,
    iso,
    items,
    link,
    moment,
    need,
    party,
    pick,
    register,
    segment,
)

MAX_PAGES = 2000
PAGE = 100


def pages(read: Callable[[int, int], list[Any]], most: int) -> list[Any]:
    """Up to ``most`` rows of a listing that is read page by page."""
    found: list[Any] = []
    size = min(most, PAGE)
    while len(found) < most:
        page = read(size, len(found) // size + 1)
        found += page
        if len(page) < size:
            break
    return found[:most]


def dated(query: History, since: str, until: str) -> dict[str, str]:
    """The time range of a query under the names that a host uses."""
    found = {since: query.since, until: query.until}
    return {name: iso(value) for name, value in found.items() if value}


def _files(rows: Any, name: str, *action: str | int) -> list[str]:
    return [f"{pick(row, *action, default='changed')} {pick(row, name)}" for row in rows]


class RepositoryOptions(HttpOptions):
    repository: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    default_ref: str = "main"


@register
class GitHub(SourceProvider):
    kind = "github"
    options_model = RepositoryOptions

    @property
    def default_ref(self) -> str:
        return self.options.default_ref

    @property
    def _repo(self) -> str:
        return f"/repos/{self.options.repository}"

    def _headers(self) -> dict[str, str]:
        return super()._headers() | {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def resolve(self, ref: str) -> str:
        return need(self.http.json(f"{self._repo}/commits/{segment(ref)}"), "sha")

    def common(self, base: str, head: str) -> str:
        answer = self.http.json(f"{self._repo}/compare/{base}...{head}", params={"per_page": 1})
        return need(answer, "merge_base_commit", "sha")

    def change(self, number: int) -> Change:
        answer = self.http.json(f"{self._repo}/pulls/{number}")
        base, head = need(answer, "base", "sha"), need(answer, "head", "sha")
        return Change(self.common(base, head), head, str(pick(answer, "title", default="")))

    def files(self, revision: str) -> list[FileEntry]:
        answer = self.http.json(f"{self._repo}/git/trees/{revision}", params={"recursive": 1})
        if pick(answer, "truncated"):
            return self._walk(revision)
        return [self._entry(item) for item in items(answer, "tree") if pick(item, "type") == "blob"]

    def _walk(self, revision: str) -> list[FileEntry]:
        """List a very large repository one directory at a time."""
        found: list[FileEntry] = []
        queue = [(revision, "")]
        requests = 0
        while queue:
            tree, prefix = queue.pop()
            requests += 1
            if requests > 5000:
                raise Unavailable("the repository has too many directories to list")
            answer = self.http.json(f"{self._repo}/git/trees/{tree}")
            if pick(answer, "truncated"):
                raise Unavailable("a repository directory could not be listed completely")
            for item in items(answer, "tree"):
                if pick(item, "type") == "tree":
                    queue.append((need(item, "sha"), prefix + need(item, "path") + "/"))
                elif pick(item, "type") == "blob":
                    found.append(self._entry(item, prefix))
        return found

    @staticmethod
    def _entry(item: Any, prefix: str = "") -> FileEntry:
        size = pick(item, "size")
        return FileEntry(prefix + need(item, "path"), need(item, "sha"), size)

    def read(self, revision: str, entry: FileEntry) -> bytes:
        return self.http.bytes(
            f"{self._repo}/git/blobs/{segment(entry.digest)}",
            headers={"Accept": "application/vnd.github.raw+json"},
        )

    def history(self, query: History) -> list[Fact]:
        params = {"sha": self.default_ref, **dated(query, "since", "until")}
        if query.path:
            params["path"] = query.path
        rows = pages(
            lambda size, page: items(
                self.http.json(
                    f"{self._repo}/commits", params={**params, "per_page": size, "page": page}
                )
            ),
            query.most,
        )
        return [self._told(row) for row in rows]

    def commit(self, revision: str) -> Fact:
        answer = self.http.json(f"{self._repo}/commits/{segment(revision)}")
        return self._told(answer, _files(pick(answer, "files", default=[]), "filename", "status"))

    def _told(self, row: Any, files: list[str] | None = None) -> Fact:
        author = pick(row, "commit", "author", default={})
        return self.told(
            need(row, "sha"),
            str(pick(row, "commit", "message", default="")),
            party(
                "author", pick(author, "name"), pick(author, "email"), pick(row, "author", "login")
            ),
            moment(pick(author, "date")),
            link(pick(row, "html_url")),
            files,
        )

    def discussion(self, number: int) -> Fact:
        answer = self.http.json(f"{self._repo}/pulls/{number}")
        talk = [
            ("issues", "comments", "created_at"),
            ("pulls", "comments", "created_at"),
            ("pulls", "reviews", "submitted_at"),
        ]
        remarks, cut = [], False
        for group, kind, when in talk:
            path = f"{self._repo}/{group}/{number}/{kind}"
            rows = items(self.http.json(path, params={"per_page": PAGE}))
            cut |= len(rows) == PAGE
            remarks += [self._remark(row, when) for row in rows]
        return self.talked(
            number,
            str(pick(answer, "title", default="")),
            "merged" if pick(answer, "merged_at") else str(pick(answer, "state", default="")),
            party("author", pick(answer, "user", "login")),
            moment(pick(answer, "created_at")),
            str(pick(answer, "body", default="")),
            remarks,
            link(pick(answer, "html_url")),
            cut,
        )

    @staticmethod
    def _remark(row: Any, when: str) -> Remark:
        path, line = pick(row, "path", default=""), pick(row, "line", default="")
        state = str(pick(row, "state", default="")).lower()
        about = f"{path}:{line}" if line else str(path or state)
        who = party("commenter", pick(row, "user", "login"))
        return Remark(who, moment(pick(row, when)), str(pick(row, "body", default="")), about)


class GitLabOptions(HttpOptions):
    project: str = Field(pattern=r"^[A-Za-z0-9_./-]+$")
    default_ref: str = "main"


@register
class GitLab(SourceProvider):
    kind = "gitlab"
    options_model = GitLabOptions

    @property
    def default_ref(self) -> str:
        return self.options.default_ref

    @property
    def _repo(self) -> str:
        return f"/api/v4/projects/{segment(self.options.project)}"

    def resolve(self, ref: str) -> str:
        return need(self.http.json(f"{self._repo}/repository/commits/{segment(ref)}"), "id")

    def common(self, base: str, head: str) -> str:
        answer = self.http.json(
            f"{self._repo}/repository/merge_base", params={"refs[]": [base, head]}
        )
        return need(answer, "id")

    def change(self, number: int) -> Change:
        answer = self.http.json(f"{self._repo}/merge_requests/{number}")
        return Change(
            need(answer, "diff_refs", "base_sha"),
            need(answer, "diff_refs", "head_sha"),
            str(pick(answer, "title", default="")),
        )

    def files(self, revision: str) -> list[FileEntry]:
        found: list[FileEntry] = []
        for number in range(1, MAX_PAGES + 1):
            params = {"ref": revision, "recursive": "true", "per_page": 100, "page": number}
            page = items(self.http.json(f"{self._repo}/repository/tree", params=params))
            found += [
                FileEntry(need(item, "path"), need(item, "id"))
                for item in page
                if pick(item, "type") == "blob"
            ]
            if len(page) < 100:
                return found
        raise Unavailable("the repository has too many files to list")

    def read(self, revision: str, entry: FileEntry) -> bytes:
        return self.http.bytes(f"{self._repo}/repository/blobs/{segment(entry.digest)}/raw")

    def history(self, query: History) -> list[Fact]:
        params = {"ref_name": self.default_ref, **dated(query, "since", "until")}
        if query.path:
            params["path"] = query.path
        rows = pages(
            lambda size, page: items(
                self.http.json(
                    f"{self._repo}/repository/commits",
                    params={**params, "per_page": size, "page": page},
                )
            ),
            query.most,
        )
        return [self._told(row) for row in rows]

    def commit(self, revision: str) -> Fact:
        path = f"{self._repo}/repository/commits/{segment(revision)}"
        answer = self.http.json(path)
        rows = items(self.http.json(f"{path}/diff", params={"per_page": PAGE}))
        files = [f"{self._did(row)} {pick(row, 'new_path')}" for row in rows]
        if len(rows) == PAGE:
            files.append("[there can be more files]")
        return self._told(answer, files)

    @staticmethod
    def _did(row: Any) -> str:
        done = (word for word in ("new", "deleted", "renamed") if pick(row, f"{word}_file"))
        return next(done, "modified")

    def _told(self, row: Any, files: list[str] | None = None) -> Fact:
        return self.told(
            need(row, "id"),
            str(pick(row, "message", default="")),
            party("author", pick(row, "author_name"), pick(row, "author_email")),
            moment(pick(row, "committed_date")),
            link(pick(row, "web_url")),
            files,
        )

    def discussion(self, number: int) -> Fact:
        path = f"{self._repo}/merge_requests/{number}"
        answer = self.http.json(path)
        params = {"sort": "asc", "order_by": "created_at", "per_page": PAGE}
        rows = items(self.http.json(f"{path}/notes", params=params))
        remarks = [
            Remark(
                self._person("commenter", pick(row, "author")),
                moment(pick(row, "created_at")),
                str(pick(row, "body", default="")),
                ":".join(
                    str(pick(row, "position", key))
                    for key in ("new_path", "new_line")
                    if pick(row, "position", key)
                ),
            )
            for row in rows
            if not pick(row, "system")
        ]
        return self.talked(
            number,
            str(pick(answer, "title", default="")),
            str(pick(answer, "state", default="")),
            self._person("author", pick(answer, "author")),
            moment(pick(answer, "created_at")),
            str(pick(answer, "description", default="")),
            remarks,
            link(pick(answer, "web_url")),
            len(rows) == PAGE,
        )

    @staticmethod
    def _person(role: str, value: Any) -> list[Party]:
        return party(role, pick(value, "name"), pick(value, "username"))


class AzureReposOptions(HttpOptions):
    project: str = Field(pattern=r"^[^/\\?#]{1,100}$")
    repository: str = Field(pattern=r"^[^/\\?#]{1,100}$")
    default_ref: str = "main"


def azure_devops_headers(credential: Any, headers: dict[str, str]) -> dict[str, str]:
    """Entra tokens are bearer JWTs. Personal access tokens use basic authentication."""
    if isinstance(credential, BearerCredential):
        token = credential.token.get_secret_value()
        if token.count(".") != 2:
            encoded = base64.b64encode(f":{token}".encode()).decode()
            return headers | {"Authorization": f"Basic {encoded}"}
    return headers


def azure_person(role: str, value: Any) -> list[Party]:
    if isinstance(value, Mapping):
        return party(role, pick(value, "displayName"), pick(value, "uniqueName"))
    return party(role, value)


@register
class AzureRepos(SourceProvider):
    kind = "azure-repos"
    options_model = AzureReposOptions

    @property
    def default_ref(self) -> str:
        return self.options.default_ref

    def _headers(self) -> dict[str, str]:
        return azure_devops_headers(self.env.credential, super()._headers())

    def _get(self, path: str, **params: Any) -> Any:
        repo = f"/{segment(self.options.project)}/_apis/git/repositories"
        return self.http.json(
            f"{repo}/{segment(self.options.repository)}{path}",
            params={**params, "api-version": "7.1"},
        )

    def resolve(self, ref: str) -> str:
        if len(ref) == 40 and all(char in "0123456789abcdef" for char in ref):
            return need(self._get(f"/commits/{ref}"), "commitId")
        for kind in ("branch", "tag"):
            try:
                answer = self._get(
                    "/commits",
                    **{
                        "searchCriteria.itemVersion.version": ref,
                        "searchCriteria.itemVersion.versionType": kind,
                        "searchCriteria.$top": 1,
                    },
                )
            except NotFound:
                continue
            if commits := items(answer, "value"):
                return need(commits[0], "commitId")
        raise NotFound("the revision does not exist")

    def common(self, base: str, head: str) -> str:
        answer = self._get(f"/commits/{base}/mergebases", otherCommitId=head)
        return need(answer, "value", 0, "commitId")

    def change(self, number: int) -> Change:
        answer = self._get(f"/pullrequests/{number}")
        base = need(answer, "lastMergeTargetCommit", "commitId")
        head = need(answer, "lastMergeSourceCommit", "commitId")
        return Change(self.common(base, head), head, str(pick(answer, "title", default="")))

    def files(self, revision: str) -> list[FileEntry]:
        answer = self._get(
            "/items",
            **{
                "recursionLevel": "full",
                "versionDescriptor.version": revision,
                "versionDescriptor.versionType": "commit",
            },
        )
        return [
            FileEntry(need(item, "path").lstrip("/"), need(item, "objectId"))
            for item in items(answer, "value")
            if pick(item, "gitObjectType") == "blob"
        ]

    def read(self, revision: str, entry: FileEntry) -> bytes:
        repo = f"/{segment(self.options.project)}/_apis/git/repositories"
        return self.http.bytes(
            f"{repo}/{segment(self.options.repository)}/blobs/{segment(entry.digest)}",
            params={"$format": "octetstream", "api-version": "7.1"},
            headers={"Accept": "application/octet-stream"},
        )

    def history(self, query: History) -> list[Fact]:
        params = {
            "searchCriteria.itemVersion.version": self.current(),
            "searchCriteria.itemVersion.versionType": "commit",
            "searchCriteria.$top": query.most,
            **dated(query, "searchCriteria.fromDate", "searchCriteria.toDate"),
        }
        if query.path:
            params["searchCriteria.itemPath"] = "/" + query.path.lstrip("/")
        return [self._told(row) for row in items(self._get("/commits", **params), "value")]

    def commit(self, revision: str) -> Fact:
        answer = self._get(f"/commits/{segment(revision)}")
        changes = self._get(f"/commits/{segment(revision)}/changes", top=300)
        rows = [
            {"path": str(pick(row, "item", "path", default="")).lstrip("/"), "did": did}
            for row in pick(changes, "changes", default=[])
            if pick(row, "item", "gitObjectType", default="blob") == "blob"
            and (did := pick(row, "changeType"))
        ]
        return self._told(answer, _files(rows, "path", "did"))

    def _told(self, row: Any, files: list[str] | None = None) -> Fact:
        revision, author = need(row, "commitId"), pick(row, "author", default={})
        message = str(pick(row, "comment", default=""))
        if pick(row, "commentTruncated"):
            message += "\n[the message is longer than this]"
        return self.told(
            revision,
            message,
            party("author", pick(author, "name"), pick(author, "email")),
            moment(pick(author, "date")),
            self._web(f"commit/{revision}"),
            files,
        )

    def _web(self, page: str) -> str | None:
        project, repository = segment(self.options.project), segment(self.options.repository)
        return link(f"{self.options.endpoint.rstrip('/')}/{project}/_git/{repository}/{page}")

    def discussion(self, number: int) -> Fact:
        answer = self._get(f"/pullrequests/{number}")
        remarks = []
        for thread in items(self._get(f"/pullrequests/{number}/threads"), "value"):
            place = pick(thread, "threadContext", default={})
            line = pick(place, "rightFileStart", "line")
            about = str(pick(place, "filePath", default="")).lstrip("/") + (
                f":{line}" if line else ""
            )
            remarks += [
                Remark(
                    azure_person("commenter", pick(row, "author")),
                    moment(pick(row, "publishedDate")),
                    str(pick(row, "content", default="")),
                    about,
                )
                for row in pick(thread, "comments", default=[])
                if pick(row, "commentType") != "system"
            ]
        return self.talked(
            number,
            str(pick(answer, "title", default="")),
            str(pick(answer, "status", default="")),
            azure_person("author", pick(answer, "createdBy")),
            moment(pick(answer, "creationDate")),
            str(pick(answer, "description", default="")),
            remarks,
            self._web(f"pullrequest/{number}"),
        )


class LocalGitOptions(Options):
    path: Path
    default_ref: str = "HEAD"


@register
class LocalGit(SourceProvider):
    """A clone on the server's disk. It has no per-user access control."""

    kind = "git"
    options_model = LocalGitOptions
    accepts = ()
    production_ready = False

    @property
    def default_ref(self) -> str:
        return self.options.default_ref

    def _git(self, *args: str) -> bytes:
        environment = {
            key: value for key, value in os.environ.items() if key in ("PATH", "SYSTEMROOT", "TEMP")
        } | {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "safe.directory",
            "GIT_CONFIG_VALUE_0": "*",
        }
        try:
            answer = subprocess.run(  # noqa: S603
                ["git", "-C", str(self.options.path), *args],  # noqa: S607
                capture_output=True,
                timeout=60,
                env=environment,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise Unavailable("the local repository cannot be read") from None
        if answer.returncode:
            raise NotFound("the revision or file does not exist in the local repository")
        return answer.stdout

    def resolve(self, ref: str) -> str:
        spec = f"{ref}^{{commit}}"
        return self._git("rev-parse", "--verify", "--end-of-options", spec).decode().strip()

    def common(self, base: str, head: str) -> str:
        return self._git("merge-base", base, head).decode().split()[0]

    def change(self, number: int) -> Change:
        raise NotFound("a local repository has no change numbers, use base and head")

    def files(self, revision: str) -> list[FileEntry]:
        found = []
        for record in self._git("ls-tree", "-r", "-l", "-z", revision).split(b"\0"):
            if not record:
                continue
            meta, _, path = record.partition(b"\t")
            _mode, kind, digest, size = meta.split()
            if kind == b"blob":
                name = path.decode("utf-8", "surrogateescape")
                found.append(FileEntry(name, digest.decode(), int(size)))
        return found

    def read(self, revision: str, entry: FileEntry) -> bytes:
        return self._git("cat-file", "blob", entry.digest)

    def history(self, query: History) -> list[Fact]:
        return self._log(
            self.default_ref,
            f"-n{query.most}",
            *(f"--{name}={value}" for name, value in dated(query, "since", "until").items()),
            path=query.path,
        )

    def _log(self, ref: str, *options: str, path: str = "") -> list[Fact]:
        revision = self.resolve(ref)
        form = "--format=%x1e%H%x00%an%x00%ae%x00%cI%x00%B"
        scope = [f":(literal){path}"] if path else []
        found = []
        for record in self._git("log", form, *options, revision, "--", *scope).split(b"\x1e")[1:]:
            values = record.decode("utf-8", "replace").split("\0", 4)
            digest, name, address, at, message = values
            who = party("author", name, address)
            found.append(self.told(digest, message, who, moment(at)))
        return found

    def commit(self, revision: str) -> Fact:
        (fact,) = self._log(revision, "-n1")
        digest = fact.reference.removeprefix("commit ")
        raw = self._git(
            "diff-tree", "--root", "--no-commit-id", "--name-status", "-r", "-z", digest
        )
        parts = raw.decode("utf-8", "replace").split("\0")[:-1]
        files = [f"{did} {name}" for did, name in zip(parts[::2], parts[1::2], strict=True)]
        return self.told(digest, fact.text or "", fact.people, fact.at, None, files)
