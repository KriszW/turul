# Turul

Turul collects what a company knows about its software and its business, and gives it to
people and to language models. It reads repositories, tickets, documents, mail, builds,
clouds, logs and telemetry. You run it yourself.

- **Ask anything.** "Why may only staff cancel an order?" gets an answer in which every
  statement names its source. What no source says is answered with "not found".
- **Give coding agents the context of their task.** Through MCP, an agent gets the ticket,
  the rules, the code in every repository and the history that belong to its task.
- **See what a change breaks before it is deployed,** in all repositories and without a
  model.

It keeps to these rules:

- **It reads as you, and only reads.** Everyone links their own accounts, so nobody sees
  more through Turul than without it. There is no shared service account.
- **Personal data is replaced before a model sees anything.** Whole logs, tickets and mails
  can go to a model, but only after a tokenizer has replaced names and addresses and removed
  secrets. You can see exactly what was sent. The tokenizer can miss something, so a system
  can also be kept away from models completely.
- **Gaps are shown.** What could not be read is named and never passed over.
- **Definitions live in Git.** Systems, profiles and models are YAML files in a directory
  that a team shares. A developer and an operator can use different profiles of it.
- **Costs are counted and nothing more.** They never change what Turul does.

| Purpose | Systems |
| --- | --- |
| Code | GitHub, GitLab, Azure Repos, Perforce, local Git |
| Tickets and documents | Jira, Azure Boards, Notion, Markdown in a repository |
| Mail | Microsoft 365, Gmail, any server with IMAP |
| Builds and releases | Azure Pipelines, TeamCity, Octopus Deploy, Helm |
| Runtime | AWS, Azure, Google Cloud, Kubernetes, Prometheus, Azure Data Explorer |
| Languages | C#, TypeScript, JavaScript, Python, Go, Java |
| Models | Anthropic and GitHub Copilot, through their SDKs |

**State:** everything runs and is tested against simulated systems. Only Perforce was also
tested against a real server. No live tenant and no paid model has been used yet, so nobody
knows how good the answers of a real model are. Try it with an account that has little
access first. [ARCHITECTURE.md](ARCHITECTURE.md#what-exists) lists what is not built.

## Try it

The lab runs the whole system on your computer with an invented company: its people,
repositories, tickets, mails, logs and models. It needs Python 3.12 or later, Rust and a
running Docker.

```sh
python -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"     # Windows: .venv\Scripts\python
cargo install --locked --path clients/cli
.venv/bin/python -m lab up
```

If `cargo install` reports that `dlltool.exe` was not found, see what the Windows
toolchains need in [clients/README.md](clients/README.md#install).

The lab prints the two variables to set in another terminal, and what to type where a
system offers no sign-in. There, sign in as `alice`:

```sh
turul login
turul accounts link
turul ask --profile company "Why may only staff cancel an order?"
turul impact 102 --profile backend
turul                                           # the terminal interface
```

Linking asks once for each system. To skip that, let `python -m lab check` link everything
for alice; it also asks a few questions. `python -m lab control --help` shows how to make
the simulated systems fail, and `python -m lab down` removes everything.

The model of the lab is a program with simple rules. It shows how Turul works, not how well
a real model answers.

## Use it

| To | Run |
| --- | --- |
| Ask a question | `turul ask --profile company "Why may only staff cancel an order?"` |
| Look something up without a model | `turul search refund deadline --profile company` |
| Read logs and telemetry | `turul rows requests --filter Status=500 --since 2h` |
| See what a change breaks | `turul impact 102 --profile backend` |
| Check your own work before you push it | `turul impact --uncommitted` |
| Stop a pipeline when a change breaks something | `turul impact 102 --fail-on high` |
| Ask and look things up in a terminal | `turul` |
| The same as a chat in a window | `turul-desktop` from `clients/desktop` |
| Give a coding agent the context of its task | `turul mcp` |

[clients/README.md](clients/README.md) has the details.

## Read more

- [OPERATIONS.md](OPERATIONS.md): install, update, back up and look after a server
- [ARCHITECTURE.md](ARCHITECTURE.md): how it works and what is missing
- [DECISIONS.md](DECISIONS.md): what was decided and why
- [AGENTS.md](AGENTS.md): how to work on the code
