# Engineering context provider SDK

`await turul.providers.fetch(kind, endpoint, options, token, revision=None)` returns
`{"files": {relative_path: text}, "revision": resolved_revision}` for source snapshots
or `{"facts": [object, ...], "sensitive": true}` for other providers. `kinds` is
the set of registered names. Treat all results as untrusted, private data.
`ProviderError` reports failed reads without echoing upstream messages.

Only operators choose the HTTPS API base (including any installation prefix,
without query, fragment or credentials) and options. Authorize access **before**
calling `fetch`. Pass the user's delegated read credential separately at runtime,
never in configuration. The default authentication scheme is Bearer. There is no
default identity, browser session, proxy from environment, redirect or retry.
Requests use GET unless a read API requires a query POST.

Each fetch has a 90-second deadline, 5-second connect and 10-second read timeout,
4 MiB per HTTP response, 16 MiB total response bytes and 16 MiB serialized result
limit. Only uncompressed responses are accepted. Facts return a bounded selection
of at most 100 records, **not** a complete inventory.

## Sources

Use `primary` for the changed repository and `related` for pinned consumers.
Use explicit `base` and `head` revisions for remote sources (the CLI's
`HEAD~1` default is a local Git expression). Optional `paths` selects exact
relative files; absent files fail the read. Prefer discovery for deletions.

| Kind | HTTPS endpoint | Options |
| --- | --- | --- |
| `github` | GitHub API root | `owner`, `repo`, optional `paths` |
| `gitlab` | GitLab root | `project` (ID or path), optional `paths` |
| `azure-repos` | Azure DevOps organization | `project`, `repo`, optional `paths` |
| `perforce` | Swarm root | `depot` (`//depot/stream`), `paths`; use submitted changelist numbers and `user:ticket` as the private grant |

For local Git, `local-git` points to a trusted server-side repository root.
Its grant is full read access to that mirror, not a delegated cloud identity.
Only use mirrors where every granted user is entitled to all revisions.

See [operations](operations.md) for build, deployment and metric providers,
and [runtime](runtime.md) for Kubernetes and cloud inventory.

Select work and documentation sources in a profile's `context` list. `jira`
uses the site's REST v3 base (or the equivalent scoped Atlassian OAuth proxy)
and `issue: APP-42`. `azure-boards` uses the organization URL, `project` name
and integer `item`. `notion` uses `https://api.notion.com` and `page` UUID;
only immediate rich-text blocks are read. All require per-user bearer tokens.
Text is available to authorized human readers, never to the model.

## Extending

Implement an async adapter in trusted server code, import its module at startup
and add mocked HTTP contract tests. No code is imported from provider config.
The default registration supplies `Facts` for `context`. A repository must
declare `result=Snapshot` for `primary` and `related`. Turul checks options
and placement when loading the directory and checks the result on every fetch.
Use `Reader` for outbound requests. Never accept arbitrary URLs, follow links in
responses, log context or include upstream text in `ProviderError`.

```python
from turul.providers import Facts, Options, Reader, register


class Inventory(Options):
    project: str


@register("inventory", Inventory)
async def inventory(reader: Reader, options: Inventory, revision: str | None):
    data = await reader.json("/items", params={"project": options.project, "limit": 100})
    return Facts(facts=data["items"])
```
