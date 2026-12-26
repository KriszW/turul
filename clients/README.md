# Turul clients

| Program | For |
| --- | --- |
| `turul` | The command line, the terminal interface and the MCP server for coding agents |
| `turul-desktop` | Questions, lookups and accounts in a window |

Both use one library, `sdk`, which is the only code that talks to the server.

## Install

```sh
cargo install --locked --path clients/cli
cargo install --locked --path clients/desktop
```

This needs Rust 1.93 or later and, depending on the system:

- **Windows:** the MSVC toolchain works as it is. The `windows-gnu` toolchain also needs
  the GNU `dlltool` and `as` on `PATH`, for example from MSYS2 or WinLibs. Programs that
  were linked with the `dlltool` of LLVM crash when they start.
- **Linux:** a running keyring that offers the Secret Service, such as GNOME Keyring or
  KWallet. The desktop application also needs OpenGL and X11 or Wayland.

## Configure

| Variable | Option | Meaning |
| --- | --- | --- |
| `TURUL_SERVER` | `--server` | The address of the server, such as `https://turul.example.com` |
| `TURUL_CA_FILE` | `--ca-file` | A PEM file with your own certificate authorities. Only these are then accepted for the server |
| `TURUL_KEYRING_SERVICE` | | Another name for the entries in the keyring, to keep two sign-ins for one server apart |

The address must be HTTPS. Plain HTTP works only for this computer. Redirects are never
followed, and a token is only sent to the address it was made for.

`turul-desktop` asks for the address when none is given and remembers it. Sign-ins are
kept in the keyring of the system and nowhere else.

## Start

```sh
turul login                              # shows an address and a code; --open opens the page
turul accounts link                      # links every account you have not linked yet
turul ask --profile company "Why may only staff cancel an order?"
```

Accounts that share a sign-in page need only one sign-in. Most pages ask for the code that
is shown and can be opened on any device.

Google offers no codes. The address then starts with `http://127.0.0.1:` and has to be
opened on the computer where the client runs, because the answer comes back to it. If that
computer has no browser, forward the port that is shown, and open the same address on yours:

```sh
ssh -L 50123:127.0.0.1:50123 you@the-computer
```

The other accounts need a credential that you type. It is not shown, and it is never an
argument:

```sh
turul accounts link personal
aws configure export-credentials | turul accounts link aws
echo "$TOKEN" | turul accounts link personal --kind bearer
```

Without a terminal, name one such account and give one value per line.

## Commands

| Command | Does |
| --- | --- |
| `turul` | Opens the terminal interface. Without a terminal it prints the help |
| `login`, `logout`, `whoami`, `status` | Sign in and out, show who you are, check the server |
| `profiles` | Lists the profiles you may use |
| `accounts`, `accounts link\|unlink\|check [NAMES]` | Lists, links, unlinks and tests accounts |
| `ask QUESTION` | Asks a question and waits for the answer |
| `questions` | Lists your questions |
| `answer [QUESTION]` | Shows an answer again; `--shown` adds everything the model was shown |
| `sent [QUESTION]` | Prints exactly what a model was sent |
| `search WORDS`, `files PATTERN`, `related NAME`, `history WORDS`, `state [WORDS]`, `rows TABLE` | Look something up without a model |
| `open REFERENCE` | Reads one file, ticket, change, commit, build or mail, or a source of an answer |
| `impact [CHANGE]` | Compares a change and shows what it breaks in every repository |
| `sources` | Lists the systems and tables that can be read |
| `context TASK` | Prints what a coding agent has to know for a task |
| `cancel QUESTION` | Stops a question |
| `usage [QUESTION]` | Shows models and estimated costs, for information |
| `mcp` | Serves the context of its tasks to a coding agent |

`turul COMMAND --help` lists all options. A question is named by its ID, by the first
characters of it, or by `latest`, which is the default except for `cancel`.

### Ask a question

```sh
turul ask --profile company "Why are orders timing out since yesterday?"
turul ask --follow latest "How do we stop that?"
turul ask --with SHOP-12 "Who decided this, and why?"
turul ask --profile company < question.txt
```

Turul reads as you, in every system of the profile, and each statement of the answer names
its sources. `turul open e1` opens one of the latest answer, and `--of ID` one of another.

- **Not found** is a normal answer. It means that no source says it.
- A **gap** is something Turul should have read and could not, such as a system that was
  down. The answer may be different without it.
- An answer is **withheld** when you no longer have access to everything it was made from.

A model never sees personal data, only tokens such as `<person:1>`. The answer is shown with
the names, which are read again from their sources with your access. `--no-names` leaves the
tokens in, and `--shown` and `sent` always do, because that is what the model saw.

When the waiting ends, with Ctrl-C or `--timeout`, the question goes on, and `--no-wait`
does not wait at all. Use `answer --wait` to wait again and `cancel` to stop it.
`--submission-key` names a request, so that a script can repeat it without asking twice.

