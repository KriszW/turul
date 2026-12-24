# Turul architecture

Turul is a self-hosted engineering context platform. Its first application is
evidence-based AI code review. A review should explain what changed, who relies
on it, what could fail, and how to verify that claim. A model is a replaceable
reasoner, not the authority on source code, identity, or billing.

This document describes the **target architecture** and implementation
boundaries, not a claim that every integration is production-ready. See
[AGENTS.md](AGENTS.md) for contribution rules and
[DECISIONS.md](DECISIONS.md) for rationale and changes. Ship small,
working slices of the roadmap below.

## System boundaries

```mermaid
flowchart LR
  CLI[Rust CLI / TUI] --> SDK[Rust client SDK]
  Desktop[Rust desktop] --> SDK
  SDK --> API[Python API]
  MCP[MCP adapter] --> API
  API --> Auth[Identity and policy]
  Auth --> Jobs[Review jobs]
  Jobs --> Worker[Python worker]
  Worker --> Context[Authorized context resolver]
  Context --> ECP[Engineering Context Providers]
  Context --> Graph[Language adapters and semantic graph]
  Worker --> Review[Review and verification]
  Review --> Privacy[Strict projection]
  Privacy --> Gateway[Inference SDK adapters]
  Gateway --> Ledger[Passive usage ledger]
  Jobs --> PG[(PostgreSQL)]
  Ledger --> PG
  Graph --> Mongo[(MongoDB)]
```

The **server is required**. Start with one monorepo, a modular Python backend
and separately deployable workers. Keep the Rust clients thin: handle local Git
selection, input, presentation and authenticated requests, not authorization
or model orchestration. Bare `turul` opens the terminal UI on an interactive
terminal; without a TTY, show help. There is no `turul tui` command. Explicit
subcommands support automation. A separate Rust desktop app shares the SDK.
FastAPI/Pydantic own the HTTP schema; check clients against its OpenAPI contract.

