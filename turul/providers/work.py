"""Requirements and knowledge: Jira, Azure Boards, Notion and Markdown documents."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from datetime import timedelta
from html.parser import HTMLParser
from typing import Any, ClassVar
from urllib.parse import unquote

from pydantic import Field

from ..contracts import Fact, Party, Slug
from ..errors import Invalid, NotFound, Unavailable
from .sdk import (
    FactProvider,
    FactQuery,
    FileEntry,
    HttpOptions,
    Options,
    Remark,
    Search,
    Searchable,
    Shelf,
    best,
    clip,
    iso,
    items,
    link,
    match_any,
    moment,
    need,
    party,
    pick,
    register,
    segment,
)
from .source import azure_devops_headers, azure_person

# How many tickets a search looks at before it chooses the best, and how many remarks are read.
CANDIDATES = 50
REMARKS = 100
DAY = timedelta(days=1)


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in ("p", "br", "li", "div", "tr", "h1", "h2", "h3"):
            self.parts.append("\n")


def plain(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    return re.sub(r"\n\s*\n+", "\n", "".join(parser.parts)).strip()


def document_text(node: Any, depth: int = 0) -> str:
    """Flatten an Atlassian Document Format tree."""
    if depth > 30:
        return ""
    if isinstance(node, str):
        return node
    kind = pick(node, "type")
    if kind == "hardBreak":
        return "\n"
    # Mentions, emoji and links keep their text in attributes.
    text = pick(node, "text") or pick(node, "attrs", "text") or pick(node, "attrs", "url") or ""
    children = "".join(document_text(c, depth + 1) for c in pick(node, "content", default=[]))
    block = kind in ("paragraph", "heading", "listItem", "codeBlock", "tableRow")
    return str(text) + children + ("\n" if block else "\t" if kind == "tableCell" else "")


def mentioned(node: Any, depth: int = 0) -> list[Party]:
    """The people that an Atlassian document names with an ``@``."""
    if depth > 30 or isinstance(node, str):
        return []
    found = [p for child in pick(node, "content", default=[]) for p in mentioned(child, depth + 1)]
    if pick(node, "type") == "mention":
        found += party("mentioned", str(pick(node, "attrs", "text", default="")).lstrip("@"))
    return found


def written(body: str, links: Iterable[str], remarks: Iterable[Remark], missing: bool) -> str:
    """A ticket as text: what it asks for, what it is linked to and what was said."""
    links = [*links]
    parts = [body.strip(), "\n".join(["Links:", *links]) if links else ""]
    parts += ["[older remarks are not shown]"] if missing else []
    parts += [item.text() for item in remarks if item.body.strip()]
    return clip("\n\n".join(part for part in parts if part))


def tickets(query: Search, find: Callable[[str], Iterable[Fact]]) -> list[Fact]:
    """The best tickets that have all words of a search, or else some of them."""
    found: dict[str, Fact] = {}
    for joiner in ("AND", "OR") if len(query.words) > 1 else ("AND",):
        if len(found) < query.most:
            found = {fact.reference: fact for fact in find(joiner)} | found
    first, last = query.since, query.until
    return best(
        (
            fact
            for fact in found.values()
            if fact.at is None
            or ((not first or fact.at >= first) and (not last or fact.at <= last))
        ),
        query,
    )


def _joined(words: Iterable[str], joiner: str) -> str:
    return f" {joiner} ".join(f"({word})" if " OR " in word else word for word in words)


class JiraOptions(HttpOptions):
    projects: list[str] = Field(min_length=1, max_length=50)


@register
class Jira(FactProvider, Searchable):
    kind = "jira"
    family = "work"
    accepts = ("bearer", "basic")
    options_model = JiraOptions
    FIELDS = "summary,status,issuetype,priority,description,labels,updated,reporter,assignee"

    def check(self) -> None:
        for project in self.options.projects:
            self.http.json(f"/rest/api/3/project/{segment(project)}")

    def claims(self, ticket: str) -> bool:
        project, _, number = ticket.rpartition("-")
        return project in self.options.projects and number.isdecimal()

    def facts(self, query: FactQuery) -> list[Fact]:
        return [self._fact(self._issue(key)) for key in filter(self.claims, query.tickets)]

    def _issue(self, key: str, more: str = "") -> Any:
        return self.http.json(
            f"/rest/api/3/issue/{segment(key)}", params={"fields": self.FIELDS + more}
        )

    def search(self, query: Search) -> list[Fact]:
        projects = ", ".join('"' + name.replace('"', "") + '"' for name in self.options.projects)

        def find(joiner: str) -> list[Fact]:
            parts = [f"project in ({projects})"]
            if query.words:
                words = [
                    " OR ".join(f'text ~ "{form}*"' for form in query.forms(word))
                    for word in query.words
                ]
                parts.append(f"({_joined(words, joiner)})")
            # Jira reads times in the time zone of the person, so ask for a day more.
            if query.since:
                parts.append(f'updated >= "{query.since - DAY:%Y-%m-%d}"')
            if query.until:
                parts.append(f'updated <= "{query.until + DAY + DAY:%Y-%m-%d}"')
            answer = self.http.post(
                "/rest/api/3/search/jql",
                {
                    "jql": " AND ".join(parts) + " ORDER BY updated DESC",
                    "fields": self.FIELDS.split(","),
                    "maxResults": CANDIDATES,
                },
            )
            return [self._fact(issue) for issue in items(answer, "issues")]

        return tickets(query, find)

    def item(self, reference: str) -> Fact:
        if not self.claims(reference):
            raise NotFound("this ticket is not in a project that is configured here")
        issue = self._issue(reference, ",issuelinks,parent,subtasks")
        answer = self.http.json(
            f"/rest/api/3/issue/{segment(reference)}/comment",
            params={"orderBy": "-created", "maxResults": REMARKS},
        )
        rows = items(answer, "comments")[::-1]
        remarks = [
            Remark(
                self._person("commenter", pick(row, "author")),
                moment(pick(row, "created")),
                document_text(pick(row, "body", default="")),
            )
            for row in rows
        ]
        fields = pick(issue, "fields", default={})
        body = pick(fields, "description", default="")
        links = [
            f"{pick(row, 'type', 'outward' if way == 'outwardIssue' else 'inward')} "
            f"{self._title(pick(row, way))}"
            for row in pick(fields, "issuelinks", default=[])
            for way in ("inwardIssue", "outwardIssue")
            if pick(row, way)
        ]
        links += (
            [f"part of {self._title(pick(fields, 'parent'))}"] if pick(fields, "parent") else []
        )
        links += [f"contains {self._title(row)}" for row in pick(fields, "subtasks", default=[])]
        missing = int(pick(answer, "total", default=len(rows))) > len(rows)
        fact = self._fact(issue)
        people = [person for item in remarks for person in item.who]
        people += [person for row in rows for person in mentioned(pick(row, "body", default=""))]
        return fact.model_copy(
            update={
                "text": written(document_text(body), links, remarks, missing),
                "people": [*fact.people, *people],
            }
        )

    @staticmethod
    def _title(issue: Any) -> str:
        return f"{need(issue, 'key')} {pick(issue, 'fields', 'summary', default='')}".strip()

    @staticmethod
    def _person(role: str, value: Any) -> list[Party]:
        return party(role, pick(value, "displayName"), pick(value, "emailAddress"))

    def _fact(self, issue: Any) -> Fact:
        fields = pick(issue, "fields", default={})
        body = pick(fields, "description", default="")
        assignee = self._person("assignee", pick(fields, "assignee"))
        key = need(issue, "key")
        # Behind the central gateway there is no address that a person can open.
        web = self.options.endpoint.rstrip("/")
        gateway = "api.atlassian.com" in web
        return self.fact(
            "work-item",
            str(pick(fields, "summary", default="")),
            key,
            attributes={
                "type": str(pick(fields, "issuetype", "name", default="")),
                "status": str(pick(fields, "status", "name", default="")),
                "priority": str(pick(fields, "priority", "name", default="")),
                "labels": ", ".join(map(str, pick(fields, "labels", default=[]))),
                "assignee": assignee[0].name if assignee else "",
            },
            text=clip(document_text(body).strip()),
            at=moment(pick(fields, "updated")),
            url=None if gateway else link(f"{web}/browse/{key}"),
            people=[
                *self._person("reporter", pick(fields, "reporter")),
                *assignee,
                *mentioned(body),
            ],
            signal="work_done"
            if pick(fields, "status", "statusCategory", "key") == "done"
            else "work_open",
        )


class BoardsOptions(HttpOptions):
    project: str = Field(pattern=r"^[^/\\?#]{1,100}$")


@register
class AzureBoards(FactProvider, Searchable):
    kind = "azure-boards"
    family = "work"
    options_model = BoardsOptions
    DONE: ClassVar = ("Done", "Closed", "Completed", "Resolved", "Removed")
    TEXTS = (
        "System.Description",
        "Microsoft.VSTS.Common.AcceptanceCriteria",
        "Microsoft.VSTS.TCM.ReproSteps",
    )
    FIELDS = (
        "System.Title",
        "System.State",
        "System.WorkItemType",
        "System.TeamProject",
        "System.ChangedDate",
        "System.Tags",
        "System.CreatedBy",
        "System.AssignedTo",
        *TEXTS,
    )

    def _headers(self) -> dict[str, str]:
        return azure_devops_headers(self.env.credential, super()._headers())

    @property
    def _items(self) -> str:
        return f"/{segment(self.options.project)}/_apis/wit"

    def check(self) -> None:
        project = segment(self.options.project)
        self.http.json(f"/_apis/projects/{project}", params={"api-version": "7.1"})

    def claims(self, ticket: str) -> bool:
        return ticket.isdecimal()

    def facts(self, query: FactQuery) -> list[Fact]:
        return [self._fact(self._item(key)) for key in filter(self.claims, query.tickets)]

    def _item(self, key: str) -> Any:
        return self.http.json(
            f"{self._items}/workitems/{key}",
            params={"$expand": "relations", "api-version": "7.1"},
        )

    def search(self, query: Search) -> list[Fact]:
        def find(joiner: str) -> list[Fact]:
            parts = ["[System.TeamProject] = @project"]
            if query.words:
                words = [
                    " OR ".join(
                        f"[System.{field}] CONTAINS WORDS '{form}*'"
                        for form in query.forms(word)
                        for field in ("Title", "Description")
                    )
                    for word in query.words
                ]
                parts.append(f"({_joined(words, joiner)})")
            if query.since:
                parts.append(f"[System.ChangedDate] >= '{iso(query.since)}'")
            if query.until:
                parts.append(f"[System.ChangedDate] <= '{iso(query.until)}'")
            answer = self.http.post(
                f"{self._items}/wiql",
                {
                    # A search has only plain words, so nothing can end the quoted text.
                    "query": f"SELECT [System.Id] FROM WorkItems WHERE {' AND '.join(parts)} "  # noqa: S608
                    "ORDER BY [System.ChangedDate] DESC"
                },
                params={"$top": CANDIDATES, "timePrecision": "true", "api-version": "7.1"},
            )
            numbers = [int(need(row, "id")) for row in items(answer, "workItems")]
            if not numbers:
                return []
            batch = self.http.post(
                f"{self._items}/workitemsbatch",
                # An item that was removed in between is left out.
                {"ids": numbers, "fields": [*self.FIELDS], "errorPolicy": "omit"},
                params={"api-version": "7.1"},
            )
            return [self._fact(row) for row in items(batch, "value") if row]

        return tickets(query, find)

    def item(self, reference: str) -> Fact:
        if not self.claims(reference):
            raise NotFound("this is not the number of a work item")
        found = self._item(reference)
        answer = self.http.json(
            f"{self._items}/workItems/{reference}/comments",
            params={"$top": REMARKS, "order": "desc", "api-version": "7.1-preview.4"},
        )
        rows = items(answer, "comments")[::-1]
        remarks = [
            Remark(
                azure_person("commenter", pick(row, "createdBy")),
                moment(pick(row, "createdDate")),
                plain(str(pick(row, "text", default=""))),
            )
            for row in rows
        ]
        links = [
            f"{pick(row, 'attributes', 'name', default='Link')} "
            # Links to code end in project/repository/number, quoted as one part.
            f"{unquote(str(pick(row, 'url', default=''))).rpartition('/')[2]}"
            for row in pick(found, "relations", default=[])
        ]
        fact = self._fact(found)
        missing = int(pick(answer, "totalCount", default=len(rows))) > len(rows)
        return fact.model_copy(
            update={
                "text": written(fact.text or "", links, remarks, missing),
                "people": [*fact.people, *(person for item in remarks for person in item.who)],
            }
        )

    def _fact(self, item: Any) -> Fact:
        fields = pick(item, "fields", default={})
        if pick(fields, "System.TeamProject", default="").casefold() != (
            self.options.project.casefold()
        ):
            raise NotFound("this work item belongs to another project")
        state = str(pick(fields, "System.State", default=""))
        number = need(item, "id")
        texts = [plain(str(pick(fields, name, default=""))) for name in self.TEXTS]
        assignee = azure_person("assignee", pick(fields, "System.AssignedTo"))
        web = f"{self.options.endpoint.rstrip('/')}/{segment(self.options.project)}"
        return self.fact(
            "work-item",
            str(pick(fields, "System.Title", default="")),
            number,
            attributes={
                "type": str(pick(fields, "System.WorkItemType", default="")),
                "status": state,
                "labels": str(pick(fields, "System.Tags", default="")),
                "assignee": assignee[0].name if assignee else "",
            },
            text=clip("\n".join(text for text in texts if text)),
            at=moment(pick(fields, "System.ChangedDate")),
            url=link(f"{web}/_workitems/edit/{number}"),
            people=[*azure_person("reporter", pick(fields, "System.CreatedBy")), *assignee],
            signal="work_done" if state in self.DONE else "work_open",
        )


class NotionOptions(HttpOptions):
    endpoint: str = "https://api.notion.com"
    pages: list[str] = Field(min_length=1, max_length=200)


@register
class Notion(FactProvider, Shelf):
    """The configured pages. A page inside a page is named, and has to be configured to be read."""

    kind = "notion"
    family = "work"
    options_model = NotionOptions
    MARKS: ClassVar = {
        "heading_1": "# ",
        "heading_2": "## ",
        "heading_3": "### ",
        "bulleted_list_item": "- ",
        "numbered_list_item": "1. ",
        "to_do": "- ",
        "quote": "> ",
    }

    def _headers(self) -> dict[str, str]:
        return super()._headers() | {"Notion-Version": "2022-06-28"}

    def check(self) -> None:
        for page in self.options.pages:
            self.http.json(f"/v1/pages/{segment(page)}")

    def _heads(self) -> list[tuple[str, str, Any]]:
        """The identifier, title and description of each page."""
        found = []
        for page in self.options.pages:
            head = self.http.json(f"/v1/pages/{segment(page)}")
            title = ""
            for value in pick(head, "properties", default={}).values():
                if pick(value, "type") == "title":
                    title = self._rich(pick(value, "title", default=[]))
            found.append((need(head, "id"), title.strip() or "Untitled", head))
        return found

    def current(self) -> str:
        return iso(self.env.now())

    def files(self, revision: str) -> list[FileEntry]:
        found: dict[str, FileEntry] = {}
        for page, title, head in self._heads():
            edited = moment(pick(head, "last_edited_time"))
            version = iso(edited) if edited else self.current()
            # Notion rounds this time down to a minute, so a new edit could look like the last one.
            if edited and self.env.now() - edited < timedelta(minutes=2):
                version += f"/{self.env.now().timestamp()}"
            name = re.sub(r"[/\\]+", " ", title)
            path = f"{name}.md" if f"{name}.md" not in found else f"{name} {page}.md"
            found[path] = FileEntry(path, f"{page}@{version}")
        return [*found.values()]

    def read(self, revision: str, entry: FileEntry) -> bytes:
        return self._blocks(entry.digest.partition("@")[0]).encode()

    def facts(self, query: FactQuery) -> list[Fact]:
        return [
            self.fact(
                "document",
                title,
                page,
                text=clip(self._blocks(page)),
                at=moment(pick(head, "last_edited_time")),
                url=link(pick(head, "url")),
            )
            for page, title, head in self._heads()
        ]

    @staticmethod
    def _rich(parts: Any) -> str:
        return "".join(str(pick(part, "plain_text", default="")) for part in parts)

    def _line(self, item: Any) -> str:
        kind = str(pick(item, "type", default=""))
        if kind in ("child_page", "child_database"):
            return f"[page: {pick(item, kind, 'title', default='')}]"
        if kind == "table_row":
            return " | ".join(self._rich(cell) for cell in pick(item, kind, "cells", default=[]))
        text = self._rich(pick(item, kind, "rich_text", default=[]))
        return self.MARKS.get(kind, "") + text if text else ""

    def _blocks(self, block: str, depth: int = 0) -> str:
        lines: list[str] = []
        cursor = None
        for _ in range(20):
            params = {"page_size": 100} | ({"start_cursor": cursor} if cursor else {})
            answer = self.http.json(f"/v1/blocks/{segment(block)}/children", params=params)
            for item in items(answer, "results"):
                if line := self._line(item):
                    lines.append("  " * depth + line)
                inside = pick(item, "type") in ("child_page", "child_database")
                if pick(item, "has_children") and depth < 3 and not inside:
                    lines.append(self._blocks(need(item, "id"), depth + 1))
            cursor = pick(answer, "next_cursor")
            if not pick(answer, "has_more") or not cursor:
                return "\n".join(line for line in lines if line)
        raise Unavailable("a document is too long to read completely")


class MarkdownOptions(Options):
    source: Slug
    paths: list[str] = Field(default=["docs/**/*.md", "adr/**/*.md"], min_length=1, max_length=50)


@register
class Markdown(FactProvider):
    """Documents kept in a repository, read with the requester's access to that source."""

    kind = "markdown"
    family = "work"
    accepts = ()
    options_model = MarkdownOptions

    def _source(self) -> Any:
        if self.env.source is None:
            raise Invalid("a document provider needs a source")
        return self.env.source(self.options.source)

    def check(self) -> None:
        self._source().check()

    def facts(self, query: FactQuery) -> list[Fact]:
        source = self._source()
        revision = query.revisions.get(self.options.source) or source.resolve(source.default_ref)
        chosen = [e for e in source.files(revision) if match_any(e.path, self.options.paths)]
        if not chosen:
            raise NotFound("no documents match the configured paths")
        found = []
        for entry in sorted(chosen, key=lambda item: item.path)[:50]:
            text = source.read(revision, entry).decode("utf-8", "replace")
            heading = re.search(r"^#\s+(.+)$", text, re.M)
            found.append(
                self.fact(
                    "document",
                    heading[1].strip() if heading else entry.path,
                    f"{entry.path}@{revision[:12]}",
                    text=clip(text),
                    source=self.options.source,
                )
            )
        return found
