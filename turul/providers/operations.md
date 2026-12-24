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

## Telemetry

Both adapters use bearer authentication and generate fixed aggregate queries
from approved selectors. They accept neither free-form query text nor a
review-supplied scope. Each `metric` fact has `provider`, `scope`, `aggregation`,
numeric `value` and a UTC `observed_at` (query evaluation time). A partial
response or an unexpected result shape fails the fetch.

| Kind | HTTPS base | Example options |
| --- | --- | --- |
| `adx` | Azure Data Explorer cluster root | `{database: Ops, table: Events, service: app-one, window_minutes: 30}` |
| `prometheus` | Prometheus root | `{metric: in_flight, job: app-one, aggregation: max}` |

ADX posts to `/v2/rest/query` only. It counts rows matching `service` exactly
in the preceding `window_minutes` (1–1440, default 15). `service_column`
defaults to `Service` and `time_column` to `TimeGenerated`. Table and column
names must be simple identifiers. No raw events are selected.

Prometheus performs an instant query for one exact metric and job. Supported
aggregations are `sum` (default), `avg`, `min`, `max` and `count`. The output
has no labels. An empty vector yields no facts, not a zero measurement.
Warnings, non-finite samples and unexpected extra series fail the fetch.
