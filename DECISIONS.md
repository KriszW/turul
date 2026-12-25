# Turul decision log

Append material decisions here with the date, reason and consequence. Accepted
means a design commitment, not proof of implementation. Supersede old entries
by ID rather than rewriting history. Keep the [architecture](ARCHITECTURE.md)
in sync. Do not record credentials, user data or private provider locations.

## 2026-12-24

| ID | Status | Decision | Why / consequence |
| --- | --- | --- | --- |
| D01 | Accepted | Self-hosted client/server, not a standalone-first product | Share indexes and policy. Clients need the server; no duplicate local review engine. |
| D02 | Accepted | Rust CLI and TUI in one binary, separate Rust desktop, shared SDK | Bare `turul` opens the TUI interactively. No `tui` subcommand. Explicit commands remain scriptable. |
| D03 | Accepted | Python server and workers, Pydantic contracts, pytest, one monorepo | Replaces the early .NET host proposal. Native language tooling remains possible behind adapters. |
| D04 | Accepted | PostgreSQL for transactions, MongoDB for variable artifacts | Give each record one authority. Publish a snapshot only after its artifacts are written. |
| D05 | Accepted | Versioned, language-neutral engineering graph plus evidence | Avoid forcing every language into C# semantics. Use graph traversal for dependencies, search for discovery, live queries for runtime state. |
| D06 | Accepted | Engineering Context Providers composed from versioned, Git-shareable files | Different roles can select different sources. Keep definitions separate from credentials, authorization and executable plugins. |
| D07 | Accepted | Never exceed the requesting user's effective privileges | Require explicit grants and user-scoped upstream access. Avoid privileged fallback, including caches, jobs and derived evidence. |
| D08 | Accepted | Treat logs and telemetry as sensitive and deny model inputs by default | Detection alone misses PII. Use approved projections and session aliases, even for local models. Accept reduced context rather than disclosing raw input. |
| D09 | Accepted | Anthropic and Copilot through Python SDKs first | Supersedes CLI subprocess adapters. A runtime that cannot be isolated must remain disabled. |
| D10 | Accepted | Passive cost ledger only | Supersedes cost budgets and model routing by price. Record reported units separately from estimates; never trade review quality for spend. |
| D11 | Accepted | Deterministic evidence before model judgment | Candidates need citations. Verify separately, deduplicate and allow zero findings. Agreement is not correctness. |
| D12 | Initial implementation | Postgres-backed worker claims rather than adding RabbitMQ immediately | Fewer services for self-hosting, atomic job claims. Revisit if measured contention or specialized worker pools require a broker. |
| D13 | Initial implementation | Expiring, owner-scoped graph snapshots instead of an unrestricted organization-wide index | Simpler access isolation at the cost of re-analysis. Cross-user reuse requires source-by-source reauthorization. |
| D14 | Accepted | Test complete user flows throughout delivery, alongside integration and positive and negative unit tests | Use real Turul components in disposable environments with simulated external dependencies. This makes failures reproducible without paid calls; live provider compatibility remains a separate check. |
| D15 | Initial implementation | Re-read pinned sources and live facts before serving a completed review | Avoid relying on a historical authorization decision. This costs additional provider requests and temporarily blocks access on upstream failure. Keep live text separate from stored structural results and model inputs. |
| D16 | Accepted | Bind profiles to declared provider capabilities at configuration load | Reject unknown adapters, invalid options and source/fact mismatches before any delegated call. A broken definition blocks loading the directory rather than failing only when a user selects it. |
| D17 | Accepted | Extend D15 to every inference pass and publication | Local grants alone cannot detect upstream revocation during a review. Re-read pinned inputs and reject changed visibility, accepting extra provider traffic and retaining usage for calls already made. |
| D18 | Accepted | Publish a private input digest, graph counts and expiry with each SQL result | Partial upstream visibility can still return HTTP 200. Deny mismatched inputs and distinguish missing graph artifacts from no impact. Pre-manifest reviews must be rerun explicitly. |
| D19 | Accepted | Treat syntax recovery as incomplete coverage, not removal | Skip claims on files an analyzer cannot parse and disclose gaps to the human. This sacrifices partial syntax matches rather than sending unsupported regressions for model review. |
| D20 | Accepted | Reconstruct human diffs on demand from authorized pinned text | Do not retain a second raw source store or extend MCP. Bound inline comparisons to 256,000 characters and 2,000 newline characters across both versions; larger files require direct inspection. |
| D21 | Accepted | Keep the persistent lab separate from ordinary installations and ephemeral tests | Local-only ingress, synthetic identities and an internal TLS simulator allow repeatable manual exploration. Fake decisions and prices are not evidence of live model quality or cost. |

## 2026-12-25

| ID | Status | Decision | Why / consequence |
| --- | --- | --- | --- |
| D22 | Accepted | Separate process liveness from service readiness | A live API without a compatible worker cannot complete reviews. Probe databases and a short-lived revision-specific heartbeat; do not contact paid or user-scoped endpoints for health checks. |
| D23 | Accepted | Namespace storage owners by issuer, audience and subject | A bare subject may be reused across identity systems. Pre-namespace rows stay private and require operator reconciliation rather than guessing identities. This includes historical usage. |
| D24 | Accepted | Require OIDC, delegated remote sources and exact HTTPS origins for production | Local bootstrap credentials and Git mounts are for development only. An isolated Copilot runtime requires explicit operator approval. Independent network controls are still required. |
| D25 | Accepted | Separate schema provisioning from serving requests in production and the lab | Only the initializer receives database administrator credentials. The shared runtime role cannot rewrite usage or delete artifacts. Existing role passwords require coordinated rotation; a mismatch blocks startup rather than resetting them. |
| D26 | Accepted | Offer a loopback-only TLS gateway as an alternative to host termination | Remove the cleartext host binding, bound traffic and isolate the key from Turul. Operators own certificate rotation, external ingress, upstream network policy and limits for shared proxy addresses. |
| D27 | Accepted | Exercise paired data-only recovery on independent, preinitialized volumes | Preserve reviews, accounting and artifacts, not database principals or worker presence. A simulated restore can catch schema and ownership drift but cannot prove a tenant's backup or recovery objectives. |
| D28 | Accepted | Separate optional TLS egress routing from Git-shareable context | Direct application egress is replaced by internal networks and a server-name relay with fixed approved destinations. No credentials or TLS termination at the relay. Operators maintain routes and DNS controls; this option assumes HTTPS on port 443. |
| D29 | Accepted | Enforce D25 at process startup even outside Compose | Production services must explicitly select preprovisioned storage and pass grant checks. The standalone writable-database test runs signed authentication in development mode; the disposable Compose journeys exercise production mode. |
| D30 | Accepted | Remove the implementation and return the repository to design documents | Keep the architecture, contributor rules and this log. D12, D13 and D15-D29 describe the removed code, which remains in history at `01d8870`; reconsider them before building again. |
