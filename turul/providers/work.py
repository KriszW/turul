"""Requirements and knowledge: Jira, Azure Boards, Notion and Markdown documents."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Any, ClassVar

from pydantic import Field

from ..contracts import Fact, Slug
from ..errors import Invalid, NotFound, Unavailable
from .sdk import (
    FactProvider,
    FactQuery,
    HttpOptions,
    Options,
    items,
    match_any,
    need,
    pick,
    register,
    segment,
)
from .source import azure_devops_headers

MAX_TEXT = 20_000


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
    return re.sub(r"\n\s*\n+", "\n", "".join(parser.parts)).strip()[:MAX_TEXT]


def document_text(node: Any, depth: int = 0) -> str:
    """Flatten an Atlassian Document Format tree."""
    if depth > 30:
        return ""
    if isinstance(node, str):
        return node
    text = str(pick(node, "text", default=""))
    children = "".join(document_text(c, depth + 1) for c in pick(node, "content", default=[]))
    block = pick(node, "type") in ("paragraph", "heading", "listItem", "codeBlock")
    return text + children + ("\n" if block else "")


class JiraOptions(HttpOptions):
    projects: list[str] = Field(min_length=1, max_length=50)


@register
class Jira(FactProvider):
    kind = "jira"
    family = "work"
    accepts = ("bearer", "basic")
    options_model = JiraOptions

    def check(self) -> None:
        for project in self.options.projects:
            self.http.json(f"/rest/api/3/project/{segment(project)}")

    def claims(self, ticket: str) -> bool:
        project, _, number = ticket.rpartition("-")
        return project in self.options.projects and number.isdigit()

    def facts(self, query: FactQuery) -> list[Fact]:
        found = []
        for key in filter(self.claims, query.tickets):
            issue = self.http.json(
                f"/rest/api/3/issue/{segment(key)}",
                params={"fields": "summary,status,issuetype,priority,description"},
            )
            fields = pick(issue, "fields", default={})
            done = pick(fields, "status", "statusCategory", "key") == "done"
            found.append(
                self.fact(
                    "work-item",
                    str(pick(fields, "summary", default="")),
                    need(issue, "key"),
                    attributes={
                        "type": str(pick(fields, "issuetype", "name", default="")),
                        "status": str(pick(fields, "status", "name", default="")),
                        "priority": str(pick(fields, "priority", "name", default="")),
                    },
                    text=document_text(pick(fields, "description", default=""))[:MAX_TEXT],
                    signal="work_done" if done else "work_open",
                )
            )
        return found


class BoardsOptions(HttpOptions):
    project: str = Field(pattern=r"^[^/\\?#]{1,100}$")


@register
class AzureBoards(FactProvider):
    kind = "azure-boards"
    family = "work"
    options_model = BoardsOptions
    DONE: ClassVar = ("Done", "Closed", "Completed", "Resolved", "Removed")

    def _headers(self) -> dict[str, str]:
        return azure_devops_headers(self.env.credential, super()._headers())

    def check(self) -> None:
        project = segment(self.options.project)
        self.http.json(f"/_apis/projects/{project}", params={"api-version": "7.1"})

    def claims(self, ticket: str) -> bool:
        return ticket.isdigit()

    def facts(self, query: FactQuery) -> list[Fact]:
        found = []
        for key in filter(self.claims, query.tickets):
            item = self.http.json(
                f"/{segment(self.options.project)}/_apis/wit/workitems/{key}",
                params={"api-version": "7.1"},
            )
            fields = pick(item, "fields", default={})
            state = str(pick(fields, "System.State", default=""))
            text = "\n".join(
                plain(str(pick(fields, name, default="")))
                for name in (
                    "System.Description",
                    "Microsoft.VSTS.Common.AcceptanceCriteria",
                )
            )
            found.append(
                self.fact(
                    "work-item",
                    str(pick(fields, "System.Title", default="")),
                    need(item, "id"),
                    attributes={
                        "type": str(pick(fields, "System.WorkItemType", default="")),
                        "status": state,
                    },
                    text=text.strip(),
                    signal="work_done" if state in self.DONE else "work_open",
                )
            )
        return found


class NotionOptions(HttpOptions):
    endpoint: str = "https://api.notion.com"
    pages: list[str] = Field(min_length=1, max_length=20)


@register
class Notion(FactProvider):
    kind = "notion"
    family = "work"
    options_model = NotionOptions

    def _headers(self) -> dict[str, str]:
        return super()._headers() | {"Notion-Version": "2022-06-28"}

    def check(self) -> None:
        for page in self.options.pages:
            self.http.json(f"/v1/pages/{segment(page)}")

    def facts(self, query: FactQuery) -> list[Fact]:
        found = []
        for page in self.options.pages:
            head = self.http.json(f"/v1/pages/{segment(page)}")
            title = ""
            for value in pick(head, "properties", default={}).values():
                if pick(value, "type") == "title":
                    title = self._rich(pick(value, "title", default=[]))
            found.append(
                self.fact(
                    "document",
                    title or "Untitled",
                    need(head, "id"),
                    attributes={"edited": str(pick(head, "last_edited_time", default=""))},
                    text=self._blocks(page)[:MAX_TEXT],
                )
            )
        return found

    @staticmethod
    def _rich(parts: Any) -> str:
        return "".join(str(pick(part, "plain_text", default="")) for part in parts)

    def _blocks(self, block: str, depth: int = 0) -> str:
        lines: list[str] = []
        cursor = None
        for _ in range(20):
            params = {"page_size": 100} | ({"start_cursor": cursor} if cursor else {})
            answer = self.http.json(f"/v1/blocks/{segment(block)}/children", params=params)
            for item in items(answer, "results"):
                kind = str(pick(item, "type", default=""))
                text = self._rich(pick(item, kind, "rich_text", default=[]))
                if text:
                    lines.append("  " * depth + text)
                if pick(item, "has_children") and depth < 3:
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
                    text=text[:MAX_TEXT],
                    source=self.options.source,
                )
            )
        return found
