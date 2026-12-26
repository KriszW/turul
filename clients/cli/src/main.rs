//! `turul`: Turul on the command line and in the terminal.

mod accounts;
mod args;
mod ask;
mod impact;
mod look;
mod mcp;
mod output;
mod tui;
mod usage;

use std::io::IsTerminal;
use std::process::ExitCode;
use std::sync::Arc;

use clap::{CommandFactory, Parser};
use turul_sdk::error::Result;
use turul_sdk::server::SERVER_VARIABLE;
use turul_sdk::{Client, Error, KeyringStore, Kind, Server};

use args::{AccountAction, Arguments, Command};

fn main() -> ExitCode {
    let arguments = Arguments::parse();
    let json = arguments.json;
    match run(arguments) {
        Ok(code) => ExitCode::from(code),
        Err(error) => {
            output::failure(&error, json);
            ExitCode::from(code(&error))
        }
    }
}

/// The documented exit codes. The verdicts are in `ask` and `impact`.
fn code(error: &Error) -> u8 {
    match error.kind {
        Kind::Invalid => 2,
        Kind::NotSignedIn => 3,
        Kind::Denied => 4,
        Kind::Unavailable => 5,
        Kind::NotFound
        | Kind::Conflict
        | Kind::Expired
        | Kind::Protocol
        | Kind::Stopped
        | Kind::Local => 1,
    }
}

fn connect(arguments: &Arguments) -> Result<Client> {
    let address = arguments.server.as_deref().unwrap_or_default().trim();
    if address.is_empty() {
        return Err(Error::invalid(format!(
            "no server is chosen; set {SERVER_VARIABLE} or use --server"
        )));
    }
    let ca_file = arguments.ca_file.as_deref();
    let ca_file = ca_file.filter(|path| !path.as_os_str().is_empty());
    let server = Server::new(address, ca_file)?;
    Ok(Client::new(server, Arc::new(KeyringStore::open()?)))
}

fn run(arguments: Arguments) -> Result<u8> {
    if arguments.command.is_none()
        && !(std::io::stdin().is_terminal() && std::io::stdout().is_terminal())
    {
        output::print(&Arguments::command().render_long_help().to_string())?;
        return Ok(0);
    }
    let client = connect(&arguments)?;
    let (client, json) = (&client, arguments.json);
    let Some(command) = arguments.command else {
        tui::run(client)?;
        return Ok(0);
    };
    match command {
        Command::Login { open } => accounts::login(client, open, json)?,
        Command::Logout => accounts::logout(client, json)?,
        Command::Whoami => accounts::whoami(client, json)?,
        Command::Status => accounts::status(client, json)?,
        Command::Profiles => accounts::profiles(client, json)?,
        Command::Accounts { action } => {
            accounts::accounts(client, action.unwrap_or(AccountAction::List), json)?;
        }
        Command::Ask(arguments) => return ask::ask(client, arguments, json),
        Command::Questions { limit, before } => {
            ask::list(client, limit, before.as_deref(), json)?;
        }
        Command::Answer(arguments) => return ask::answer(client, &arguments, json),
        Command::Sent { question, step } => ask::sent(client, &question, step, json)?,
        Command::Look(look) => look::look(client, look, json)?,
        Command::Impact(arguments) => return impact::impact(client, arguments, json),
        Command::Open(arguments) => look::open(client, arguments, json)?,
        Command::Sources { profile } => look::sources(client, profile, json)?,
        Command::Context(arguments) => look::context(client, arguments, json)?,
        Command::Cancel { question } => ask::cancel(client, &question, json)?,
        Command::Usage { question, limit } => {
            usage::usage(client, question.as_ref(), limit, json)?;
        }
        Command::Mcp { profile, repo } => {
            if std::io::stdin().is_terminal() {
                output::note("This speaks MCP with a coding agent. Press Ctrl-C to stop it.");
            }
            mcp::serve(client.clone(), profile, repo.unwrap_or_else(|| ".".into()))?;
        }
    }
    Ok(0)
}
