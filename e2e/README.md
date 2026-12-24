# Native client journey

From the checkout root, run `python e2e/run.py` with Python 3.12+, Git, and
Docker Compose 2.24.4+ on a local Linux container engine. No host Rust, display,
keyring, or Python packages are required. The first build downloads public
images, compiler dependencies, and packages; allow several minutes.

The runner bootstraps fresh local credentials and a three-commit synthetic Git
repository. It starts the real API, worker, PostgreSQL and MongoDB with no
published ports and only internal networks. The Linux clients share the API's
loopback network namespace; they receive only the generated token. The default
profile uses deterministic review without inference or remote providers.
The storage initializer provisions fresh restricted roles and runs again
before native startup. Both journeys use those roles. The signed journey
checks that schema changes, usage mutations, artifact deletion and unrelated
collection reads are denied, then duplicates one artifact to verify that
inconsistent graphs are withheld. The standalone pytest journey simulates
missing artifacts instead on its disposable writable database.

Before starting the local worker, a separate test container runs the signed
identity journey against the same disposable databases with a distinct subject.
It drives the compiled CLI, the real MCP stdio bridge, API and worker against
local HTTPS simulations of two repositories, Jira, Prometheus and Anthropic.
It checks cross-language impact, accounting, privacy, mid-review revocation,
denied reads and recovery. No production accounts or model calls are required.

The CLI signs in using a disposable Linux keyring, verifies a rejected login
does not replace the saved token, and checks denied requests, a clean body edit, then a removed Python
function with an unchanged caller. It verifies the finding's citations, call
edge, search and impact against stored results. Both interactive clients check
denial, load history, submit another regression and inspect findings and graph
queries. `pyte` reads terminal frames from a PTY. The desktop test clicks the
native window under Xvfb and locates controls by rendered text with Tesseract.
It recovers from a rejected environment token using the saved key, opens a
review from history and inspects inline annotations, usage and account scope.
Final checks cover completed job
count and empty usage. A missing UI or failed check fails the run.

Each run has its own Compose project and ignored fixture directory. Cleanup runs
on success and failure; Docker build caches are reusable. After an ungraceful
host shutdown, identify the printed project name and remove only that project's
containers, networks, volumes, images and matching `e2e/.run-<project>` directory.

## Deployment and recovery drill

Run `python e2e/release.py` from the checkout root with the same prerequisites.
This starts two isolated projects using the production, storage, TLS and egress overlays.
The drill overlay supplies only synthetic systems and certificates, closes all
networks to outbound traffic and removes published ports. Both backends reach
the test authority only via a TLS pass-through relay. The drill verifies an
approved name reaches the expected certificate and other names are refused
before certificate exchange. The client verifies
the gateway certificate, rejected requests, request size and rate limits, then
checks a signed multi-repository AI review, graph, diff, usage and second-user
denial. The runner quiesces writes, exports only reviews, usage and artifacts,
restores them to fresh volumes with new database credentials, and reopens the
same review without resubmission. Dumps stay in memory and are small by design.
Never run this test harness with live data. It is not a backup utility.
