"""Read only explicitly configured work items and page blocks under the user's grant."""

from uuid import UUID

from pydantic import Field, PositiveInt

from .sdk import Facts, Options, ProviderError, Reader, register, segment


class Jira(Options):
    issue: str = Field(pattern=r"^[A-Z][A-Z0-9_]+-[1-9][0-9]*$")


class Boards(Options):
    project: str
    item: PositiveInt


class Notion(Options):
    page: str


@register("jira", Jira)
async def jira(reader: Reader, options: Jira, revision: str | None):
    issue = await reader.json(
        f"/rest/api/3/issue/{options.issue}",
        params={"fields": "summary,status,description,updated"},
    )
    if issue["key"] != options.issue:
        raise ProviderError("Unexpected issue")
    fields = issue["fields"]
    return Facts(
        facts=[
            {
                "kind": "ticket",
                "id": options.issue,
                "title": fields["summary"],
                "description": fields.get("description"),
                "state": fields["status"]["name"],
                "updated": fields["updated"],
            }
        ]
    )


@register("azure-boards", Boards)
async def boards(reader: Reader, options: Boards, revision: str | None):
    item = await reader.json(
        f"/{segment(options.project)}/_apis/wit/workitems/{options.item}",
        params={
            "api-version": "7.1",
            "fields": "System.TeamProject,System.Title,System.Description,System.State,System.ChangedDate",
        },
    )
    fields = item["fields"]
    if item["id"] != options.item or fields["System.TeamProject"] != options.project:
        raise ProviderError("Unexpected work item")
    return Facts(
        facts=[
            {
                "kind": "ticket",
                "id": options.item,
                "title": fields["System.Title"],
                "description": fields.get("System.Description"),
                "state": fields["System.State"],
                "updated": fields["System.ChangedDate"],
            }
        ]
    )


@register("notion", Notion)
async def notion(reader: Reader, options: Notion, revision: str | None):
    page = UUID(options.page)
    data = await reader.json(
        f"/v1/blocks/{page}/children",
        params={"page_size": 100},
        headers={"Notion-Version": "2025-09-03"},
    )
    if data["has_more"]:
        raise ProviderError("Page exceeds configured read limit")
    facts = []
    for block in data["results"]:
        if UUID(block["parent"]["page_id"]) != page:
            raise ProviderError("Unexpected block parent")
        content = block[block["type"]].get("rich_text", [])
        if content:
            facts.append(
                {
                    "kind": "document",
                    "id": str(UUID(block["id"])),
                    "updated": block["last_edited_time"],
                    "text": "".join(span["plain_text"] for span in content),
                }
            )
    return Facts(facts=facts)
