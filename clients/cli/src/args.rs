//! The command line.

use std::path::PathBuf;
use std::time::Duration;

use clap::builder::{OsStringValueParser, TypedValueParser};
use clap::{Args, Parser, Subcommand, ValueEnum};
use jiff::Timestamp;
use turul_sdk::error::Result;
use turul_sdk::models::{CredentialKind, Severity};
use turul_sdk::requests::NewSelection;
use turul_sdk::server::{CA_VARIABLE, SERVER_VARIABLE};
use turul_sdk::{Error, ReviewName};

const CODES: &str = "\
Exit codes:
  0  it worked
  1  something else went wrong
  2  the command or its values are wrong
  3  you are not signed in
  4  you may not do this, or an account is not linked
  5  the server cannot be reached, or waiting took too long
  6  the review failed, was interrupted or was cancelled
  7  the review has findings (only with --fail-on)";

/// Asks a Turul server to review changes and shows what it found.
///
/// Without a command it opens the terminal interface.
#[derive(Debug, Parser)]
#[command(name = "turul", version, after_help = CODES, max_term_width = 100)]
pub struct Arguments {
    /// The address of the Turul server.
    #[arg(long, global = true, env = SERVER_VARIABLE, value_name = "URL")]
    pub server: Option<String>,

    /// The certificates that vouch for the server, when it uses a private authority.
    #[arg(long, global = true, env = CA_VARIABLE, value_name = "FILE",
        value_parser = OsStringValueParser::new().map(PathBuf::from))]
    pub ca_file: Option<PathBuf>,

    /// Print JSON for programs. Failures are JSON on standard error.
    #[arg(long, global = true)]
    pub json: bool,

    #[command(subcommand)]
    pub command: Option<Command>,
}

#[derive(Debug, Subcommand)]
pub enum Command {
    /// Sign in to the server.
    Login {
        /// Also open the sign-in page in a browser.
        #[arg(long)]
        open: bool,
    },
    /// Forget the sign-in for the server.
    Logout,
    /// Show who you are to the server.
    Whoami,
    /// Show whether the server works and whether you are signed in.
    Status,
    /// List the profiles you can use.
    Profiles,
    /// List, link or unlink the accounts that reviews read with.
    #[command(args_conflicts_with_subcommands = true)]
    Accounts {
        #[command(subcommand)]
        action: Option<AccountAction>,
    },
    /// Ask for a review and wait for its result.
    Review(ReviewArguments),
    /// List your reviews, newest first.
    Reviews {
        /// How many to list, at most 100.
        #[arg(long, default_value_t = 20, value_parser = clap::value_parser!(u16).range(1..=100))]
        limit: u16,
        /// Continue an earlier list from its cursor.
        #[arg(long, value_name = "CURSOR")]
        before: Option<String>,
    },
    /// Show a review with its findings and what was not covered.
    Show {
        #[command(flatten)]
        review: Which,
        /// Also show claims that were refuted.
        #[arg(long)]
        all: bool,
        /// Wait until the review has finished.
        #[arg(long)]
        wait: bool,
        #[command(flatten)]
        judging: Judging,
    },
    /// Stop a review.
    Cancel {
        /// The ID, its first characters or "latest".
        #[arg(value_parser = ReviewName::parse)]
        review: ReviewName,
    },
    /// Show the tickets, builds, releases and telemetry a review looked at.
    Context {
        #[command(flatten)]
        review: Which,
    },
    /// Show the compared files.
    Diff {
        #[command(flatten)]
        review: Which,
        /// The file. Without it, the server picks one with findings.
        path: Option<String>,
        /// The repository, by its name in Turul. Without it, the primary one.
        #[arg(long)]
        source: Option<String>,
    },
    /// Show what the change is related to.
    Graph {
        #[command(flatten)]
        review: Which,
        /// Show what surrounds this node ID instead.
        #[arg(long, value_name = "NODE")]
        focus: Option<String>,
        /// How many steps to follow.
        #[arg(long, value_parser = clap::value_parser!(u8).range(1..=6))]
        depth: Option<u8>,
    },
    /// Print the evidence that coding agents may see. It is always JSON.
    Evidence {
        #[command(flatten)]
        review: Which,
    },
    /// Show which models were used. Costs are estimates for information.
    Usage {
        /// Only for this review.
        #[arg(value_parser = ReviewName::parse)]
        review: Option<ReviewName>,
        /// How many calls to list.
        #[arg(long, default_value_t = 100, value_parser = clap::value_parser!(u16).range(1..=1000))]
        limit: u16,
    },
    /// Serve review evidence to a coding agent over standard input and output.
    Mcp,
}

#[derive(Debug, Args)]
pub struct Which {
    /// The ID, its first characters or "latest".
    #[arg(default_value = "latest", value_parser = ReviewName::parse)]
    pub review: ReviewName,
}

#[derive(Debug, Subcommand)]
pub enum AccountAction {
    /// List the accounts and whether they are linked.
    List,
    /// Link accounts. Without names, every missing one.
    ///
    /// Accounts that need a typed credential ask for it without showing it. Without a
    /// terminal it is read from standard input, one line for each value.
    Link {
        names: Vec<String>,
        /// The kind of credential to type, when an account accepts several.
        #[arg(long, value_enum, requires = "names")]
        kind: Option<Kind>,
        /// When the typed credential ends, such as 2026-01-31T12:00:00Z.
        #[arg(long, value_name = "TIME", requires = "names")]
        expires_at: Option<Timestamp>,
        /// Also open sign-in pages in a browser.
        #[arg(long)]
        open: bool,
    },
    /// Delete the stored credentials of accounts.
    Unlink {
        #[arg(required = true)]
        names: Vec<String>,
    },
    /// Ask the providers whether linked accounts still work. Without names, all of them.
    Check { names: Vec<String> },
}