### Look something up

```sh
turul search refund deadline --since 2026-01-31
turul open docs/ordering.md --source orders --lines 10-40
turul history --file src/OrdersController.cs
turul rows requests --filter Status=500 --since 2h --group Operation
turul context SHOP-12 --most 20000
```

These need no model. `--source` limits them to one system, and can be repeated. Times are a
day, a full time, or how long ago, such as `45m`, `2h`, `3d` or `4w`. Without times, `rows`
reads the last 24 hours.

What they print is for people and has real names and addresses. **Do not give it to a coding
agent.** Use `turul context` or `turul mcp` for that, where personal data stays hidden.

### See what a change breaks

```sh
turul impact 102 --profile backend
turul impact 101 --source orders --with "7 in shipping"
turul impact my-branch --base release-2 --lines
turul impact --uncommitted
turul impact 102 --fail-on high
```

This needs no model either. Fixed rules compare both versions and look for users of what
changed in every repository of the profile. Each problem names its place, how severe it is,
and whether it is `proven` by the code or only `indicated`.

`--with` adds a change that is deployed together with this one. `--source` says in which
repository the change is. `--lines` also shows the changed lines.

`--uncommitted` compares your files with the newest commit of the branch that a remote
has. So commits you have not pushed are included, and new files unless Git ignores them.
What is sent is listed, and the server does not keep it. Binary files, symbolic links,
submodules and files over 1,000,000 bytes are not sent, and the list names them with the
reason. At most 300 files with 5,000,000 characters in total can be sent.

**No problems does not mean that the change is right**, only that no rule found one. A
repository that could not be read is a gap. Gaps do not change the exit code, so a script
has to look at `gaps` in the output of `--json`. When nothing was compared at all,
`--fail-on` ends with 1.

### Use it in scripts

Every command that reads takes `--json`. Results go to standard output. Notes, progress and
errors go to standard error, where `--json` makes an error look like this:

```json
{"error": {"kind": "not_signed_in", "code": "unauthenticated", "message": "...", "hint": "..."}}
```

| Exit code | Meaning |
| --- | --- |
| 0 | It worked |
| 1 | Something else went wrong, such as an unknown question |
| 2 | The command or its values are wrong |
| 3 | You are not signed in |
| 4 | You may not do this, an account is not linked, or an answer is withheld |
| 5 | The server cannot be reached, or waiting took too long |
| 6 | The question failed, was interrupted or was cancelled |
| 7 | `impact` found something of the severity of `--fail-on` or worse |

These numbers do not change. "Not found" and an answer with gaps are 0. Without `--fail-on`,
what `impact` finds does not change the exit code.

## Terminal interface

`turul` without a command opens on a field for your question, with your earlier questions
below it. Everything works with the keyboard, from 80 columns and 24 rows. The last line
shows the most important keys and `?` shows all of them. `Ctrl-C` always quits.

| Where | Keys |
| --- | --- |
| Everywhere | `Ctrl-F` look something up, `Ctrl-O` accounts, `Esc` back, `PgUp PgDn` scroll |
| Asking | `Enter` asks, or opens the chosen question when the field is empty; `↑ ↓` choose; `Ctrl-J` new line; `Tab` other profile; `Ctrl-L` link what the profile needs; `Ctrl-X` stop; `Ctrl-U` clear; `Ctrl-R` refresh |
| A question | `1`-`4` or `Tab` for its parts, `f` ask further, `e` change it and ask again, `← →` through the conversation, `x` stop, `r` refresh |
| Its answer | `↑ ↓` choose a source, `Enter` opens it, `t` names or tokens |
| What was sent | `n p` request |
| Looking up | `Enter` looks it up, `Tab` next field, `← →` choose, `Ctrl-U` clear, `Ctrl-R` read the sources again, `Ctrl-L` link accounts |
| What was found | `↑ ↓` choose, `Enter` opens it, `m` lines after these, `w` whole file, `← →` sideways in a table |
| Accounts | `Enter` link, `m` link all missing, `t` type a credential, `c` check, `C` check all, `u` unlink, `r` refresh, `o` sign out, `q` quit |
| Typed credential | `Enter` next value, `Ctrl-T` other kind, `Esc` stop |

A question has four parts: its **answer**, everything that was **shown** to the model, what
was **sent** in each request, word for word, and the **usage**. The answer has the original
names, and `t` shows the tokens that the model wrote. The other parts always have tokens.

## Desktop application

`turul-desktop` takes the same variables and options and works like the chat windows of
coding agents:

- **Left:** your conversations by day, with what became of each. `Ctrl+K` searches them,
  and runs every command of the application.
- **Middle:** one conversation. While Turul works, you see what it looks up, step by step.
  The steps fold away when the answer is there. Every statement carries its sources, and
  what is not known or could not be read is said separately.
- **Right:** whatever you opened: a source, a lookup of your own, or how an answer came to
  be, with everything that was shown and sent to the model and what it used.

