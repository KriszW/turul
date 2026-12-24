# Turul lab

From the repository root, use Python 3.12+, Git and a local Docker Compose
2.24.4+ Linux engine. No local Python packages, cloud credentials or real
models are required. Use the same Rust build as the main README.

```powershell
python lab\run.py check
$env:TURUL_URL = 'http://127.0.0.1:18080'
$env:TURUL_TOKEN = (Get-Content -Raw lab\.turul-state\token).Trim()
.\clients\target\debug\turul-desktop.exe
```

`check` builds the stack and submits six reviews, including two expected
failures. `up` seeds just the two normal reviews on a fresh installation.
Both actions recreate only the lab containers; they retain its data. Use
`python lab\run.py down` to stop the lab without deleting its volumes.
Keep `lab\.turul-state` private. It holds the project marker, synthetic Git
repository, generated database passwords and local access credentials.

Open the newest completed **default** review. The C# `Order.Id` field changed
from an integer to a string, but the TypeScript checkout client still calls
`toFixed`. Compare **Changes**, search **Graph** for `Id` and follow its
impact. Expand **Live context** for the ticket, failing build, metric and
under-replicated deployment. **Usage** includes simulated prices, not bills.

| Profile | Base / head | Expected outcome |
| --- | --- | --- |
| `default` | `HEAD~1` / `HEAD` | Cited cross-repo type change, reviewer and verifier |
| `default` | `HEAD~2` / `HEAD~1` | Clean price change, no model call |
| `offline` | `HEAD~1` / `HEAD` | Same finding without inference, still reads the mock buyer |
| `challenge` | `HEAD~1` / `HEAD` | Verifier rejects the hypothesis |
| `bad-response` | `HEAD~1` / `HEAD` | Invalid SDK response, failed job, one recorded call |
| `revoked` | `HEAD~1` / `HEAD` | Upstream access denied, failed job, no model call |

The API, worker, databases and HTTPS fixtures run on an internal network.
Only the local reverse proxy publishes a loopback port. The real Anthropic
SDK talks to a deterministic fixture, not an intelligent model. The fixture
rejects known synthetic canaries in requests. TLS certificates and delegated
test credentials are local to this lab. Never point it at production resources.
Signed identity, Copilot event simulation and native UI automation are covered
separately by the [test suite](../e2e/README.md).
