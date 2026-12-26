# Turul

Turul reviews code changes with the context a reviewer would want: the related
repositories, the messages and HTTP calls between services, the ticket, the last
builds and releases, the cluster, and what production reports. You run it yourself.

- **It reads as you.** Everyone links their own accounts, so a review never sees more
  than the person who asked for it. There is no shared service account.
- **Findings carry evidence.** Every claim names the lines it rests on and is checked
  against them. What could not be read is shown as a gap and not as a clean result.
- **Personal data stays out of prompts.** Text is replaced by typed tokens before a
  model sees it, and only that sealed form can be sent.
- **Context lives in Git.** Repositories, providers, profiles and rules are YAML files
  in a directory that a team shares. A backend developer and an operator can use
  different profiles of the same directory.
- **Costs are counted and nothing more.** They never change what a review does.

| Purpose | Systems |
| --- | --- |
| Code | GitHub, GitLab, Azure Repos, Perforce, uncommitted Git changes |
| Tickets and documents | Jira, Azure Boards, Notion, Markdown in a repository |
| Mail | Microsoft 365, Gmail, any server with IMAP |
| Builds and releases | Azure Pipelines, TeamCity, Octopus Deploy, Helm |
| Runtime | AWS, Azure, Google Cloud, Kubernetes, Prometheus, Azure Data Explorer |
| Languages | C#, TypeScript, JavaScript, Python, Go, Java |
| Models | Anthropic and GitHub Copilot, through their SDKs |

**State:** everything runs and is tested against simulated systems. No live tenant and
no paid model has been used yet, so try it with an account that has little access
first. [ARCHITECTURE.md](ARCHITECTURE.md#what-exists) lists what is not built.

## Try it

The lab runs the whole system on your computer with invented people, repositories,
systems and models. It needs Python 3.12 or later, Rust and a running Docker.

```sh
python -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"     # Windows: .venv\Scripts\python
cargo install --locked --path clients/cli
.venv/bin/python -m lab up
```

If `cargo install` reports that `dlltool.exe` was not found, see what the Windows
toolchains need in [clients/README.md](clients/README.md#install).

The lab prints the two variables to set in another terminal, and what to type where a
system offers no sign-in. There, sign in as `alice` and ask for a review:

```sh
turul login
turul accounts link
turul review 102 --profile backend
turul                                           # the terminal interface
```

Linking asks once for each system. To skip that, let `python -m lab check` link everything
for alice; it also reviews three changes. `python -m lab control --help` shows how to make
the simulated systems fail, and `python -m lab down` removes everything.

## Use it

| To | Run |
| --- | --- |
| Ask a question | `turul ask --profile company "Why may only staff cancel an order?"` |
| Look something up without a model | `turul search refund deadline --profile company` |
| Review a change | `turul review 102 --profile backend` |
| Review what you have not committed | `turul review --uncommitted` |
| Stop a pipeline on serious findings | `turul review 102 --fail-on high` |
| See everything interactively | `turul`, or `turul-desktop` from `clients/desktop` |
| Give a coding agent the context of its task | `turul mcp` |

[clients/README.md](clients/README.md) has the details.

## Read more

- [OPERATIONS.md](OPERATIONS.md): install, update, back up and look after a server
- [ARCHITECTURE.md](ARCHITECTURE.md): how it works and what is missing
- [DECISIONS.md](DECISIONS.md): what was decided and why
- [AGENTS.md](AGENTS.md): how to work on the code