#[derive(Clone, Copy, Debug, ValueEnum)]
pub enum Kind {
    Bearer,
    Basic,
    Aws,
}

impl From<Kind> for CredentialKind {
    fn from(kind: Kind) -> Self {
        match kind {
            Kind::Bearer => Self::Bearer,
            Kind::Basic => Self::Basic,
            Kind::Aws => Self::Aws,
        }
    }
}

#[derive(Debug, Args)]
#[command(after_help = "\
Examples:
  turul review 102 --profile backend
  turul review --base main --head my-branch --ticket PAY-12
  turul review --uncommitted")]
pub struct ReviewArguments {
    /// A change number, or two revisions as BASE..HEAD.
    #[arg(value_name = "CHANGE", value_parser = NewSelection::parse, conflicts_with_all = ["base", "head"])]
    pub change: Option<NewSelection>,
    /// The profile. It can be left out when there is only one.
    #[arg(long, short)]
    pub profile: Option<String>,
    /// The revision to compare with.
    #[arg(long, value_name = "REVISION")]
    pub base: Option<String>,
    /// The revision to review.
    #[arg(long, value_name = "REVISION")]
    pub head: Option<String>,
    /// Add the uncommitted and unpushed work of the local Git repository.
    #[arg(long, short, visible_alias = "pending")]
    pub uncommitted: bool,
    /// The local repository, when it is not the current directory.
    #[arg(long, value_name = "DIRECTORY", requires = "uncommitted")]
    pub repo: Option<PathBuf>,
    /// A ticket the change belongs to. Can be repeated.
    #[arg(long = "ticket", short, value_name = "KEY")]
    pub tickets: Vec<String>,
    /// Compare a related repository at NAME=CHANGE, NAME=REVISION or NAME=BASE..HEAD.
    #[arg(long, value_name = "NAME=REVISION", value_parser = related)]
    pub related: Vec<(String, NewSelection)>,
    /// Return as soon as the review has been accepted.
    #[arg(long, conflicts_with_all = ["fail_on", "timeout"])]
    pub no_wait: bool,
    #[command(flatten)]
    pub judging: Judging,
    /// Name this request, so that repeating it does not start a second review.
    #[arg(long, value_name = "KEY")]
    pub submission_key: Option<String>,
}

#[derive(Debug, Args)]
pub struct Judging {
    /// Exit with 7 when there is a finding of this severity or worse.
    #[arg(long, value_enum, value_name = "SEVERITY")]
    pub fail_on: Option<Level>,
    /// Stop waiting after this time, such as 90s, 10m or 1h. The review goes on.
    #[arg(long, value_name = "TIME", value_parser = duration)]
    pub timeout: Option<Duration>,
}

#[derive(Clone, Copy, Debug, ValueEnum)]
pub enum Level {
    Low,
    Medium,
    High,
    Critical,
}

impl From<Level> for Severity {
    fn from(level: Level) -> Self {
        match level {
            Level::Low => Self::Low,
            Level::Medium => Self::Medium,
            Level::High => Self::High,
            Level::Critical => Self::Critical,
        }
    }
}

fn related(text: &str) -> Result<(String, NewSelection)> {
    let (name, selection) = text
        .split_once('=')
        .ok_or_else(|| Error::invalid("write it as NAME=REVISION"))?;
    Ok((name.into(), NewSelection::parse(selection)?))
}

fn duration(text: &str) -> Result<Duration> {
    let digits = text.trim_end_matches(|c: char| !c.is_ascii_digit());
    let unit = match &text[digits.len()..] {
        "" | "s" => Some(1),
        "m" => Some(60),
        "h" => Some(3600),
        _ => None,
    };
    let seconds = unit.and_then(|unit| digits.parse::<u32>().ok()?.checked_mul(unit));
    match seconds {
        Some(seconds) if seconds > 0 => Ok(Duration::from_secs(seconds.into())),
        _ => Err(Error::invalid("write a time such as 90s, 10m or 1h")),
    }
}

#[cfg(test)]
mod tests {
    use clap::CommandFactory;

    use super::*;

    #[test]
    fn the_command_line_is_consistent() {
        Arguments::command().debug_assert();
        let names: Vec<_> = Arguments::command()
            .get_subcommands()
            .map(|command| command.get_name().to_owned())
            .collect();
        assert!(!names.contains(&"tui".to_owned()));
    }

    #[test]
    fn times_have_a_unit() {
        assert_eq!(duration("90").unwrap(), Duration::from_secs(90));
        assert_eq!(duration("10m").unwrap(), Duration::from_secs(600));
        assert_eq!(duration("1h").unwrap(), Duration::from_secs(3600));
        for wrong in ["", "0", "m", "-1s", "1d", "1.5h", "99999999h"] {
            assert!(duration(wrong).is_err(), "{wrong}");
        }
    }

    #[test]
    fn what_contradicts_itself_is_refused() {
        for wrong in [
            "review 102 --base main",
            "review 102 --no-wait --fail-on low",
            "review 0",
            "review --repo . 102",
            "review 102 --related storefront",
            "accounts link --kind aws",
            "accounts unlink",
            "cancel",
            "tui",
            "reviews --limit 101",
            "graph latest --depth 7",
            "show ../me",
        ] {
            let words = std::iter::once("turul").chain(wrong.split(' '));
            assert!(Arguments::try_parse_from(words).is_err(), "{wrong}");
        }
    }
}
