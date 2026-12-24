# Runtime and cloud providers

Use the [provider SDK](README.md). These are sensitive, live observations, not
source snapshots: `revision` does not select historical data. Only the first
page (up to 100 items per list) is requested; absence is not evidence that a
resource doesn't exist. The operator selects the HTTPS base and options.
Never store credentials in those options.

## `kubernetes`

Point at the Kubernetes API server with options
`{"namespace":"shop","workload":"deployments"}`. `namespace` is required;
`workload` defaults to `deployments` and may also be `statefulsets` or
`daemonsets`. The user's bearer token needs `list` on Services and the
chosen apps/v1 workload kind in that namespace.

Each workload fact includes declared container image references (not resolved
digests), resource version, desired and ready counts when reported, and
`selector_matches` with Service names and versions. Matches require all terms
of a nonempty Service selector on the pod **template**, not the workload's
own labels. ExternalName and selectorless Services are excluded. `more_services`
indicates a truncated Service page. Lists are read separately; matches do not
establish live endpoints or traffic. No Secrets or Pods are queried; environment
variables, labels and annotations are not returned.
