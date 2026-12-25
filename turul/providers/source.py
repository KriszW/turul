"""Repository hosts: GitHub, GitLab, Azure Repos and, for development, a local clone."""

from __future__ import annotations

import base64
import os
import subprocess
from pathlib import Path
from typing import Any

from pydantic import Field

from ..errors import NotFound, Unavailable
from .sdk import (
    BearerCredential,
    Change,
    FileEntry,
    HttpOptions,
    Options,
    SourceProvider,
    items,
    need,
    pick,
    register,
    segment,
)

MAX_PAGES = 2000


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
