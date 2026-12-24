# Turul

Self-hosted, server-backed code review with Rust clients and Python workers.
Read the [architecture](ARCHITECTURE.md), [decision log](DECISIONS.md)
and [contributor rules](AGENTS.md). This is an initial implementation, not
a production security certification.

## Try the simulated environment

Use `python lab\run.py check` for a [standalone demo](lab/README.md) with
seeded cross-repository reviews, synthetic tickets, CI logs, metrics,
Kubernetes and simulated inference. No host cloud credentials are needed.
The lab uses port **18080** and separate storage; the ordinary install below
uses **8000**. Neither requires access to paid models by default.

## Try a deterministic review

Use Python 3.12+, Git, Docker Compose 2.24.4+ with Linux containers and a recent
Rust toolchain (tested with 1.93.1). From a normal checkout with at least
two commits, in PowerShell:

```powershell
python -m turul.bootstrap
docker compose --env-file .turul-state\compose.env up -d --build --wait
$env:TURUL_URL = 'http://127.0.0.1:8000'
$env:TURUL_TOKEN = Get-Content -Raw .turul-state\token
Set-Location clients
cargo build --locked --workspace --all-features
.\target\debug\turul.exe me
$review = .\target\debug\turul.exe review --base HEAD~1 --head HEAD | ConvertFrom-Json
.\target\debug\turul.exe findings $review.id
```

`review` queues a job. Repeat `findings` until it completes. Use `profiles`, `jobs`,
`diff <id> --file 0` (zero-based changed file, includes private source),
`graph <id>`, `search <id> <name>`, `impact <id> <name>`, `usage` and
`usage --summary` for JSON reports. Run `turul` without arguments in a
terminal for the TUI (left/right selects pages, Tab changes fields, Enter
runs, Esc exits). `turul-desktop` starts the native desktop. Both remember
the current job ID after submission. To use the system keyring instead of
`TURUL_TOKEN`, pipe the token to `turul login` on stdin, then unset the
environment variable. A failed login does not replace a working key.

### Desktop workflow

Without `TURUL_URL`, the desktop opens a connection form. Enter a trusted
server and a session-only token, or leave the token blank to use that server's
saved key. After connection, choose **New review**, confirm the profile's
repositories, live sources and model passes, and select two committed revisions.
The app follows the job until completion. **Review history** reopens a job
without copying IDs. **Findings** shows evidence, coverage gaps, live context
and pinned revisions. **Changes** aligns text and attaches findings to the
corresponding base or head line. **Graph** follows individual relationships,
searches symbols and traces downstream impact. **Usage** reports model calls
and units. **Account** lists authorized profiles and disconnects the session.

The default installation binds only to loopback. Bootstrap refuses to
overwrite `.turul-state`. Protect this directory: it holds private local
development credentials. Set `TURUL_GIT_DIR` to a different trusted `.git`
directory before starting Compose to review another repository. Only committed
objects are read. No checked-out project code is run. From the repository
root, `docker compose --env-file .turul-state\compose.env down` stops the
installation without deleting its volumes.

## Share a context, not credentials

`TURUL_CONFIG_DIR` selects the operator-approved context directory. Start
with [the local example](examples/context). The following is an alternative
`turul.yaml` in a new directory. Entries can instead live under
`providers/<name>.yaml`, `models/<name>.yaml` and `profiles/<name>.yaml`.

```yaml
version: 1
providers:
  shop:
    kind: github
    endpoint: https://api.github.com
    options: {owner: example, repo: shop}
  buyer:
    kind: gitlab
    endpoint: https://gitlab.example.org
    options: {project: example/buyer}
    revision: main
  request:
    kind: jira
    endpoint: https://example.atlassian.net
    options: {issue: SHOP-42}
models:
  reviewer: {provider: anthropic, model: replace-with-enabled-model}
  critic: {provider: copilot, model: replace-with-enabled-model}
profiles:
  default: {primary: shop}
  reviewer:
    primary: shop
    related: [buyer]
    context: [request]
    reviewers: [reviewer]
    verifier: critic
```

