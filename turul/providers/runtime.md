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

## Resource inventories

These return one fact per resource with `scope`, `id`, `type`, `location`
and `state` (null for unavailable fields). Tags, arbitrary properties and
continuation tokens are not returned. A mismatched scope fails the read.

- `azure`: Azure Resource Manager `https://management.azure.com` with
  `{"subscription":"00000000-0000-0000-0000-000000000001","resource_group":"shop"}`.
  Use a delegated ARM bearer token allowed to list resources in that group.
  The GET requests provisioning state, not deployment history.
- `gcp`: Cloud Asset Inventory `https://cloudasset.googleapis.com` with
  `{"project_number":"12345678"}`. Supply a user OAuth access token with
  `cloudasset.assets.searchAllResources` on the project. Use the numeric
  project number, not the project ID, to verify returned asset ownership.
- `aws`: Resource Explorer `https://resource-explorer-2.us-west-2.amazonaws.com`
  with `{"account_id":"123456789012","region":"us-west-2"}`. Match the
  endpoint region. Install `turul/providers/requirements.txt` for signing.
  Pass the user's **temporary** STS credentials as the SDK token, a JSON string
  containing `AccessKeyId`, `SecretAccessKey` and `SessionToken`. No local
  credential chain is consulted. A SigV4-signed read-only `POST /Search`
  requires `resource-explorer-2:Search` on the regional default view. Fixed
  account and region filters restrict the view further, excluding global
  resources. AWS state is unavailable from this operation.
