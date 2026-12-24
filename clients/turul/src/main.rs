use std::{
    error::Error,
    io::{self, IsTerminal, Read},
    process::ExitCode,
};

use clap::{CommandFactory, Parser, Subcommand};
use turul_sdk::Server;

mod request;
mod tui;
mod ui;
use request::Request;

type Result<T> = std::result::Result<T, Box<dyn Error>>;

#[derive(Parser)]
#[command(
    version,
    about = "Review code with Turul. Run without arguments for the terminal UI.",
    after_help = "Set TURUL_URL to your server and run turul login, or set TURUL_TOKEN."
)]
struct Cli {
    #[command(subcommand)]
    command: Option<Command>,
}

#[derive(Subcommand)]
enum Command {
    /// Read a bearer token from piped stdin and save it in the OS keyring.
    Login,
    #[command(flatten)]
    Api(Request),
}

fn run() -> Result<()> {
    match Cli::parse().command {
        None if io::stdin().is_terminal() && io::stdout().is_terminal() => tui::run()?,
        None => Cli::command().print_help()?,
        Some(Command::Login) => {
            if io::stdin().is_terminal() {
                return Err("pipe a Turul token to stdin to avoid echoing it".into());
            }
            let server = Server::from_env()?;
            let token = io::read_to_string(io::stdin().take(16_385))?;
            if token.len() > 16_384 {
                return Err("token too long".into());
            }
            let user = server.login(token.trim_end_matches(['\r', '\n']))?;
            println!("{}", serde_json::to_string_pretty(&user)?);
        }
        Some(Command::Api(request)) => {
            println!("{}", serde_json::to_string_pretty(&request.execute()?)?);
        }
    }
    Ok(())
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("turul: {error}");
            ExitCode::FAILURE
        }
    }
}