Use `review --profile reviewer --base <commit> --head <commit>` with real
revisions. The selected profile must be authorized for **every** dependency.
See [scoped source and knowledge adapters](turul/providers/README.md),
[builds, deployment and metrics](turul/providers/operations.md), and
[cloud inventory and Kubernetes](turul/providers/runtime.md) for options.

## Operator controls

For a non-development deployment, read [operations and release gates](OPERATIONS.md)
before using `compose.production.yaml`. `/health` checks liveness; `/ready`
also requires both databases and a worker using the current configuration.

- `TURUL_GRANTS_FILE` selects a private JSON file mounted into both services.
  `accounts` maps subject IDs to `profiles` (a list), `providers` and
  `models` (maps from configured names to that user's delegated credentials).
  An empty value grants full access to a named `local-git` mirror **only**.
  Only grant the mirror if the user can already read all its history.
  Never put credentials in the shareable directory. Protect the mount and
  recreate containers when replacing a bind-mounted file.
- For OIDC set top-level `issuer`, `audience`, `jwks` (HTTPS URL) on that
  private JSON object. Supply an RS256 bearer token for Turul via the client.
  Static `key_hash` login is disabled in OIDC mode. Provide an external identity
  broker for interactive SSO, federation and provider token renewal. Turul does
  not turn one Windows or cloud login into delegated access to another system.
- Use TLS outside loopback. Set `TURUL_CA_FILE` inside the services to a
  trusted PEM bundle for private endpoints. `TURUL_ANTHROPIC_URL` is an
  operator-only HTTPS override; use only a trusted SDK-compatible endpoint.
  Configure extra mounts and environment variables via a private Compose override.
- By default the model pass is off. When enabled, the worker sends only
  approved structural facts with random aliases. The SDKs classify candidates;
  they cannot read arbitrary code or ticket text. Use an isolated worker with
  restricted egress. Copilot's SDK manages its bundled runtime in empty mode
  with tools disabled; no CLI output is parsed.
- `TURUL_USD_PER_MILLION` is optional JSON keyed by Anthropic model, each
  value containing numeric `input_tokens`, `output_tokens`, `cache_read`
  and `cache_write` rates per million. Omitted counts or missing applicable
  prices mean unknown, not zero. Copilot `nano_aiu` stays separate. Neither
  pricing nor ledger availability controls inference.
- Run `python -m turul.mcp` as a trusted stdio bridge with `TURUL_URL` and
  `TURUL_TOKEN` in its private environment. The only tool is
  `review_evidence(review_id)`. Do not give these credentials to the model.

## Scope and checks

The current analysis is syntax-based (C#, Python, TypeScript/TSX,
JavaScript/JSX and JSON Schema), not compiler-verified. It compares two
snapshots, identifies unchanged dependents and links literal messaging topics.
Reports list `unparsed_files` and count `unsupported_files` per snapshot.
Missing symbols, runtime routing, dynamically generated contracts and incomplete
provider inventories need human review. An empty finding list does not prove
safety. Mongo graph snapshots expire after seven days; expired or incomplete
graphs return HTTP 410. Server-side authorization revisits pinned sources
before each model call, publication and completed review read. Unavailable or
partially visible inputs block retrieval. Reviews created before the input
manifest was introduced require explicit resubmission, which may incur usage.

```powershell
python -m pip install -e '.[dev]' -r turul\providers\requirements.txt -r turul\intelligence\requirements.txt -r turul\inference\requirements.txt
python -m pytest -q
python -m turul.replay --check examples\regressions.jsonl
python e2e\run.py
python e2e\release.py
```

For the **full** pytest suite, set `TURUL_TEST_POSTGRES` and
`TURUL_TEST_MONGO` to empty, disposable databases with no other worker
connected. Otherwise database tests, including the simulated HTTPS journey,
are skipped. That journey runs real API and worker processes, a signed test
identity issuer, two repositories, a ticket, a metric and a simulated
Anthropic endpoint. Copilot SDK events use a typed test double. The
[native journey](e2e/README.md) creates its own isolated Compose project,
repeats the signed journey using the compiled CLI and stdio MCP, then runs
the local keyring, CLI, TUI and desktop flows. Replay checks a small synthetic
regression suite, not production precision or recall.
The [CI jobs](.github/workflows/checks.yml) describe all required checks.