Use Docker Compose for a single installation. Only the authenticated API
should be reachable by clients, behind TLS outside loopback. Keep databases,
workers and credentials private. Isolate analysis of untrusted repositories
from the inference runtime. A production deployment should constrain egress
independently of application checks. Scale worker pools by capability before
splitting business logic into services.
The optional [TLS gateway](OPERATIONS.md#bundled-tls-gateway) replaces the
loopback HTTP binding, limits traffic and shares a private network with the
API only. Upstream network policy and public ingress remain operator-owned.
The optional [outbound relay](OPERATIONS.md#restricted-outbound-routing)
removes direct outbound routes from both application containers. It uses a
separate operator-controlled TLS server-name map; end-to-end certificate
verification and per-user credentials stay with the application.

## Identity is part of the data model

The requesting user's effective access is the upper bound on **every** read,
including background work, graph edges, existence/counts, snippets, caches,
retrieval, embeddings, derived findings, exports and MCP results.

1. Authenticate the client to Turul. Map a verified subject to explicit grants.
   Prefer OIDC with issuer, audience, signature and expiry validation.
2. Link provider identities separately. Examples include Entra ID, Windows
   integrated authentication where supported, GitHub, GitLab, AWS IAM Identity
   Center, GCP and per-user provider authorization. Signing in to one system
   does not imply permission in another.
3. Intersect the approved configuration, selected profile, account grants,
   current upstream permissions, task needs and mandatory privacy policy.
   A role selects context; it cannot grant access.
4. Use only supported, user-scoped credentials. Recheck authorization on
   execution and retrieval; expire or refuse work if it cannot be established.
   Never fall back to a privileged shared account. Queue identifiers, not tokens.
5. Track contributing resources and revisions. Reuse an artifact only if the
   requester still has access to **all** its inputs. If a connector cannot
   validate access, deny access to dependent cached content. Isolate users
   and workspaces even when their source revisions are identical.

Private grants and secrets are **not** part of the Git-shareable configuration.
Static grants for a private installation require operator-managed revocation;
they are not equivalent to live upstream SSO or resource permission checks.
Production mode requires OIDC and remote delegated providers. Storage owners
are scoped by issuer, audience and subject. New jobs cannot claim results from
a different identity domain or from the legacy unqualified owner format.
Exact outbound origins are a deployment guard, not a network firewall.

## Engineering Context as Code

An Engineering Context Provider (ECP) exposes typed, read-only capabilities:
configuration validation, identity requirements, discovery, bounded retrieval,
relationships, provenance, classification and health. Use a different adapter
for inference; a model provider does not get source credentials.

An operator deploys a reviewed context directory, such as
[`examples/context`](examples/context). Definitions can live in a separate
private Git repo. `turul.yaml` specifies the schema version. Named YAML files
under `providers`, `profiles` and `models` compose a workspace; e.g.
`providers/app.yaml` defines `app`, referenced by `profiles/default.yaml`.
A profile selects a primary source, related repositories, contextual providers,
reviewers and a verifier. Role-specific profiles can share definitions.
Keep configuration portable: locations, resource selectors, approved queries
and model identifiers, never credentials. Bind jobs to the configuration
revision. Reject duplicate or unknown references and ambiguous settings.

Future workspace, service, policy and playbook overlays may narrow scope but
must not relax mandatory controls. Never treat the branch under review as
authority for provider endpoints, executable plugins, policy or permissions.
Trusted registrations declare either snapshot or fact retrieval. Validate
configuration against these capabilities before queueing, and enforce each
adapter's declared return type at runtime.

| Provider family | Target coverage | What it supplies |
| --- | --- | --- |
| Source | GitHub, GitLab, Azure DevOps Repos, Perforce, local Git | Pinned revisions, files and reviewable changes; do not assume every revision is a Git SHA |
| Work and knowledge | Jira, Azure Boards, Notion, Markdown | Requirements, issues, business rules and architecture decisions |
| CI and releases | TeamCity, Azure Pipelines, Octopus Deploy | Builds, tests, release and environment history |
| Cloud | AWS, Azure, GCP | Scoped resource inventory and deployment metadata |
| Runtime | Kubernetes, Helm | Namespaces, workloads, image digests, service selectors and rollout state; exclude secret values |
| Operations | Azure Data Explorer, Prometheus and extensible telemetry adapters | Approved bounded queries, aggregate metrics and runtime observations |

Logs and telemetry, including build/deployment logs, are **sensitive by
default**. Query the authoritative system on demand. Do not ingest whole log
streams into a vector index. Configuration, tags and annotations can also
contain sensitive data.

The authenticated human review endpoint presents fresh provider facts as
`live_context`, separate from the review-time observations. Retrieval repeats
the scoped reads at pinned source versions. The worker also repeats the reads
before each inference pass and publication and checks that pinned file sets
and contents remain unchanged. This favors current permission checks over
latency. Neither the model nor MCP receives these human-only fields.
`/v1/profiles` lists granted profiles without connection settings. For humans,
`/v1/diff/{id}?file=0` compares one changed text file from the same reauthorized
snapshots. File indexes select from a sorted list, never a filesystem path.
Annotations reference the finding index and its base or head line. Source is
not persisted in the job or graph; API responses forbid caching.

## Context and engineering intelligence

Separate retrieval from review. The context platform answers factual queries;
the harness decides which evidence matters to a specific change.

| Lifetime | Examples | Strategy |
| --- | --- | --- |
| Indexed | Symbols, dependencies, contracts, ADRs | Versioned artifacts, exact search, graph traversal |
| Live | Runtime health, deployments, active incidents | Delegated queries with observation time and bounds |
| Per review | Base/head overlay, pending changes, hypotheses | Isolated, expiring session state |

Normalize source into versioned **entities**, not one graph node per lexical
token. Preserve logical identity separately from a revision-specific occurrence.
Record source, revision, location, language, kind, relationships, provenance and
resolution quality. Language adapters parse declarations, references and
behavior; framework adapters interpret conventions; communication adapters
link wire contracts. Preserve language-specific metadata instead of making
every language behave like C#. Tree-sitter provides offline syntax; compiler
adapters (e.g. Roslyn), SCIP and language servers can add semantic resolution.
An unsupported construct or missing reference is unknown, not proof of absence.
Trusted analyzers implement `Analyzer.parse` and can be supplied to `analyze`
by suffix. A parse refusal excludes that file from change claims; an adapter
exception fails the job. Reports list unparsed paths and count unsupported
text files by snapshot. These details are not passed to models or MCP.

Compare base and head graphs including deleted entities, changed signatures
and new or removed edges. Traverse only relevant relationships and attach
source evidence. A C# publisher and TypeScript consumer may share a contract
without sharing type names. Resolve through serialized fields, routing,
schema versions and deployment information. Distinguish inferred matches,
declared contracts, configured routes and observed execution. A matching name
alone cannot establish delivery. Include staged rollout states as well as the
combined end state when reviewing coordinated changes.

Use exact references and graph traversal for dependencies. Use full-text or
semantic retrieval for related prose; pgvector is optional, not a prerequisite
for a review. Apply access controls before ranking. Retrieve progressively,
retain citations, and disclose missing evidence rather than silently inventing it.

## Privacy boundary

Treat all models, including local ones, as untrusted consumers. Authorization
to read information is **not** authorization to send it to a model.

- Classify structured fields, propagate sensitivity through mappings and use
  deterministic detection and optional local entity recognition as defense
  in depth. Never depend on recognition of arbitrary text as proof of safety.
- In strict mode, construct a new payload from a closed vocabulary of approved
  non-identifying facts. Reject unsupported content. Do not forward arbitrary
  strings, code, paths, tickets, logs, attachments, identifiers or exception text.
- Use session-scoped opaque aliases to preserve equality where permitted.
  Pseudonymization is not anonymization. Remove credentials rather than
  reversibly tokenizing them. Avoid storing mappings; if needed, isolate and
  expire them. Resolve references only for an authorized destination.
- Apply the same boundary to tool results, retries, summaries, embeddings,
  reranking, verification and MCP. Agent runtimes must not independently read
  the working tree, environment or tools. Disable incompatible runtimes.
- Fail closed on transformation or policy failure. Keep raw payloads out of
  diagnostics, usage events, traces, caches and job messages. Test what actually
  reaches an SDK using synthetic canaries. Limitations of strict projection
  must be visible: a model cannot review details it never receives.

## Review lifecycle and measurement

1. Pin authorized base/head snapshots, related versions and context revision.
2. Compute semantic changes and impacted consumers. Plan passes by change
   type and risk, not price. Check intent, correctness, regressions, API and
   deployment compatibility, data integrity, concurrency, tests and reliability.
3. Collect evidence and generate hypotheses. Give each reviewer only approved
   facts. Reviewers can run independently; a verifier should seek counterexamples.
4. Check citations, introduced behavior and actual consequences. Deduplicate
   by cause and location. Separate severity from confidence. Consensus is not
   proof. Allow zero findings and report incomplete coverage.
5. Return actionable findings to the authorized client. Recheck access before
   publishing elsewhere. Preserve stable fingerprints for incremental review.
6. Replay pinned historical inputs without later fixes or future knowledge.
   Compare precision, recall, duplicates, actionability, latency and coverage
   against labeled examples, including clean changes.

The first inference integrations are the **Anthropic and Copilot Python SDKs**,
not shell commands or terminal output parsing. Copilot uses an agent runtime;
its isolation requirements differ from a direct Messages API.

**Cost is passive accounting only.** Persist per-call usage with review,
phase, model and provider. Deduplicate retries of event delivery, not distinct
billable calls. Distinguish cache reads/writes, input/output, credits, estimates
and actual charges. Unknown is not zero. Never sum session totals with per-call
events or treat credits as dollars. No spending caps, price-based routing,
truncation, quality reduction or interruption. Technical model limits still apply.

## Storage and recovery

The production and lab stacks run a one-shot administrator container to
initialize dedicated databases, roles and indexes. API and worker start
only after it succeeds, verify runtime grants and never migrate schemas.
Production mode also refuses schema bootstrap outside Compose.
Their shared role can manage review state and heartbeats, append and read
usage, and find and insert graph artifacts. MongoDB owns artifact expiry.
This limits mutation, not cross-user reads; user authorization stays in Turul.

PostgreSQL owns transactional job state, publication, review results and
usage. The initial worker queue uses `FOR UPDATE SKIP LOCKED`; a separate
broker is not required. MongoDB stores heterogeneous, expiring graph artifacts
under an owner and snapshot key. Write artifacts before publishing the result;
an interrupted write must not expose a partial graph. Expire orphan artifacts.
Publish a private manifest in the same transaction as the review. Verify its
source digest against current pinned reads, and deny reuse of legacy results
without a manifest. Graph, search and impact return HTTP 410 for expired or
incomplete artifacts rather than presenting missing data as an empty result.
Bound the lifetime of claims, and do not silently repeat potentially paid work.
`/health` is liveness. `/ready` checks both databases and a worker heartbeat
for the loaded context revision, not external provider availability. Workers
report every ten seconds; after forty seconds without a match readiness fails.
Do not persist provider credentials alongside job inputs. Mature deployments
can add relational edge indexes, artifact storage and a broker as needed.

## Validation strategy

The [persistent lab](lab/README.md) is an independent Compose project with
generated credentials, internal-only provider and inference fixtures and a
loopback proxy. Its simulated grants are never loaded by the normal deployment.
The separate deployment drill exercises the production overlays with signed
test identities and restores a quiesced database pair into a second isolated
installation. It checks the original job and owner without replaying inference.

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

For example, authenticate, select a profile, submit a multi-repository review,
observe completion, inspect a cited finding and its impact, then check usage.
Repeat with a clean change. Exercise invalid credentials, access lost while
queued, unavailable providers, privacy rejection, malformed model responses
and interrupted workers. Check that denials produce no unauthorized model call
or disclosure, incomplete graphs remain hidden, and recovery does not double
charge. A usage observer failure must not change the review.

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
| 11 | Review | Change to cited finding and clean-change replay |
| 12 | Cross-repo | Producer change linked to downstream consumer |
| 13 | Engineering systems | Ticket, document, build and release contract tests |
| 14 | Operations | Scoped cluster/cloud snapshots and sensitive telemetry |
| 15 | Verification and MCP | Counterexample rejection, labeled replay and authorized agent output |

Fixture tests establish adapter behavior, not live tenant access. Production
sign-off additionally requires a configured identity provider, delegated test
accounts, isolation checks and non-production provider smoke tests.
