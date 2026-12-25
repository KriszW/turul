"""GitHub, GitLab and Azure Repos wire formats over the same synthetic repositories."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .core import Request, Response, Simulator, Stop, reply, route
from .repositories import Commit, Repository, blob_id


def _commit(repository: Repository, ref: str) -> str:
    revision = repository.resolve(ref)
    if not revision:
        raise Stop(404)
    return revision


def _change(repository: Repository, number: str):
    change = repository.changes.get(int(number))
    if not change:
        raise Stop(404)
    return change


def _listed(
    sim: Simulator, repository: Repository, ref: str, path: str, since: str, until: str
) -> list[Commit]:
    """The history that a host shows, with its times checked as strictly as a host would."""
    first = datetime.fromisoformat(since) if since else None
    last = datetime.fromisoformat(until) if until else None
    return [
        commit
        for commit in repository.history(_commit(repository, ref), path)
        if (not first or sim.at(commit.ago) >= first) and (not last or sim.at(commit.ago) <= last)
    ]


def _page(request: Request, rows: list[Any], most: int = 100) -> list[Any]:
    size, page = int(request.one("per_page", "30")), int(request.one("page", "1"))
    if not 1 <= size <= most:
        raise Stop(422)
    return rows[(page - 1) * size : page * size]


# --- GitHub ----------------------------------------------------------------


def _github_commit(sim: Simulator, name: str, commit: Commit) -> dict[str, Any]:
    at = f"{sim.at(commit.ago):%Y-%m-%dT%H:%M:%SZ}"
    who = {"name": commit.author.name, "email": commit.author.mail, "date": at}
    return {
        "sha": commit.revision,
        "commit": {"message": commit.message, "author": who, "committer": who},
        "author": {"login": commit.author.login},
        "html_url": f"{sim.base_url}/github/shop/{name}/commit/{commit.revision}",
    }


@route("GET", r"/github/repos/shop/([^/]+)/commits", "github")
def github_commits(sim: Simulator, request: Request, name: str) -> Response:
    repository = sim.repository(request, name)
    wanted = [request.one(key) for key in ("sha", "path", "since", "until")]
    rows = _listed(sim, repository, *wanted)
    return reply([_github_commit(sim, name, row) for row in _page(request, rows)])


@route("GET", r"/github/repos/shop/([^/]+)/commits/([^/]+)", "github")
def github_commit(sim: Simulator, request: Request, name: str, ref: str) -> Response:
    repository = sim.repository(request, name)
    revision = _commit(repository, ref)
    touched = repository.touched(revision)
    files = [{"filename": path, "status": status} for path, status in touched.items()]
    return reply(_github_commit(sim, name, repository.log[revision]) | {"files": files})


@route("GET", r"/github/repos/shop/([^/]+)/compare/([^/]+)\.\.\.([^/]+)", "github")
def github_compare(sim: Simulator, request: Request, name: str, base: str, head: str) -> Response:
    repository = sim.repository(request, name)
    _commit(repository, head)
    return reply({"merge_base_commit": {"sha": _commit(repository, base)}})


@route("GET", r"/github/repos/shop/([^/]+)/pulls/(\d+)", "github")
def github_pull(sim: Simulator, request: Request, name: str, number: str) -> Response:
    change = _change(sim.repository(request, name), number)
    return reply(
        {
            "title": change.title,
            "state": "open",
            "body": change.body or None,
            "user": {"login": change.author.login},
            "created_at": f"{sim.at(change.ago):%Y-%m-%dT%H:%M:%SZ}",
            "merged_at": None,
            "html_url": f"{sim.base_url}/github/shop/{name}/pull/{number}",
            "base": {"sha": change.base},
            "head": {"sha": change.head},
        }
    )


def _github_remark(sim: Simulator, row: dict[str, Any], when: str) -> dict[str, Any]:
    found = {"user": {"login": row["who"].login}, "body": row["text"]}
    if row.get("about"):
        found |= {"path": row["about"][0], "line": row["about"][1]}
    return found | {when: f"{sim.at(row['ago']):%Y-%m-%dT%H:%M:%SZ}"}


@route("GET", r"/github/repos/shop/([^/]+)/(issues|pulls)/(\d+)/comments", "github")
def github_comments(
    sim: Simulator, request: Request, name: str, kind: str, number: str
) -> Response:
    """What is said about a line belongs to the pull request, everything else to its issue."""
    change = _change(sim.repository(request, name), number)
    rows = [row for row in change.remarks if bool(row.get("about")) == (kind == "pulls")]
    return reply([_github_remark(sim, row, "created_at") for row in _page(request, rows)])


@route("GET", r"/github/repos/shop/([^/]+)/pulls/(\d+)/reviews", "github")
def github_reviews(sim: Simulator, request: Request, name: str, number: str) -> Response:
    change = _change(sim.repository(request, name), number)
    rows = [
        {"who": row["who"], "ago": row["ago"], "text": ""}
        for row in change.remarks
        if "about" in row
    ]
    return reply(
        [
            _github_remark(sim, row, "submitted_at") | {"state": "CHANGES_REQUESTED"}
            for row in _page(request, rows)
        ]
    )


@route("GET", r"/github/repos/shop/([^/]+)/git/trees/([^/]+)", "github")
def github_tree(sim: Simulator, request: Request, name: str, tree: str) -> Response:
    repository = sim.repository(request, name)
    revision, _, folder = tree.replace("|", "/").partition(":")
    files = repository.commits[_commit(repository, revision)]
    if request.one("recursive"):
        if sim.live.get("truncate_trees"):
            return reply({"truncated": True, "tree": []})
        rows = [
            {"path": path, "type": "blob", "sha": blob_id(data), "size": len(data)}
            for path, data in files.items()
        ]
        return reply({"truncated": False, "tree": rows})
    prefix = folder + "/" if folder else ""
    rows, folders = [], set()
    for path, data in files.items():
        if path.startswith(prefix):
            first, _, rest = path[len(prefix) :].partition("/")
            if not rest:
                rows.append({"path": first, "type": "blob", "sha": blob_id(data), "size": 1})
            elif first not in folders:
                folders.add(first)
                rows.append(
                    {
                        "path": first,
                        "type": "tree",
                        "sha": f"{revision}:{prefix}{first}".replace("/", "|"),
                    }
                )
    return reply({"truncated": False, "tree": rows})


@route("GET", r"/github/repos/shop/([^/]+)/git/blobs/([0-9a-f]+)", "github")
def github_blob(sim: Simulator, request: Request, name: str, digest: str) -> Response:
    data = sim.repository(request, name).blob(digest)
    if data is None:
        raise Stop(404)
    return Response(200, data, {"Content-Type": "application/vnd.github.raw+json"})


# --- GitLab ----------------------------------------------------------------

GITLAB = r"/gitlab/api/v4/projects/shop%2F([^/]+)"


def _gitlab_commit(sim: Simulator, name: str, commit: Commit) -> dict[str, Any]:
    return {
        "id": commit.revision,
        "message": commit.message + "\n",
        "author_name": commit.author.name,
        "author_email": commit.author.mail,
        "committed_date": sim.at(commit.ago).isoformat(),
        "web_url": f"{sim.base_url}/gitlab/shop/{name}/-/commit/{commit.revision}",
    }


@route("GET", GITLAB + r"/repository/commits", "gitlab")
def gitlab_commits(sim: Simulator, request: Request, name: str) -> Response:
    repository = sim.repository(request, name)
    wanted = [request.one(key) for key in ("ref_name", "path", "since", "until")]
    rows = _listed(sim, repository, *wanted)
    return reply([_gitlab_commit(sim, name, row) for row in _page(request, rows)])


@route("GET", GITLAB + r"/repository/commits/([^/]+)", "gitlab")
def gitlab_commit(sim: Simulator, request: Request, name: str, ref: str) -> Response:
    repository = sim.repository(request, name)
    return reply(_gitlab_commit(sim, name, repository.log[_commit(repository, ref)]))


@route("GET", GITLAB + r"/repository/commits/([^/]+)/diff", "gitlab")
def gitlab_diff(sim: Simulator, request: Request, name: str, ref: str) -> Response:
    repository = sim.repository(request, name)
    rows = [
        {
            "old_path": path,
            "new_path": path,
            "new_file": status == "added",
            "renamed_file": False,
            "deleted_file": status == "removed",
        }
        for path, status in repository.touched(_commit(repository, ref)).items()
    ]
    return reply(_page(request, rows))


@route("GET", GITLAB + r"/repository/merge_base", "gitlab")
def gitlab_merge_base(sim: Simulator, request: Request, name: str) -> Response:
    base, head = request.query["refs[]"]
    repository = sim.repository(request, name)
    _commit(repository, head)
    return reply({"id": _commit(repository, base)})


@route("GET", GITLAB + r"/merge_requests/(\d+)", "gitlab")
def gitlab_change(sim: Simulator, request: Request, name: str, number: str) -> Response:
    change = _change(sim.repository(request, name), number)
    refs = {"base_sha": change.base, "head_sha": change.head, "start_sha": change.base}
    return reply(
        {
            "title": change.title,
            "description": change.body or None,
            "state": "opened",
            "author": {"name": change.author.name, "username": change.author.login},
            "created_at": sim.at(change.ago).isoformat(),
            "web_url": f"{sim.base_url}/gitlab/shop/{name}/-/merge_requests/{number}",
            "diff_refs": refs,
        }
    )


@route("GET", GITLAB + r"/merge_requests/(\d+)/notes", "gitlab")
def gitlab_notes(sim: Simulator, request: Request, name: str, number: str) -> Response:
    change = _change(sim.repository(request, name), number)
    if (request.one("sort"), request.one("order_by")) != ("asc", "created_at"):
        raise Stop(400)
    author = {"name": change.author.name, "username": change.author.login}
    rows = [{"system": True, "author": author, "body": "added 1 commit"}]
    for row in change.remarks:
        note = {
            "system": False,
            "author": {"name": row["who"].name, "username": row["who"].login},
            "body": row["text"],
            "created_at": sim.at(row["ago"]).isoformat(),
        }
        if row.get("about"):
            note["position"] = {"new_path": row["about"][0], "new_line": row["about"][1]}
        rows.append(note)
    return reply(_page(request, rows))


@route("GET", GITLAB + r"/repository/tree", "gitlab")
def gitlab_tree(sim: Simulator, request: Request, name: str) -> Response:
    repository = sim.repository(request, name)
    files = repository.commits[_commit(repository, request.one("ref"))]
    size, page = int(request.one("per_page")), int(request.one("page"))
    rows = [{"path": p, "type": "blob", "id": blob_id(d)} for p, d in sorted(files.items())]
    return reply(rows[(page - 1) * size : page * size])


@route("GET", GITLAB + r"/repository/blobs/([0-9a-f]+)/raw", "gitlab")
def gitlab_blob(sim: Simulator, request: Request, name: str, digest: str) -> Response:
    return github_blob(sim, request, name, digest)


# --- Azure Repos -----------------------------------------------------------

AZURE = r"/azure-devops/shop/_apis/git/repositories/([^/]+)"


def _azure_commit(sim: Simulator, commit: Commit, whole: bool) -> dict[str, Any]:
    """A listing has only the first line of a message and says so."""
    who = {"name": commit.author.name, "email": commit.author.mail}
    first, _, rest = commit.message.partition("\n")
    return {
        "commitId": commit.revision,
        "comment": commit.message if whole else first,
        "author": who | {"date": f"{sim.at(commit.ago):%Y-%m-%dT%H:%M:%SZ}"},
    } | ({"commentTruncated": True} if rest and not whole else {})


@route("GET", AZURE + r"/commits/([0-9a-f]{40})", "azure-devops")
def azure_commit(sim: Simulator, request: Request, name: str, ref: str) -> Response:
    repository = sim.repository(request, name)
    return reply(_azure_commit(sim, repository.log[_commit(repository, ref)], True))


@route("GET", AZURE + r"/commits/([0-9a-f]{40})/changes", "azure-devops")
def azure_changes(sim: Simulator, request: Request, name: str, ref: str) -> Response:
    repository = sim.repository(request, name)
    did = {"added": "add", "modified": "edit", "removed": "delete"}
    rows: list[dict[str, Any]] = [
        {"item": {"gitObjectType": "tree", "path": "/src"}, "changeType": "edit"}
    ]
    for path, status in repository.touched(_commit(repository, ref)).items():
        item = {"gitObjectType": "blob", "path": f"/{path}"}
        rows.append({"item": item, "changeType": did[status]})
    return reply({"changes": rows})


@route("GET", AZURE + r"/commits", "azure-devops")
def azure_commits(sim: Simulator, request: Request, name: str) -> Response:
    repository = sim.repository(request, name)

    def asked(key: str) -> str:
        return request.one(f"searchCriteria.{key}")

    ref, kind = asked("itemVersion.version"), asked("itemVersion.versionType")
    if (ref in repository.branches) != (kind == "branch") or kind not in ("branch", "commit"):
        raise Stop(404)
    wanted = (asked("itemPath").lstrip("/"), asked("fromDate"), asked("toDate"))
    rows = _listed(sim, repository, ref, *wanted)[: int(asked("$top") or 100)]
    return reply({"value": [_azure_commit(sim, row, False) for row in rows]})


@route("GET", AZURE + r"/commits/([0-9a-f]{40})/mergebases", "azure-devops")
def azure_merge_base(sim: Simulator, request: Request, name: str, base: str) -> Response:
    repository = sim.repository(request, name)
    _commit(repository, request.one("otherCommitId"))
    return reply({"value": [{"commitId": _commit(repository, base)}]})


@route("GET", AZURE + r"/pullrequests/(\d+)", "azure-devops")
def azure_pull(sim: Simulator, request: Request, name: str, number: str) -> Response:
    change = _change(sim.repository(request, name), number)
    return reply(
        {
            "title": change.title,
            "description": change.body,
            "status": "active",
            "createdBy": {
                "displayName": change.author.name,
                "uniqueName": change.author.mail,
            },
            "creationDate": f"{sim.at(change.ago):%Y-%m-%dT%H:%M:%SZ}",
            "lastMergeTargetCommit": {"commitId": change.base},
            "lastMergeSourceCommit": {"commitId": change.head},
        }
    )


@route("GET", AZURE + r"/pullrequests/(\d+)/threads", "azure-devops")
def azure_threads(sim: Simulator, request: Request, name: str, number: str) -> Response:
    change = _change(sim.repository(request, name), number)
    rows: list[dict[str, Any]] = [
        {"comments": [{"commentType": "system", "content": "The reviewers were updated"}]}
    ]
    for row in change.remarks:
        comment = {
            "commentType": "text",
            "content": row["text"],
            "author": {"displayName": row["who"].name, "uniqueName": row["who"].mail},
            "publishedDate": f"{sim.at(row['ago']):%Y-%m-%dT%H:%M:%S.123Z}",
        }
        thread: dict[str, Any] = {"comments": [comment], "threadContext": None}
        if row.get("about"):
            path, line = row["about"]
            thread["threadContext"] = {"filePath": f"/{path}", "rightFileStart": {"line": line}}
        rows.append(thread)
    return reply({"value": rows})


@route("GET", AZURE + r"/items", "azure-devops")
def azure_items(sim: Simulator, request: Request, name: str) -> Response:
    repository = sim.repository(request, name)
    files = repository.commits[_commit(repository, request.one("versionDescriptor.version"))]
    rows = [{"path": "/", "gitObjectType": "tree", "objectId": "0" * 40}] + [
        {"path": "/" + path, "gitObjectType": "blob", "objectId": blob_id(data)}
        for path, data in files.items()
    ]
    return reply({"count": len(rows), "value": rows})


@route("GET", AZURE + r"/blobs/([0-9a-f]+)", "azure-devops")
def azure_blob(sim: Simulator, request: Request, name: str, digest: str) -> Response:
    return github_blob(sim, request, name, digest)