The field at the bottom is always ready: typing anywhere goes there. `/` in it looks
something up without a model, such as `/search refund deadline`, and "Ask about this" on
anything you found brings it along to the next question. An answer appears as a whole and
not word by word, because statements without a source are taken out first.

Answers show names. The button above the conversation shows the tokens that the model wrote
instead. What was shown and sent always has tokens. Addresses are shown for copying and are
never opened, except the page of a sign-in when you press its button.

Everything works with the keyboard alone:

| Where | Keys |
| --- | --- |
| Everywhere | `Ctrl+N` new question, `Ctrl+K` search and commands, `Ctrl+B` show or hide the conversations, `Ctrl+1 2 3` conversation, look up, accounts, `Ctrl+,` settings, `Ctrl+/` all shortcuts, `F5` read again, `Ctrl+Q` quit |
| Asking | `Enter` asks, `Shift+Enter` new line, `?` in an empty field changes the last question, `/` looks something up |
| A conversation | `Alt+? ?` question before or after, `Ctrl+PageUp PageDown` conversation before or after, `PageUp PageDown` scroll, `Ctrl+Shift+C` copies the last answer |
| Going back | `Esc` closes what was opened last, and then asks whether to stop a running question |
| Confirming | `Y`, `N` |

On macOS, `Cmd` takes the place of `Ctrl`.

Colours, size, whether steps stay unfolded and whether anything moves are in the settings.
They are kept in `window.json` in the folder `turul` of `%LOCALAPPDATA%`,
`~/Library/Application Support` or `~/.local/state`. Below 720 points of width the conversations move into a drawer, and
what you open covers the conversation instead of standing beside it. The window calls for
your attention when an answer arrives while you work in another one.

The fonts Inter and JetBrains Mono and the icons of Lucide are part of the program. Their
licences are in `desktop/assets`.

## Coding agents

`turul mcp` is an MCP server over standard input and output. It uses the sign-in of
`turul login` and gives an agent what the company knows, without changing anything:

| Tool | Gives |
| --- | --- |
| `task_context` | The best evidence for a ticket or a described task. Agents start here. |
| `search` | What tickets, documents, mails, changes and code say about something |
| `files` | Files by a part of their path |
| `open` | A thing by its id (`e7`), ticket key, path, commit or change |
| `related` | What uses a type, message, endpoint or table, in every repository |
| `impact` | What a change breaks, or the work of the agent that is not pushed yet |
| `history` | The changes of a file, and what was said about them |
| `state` | What is deployed and running, and what failed |
| `rows` | Logs and telemetry, with conditions and a time range |
| `sources` | The systems and tables that can be read |

Most agents take a configuration like this one:

```json
{
  "mcpServers": {
    "turul": {
      "command": "turul",
      "args": ["mcp", "--profile", "company"],
      "env": {
        "TURUL_SERVER": "https://turul.example.com",
        "TURUL_CA_FILE": "/path/to/ca.pem"
      }
    }
  }
}
```

`--profile` is only needed if you may use several profiles.

Without a change, `impact` compares the work that is not pushed in the directory where
`turul mcp` was started. `--repo DIRECTORY` names another one. The agent cannot choose it.

The agent reads as you, so it never sees more than you do and loses access when you do.
Personal data arrives as tokens such as `<person:3>`. The agent can use a token in its next
lookup, but cannot learn who it is. Systems with `models: false` are left out.

Reading everything for the first time can take minutes. After 50 seconds a tool answers that
Turul is still reading, and the same call later continues. When you are signed out, the tools
say so and work again after `turul login`.

## Develop

| Directory | Contains |
| --- | --- |
| `sdk` | Models, sign-in, keyring, server calls, local Git, and the shared texts and state of the interfaces |
| `cli` | `turul`: commands, `src/tui`, `src/mcp.rs` |
| `desktop` | `turul-desktop` |
| `testkit` | A pretend server, a pseudo-terminal and the lab, for tests only |
| `openapi.json` | What the server offers. The tests in `sdk/src/contract.rs` fail when the models differ |

```sh
cargo fmt --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --locked
```

The tests start their own server and use their own keyring entries, which they delete.
Without a keyring, most tests of the programs are shown as ignored. Outside Windows, the
test of the keyring itself always is. With an unlocked keyring, run it with
`cargo test -p turul-sdk --locked --lib -- --ignored`.

The journeys through the real server are ignored unless a [lab](../README.md#try-it) is
running and named. They take about 20 minutes:

```sh
TURUL_TEST_LAB_URL=https://127.0.0.1:9444 cargo test --workspace --locked
```

- They need the keyring, and Python with the `mcp` package from `.venv` or the `PATH`.
- They reset the simulated systems, change `grants.yaml` for a moment, and link and
  unlink the accounts of alice, bob and eve. Do not use that lab for anything else
  meanwhile.
- `TURUL_TEST_LAB_STATE` names the directory of a lab that is not in `lab/.state`.
