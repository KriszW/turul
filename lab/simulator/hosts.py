"""GitHub, GitLab and Azure Repos wire formats over the same synthetic repositories."""

from __future__ import annotations

from .core import Request, Response, Simulator, Stop, reply, route
from .repositories import Repository, blob_id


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


# --- GitHub ----------------------------------------------------------------


@route("GET", r"/github/repos/shop/([^/]+)/commits/([^/]+)", "github")
def github_commit(sim: Simulator, request: Request, name: str, ref: str) -> Response:
    return reply({"sha": _commit(sim.repository(request, name), ref)})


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
            "base": {"sha": change.base},
            "head": {"sha": change.head},
        }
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


@route("GET", GITLAB + r"/repository/commits/([^/]+)", "gitlab")
def gitlab_commit(sim: Simulator, request: Request, name: str, ref: str) -> Response:
    return reply({"id": _commit(sim.repository(request, name), ref)})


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
    return reply({"title": change.title, "diff_refs": refs})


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


@route("GET", AZURE + r"/commits/([0-9a-f]{40})", "azure-devops")
def azure_commit(sim: Simulator, request: Request, name: str, ref: str) -> Response:
    return reply({"commitId": _commit(sim.repository(request, name), ref)})


@route("GET", AZURE + r"/commits", "azure-devops")
def azure_commits(sim: Simulator, request: Request, name: str) -> Response:
    repository = sim.repository(request, name)
    if request.one("searchCriteria.itemVersion.versionType") != "branch":
        raise Stop(404)
    ref = request.one("searchCriteria.itemVersion.version")
    return reply({"value": [{"commitId": _commit(repository, ref)}]})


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
            "lastMergeTargetCommit": {"commitId": change.base},
            "lastMergeSourceCommit": {"commitId": change.head},
        }
    )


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
