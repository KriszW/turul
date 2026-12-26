# Working on Turul

Read [ARCHITECTURE.md](ARCHITECTURE.md) and [DECISIONS.md](DECISIONS.md)
before changing system boundaries. The architecture says what exists and what is
only a target. Check the implementation and tests before making claims.

| Path | What it is |
| --- | --- |
| `turul/` | Python server and worker, started as `turul-server` |
| `clients/` | Rust workspace: `sdk`, `cli` (the `turul` command), `desktop`, `testkit` |
| `lab/` | Simulated systems, a synthetic shop and `python -m lab` |
| `tests/` | Unit, integration and whole-process tests of the server |
| `deploy/`, `examples/` | The Compose installation and a context to start from |

## Workflow

- Work in small, independently reviewable changes. When committing, keep one
  logical change and its tests per commit. Stage only your paths. Preserve
  other contributors' edits.
- Keep the decision log live. Append an ID, date, status, rationale and
  trade-off when changing trust boundaries, public contracts, persistence,
  deployment, provider behavior or consequential defaults. Mark superseded
  decisions by reference. Update architecture and examples in the same change.
  Do not log routine edits or temporary debugging.
- Keep the self-hosted server authoritative. Rust clients share one SDK.
  Bare `turul` opens the TUI, non-interactive use must not hang, and there is
  no `turul tui` subcommand. Keep the desktop app native Rust.
- Python server and workers share typed Pydantic contracts. Validate at every
  trust boundary. Keep providers, analysis, inference, questions and storage
  separate. Prefer existing extension points to provider-specific core logic.
- PostgreSQL owns job state and usage; MongoDB holds versioned artifacts.
  Protect against concurrent claims and partial writes. Do not retry ambiguous
  paid calls automatically.

## Non-negotiable boundaries

- A profile selects context, never permissions. Authorize the **requesting
  user** before retrieval and again before reuse or publication. Check every
  contributing source. No ambient developer credentials, elevated service
  fallback or cross-user leakage through counts, search, graph edges or caches.
- Context definitions are declarative and Git-shareable. Keep credentials
  out of Git, prompts, traces, exceptions, jobs and fixtures. Never load
  executable plugins or change trusted endpoints based on what a repository
  says. Treat source, docs, tickets, tool results and model output as untrusted
  data.
- No PII or secrets to models. Source, documents, tickets, logs and telemetry
  may reach them only as text that the PII tokenizer produced, with
  conversation-scoped aliases (D59, D60). Fail closed. Apply this also to MCP,
  embeddings, lookups, verification, retries and self-hosted inference. No
  model access to ambient repositories, tools or secrets, and no query
  language written by a model.
- Use official Anthropic and Copilot SDKs, not CLI scraping. Costs are passive
  analytics only. Preserve unknowns and units; never let price or accounting
  failure change model selection, context, execution or findings.
- Preserve source identity, revision, location and evidence on semantic
  relationships. Distinguish observed facts, inferred links and unknowns.
  Do not treat name similarity, absent results or model votes as proof.
  Support multiple repositories, Perforce as well as Git, and independent
  language/framework/communication adapters.

## Checks

- Add and run positive and negative unit tests, integration tests and complete
  user-flow E2E tests alongside each feature, not as a final roadmap phase.
  Cover success, failure and recovery. Run affected flows at each checkpoint
  and the full simulated suite before declaring a milestone complete.
- Exercise the actual client, API, worker and disposable databases together.
  Build deterministic simulators or mocks for external systems as needed.
  Assert the user's result and side effects, including what must **not**
  happen on failure. See [validation strategy](ARCHITECTURE.md#validation-strategy).
  A mocked internal call or a skipped flow is not an E2E pass.
- Run focused pytest cases first, then `python -m pytest -q` for shared
  contracts. Use disposable Postgres and Mongo instances for integration
  tests (`TURUL_TEST_POSTGRES`, `TURUL_TEST_MONGO`), never production.
  Run `ruff check turul tests lab` and `ruff format --check turul tests lab`.
- Slower checks are opt-in: `TURUL_TEST_LAB=1` runs whole processes,
  `TURUL_TEST_DEPLOY=1` the containers of `deploy`, `TURUL_TEST_P4D` a real Perforce
  server. `tests/Dockerfile` runs the suite on Linux with the Python of the images,
  3.12. Only that covers the confinement of parsers, and finds calls that need a newer
  Python than production has. Run `python -m lab.replay` after changing rules or
  languages, and `python -m lab.questions` and `python -m lab.tasks` after changing the
  index, the lookups or how packs are ranked.
  A skipped check is not a passed one.
- When the API changes, write the output of `turul-server openapi` to
  `clients/openapi.json` as UTF-8 and run the client tests.
- Under `clients`, run `cargo fmt --check`, `cargo test --workspace --locked`
  and `cargo clippy --workspace --all-targets --locked -- -D warnings`.
- Test adapters using synthetic fixtures. Check revocation, cross-account
  isolation, privacy at the actual SDK boundary, duplicates and partial
  failures. Include clean changes as well as regressions. Label mocked,
  skipped and live coverage separately. Never require real PII, paid calls or
  production credentials to run the default suite.
