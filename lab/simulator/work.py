"""Tickets and documents: Jira, Azure Boards and Notion."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from urllib.parse import quote

from .company import Human, begins
from .core import Request, Response, Simulator, Stop, reply, route


def _fits(query: str, texts: Any) -> bool:
    """Whether texts have words that begin like these, all of them or only some.

    A word can be asked for in several forms, which are then in brackets of their own.
    """
    some = " OR " in re.sub(r"\([^()]*\)", "", query)
    found = [
        any(begins(texts, form) for form in re.findall(r"(\w+)\*", word.group()))
        for word in re.finditer(r"\([^()]*\)|\w+\*", query)
    ]
    return any(found) if some else all(found)


# --- Jira -------------------------------------------------------------------

_TERM = r'text ~ "\w+\*"'
_ANY = rf"(?:{_TERM}|\({_TERM}(?: OR {_TERM})+\))"
JQL = re.compile(
    r'project in \((?P<projects>"[^"]+"(?:, "[^"]+")*)\)'
    rf"(?: AND \((?P<words>{_ANY}(?: AND {_ANY})*|{_ANY}(?: OR {_ANY})*)\))?"
    r'(?: AND updated >= "(?P<since>\d{4}-\d\d-\d\d)")?'
    r'(?: AND updated <= "(?P<until>\d{4}-\d\d-\d\d)")?'
    r" ORDER BY updated DESC"
)


def _atlassian(value: str, mentions: list[Human]) -> dict[str, Any]:
    content: list[dict[str, Any]] = [
        {"type": "mention", "attrs": {"text": f"@{who.name}"}} for who in mentions
    ]
    content.append({"type": "text", "text": f" {value}" if content else value})
    return {"type": "doc", "content": [{"type": "paragraph", "content": content}]}


def _jira_user(who: Human) -> dict[str, str]:
    return {"displayName": who.name, "emailAddress": who.mail, "accountId": who.login}


def _issue(sim: Simulator, key: str, wanted: list[str]) -> dict[str, Any]:
    tickets, people = sim.company["tickets"], sim.company["people"]
    ticket = tickets[key]
    done = ticket["status"] == "Done"

    def link(way: str, how: str, other: str) -> dict[str, Any]:
        back = {"blocks": "is blocked by"}.get(how, how)
        about = {"key": other, "fields": {"summary": tickets[other]["title"]}}
        return {"type": {"outward": how, "inward": back}, way: about}

    links = [link("outwardIssue", how, other) for how, other in ticket.get("links", [])]
    links += [
        link("inwardIssue", how, name)
        for name, other in tickets.items()
        for how, target in other.get("links", [])
        if target == key
    ]
    assignee = ticket.get("assignee")
    fields = {
        "summary": ticket["title"],
        "status": {
            "name": ticket["status"],
            "statusCategory": {"key": "done" if done else "indeterminate"},
        },
        "issuetype": {"name": ticket["type"]},
        "priority": {"name": ticket["priority"]},
        "labels": ticket["labels"],
        "description": _atlassian(ticket["text"].strip(), []),
        "updated": f"{sim.at(ticket['ago']):%Y-%m-%dT%H:%M:%S.000%z}",
        "reporter": _jira_user(people[ticket["who"]]),
        "assignee": _jira_user(people[assignee]) if assignee else None,
        "issuelinks": links,
        "subtasks": [],
    }
    return {"key": key, "fields": {name: fields[name] for name in wanted if name in fields}}


@route("GET", r"/jira/rest/api/3/project/([^/]+)", "jira")
def jira_project(sim: Simulator, request: Request, key: str) -> Response:
    if key != "SHOP":
        raise Stop(404)
    return reply({"key": key})


@route("GET", r"/jira/rest/api/3/issue/([^/]+)", "jira")
def jira_issue(sim: Simulator, request: Request, key: str) -> Response:
    if key not in sim.company["tickets"]:
        raise Stop(404)
    return reply(_issue(sim, key, request.one("fields").split(",")))


@route("POST", r"/jira/rest/api/3/search/jql", "jira")
def jira_search(sim: Simulator, request: Request) -> Response:
    body = request.json()
    asked = JQL.fullmatch(body["jql"])
    if not asked or asked["projects"] != '"SHOP"' or not 1 <= body["maxResults"] <= 5000:
        raise Stop(400)
    found = []
    for key, ticket in sim.company["tickets"].items():
        day = f"{sim.at(ticket['ago']):%Y-%m-%d}"
        said = [comment["text"] for comment in ticket["comments"]]
        inside = (asked["since"] or "") <= day <= (asked["until"] or "9999")
        if inside and _fits(asked["words"] or "", [ticket["title"], ticket["text"], said]):
            found.append((ticket["ago"], key))
    rows = [_issue(sim, key, body["fields"]) for _, key in sorted(found)[: body["maxResults"]]]
    return reply({"issues": rows, "isLast": len(rows) == len(found)})


@route("GET", r"/jira/rest/api/3/issue/([^/]+)/comment", "jira")
def jira_comments(sim: Simulator, request: Request, key: str) -> Response:
    if key not in sim.company["tickets"]:
        raise Stop(404)
    if request.one("orderBy") != "-created":
        raise Stop(400)
    people = sim.company["people"]
    rows = [
        {
            "author": _jira_user(people[comment["who"]]),
            "created": f"{sim.at(comment['ago']):%Y-%m-%dT%H:%M:%S.000%z}",
            "body": _atlassian(
                comment["text"].strip(), [people[name] for name in comment.get("mentions", [])]
            ),
        }
        for comment in sorted(
            sim.company["tickets"][key]["comments"], key=lambda comment: comment["ago"]
        )
    ]
    return reply({"comments": rows[: int(request.one("maxResults"))], "total": len(rows)})


# --- Azure Boards -------------------------------------------------------------

_BOTH = (
    r"\[System\.Title\] CONTAINS WORDS '\w+\*' "
    r"OR \[System\.Description\] CONTAINS WORDS '\w+\*'"
)
_WORD = rf"\({_BOTH}(?: OR {_BOTH})*\)"
_TIME = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"
WIQL = re.compile(
    r"SELECT \[System\.Id\] FROM WorkItems WHERE \[System\.TeamProject\] = @project"  # noqa: S608
    rf"(?: AND \((?P<words>{_WORD}(?: AND {_WORD})*|{_WORD}(?: OR {_WORD})*)\))?"
    rf"(?: AND \[System\.ChangedDate\] >= '(?P<since>{_TIME})')?"
    rf"(?: AND \[System\.ChangedDate\] <= '(?P<until>{_TIME})')?"
    r" ORDER BY \[System\.ChangedDate\] DESC"
)


def _azure_user(who: Human) -> dict[str, str]:
    return {"displayName": who.name, "uniqueName": who.mail}


def _work_item(sim: Simulator, number: int) -> dict[str, Any]:
    item, people = sim.company["items"][number], sim.company["people"]
    fields: dict[str, Any] = {
        "System.Title": item["title"],
        "System.State": item["state"],
        "System.WorkItemType": item["type"],
        "System.TeamProject": item.get("project", "shop"),
        "System.ChangedDate": f"{sim.at(item['ago']):%Y-%m-%dT%H:%M:%S.51Z}",
        "System.Tags": item["tags"],
        "System.CreatedBy": _azure_user(people[item["who"]]),
        "System.Description": item["text"],
    }
    if item.get("assignee"):
        fields["System.AssignedTo"] = _azure_user(people[item["assignee"]])
    return {"id": number, "fields": fields}


@route("GET", r"/azure-devops/_apis/projects/shop", "azure-devops")
def boards_project(sim: Simulator, request: Request) -> Response:
    return reply({"name": "shop"})


@route("GET", r"/azure-devops/shop/_apis/wit/workitems/(\d+)", "azure-devops")
def boards_item(sim: Simulator, request: Request, number: str) -> Response:
    """Numbers are unique in an organization, so this also answers for other projects."""
    if int(number) not in sim.company["items"]:
        raise Stop(404)
    found = _work_item(sim, int(number))
    if request.one("$expand") == "relations":
        found["relations"] = [
            {
                "url": where if ":" in where else f"{sim.base_url}/azure-devops/{where}",
                "attributes": {"name": name},
            }
            for name, where in sim.company["items"][int(number)].get("links", [])
        ]
    return reply(found)


@route("POST", r"/azure-devops/shop/_apis/wit/wiql", "azure-devops")
def boards_search(sim: Simulator, request: Request) -> Response:
    asked = WIQL.fullmatch(request.json()["query"])
    if not asked or request.one("timePrecision") != "true":
        raise Stop(400)
    since = datetime.fromisoformat(asked["since"] or "0001-01-01T00:00:00Z")
    until = datetime.fromisoformat(asked["until"] or "9999-01-01T00:00:00Z")
    found = [
        (item["ago"], number)
        for number, item in sim.company["items"].items()
        if "project" not in item
        and since <= sim.at(item["ago"]) <= until
        and _fits(asked["words"] or "", [item["title"], item["text"]])
    ]
    rows = [{"id": number} for _, number in sorted(found)[: int(request.one("$top"))]]
    return reply({"workItems": rows})


@route("POST", r"/azure-devops/shop/_apis/wit/workitemsbatch", "azure-devops")
def boards_batch(sim: Simulator, request: Request) -> Response:
    body = request.json()
    if not 1 <= len(body["ids"]) <= 200:
        raise Stop(400)
    rows: list[dict[str, Any] | None] = []
    for number in body["ids"]:
        if number == sim.live.get("removed_item"):
            rows.append(None)
            continue
        found = _work_item(sim, number)
        fields = {name: value for name, value in found["fields"].items() if name in body["fields"]}
        rows.append(found | {"fields": fields})
    return reply({"value": rows})


@route("GET", r"/azure-devops/shop/_apis/wit/workItems/(\d+)/comments", "azure-devops")
def boards_comments(sim: Simulator, request: Request, number: str) -> Response:
    if int(number) not in sim.company["items"]:
        raise Stop(404)
    if request.one("order") != "desc" or "preview" not in request.one("api-version"):
        raise Stop(400)
    people = sim.company["people"]
    rows = [
        {
            "createdBy": _azure_user(people[row["who"]]),
            "createdDate": f"{sim.at(row['ago']):%Y-%m-%dT%H:%M:%SZ}",
            "text": row["text"],
        }
        for row in sorted(sim.company["items"][int(number)]["comments"], key=lambda row: row["ago"])
    ]
    return reply({"comments": rows[: int(request.one("$top"))], "totalCount": len(rows)})


# --- Notion -------------------------------------------------------------------


def _rich(value: str) -> list[dict[str, str]]:
    return [{"plain_text": value}]


@route("GET", r"/notion/v1/pages/([^/]+)", "notion")
def notion_page(sim: Simulator, request: Request, page: str) -> Response:
    if page not in sim.company["pages"]:
        raise Stop(404)
    about = sim.company["pages"][page]
    title = {"type": "title", "title": _rich(about["title"])}
    return reply(
        {
            "id": page,
            "url": f"https://www.notion.so/{quote(page)}",
            "last_edited_time": f"{sim.at(about['ago']):%Y-%m-%dT%H:%M:00.000Z}",
            "properties": {"Name": title},
        }
    )


@route("GET", r"/notion/v1/blocks/([^/]+)/children", "notion")
def notion_blocks(sim: Simulator, request: Request, block: str) -> Response:
    """One block at a time, so that every reader has to follow the pages."""
    name, *path = block.split("~")
    if name not in sim.company["pages"]:
        raise Stop(404)
    rows = sim.company["pages"][name]["blocks"]
    for index in path:
        rows = rows[int(index)]["inside"]
    at = int(request.one("start_cursor", "0"))
    row = rows[at]
    kind = row.get("type", "paragraph")
    item = {
        "id": f"{block}~{at}",
        "type": kind,
        "has_children": "inside" in row,
        kind: {"rich_text": _rich(row["text"])},
    }
    more = at + 1 < len(rows)
    following = str(at + 1) if more else None
    return reply({"results": [item], "has_more": more, "next_cursor": following})
