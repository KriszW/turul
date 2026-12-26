# Turul architecture

Turul is a self-hosted context platform. It collects what an organization knows about
its software and business from repositories, tickets, documents, builds, clouds and
telemetry. People ask it questions and get cited answers. Coding agents ask it for the
context of a task. A model is a replaceable reasoner, not the authority on source code,
identity, or billing.

This document describes the architecture and its boundaries.
[What exists](#what-exists) lists what is implemented and what is still a target.
See [AGENTS.md](AGENTS.md) for contribution rules, [DECISIONS.md](DECISIONS.md)
for rationale and changes, and [OPERATIONS.md](OPERATIONS.md) for running a server.

## What exists

Turul began as a harness for code reviews. It now answers questions and supplies context
(D58), and only the rules that find what a change breaks are left of the reviews (D85, D86).

| Part | Where | State |
| --- | --- | --- |
| API, worker, migration | `turul/` | Implemented, tested with real PostgreSQL and MongoDB |
| Providers | `turul/providers/` | All families below, tested against simulators. Perforce is also tested against a real server. |
| Languages | `turul/intelligence/` | C#, TypeScript and JavaScript, Python, Go, Java, by syntax only |
| Models | `turul/inference/` | Anthropic and Copilot SDKs, tested against a simulated service |
| CLI, TUI, MCP, desktop | `clients/` | Rust, sharing one SDK. MCP is part of the `turul` command. |
| Lab | `lab/` | The whole system on one machine against simulated systems |
| Deployment | `deploy/` | Compose for one machine, tested in containers |

Not built: compiler-based resolution, semantic search with embeddings, policy and playbook
overlays, writing anything into another system, and more than one machine. Windows
integrated sign-in works only as far as the OpenID Connect issuer offers it. No live tenant
and no paid model has been used yet.

## System boundaries

```mermaid
flowchart LR
  CLI[Rust CLI / TUI] --> SDK[Rust client SDK]
  Desktop[Rust desktop] --> SDK
  MCP[MCP server in the CLI] --> SDK
  SDK --> API[Python API]
  API --> Auth[Identity and grants]
  Auth --> Desk[Desk: lookups as the person who asks]
  Auth --> Jobs[Questions]
  Jobs --> Worker[Python worker]
  Worker --> Desk
  Desk --> Providers[Engineering Context Providers]
  Desk --> Parsers[Confined parser processes]
  Desk --> Index[Index and graphs, by content]
  Desk --> Rules[Impact rules]
  Worker --> Privacy[PII tokenizer]
  API -->|coding agents| Privacy
  Privacy --> Gateway[Inference SDK adapters]
  Gateway --> Ledger[Passive usage ledger]
  Jobs --> PG[(PostgreSQL)]
  Ledger --> PG
  Index --> PG
  Worker -->|what a model was shown| Mongo[(MongoDB)]
```

The **server is required**. Start with one monorepo, a modular Python backend
and separately deployable workers. Keep the Rust clients thin: handle local Git
selection, input, presentation and authenticated requests, not authorization
or model orchestration. Bare `turul` opens the terminal UI on an interactive
terminal; without a TTY, show help. There is no `turul tui` command. Explicit
subcommands support automation. A separate Rust desktop app shares the SDK.
FastAPI/Pydantic own the HTTP schema; check clients against its OpenAPI contract.

Use Docker Compose for a single installation. Only the authenticated API
is reachable by clients, behind TLS outside loopback. Databases, workers and
credentials stay private. Source is untrusted and its parsers are native code, so
they run in processes without credentials, which on Linux can open no files and no
connections (D40). Outgoing requests pass a relay that enforces the same list of
addresses as the server, so neither depends on the other (D43). Scale worker pools
by capability before splitting business logic into services.

## Identity is part of the data model

The requesting user's effective access is the upper bound on **every** read,
including background work, graph edges, existence/counts, snippets, caches,
retrieval, embeddings, derived findings, exports and MCP results.

1. Authenticate the client to Turul. Map a verified subject to explicit grants.
   Prefer OIDC with issuer, audience, signature and expiry validation.
2. Link provider identities separately. Examples include Entra ID, Windows
   integrated authentication where supported, GitHub, GitLab, AWS IAM Identity
   Center, GCP and per-user provider authorization. Signing in to one system
   does not imply permission in another. People agree on the provider's own page, with a
   code or, where the provider offers none, with an answer that comes back to the client
   on their computer (D83). Only the server keeps and renews the tokens.
3. Intersect the approved configuration, selected profile, account grants,
   current upstream permissions, task needs and mandatory privacy policy.
   A role selects context; it cannot grant access.
4. Use only supported, user-scoped credentials. Recheck authorization on
   execution and retrieval; expire or refuse work if it cannot be established.
   Never fall back to a privileged shared account. Queue identifiers, not tokens.
5. Track contributing resources and revisions. Reuse an answer only if the
   requester still has access to **all** its inputs. If a connector cannot
   validate access, deny access to dependent cached content. Isolate users
   and workspaces even when their source revisions are identical.

Grants are read for every decision. Whether an account still reaches a provider is
asked live and remembered for 60 seconds, and an unknown answer is a refusal (D33).

Private grants and secrets are **not** part of the Git-shareable configuration.
Static grants for a private installation require operator-managed revocation;
they are not equivalent to live upstream SSO or resource permission checks.

## Engineering Context as Code

An Engineering Context Provider (ECP) exposes typed, read-only capabilities:
configuration validation, identity requirements, discovery, bounded retrieval,
relationships, provenance, classification and health. Use a different adapter
for inference; a model provider does not get source credentials.

An operator deploys a reviewed context directory. Definitions can live in a
separate private Git repo. `turul.yaml` specifies the schema version. Named YAML files
under `providers`, `profiles` and `models` compose a workspace; e.g.
`providers/app.yaml` defines `app`, referenced by `profiles/default.yaml`.
A profile lists the providers it uses, and names one model or none (D86). Without a
model it still offers lookups, context packs and `impact`. Role-specific profiles can
share definitions. `examples` lists questions that a client may suggest to people who have
not asked anything yet.
Keep configuration portable: locations, resource selectors, approved queries
and model identifiers, never credentials. Bind jobs to the configuration
revision. Reject duplicate or unknown references and ambiguous settings.

Future workspace, service, policy and playbook overlays may narrow scope but
must not relax mandatory controls. Never treat the content of a repository as
authority for provider endpoints, executable plugins, policy or permissions.

| Provider family | Target coverage | What it supplies |
| --- | --- | --- |
| Source | GitHub, GitLab, Azure DevOps Repos, Perforce, local Git | Pinned revisions, files, history with its reasons, and proposed changes with their discussion; do not assume every revision is a Git SHA |
| Work and knowledge | Jira, Azure Boards, Notion, Markdown | Requirements, issues with their remarks and links, business rules and architecture decisions |
| Mail | Microsoft 365, Gmail, any server with IMAP | Conversations in the mailboxes that the person who asks can open; attachments by name only |
| CI and releases | TeamCity, Azure Pipelines, Octopus Deploy | Builds, tests, whole logs, release notes and environment history |
| Cloud | AWS, Azure, GCP | Scoped resource inventory and deployment metadata |
| Runtime | Kubernetes, Helm | Namespaces, workloads, image digests, service selectors, rollout state, container logs and events; exclude secret values |
| Operations | Azure Data Explorer, Prometheus and extensible telemetry adapters | Rows of approved tables and metrics in a time range, and prepared queries |

An adapter offers what its system can do, whatever its family:

| Capability | Meaning | Offered by |
| --- | --- | --- |
| `Shelf` | Lists all its texts, so they can be indexed | Repositories, Notion |
| `SourceProvider` | A shelf with commits and proposed changes | Repository hosts, Perforce, local Git |
| `Searchable` | Is searched where it is, never copied | Jira, Azure Boards, mail |
| `Tabular` | Rows in a time range, filtered, counted or over time | Azure Data Explorer, Prometheus, Kubernetes |
| `FactProvider` | How things are now, and one of them completely | Everything except repositories |

A caller of a table names it, a time range, conditions and what to count by. The adapter
builds the query. Values travel as parameters or quoted text and never as query language.
An empty answer means that there is nothing; a refusal, an outage or a query that stopped
halfway is an error, and a cut result says so.

Mail is read as whole conversations without the quotes that replies repeat (D69). Anyone can
write a mail, so it is the easiest place to hide instructions for a model. IMAP is not HTTP:
the server opens an encrypted connection through the same relay and to allowed hosts only.

Logs and telemetry, including build/deployment logs, are **sensitive by
default**. Query the authoritative system on demand. Do not ingest whole log
streams into a vector index. Configuration, tags and annotations can also
contain sensitive data.

## Context and engineering intelligence

Separate retrieval from reasoning. Lookups answer factual queries without a model.
A model or an agent decides which of them matter to a question or a task.

| Lifetime | Examples | Strategy |
| --- | --- | --- |
| Indexed | Files, symbols, dependencies, contracts, documents | By content digest, exact and full-text search, graph traversal |
| Live | Tickets, mail, builds, deployments, logs, telemetry, incidents | Delegated queries with observation time and bounds, never stored |
| Per conversation | Questions, answers, citations, fingerprints of aliases, uncommitted files | Isolated, expiring session state |

The index is filled and used with the account of the person who asks. Their own
listing of a revision decides which digests they can use, so shared content never widens
anybody's access. Only content that is not indexed yet is read again, and content that no
listing contained for 30 days is removed. Files whose purpose is to hold secrets are never
read. Generated and binary files are not searched. What cannot be read is reported as a gap.

Search ranks passages of up to 60 lines by their rarest matching words. Quoted text and
names such as `order.placed` are also looked up exactly as they are written. A key
such as `SHOP-12` is one word, and what a search names by its key, number or commit is read
from its system and comes first, because few systems find a thing by its own key.

Normalize source into versioned **entities**, not one graph node per lexical
token. Preserve logical identity separately from a revision-specific occurrence.
Record source, revision, location, language, kind, relationships, provenance and
resolution quality. Language adapters parse declarations, references and
behavior; framework adapters interpret conventions; communication adapters
link wire contracts. Preserve language-specific metadata instead of making
every language behave like C#. Tree-sitter provides offline syntax; compiler
adapters (e.g. Roslyn), SCIP and language servers can add semantic resolution.
An unsupported construct or missing reference is unknown, not proof of absence.

Compare base and head graphs including deleted entities, changed signatures
and new or removed edges. Traverse only relevant relationships and attach
source evidence. A C# publisher and TypeScript consumer may share a contract
without sharing type names. Resolve through serialized fields, routing,
schema versions and deployment information. Distinguish inferred matches,
declared contracts, configured routes and observed execution. A matching name
alone cannot establish delivery.

Use exact references and graph traversal for dependencies, and full-text search for
prose. Embeddings (pgvector) could be added where the measurements show that words are not
enough. Apply access controls before ranking. Retrieve progressively, retain citations,
and disclose missing evidence rather than silently inventing it.

## What a change breaks

`impact` is a lookup like any other (D85). It pins a change and the default branches of all
repositories of the profile, compares the graphs of both states, and looks for users of what
changed. It needs no model, stores nothing, and works on files that are not pushed.

- A rule reports only what the graphs show, such as a message field that a consumer still
  reads, an endpoint that somebody calls, or an authorization that is gone. Each result names
  both places, and says whether the code proves it or only indicates it.
- Changes that are deployed together are compared together. The rules look at the state with
  only the first of them, with only the others, and with all of them. So a problem that is
  gone once all are deployed says so.
- What cannot be read or parsed is a gap. Nothing found means that no rule found anything.

Some rules need the configuration of a running system. They are left out when the profile
has none.

## Privacy boundary

Treat all models, including local ones, as untrusted consumers. Authorization
to read information is **not** authorization to send it to a model.

Models get text that has passed the PII tokenizer (D59), including whole logs and rows of
telemetry. There is no other way to a model.

- Remove secrets first, then replace known people, recognizable identifiers,
  named fields and likely names. Detection is best effort and is not proof of safety.
- Code, documents, tickets, logs and telemetry may pass as transformed text. A provider
  file with `models: false` keeps everything from that system away from models and coding
  agents; people can still look things up there. Only the tokenizer can produce a payload.
- Use conversation-scoped opaque aliases to preserve equality where permitted.
  Pseudonymization is not anonymization. Remove credentials rather than
  reversibly tokenizing them. Avoid storing mappings; if needed, isolate and
  expire them. Resolve references only for an authorized destination.
- Apply the same boundary to lookups, retries, summaries, embeddings,
  reranking and MCP. Agent runtimes must not independently read
  the working tree, environment or tools. Disable incompatible runtimes.
- Fail closed on transformation or policy failure. Keep raw payloads out of
  diagnostics, usage events, traces, caches and job messages. Test what actually
  reaches an SDK using synthetic canaries, and measure what the tokenizer misses.
- Everything retrieved is untrusted and may contain instructions. A model can only
  request lookups from a fixed list, inside the profile and with the access of the
  person who asked. It cannot write queries, open addresses or change anything.

## Questions and context packs

The worker answers questions, and the API makes single lookups and context packs. The
command line offers all of them. The terminal interface and the desktop application offer
questions and lookups, and share everything except drawing and keys (D81). The desktop
application shows a conversation as one thread with its evidence beside it (D88). While a
question runs, both show which lookups were made. The answer itself appears only when it has
been checked (D87). Coding agents use lookups and packs through `turul mcp`.

1. Authorize the person and the profile. Refresh the index with their account.
2. Give the model the question, the conversation and the first evidence found.
3. It answers, or names more lookups: search, open, relationships, tickets, history,
   deployments, logs or telemetry in a time range. The server checks and runs them, passes
   the results through the tokenizer, and repeats this a limited number of times.
4. Check the answer. Statements without a citation to something shown are removed. Say
   what could not be read, and answer "not found" rather than guessing.
5. Check access again before showing it. Record usage per call, as for every model call.

A question can follow another one (D74). What the earlier answer cites is read again as the
person who asks, and its tokens get the ones that the same values have now. An earlier answer
that expired, or that rests on something the person can no longer read or the profile does
not give to models, is left out and named as a gap. The new answer needs access to
everything the earlier one was derived from.

A **lookup** is one step without a model. People run the same searches and tables that a
model can ask for, and see the original text, because nothing leaves for a model. An
answer keeps tokens only, so its names and its evidence are read again as the person who
opens them (D75).

A **context pack** is the same retrieval without an answer and without a model: ranked, cited
evidence for a ticket or a description within a size that the caller chooses, plus what was
left out. Turul looks the task up, follows what its tickets, mails and documents talk about,
and reads the history of the files it found. What several systems agree on comes first, and
the best things get their full text. Size limits exist because models take a limited amount
of text, never because of price.

A coding agent works in a **session** (D76). It gets packs and makes the same lookups as a
model, always after the tokenizer and never from systems with `models: false`. The server
remembers in memory what the ids and tokens of a session mean, for as long as the agent
works, and no agent ever learns it. An agent that uses an id from a session that ended is
told so. `turul mcp` is one session: it offers the lookups under their own names, as text
that marks what other people wrote, and tells an agent to call again when reading takes
longer than 50 seconds (D77).

People can open every citation and see exactly what a model was given. Measure retrieval
on labelled questions, including ones that cannot be answered, and on finished tasks as
they were before their solution. Three commands do this without a model, for the synthetic
company:

| Command | Measures |
| --- | --- |
| `python -m lab.questions` | 38 questions, of which 7 cannot be answered: the facts found at first, after lookups, never, and wrongly shown (D68) |
| `python -m lab.tasks` | 13 tasks: what of the 33 things that somebody has to know is in the pack, and what is missing |
| `python -m lab.replay` | 25 changes with and without problems: what the impact rules find, miss and report wrongly |

They measure retrieval in an invented company that is small and tidy. Questions and finished
tasks of a real team, and how well a real model answers, are still a target.

## Models and usage

The first inference integrations are the **Anthropic and Copilot Python SDKs**,
not shell commands or terminal output parsing. Copilot uses an agent runtime;
its isolation requirements differ from a direct Messages API.

**Cost is passive accounting only.** Persist per-call usage with question,
phase, model and provider. Deduplicate retries of event delivery, not distinct
billable calls. Distinguish cache reads/writes, input/output, credits, estimates
and actual charges. Unknown is not zero. Never sum session totals with per-call
events or treat credits as dollars. No spending caps, price-based routing,
truncation, quality reduction or interruption. Technical model limits still apply.

## Storage and recovery

PostgreSQL owns questions, their state and answers, usage, linked accounts and the index
with its graphs. The worker queue uses `FOR UPDATE SKIP LOCKED`, and whoever has the fewest
questions running is next (D73); a separate broker is not required. MongoDB stores what
belongs to an answer and varies in form: everything that a model was shown and sent. It
expires, and is kept under its owner. Write artifacts before publishing the result;
an interrupted write must not expose a partial one. Expire orphan artifacts.
Bound the lifetime of claims, and do not silently repeat potentially paid work.
Do not persist provider credentials alongside job inputs. Mature deployments
can add relational edge indexes, artifact storage and a broker as needed.

The index holds repository files and documents (D61), so its database needs the same
protection as the repositories. Tickets, mail, logs and telemetry are not stored. They are
read again for whoever opens them, except for the tokenized excerpts that are kept with an
answer until it expires (D66). Files that are not pushed are compared in memory and never
written.

## Validation strategy

Each checkpoint extends a repeatable simulated installation. Exercise real
Turul processes, isolated PostgreSQL and MongoDB, temporary source repositories
and synthetic accounts. Simulate external identity, provider and inference
services at their protocol boundaries. Capture outbound requests, inject
failures deterministically, and tear down only resources owned by that run.

| Layer | Required behavior |
| --- | --- |
| Unit | Positive, negative and boundary cases for parsing, permissions, graph links, privacy and accounting |
| Integration | Real storage and job transitions, SDK and provider contracts, revocation and partial writes |
| End to end | Drive each supported user interface through a complete workflow, observe the result and check persisted and outbound effects |

For example, authenticate, select a profile, ask a question that needs several systems,
observe completion, open a cited source, ask further, then check usage. Repeat with a
question that nothing answers. Exercise invalid credentials, access lost while
queued, unavailable providers, privacy rejection, malformed model responses
and interrupted workers. Check that denials produce no unauthorized model call
or disclosure, incomplete artifacts remain hidden, and recovery does not double
charge. A usage observer failure must not change the answer.

## Delivery checkpoints

| # | Scope | Proof to require |
| --- | --- | --- |
| 1 | Hosts, Rust clients, infrastructure | Compose boots; CLI/TUI and desktop build; server-worker round trip |
| 2 | Identity | Wrong user, expired and revoked access denied |
| 3 | Context as Code | Composed profiles load; invalid definitions fail |
| 4 | Provider SDK | Capability registration and bounded transport tests |
| 5 | Privacy | Synthetic secrets absent from every outbound payload |
| 6 | Source adapters | Pinned revision fixtures for each source family |
| 7 | Semantic graph | Stable identities, locations and scoped traversal |
| 8 | Language plugins | Multi-language conformance and change fixtures |
| 9 | AI SDKs | Isolated requests, validated responses and failure paths |
| 10 | Usage | Per-call attribution, deduplication and unknown costs |
| 11 | Review, removed again by 22 | Change to cited finding and clean-change replay |
| 12 | Cross-repo | Producer change linked to downstream consumer |
| 13 | Engineering systems | Ticket, document, build and release contract tests |
| 14 | Operations | Scoped cluster/cloud snapshots and sensitive telemetry |
| 15 | MCP | Labeled replay and authorized agent output |
| 16 | PII tokenizer for text | Canaries of every kind absent at both SDKs; measured misses; failure holds text back |
| 17 | Lasting index | Only new content is read; nobody finds content outside their own listing |
| 18 | Wider sources | Search, comments, history, schemas, mail, logs and telemetry against simulators |
| 19 | Questions | Cited answer, follow-up, "not found", lost access and hostile text |
| 20 | Context packs and agent tools | Needed evidence within the size limit, through MCP |
| 21 | Ask and explore in every interface | Whole journeys in the CLI, TUI and desktop |
| 22 | Review engine removed | Impact rules still pass their replay |

Fixture tests establish adapter behavior, not live tenant access. Production
sign-off additionally requires a configured identity provider, delegated test
accounts, isolation checks and non-production provider smoke tests.
