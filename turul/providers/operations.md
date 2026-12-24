# Operational context providers

Use the [provider SDK](README.md) with a reviewed HTTPS base and the requesting
user's delegated credential. These are live observations, not source snapshots:
they ignore `revision`. All facts are sensitive, including counts and IDs.
Do not send them directly to models. No links returned by a provider are followed.

## Build and deployment history

Options below are examples. `limit` selects up to 1–10 records (default 5).
Each fact includes `kind`, `provider`, the configured `scope`, the upstream `id`
and a normalized `status` (`unknown` for unrecognized states). Timestamps are UTC.

| Kind | HTTPS base | Example options |
| --- | --- | --- |
| `teamcity` | TeamCity root | `{build_type: App_Build, limit: 2, include_logs: true}` |
| `azure-pipelines` | Azure DevOps organization | `{project: App One, definition_id: 31}` |
| `octopus` | Octopus Deploy root | `{space_id: Spaces-1, project_id: Projects-3, environment_id: Environments-5}` |

TeamCity and Azure Pipelines use bearer authentication and select finished
builds for one build configuration or definition. Use the exact Azure project
name or ID. Build facts include `finished_at` and `revisions` (only full Git
hashes or numeric changesets, not proof of which repository they belong to).
TeamCity also reports available `tests` counts. `include_logs` defaults to
false. When enabled, the optional `log` object counts lines, lines containing
the word error/errors and lines containing warning/warnings, case insensitive.
These are textual signals, not failure counts. No log lines are returned.
Azure reads at most 32 log files per run. Excess files, oversized responses,
duplicate IDs or failed reads fail the fetch rather than return partial facts.

Octopus uses the user's API key in `X-Octopus-ApiKey` instead of bearer auth.
Deployment facts link `release_id` and `created_at` to the status of the
corresponding task in the same space. Deployment logs are never requested.
