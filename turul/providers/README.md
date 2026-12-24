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

## Extending

Implement an async adapter in trusted server code, import its module at startup
and add mocked HTTP contract tests. No code is imported from provider config.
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
