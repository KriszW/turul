# Operating Turul

The default stack is a loopback development installation. The production
overlay is a **single-host deployment baseline**, not an HA installation or
a substitute for a tenant readiness review. Do not deploy the lab or the
development bootstrap as production. Keep test, staging and production
identity domains, databases, networks, keys and volumes separate.

## Before deployment

1. Provision a trusted OIDC issuer with an audience specifically for Turul.
   Use RS256 access tokens containing `sub`, `iss`, `aud`, `iat` and integer
   `exp`. The issuer must serve keys over HTTPS. Give every human a separate
   account and short-lived credentials scoped to their own upstream access.
   Use your identity broker for interactive login and token renewal. Turul
   does not mint a provider identity from a Turul login.
2. Deploy reviewed [context files](README.md#share-a-context-not-credentials)
   outside the reviewed repositories. Use remote sources only. Mount a
   separate private grant file readable by container UID 12001. The JSON
   shape below is schematic; supply private values through your secret
   manager, never commit a populated file. If an account loses upstream
   access, revoke its credentials and update the account mapping immediately.
3. Approve the exact HTTPS origins, including non-default ports, for the
   issuer, JWKS, source, context and inference endpoints. Enforce the same
   restrictions at the network boundary, including DNS, cloud metadata
   and private address ranges. The origin check does not control DNS or
   arbitrary network traffic. Do not set `TURUL_ISOLATED_COPILOT=1` unless
   an independent runtime isolation and egress review is complete. Without
   this explicit private override the production configuration rejects
   Copilot models. The supplied overlay does not provision a sandbox.
4. Terminate TLS on a trusted proxy in front of `127.0.0.1:8000`. Require
   valid hostnames and certificates. Disable caching and access/body logs
   for requests containing tokens, queries, diffs and live data. Bound
   request bodies, request rate and concurrent connections; permit long
   enough reads for scoped upstream checks. Never publish either database.
5. Supply four independent random 64-character hex values for `PG_PASSWORD`,
   `MONGO_PASSWORD`, `APP_PG_PASSWORD` and `APP_MONGO_PASSWORD` in a protected
   environment file. The storage overlay runs a one-shot schema and role
   initializer with the administrator credentials. API and worker receive
   only runtime credentials. Use a fresh, dedicated database pair. Initialization
   does not reset existing passwords; coordinate rotations with each database.
   Require encrypted volumes and managed backups, and configure encrypted
   database transport when crossing trust boundaries. Restrict Docker daemon
   access; environment variables are visible to host administrators.

```json
{
  "issuer": "https://identity.example.org/tenant",
  "audience": "turul",
  "jwks": "https://identity.example.org/tenant/keys",
  "accounts": {
    "<verified-subject>": {
      "profiles": ["default"],
      "providers": {"shop": "<user-delegated-read-token>"},
      "models": {}
    }
  }
}
```

## Rollout

Use Compose 2.24.4+ with reviewed, pinned build inputs. The private environment
file must also set `TURUL_CONFIG_DIR`, `TURUL_GRANTS_FILE` (absolute paths)
and `TURUL_ALLOWED_ORIGINS` (comma-separated, e.g.
`https://identity.example.org,https://api.github.com`). Add any private
override last to **both** commands. Avoid printing rendered Compose files.

```powershell
$stack = @('--env-file', 'C:\private\turul.env', '-f', 'compose.yaml', '-f', 'compose.storage.yaml', '-f', 'compose.production.yaml')
docker compose @stack config --quiet
docker compose @stack up -d --build --wait --wait-timeout 150
Invoke-RestMethod http://127.0.0.1:8000/ready
```

`config --quiet` checks Compose interpolation, not grants. The API and worker
load and validate deployment policy at startup and on subsequent requests.
Production rejects static login, unapproved origins and local Git. Use matching
configuration revisions on the API and workers. When replacing a bind-mounted
credential file or CA bundle, recreate both services to pick up the new files.
Never rotate by editing a live credential file in place.

## Acceptance and monitoring

- `/health` checks the API process. `/ready` returns 503 if configuration,
  PostgreSQL, MongoDB or the matching worker heartbeat is unavailable. It
  does not confirm tenant permissions or inference health. Monitor both,
  queue age, failure rates, worker restarts, database space and backup age.
- Use two non-production test accounts. Check `me`, `profiles`, a clean
  and a breaking review, cross-user denial, revocation, graph, diff, MCP
  and metering. Verify only the selected identity reaches each provider.
  Require explicit authorization for live paid calls. Reject deployment if
  any raw canary reaches inference or an unavailable dependency appears clean.
- Run the documented test suite, replay, [lab](lab/README.md) and native
  journey in isolation, not against production databases. Load-test the
  selected repository sizes and upstream rate limits. Source caps and
  repeated access checks are described in the [provider guide](turul/providers/README.md).

## Upgrade and recovery

Drain submissions before stopping workers. A lost worker claim expires after
30 minutes and a subsequent claim marks it failed. Never automatically resubmit
ambiguous paid work. Check the user's usage and upstream billing first.
Back up PostgreSQL and MongoDB together while writes are quiescent, retain
the exact configuration, image versions and key references, and exercise
restores in a separate isolated installation. Do not use `down --volumes`.
Restore both stores to the same point or expect missing graphs (HTTP 410).
Confirm owner isolation and readiness before reopening ingress. Roll back
application images and configuration together; restore a matching backup
if the previous version cannot read the upgraded schema.

**Upgrade boundary:** pre-manifest reviews cannot be reopened as verified
results. Older, unqualified owner rows are deliberately not mapped to new
issuer/audience/subject identities. Preserve legacy records for accounting
and reconcile them offline against an audited account mapping. Do not
blindly rewrite owners or resubmit reviews. Changing issuer or audience
also creates a new ownership scope. Current graph retention is seven days;
review and usage records need an operator-defined retention policy.
