# Running Turul

For the person who installs and looks after a Turul server. The files are in
[deploy/](deploy), and [examples/](examples) has a context directory to start from.
[ARCHITECTURE.md](ARCHITECTURE.md) explains why things are the way they are.

The commands below are run by `tests/test_deploy.py` in real containers against
simulated systems, except where this page says "not tested".

## What you need

- A Linux machine with Docker and Compose. Windows and macOS are fine for trying it
  out, but only Linux confines the processes that parse source code.
- Memory: the API and one worker are limited to 4 GB together, and the databases come
  on top. 8 GB is a reasonable start, and each further worker can use up to 3 GB.
- An OpenID Connect issuer, such as Microsoft Entra ID or Keycloak.
- A host name and a certificate for it. A public name can use Let's Encrypt instead
  (the configuration is validated, but issuing a certificate is not tested).
- A key for each model that you pay for. Profiles without models work without one.

## Install

```sh
sh deploy/setup.sh       # creates deploy/secrets, deploy/config and deploy/.env
```

1. Put your definitions in `deploy/config/context`. Start from `examples/context` and
   remove what you do not use. The directory holds no secrets and belongs in Git.
2. Say who may use what in `deploy/config/grants.yaml`, see `examples/grants.yaml`.
3. Put each model key in a file of `deploy/secrets/models`, named like the model.
4. Put the certificate and its key in `deploy/secrets/tls`.
5. If people link Google accounts, put the client secret of each such provider in a file
   of `deploy/secrets/sign-ins`, named like the provider. See [Google](#google).
6. Everything in these three folders needs mode 444. `deploy/secrets` itself is closed to
   other users.
7. Fill in `deploy/.env`. Every setting is explained there.

Then, from the `deploy` folder:

```sh
docker compose run --rm check     # says what is wrong or missing, without any network
docker compose up -d
```

`check` lists every address that your definitions need and `TURUL_ALLOWED_ORIGINS` lacks.

### Signing in to Turul

Register two things with your issuer:

- An API whose access tokens are JWTs with `iss`, `aud`, `exp` and `sub`. Set its
  audience as `TURUL_OIDC_AUDIENCE`. Add a `groups` claim to grant by group.
- A public client with the device flow, as `TURUL_OIDC_CLIENT_ID`.

`TURUL_OIDC_ISSUER` must be exactly the `issuer` of the discovery document. If its
`jwks_uri` is on another host, allow that one too.

### Accounts for other systems

Turul reads every system as the person who asks. There is no shared account, so each
person links their own. Where a provider has a `sign_in` section, the client leads to the
system's own sign-in. With a `device_url` it shows a code that works on any device. With a
`page_url` the person has to open the page on the computer where the client runs.
Otherwise people paste a token that they created themselves.

| System | How people link it |
| --- | --- |
| GitHub | Sign-in through a GitHub App with device flow enabled. The app needs read access to contents and pull requests and must be installed on the repositories. |
| GitLab 17.1 or later | Sign-in through an application without a secret, scope `read_api`. |
| Azure Repos, Boards, Pipelines, Azure, Data Explorer | Sign-in with Microsoft Entra through a public client. The examples contain the scopes. |
| AWS | Temporary credentials from `aws configure export-credentials`. Permanent keys are refused. |
| Google Cloud | Sign-in on Google's page, see [Google](#google). A token from `gcloud auth print-access-token` works too, for an hour. |
| Kubernetes, Helm | Token for the cluster's API. |
| Perforce | User name and ticket from `p4 login -p`. |
| Jira, Notion, TeamCity, Octopus, Prometheus | Personal token or key. |
| Microsoft 365 mail | Sign-in with Microsoft Entra, with the delegated permission `Mail.Read` for people's own mail and `Mail.Read.Shared` for shared mailboxes. |
| Gmail | Sign-in on Google's page, see [Google](#google). |
| Other mail servers | User name and password over IMAP, or an app password where the server offers them. |

None of these sign-ins has been tested against the real services yet. Try each of them
with an account that has little access before you invite people.

### Google

Google allows neither mail nor cloud access with a code, so people sign in on its page.
`examples/context/providers` has a file for each, `newsletter.yaml` and `gcp.yaml`.

1. Create an OAuth client of the type **Desktop app** in a Google Cloud project. Enable
   the Gmail API or the Cloud Asset API there.
2. Put its client ID into the provider's file, with `needs_secret: true`.
3. Put its client secret into `deploy/secrets/sign-ins/NAME`, where `NAME` is the name of
   the provider. Two providers with one client need two files.

Google does not treat the secret of a desktop client as confidential. Turul hands it to
everybody who is signed in and may use the provider, because their own computer needs it.
Never use the secret of a web application here.

- **Google Cloud:** the only scope for listing resources, `cloud-platform`, allows
  everything that the person's roles allow. Turul only reads. `roles/cloudasset.viewer` and
  `roles/serviceusage.serviceUsageConsumer` are enough for it.
- **Sign-ins that end:** after 7 days while the consent screen is for external users and in
  "Testing", after six months without use, after a new password if mail is included, and
  after the session length that an administrator set for Google Cloud. `turul accounts link`
  signs in again.

### Mail

Everybody searches the mailboxes that they can open themselves, and no mail is copied.
Never grant Turul an application permission that reads all mailboxes.

- **Microsoft 365** offers no IMAP with a password any more. Use `microsoft-mail`. One
  provider file is for people's own mail, and each shared mailbox needs another one.
- **Gmail:** Google restricts `gmail.readonly`. An application needs their verification
  unless only people of your own organization use it.
- **IMAP** needs TLS from the first byte, normally port 993. Allow it with its port, such
  as `https://imap.example.com:993`, although it is not a web address. List every folder
  to search, with the one for sent mail. A folder that somebody does not have is skipped,
  and `turul accounts check` names it.

Turul reads the text of mails. Attachments are listed by name but not opened, and links and
pictures are left out. Junk, deleted mail and drafts are not searched; for IMAP this means
that you do not list those folders.

### Private certificate authorities

Put the authorities in `deploy/config/ca.pem` and set `TURUL_CA_FILE=/config/ca.pem`.
The file **replaces** the public ones, so add those that you still need.

### Perforce

Perforce does not speak HTTP and gets a relay of its own. Set `TURUL_WITH_PERFORCE=yes`
and `TURUL_PERFORCE=host:port` in `.env`, use `port: ssl:perforce:1666` in the provider,
and start with both files:

```sh
docker compose -f compose.yaml -f compose.perforce.yaml up -d --build
```

Perforce sometimes replaces its downloads. If the build reports another checksum,
compare it with the one Perforce publishes and update it in `deploy/Dockerfile`.

### Copilot

The Copilot SDK needs a local runtime, which `TURUL_WITH_COPILOT=yes` adds to the image.
Production also requires `TURUL_COPILOT_ISOLATED=true`. By setting it you confirm that
the worker runs in these containers or in something equally closed. The runtime is not
tested against the real service.

## Everyday tasks

| Task | What to do |
| --- | --- |
| Change definitions | Edit `config/context`, run `check`, then `docker compose restart api worker`. |
| Change grants | Edit `config/grants.yaml`. It is read for every decision, so it works at once. |
| Run more at once | Raise `TURUL_WORKER_JOBS` in `.env`, 4 by default, or `docker compose up -d --scale worker=3`. Comparing and searching large repositories needs the most memory. |
| Upgrade | Update the files, then `docker compose build` and `docker compose up -d`. The databases are migrated first. Make a backup before, because there is no way back to an older schema. |
| Replace the certificate | Replace the files in `secrets/tls`, then `docker compose restart gateway`. |

A worker that is stopped hands its questions back within 20 seconds, and another one starts
them again. If a model had already been asked, the question ends as "interrupted" instead,
because repeating it could cost money twice.

### When somebody leaves

1. Remove their grant. From then on they can see nothing.
2. `docker compose run --rm --no-deps api forget SUBJECT` removes their linked accounts
   and questions. `SUBJECT` is the `sub` claim, as in the grants.

Usage stays, under a hash instead of a name. What models were shown for their questions stays
in MongoDB until it expires, and nobody can open it any more.

### Rotate the key for linked accounts

```sh
sh setup.sh new-key
docker compose up -d --no-deps --force-recreate api worker
```

New and renewed accounts use the new key, and the old key still opens the others. If the
old key leaked, delete its line from `secrets/vault.key` and recreate both services
again. People then have to link the accounts that had not been renewed. Those still show
as linked until they are used.

## Backup and restore

Back up PostgreSQL first and MongoDB second, so that every answer in the backup has what
the model was shown. Use a Linux shell: redirecting in Windows PowerShell 5.1 damages binary
files.

```sh
docker compose exec -T postgres pg_dump -U postgres -Fc turul > turul.pg
docker compose exec -T mongo sh -c 'mongodump --quiet --uri "mongodb://root:$(cat /run/secrets/admin-password)@localhost/?authSource=admin" --db turul --archive --gzip' > turul.mongo
```

Keep `secrets/` and `config/` too, but **apart from the databases**. Without
`secrets/vault.key` the linked accounts are lost. With both, somebody can use them.

To restore into an empty installation with the same `secrets/` and `config/`:

```sh
docker compose up -d
docker compose stop api worker
docker compose exec -T postgres pg_restore -U postgres -d turul --clean --if-exists < turul.pg
docker compose exec -T mongo sh -c 'mongorestore --quiet --uri "mongodb://root:$(cat /run/secrets/admin-password)@localhost/?authSource=admin" --nsInclude "turul.*" --drop --archive --gzip' < turul.mongo
docker compose up -d
```

## Watching it

- `GET /health` answers while the API process runs. `GET /ready` also needs both
  databases and a worker that uses the same context, and returns 503 otherwise.
- `docker compose logs api worker` has one JSON object per line, with a fixed list of
  fields. Source text, names of people, addresses and upstream answers never appear.
- `docker compose logs egress` has a line for every connection, once it closes. A refused
  one means that an address is missing from `TURUL_ALLOWED_ORIGINS`, or that something
  tried to go where it should not.

| What you see | What it means |
| --- | --- |
| `/ready` says `"worker": false` | The worker is stopped, or it still uses the previous context. Restart both. |
| "is not in TURUL_ALLOWED_ORIGINS" | Add the address to `.env`, then `docker compose up -d`. |
| "link an account for ... first" | That person has not linked the system. |
| "sign in to ... again" | The system ended that person's sign-in. `turul accounts link` offers it again. |
| "the linked account was not accepted" | The system refuses a token or password that cannot renew itself. The person replaces it with `turul accounts link NAME`. |
| "did not renew the account" | The sign-in service failed or refused the client. Check `client_id` and `token_url` in the provider's file, and its secret in `secrets/sign-ins` if it needs one. The accounts are kept. |
| "the client secret for the sign-in of ... is needed" | Put it into `secrets/sign-ins`, in a file named like the provider, with mode 444. Then restart the API and the worker. |
| The browser cannot open `127.0.0.1` | The page was opened on another computer than the one where the client runs. The [client guide](clients/README.md#start) says how to do this over SSH. |
| "the source parser cannot be started" | The worker is out of memory or processes. |
| "the source keeps stopping the parser" | More than five files crashed or stalled the parser. Exclude them in the profile. |
| A gap says that a file "could not be parsed" | It is still searched, but links from and to it can be missing. |

## What is stored

| Where | What | How long |
| --- | --- | --- |
| PostgreSQL | Questions as people wrote them, and answers | `TURUL_RETENTION_DAYS`, 14 by default |
| PostgreSQL | **The full text of repository files and documents**, for searching, and what was parsed from them | Until no listing contained it for 30 days |
| PostgreSQL | Linked accounts, encrypted with `vault.key` | Until unlinked or forgotten. Expired ones that cannot renew themselves go after a day. |
| PostgreSQL | Usage of models, without names | Until you delete it |
| MongoDB | Everything a model was told for an answer, after the tokenizer. This has excerpts of tickets, mail, logs and telemetry. | `TURUL_RETENTION_DAYS` |

The index has source code and documents exactly as they are, including names in them, so
protect both databases like the repositories themselves. Encrypt the disk and the backups
if your rules for source code require it.

Tickets, mail, logs and telemetry are otherwise not stored. They are read again, with the
reader's own accounts, whenever somebody opens them. What the tokens of an answer stand for
is not stored either, only fingerprints that need `vault.key` (D74). The tokenizer can miss
a name, so what a model was told can have personal data in it.

Files that somebody compares before pushing them, with `turul impact --uncommitted`, are
only in the memory of the API while they are compared.

What coding agents were given is only in the memory of the API, too. It ends two hours after an
agent last asked, when the API restarts, and when the person changes their accounts. The agent
is told and starts again. Run one API process, as the Compose file does, because a second one
would not know the sessions of the first.

## Limits

| Limit | Value |
| --- | --- |
| Unfinished questions per person | 20 |
| Earlier answers that a question is told of | 3 |
| Requests to a model per question, and lookups per request | 8 and 6 |
| Lookups that one person can run at once, and everybody together | 6 and 24 |
| Time the API waits for a lookup before the client has to ask again | 25 seconds, the lookup goes on |
| Text that a coding agent is given at once | 40,000 characters, or 1,000 to 400,000 if it asks for that |
| Coding agents at work per person, and for everybody together | 20 and 500, then the one that was idle the longest ends |
| Size of an analysed file | 1 MB |
| Time to parse one file | 60 seconds |
| Uncommitted files per comparison | 300 files, 5 million characters |
| Access removed in another system | Noticed after at most a minute |

This setup is for one machine. It has no failover: if the machine is lost, restore the
backup on another one. Limiting requests per address and blocking other traffic to and
from the machine are up to your network.
