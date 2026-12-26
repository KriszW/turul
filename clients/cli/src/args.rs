//! The command line.

use std::path::PathBuf;
use std::time::Duration;

use clap::builder::{OsStringValueParser, TypedValueParser};
use clap::{Args, Parser, Subcommand, ValueEnum};
use jiff::civil::Date;
use jiff::{SignedDuration, Timestamp};
use turul_sdk::error::Result;
use turul_sdk::models::{CredentialKind, Operator, Severity, Tool};
use turul_sdk::requests::{NewCondition, NewLookup, NewSelection, is_evidence, related};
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
  6  the question or the review failed, was interrupted or was cancelled
  7  the review has findings (only with --fail-on)";

/// Answers questions about the company from its systems, and gives coding agents what they
/// have to know.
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
    /// List, link or unlink the accounts that Turul reads with.
    #[command(args_conflicts_with_subcommands = true)]
    Accounts {
        #[command(subcommand)]
        action: Option<AccountAction>,
    },
    /// Ask a question and wait for the answer.
    Ask(AskArguments),
    /// List your questions, newest first.
    Questions {
        /// How many to list, at most 100.
        #[arg(long, default_value_t = 20, value_parser = clap::value_parser!(u16).range(1..=100))]
        limit: u16,
        /// Continue an earlier list from its cursor.
        #[arg(long, value_name = "CURSOR")]
        before: Option<String>,
    },
    /// Show the answer to a question.
    Answer(AnswerArguments),
    /// Print what a model was sent for a question, exactly as it was sent.
    Sent {
        /// The question: its ID, the first characters of it or "latest".
        #[arg(default_value = "latest", value_parser = ReviewName::parse)]
        question: ReviewName,
        /// The number of the request. Without it, the last one, which has everything.
        #[arg(long, value_parser = clap::value_parser!(u64).range(1..))]
        step: Option<u64>,
    },
    #[command(flatten)]
    Look(Look),
    /// Read one thing: a file, ticket, change, commit, build, mail or a source of an answer.
    Open(OpenArguments),
    /// List the systems that can be asked, and their tables.
    Sources {
        /// The profile. It can be left out when there is only one.
        #[arg(long, short)]
        profile: Option<String>,
    },
    /// Print what a coding agent has to know for a task. Personal data stays hidden.
    Context(ContextArguments),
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
    /// Stop a question or a review.
    Cancel {
        /// The ID, its first characters or "latest".
        #[arg(value_parser = ReviewName::parse)]
        job: ReviewName,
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
    /// Print the evidence of a review that coding agents may see. It is always JSON.
    Evidence {
        #[command(flatten)]
        review: Which,
    },
    /// Show which models were used. Costs are estimates for information.
    Usage {
        /// Only for this question or review.
        #[arg(value_parser = ReviewName::parse)]
        job: Option<ReviewName>,
        /// How many calls to list.
        #[arg(long, default_value_t = 100, value_parser = clap::value_parser!(u16).range(1..=1000))]
        limit: u16,
    },
    /// Give a coding agent the context of its tasks, over standard input and output.
    Mcp {
        /// The profile. It can be left out when there is only one.
        #[arg(long, short)]
        profile: Option<String>,
    },
}

#[derive(Debug, Args)]
pub struct Which {
    /// The ID, its first characters or "latest".
    #[arg(default_value = "latest", value_parser = ReviewName::parse)]
    pub review: ReviewName,
}

#[derive(Debug, Args)]
#[command(after_help = "\
Examples:
  turul ask Why are orders timing out since yesterday?
  turul ask --follow latest \"How do we stop that?\"
  turul ask --with SHOP-12 \"Who decided this, and why?\"
  turul ask --profile company < question.txt")]
pub struct AskArguments {
    /// The question. Without it, it is read from standard input.
    pub words: Vec<String>,
    /// The profile. It can be left out when there is only one.
    #[arg(long, short)]
    pub profile: Option<String>,
    /// Go on from this answer: its ID, the first characters of it or "latest".
    #[arg(long, short, value_name = "QUESTION", value_parser = ReviewName::parse)]
    pub follow: Option<ReviewName>,
    /// Look at this first, such as a ticket or a file. Can be repeated.
    #[arg(long, short, value_name = "REFERENCE")]
    pub with: Vec<String>,
    /// Return as soon as the question has been accepted.
    #[arg(long, conflicts_with_all = ["timeout", "no_names"])]
    pub no_wait: bool,
    /// Stop waiting after this time, such as 90s, 10m or 1h. The question goes on.
    #[arg(long, value_name = "TIME", value_parser = duration)]
    pub timeout: Option<Duration>,
    /// Leave personal data hidden, as the model saw it.
    #[arg(long)]
    pub no_names: bool,
    /// Name this request, so that repeating it does not ask twice.
    #[arg(long, value_name = "KEY")]
    pub submission_key: Option<String>,
}

#[derive(Debug, Args)]
pub struct AnswerArguments {
    /// The question: its ID, the first characters of it or "latest".
    #[arg(default_value = "latest", value_parser = ReviewName::parse)]
    pub question: ReviewName,
    /// Wait until there is an answer.
    #[arg(long)]
    pub wait: bool,
    /// Stop waiting after this time, such as 90s, 10m or 1h. The question goes on.
    #[arg(long, value_name = "TIME", value_parser = duration, requires = "wait")]
    pub timeout: Option<Duration>,
    /// Leave personal data hidden, as the model saw it.
    #[arg(long)]
    pub no_names: bool,
    /// Also list everything the model was shown.
    #[arg(long)]
    pub shown: bool,
}

/// Where to look.
#[derive(Debug, Default, Args)]
pub struct Place {
    /// The profile. It can be left out when there is only one.
    #[arg(long, short)]
    pub profile: Option<String>,
    /// Only this system, by its name in "turul sources". Can be repeated.
    #[arg(long = "source", short, value_name = "NAME")]
    pub sources: Vec<String>,
}

#[derive(Debug, Default, Args)]
pub struct Times {
    /// The earliest time: 2026-01-31, 2026-01-31T09:30:00Z, or how long ago, such as 2h or 3d.
    #[arg(long, value_name = "TIME", value_parser = moment)]
    pub since: Option<String>,
    /// The latest time, written in the same way.
    #[arg(long, value_name = "TIME", value_parser = moment)]
    pub until: Option<String>,
}

/// Looking something up as yourself, without a model.
#[derive(Debug, Subcommand)]
pub enum Look {
    /// Find passages in code, documents, tickets and mails.
    Search {
        #[arg(required = true)]
        words: Vec<String>,
        #[command(flatten)]
        place: Place,
        #[command(flatten)]
        times: Times,
    },
    /// Find files by a part of their path, or a pattern such as "*.sql".
    Files {
        #[arg(required = true)]
        pattern: Vec<String>,
        #[command(flatten)]
        place: Place,
    },
    /// Find what defines, calls, uses, sends or receives something.
    Related {
        #[arg(required = true)]
        name: Vec<String>,
        #[command(flatten)]
        place: Place,
    },
    /// Find commits about something, or those of one file.
    History {
        #[arg(required_unless_present = "file")]
        words: Vec<String>,
        /// The path of the file.
        #[arg(long, value_name = "PATH")]
        file: Option<String>,
        #[command(flatten)]
        place: Place,
        #[command(flatten)]
        times: Times,
    },
    /// Show how builds, deployments, workloads and alerts are now.
    State {
        words: Vec<String>,
        #[command(flatten)]
        place: Place,
    },
    /// Read or count logs, requests and measurements.
    #[command(after_help = "\
Examples:
  turul rows requests --filter Status=500 --since 2h
  turul rows requests --filter \"DurationMs>1000\" --group Operation

Conditions:
  Status=500  Status!=500  \"Message~timeout\" (has the text)  \"DurationMs>1000\"  \"DurationMs<10\"")]
    Rows {
        /// The name of the table in "turul sources".
        table: String,
        /// Only rows that have this text.
        #[arg(long, value_name = "TEXT")]
        about: Option<String>,
        /// What a column has to be. Can be repeated, and all of it has to be true.
        #[arg(long = "filter", short, value_name = "CONDITION", value_parser = condition)]
        filters: Vec<NewCondition>,
        /// Count the rows by this column instead of listing them. Can be repeated.
        #[arg(long, short, value_name = "COLUMN")]
        group: Vec<String>,
        #[command(flatten)]
        place: Place,
        #[command(flatten)]
        times: Times,
    },
}

impl Look {
    pub fn read(self) -> (Place, NewLookup) {
        let new = |tool: Tool, words: &[String], place: &Place, times: Times| NewLookup {
            about: words.join(" "),
            sources: place.sources.clone(),
            since: times.since.unwrap_or_default(),
            until: times.until.unwrap_or_default(),
            ..NewLookup::new(tool)
        };
        match self {
            Self::Search {
                words,
                place,
                times,
            } => {
                let lookup = new(Tool::Search, &words, &place, times);
                (place, lookup)
            }
            Self::Files { pattern, place } => {
                let lookup = new(Tool::Files, &pattern, &place, Times::default());
                (place, lookup)
            }
            Self::Related { name, place } => {
                let lookup = new(Tool::Related, &name, &place, Times::default());
                (place, lookup)
            }
            Self::History {
                words,
                file,
                place,
                times,
            } => {
                let mut lookup = new(Tool::History, &words, &place, times);
                lookup.reference = file.unwrap_or_default();
                (place, lookup)
            }
            Self::State { words, place } => {
                let lookup = new(Tool::State, &words, &place, Times::default());
                (place, lookup)
            }
            Self::Rows {
                table,
                about,
                filters,
                group,
                place,
                times,
            } => {
                let words: Vec<_> = about.into_iter().collect();
                let mut lookup = new(Tool::Rows, &words, &place, times);
                (lookup.table, lookup.filters, lookup.group) = (table, filters, group);
                (place, lookup)
            }
        }
    }
}

#[derive(Debug, Args)]
#[command(after_help = "\
Examples:
  turul open SHOP-12
  turul open docs/ordering.md --lines 10-40
  turul open change 102
  turul open e3 --of latest")]
pub struct OpenArguments {
    /// A path, the key of a ticket, a reference such as "change 102" or "commit 1a2b3c4", or
    /// a source of an answer such as e3.
    #[arg(required = true)]
    pub reference: Vec<String>,
    /// Only these lines, such as 10-40.
    #[arg(long, value_name = "FIRST-LAST", value_parser = lines)]
    pub lines: Option<(u64, u64)>,
    /// Only the parts that have this text.
    #[arg(long, value_name = "TEXT")]
    pub about: Option<String>,
    /// The branch, tag or commit at which to read a file.
    #[arg(long, value_name = "REVISION")]
    pub revision: Option<String>,
    /// The question whose answer has this source. Something like e3 means the latest one.
    #[arg(long, value_name = "QUESTION", value_parser = ReviewName::parse,
        conflicts_with_all = ["lines", "about", "revision", "profile", "sources"])]
    pub of: Option<ReviewName>,
    #[command(flatten)]
    pub place: Place,
}

impl OpenArguments {
    /// The question whose source is meant, if it is one.
    pub fn answer(&self, reference: &str) -> Option<ReviewName> {
        let alone = self.lines.is_none()
            && self.about.is_none()
            && self.revision.is_none()
            && self.place.profile.is_none()
            && self.place.sources.is_empty();
        let latest = || (alone && is_evidence(reference)).then_some(ReviewName::Latest);
        self.of.clone().or_else(latest)
    }

    pub fn read(self, reference: String) -> (Place, NewLookup) {
        let (first, last) = self.lines.unwrap_or_default();
        let lookup = NewLookup {
            about: self.about.unwrap_or_default(),
            sources: self.place.sources.clone(),
            revision: self.revision.unwrap_or_default(),
            first,
            last,
            ..NewLookup::open(reference)
        };
        (self.place, lookup)
    }
}

#[derive(Debug, Args)]
#[command(after_help = "\
Examples:
  turul context SHOP-12
  turul context \"Make the search tolerate typing mistakes\" --most 20000")]
pub struct ContextArguments {
    /// The key of a ticket, or the task in words. Without it, it is read from standard input.
    pub task: Vec<String>,
    /// The profile. It can be left out when there is only one.
    #[arg(long, short)]
    pub profile: Option<String>,
    /// How many characters to print at most, from 1000 to 400000.
    #[arg(long, value_name = "CHARACTERS")]
    pub most: Option<u64>,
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

/// A time as the server takes it. `2h` is two hours ago.
fn moment(text: &str) -> Result<String> {
    let wrong =
        || Error::invalid("write a time such as 2026-01-31, 2026-01-31T09:30:00Z, 2h or 3d");
    let sent = |time: Timestamp| time.strftime("%Y-%m-%dT%H:%M:%SZ").to_string();
    if text.len() == 10 && text.parse::<Date>().is_ok() {
        return Ok(text.to_owned());
    }
    if let Ok(time) = text.parse::<Timestamp>() {
        return Ok(sent(time));
    }
    let digits = text.trim_end_matches(|c: char| !c.is_ascii_digit());
    let hours = match &text[digits.len()..] {
        "m" => None,
        "h" => Some(1),
        "d" => Some(24),
        "w" => Some(7 * 24),
        _ => return Err(wrong()),
    };
    let number: i64 = digits.parse::<u32>().map_err(|_| wrong())?.into();
    let ago = hours.map_or_else(
        || SignedDuration::from_mins(number),
        |hours| SignedDuration::from_hours(number * hours),
    );
    let time = Timestamp::now().checked_sub(ago).map_err(|_| wrong())?;
    Ok(sent(time))
}

/// `10-40`, or `10` for a single line.
fn lines(text: &str) -> Result<(u64, u64)> {
    let (first, last) = text.split_once('-').unwrap_or((text, text));
    match (first.parse(), last.parse()) {
        (Ok(first), Ok(last)) if 0 < first && first <= last => Ok((first, last)),
        _ => Err(Error::invalid("write lines such as 10-40")),
    }
}

/// `Status=500`, `Status!=500`, `Message~timeout`, `DurationMs>1000` or `DurationMs<10`.
fn condition(text: &str) -> Result<NewCondition> {
    let wrong = || {
        Error::invalid(
            "write a condition such as Status=500, Status!=500, Message~text, Ms>10 or Ms<10",
        )
    };
    let at = text.find(['=', '!', '~', '>', '<']).ok_or_else(wrong)?;
    let (field, rest) = text.split_at(at);
    let (op, value) = if let Some(value) = rest.strip_prefix("!=") {
        (Operator::Not, value)
    } else {
        let op = match &rest[..1] {
            "=" => Operator::Is,
            "~" => Operator::Has,
            ">" => Operator::Over,
            "<" => Operator::Under,
            _ => return Err(wrong()),
        };
        (op, &rest[1..])
    };
    // There is no "at least", and ">=10" would silently compare with the text "=10".
    if field.trim().is_empty() || value.starts_with('=') {
        return Err(wrong());
    }
    Ok(NewCondition {
        field: field.trim().into(),
        op,
        value: value.trim().into(),
    })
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
    fn times_can_be_written_as_how_long_ago() {
        for (written, sent) in [
            ("2026-01-31", "2026-01-31"),
            ("2026-01-31T09:30:00Z", "2026-01-31T09:30:00Z"),
            ("2026-01-31T09:30:00+01:00", "2026-01-31T08:30:00Z"),
        ] {
            assert_eq!(moment(written).unwrap(), sent);
        }
        for (written, minutes) in [("90m", 90), ("2h", 120), ("3d", 4320), ("1w", 10080)] {
            let time: Timestamp = moment(written).unwrap().parse().unwrap();
            let ago = Timestamp::now().duration_since(time).as_secs() - minutes * 60;
            assert!((0..60).contains(&ago), "{written}: {ago}");
        }
        for wrong in [
            "",
            "yesterday",
            "h",
            "-1h",
            "1.5h",
            "2026-02-30",
            "2026-01-31T09:30:00",
            "3é",
            "4294967295w",
        ] {
            assert!(moment(wrong).is_err(), "{wrong}");
        }
    }

    #[test]
    fn conditions_and_lines_are_read_as_they_are_written() {
        for (written, field, op, value) in [
            ("Status=500", "Status", Operator::Is, "500"),
            ("Status!=500", "Status", Operator::Not, "500"),
            ("Message~a = b", "Message", Operator::Has, "a = b"),
            ("Duration ms > 10", "Duration ms", Operator::Over, "10"),
            ("Ms<-1.5", "Ms", Operator::Under, "-1.5"),
            ("Caller=", "Caller", Operator::Is, ""),
        ] {
            let condition = condition(written).unwrap();
            assert_eq!(
                (&*condition.field, condition.op, &*condition.value),
                (field, op, value)
            );
        }
        for wrong in [
            "", "Status", "=500", " =500", "Ms>=10", "Ms<=10", "a!b", "a==b",
        ] {
            assert!(condition(wrong).is_err(), "{wrong}");
        }
        assert_eq!(lines("10-40").unwrap(), (10, 40));
        assert_eq!(lines("7").unwrap(), (7, 7));
        for wrong in ["", "0", "0-3", "9-3", "3-", "-3", "a-b", "1-2-3"] {
            assert!(lines(wrong).is_err(), "{wrong}");
        }
    }

    #[test]
    fn a_source_of_an_answer_is_told_from_everything_else() {
        let read = |words: &str| {
            let words = std::iter::once("turul").chain(words.split(' '));
            let Some(Command::Open(arguments)) = Arguments::parse_from(words).command else {
                panic!("{words:?}", words = "another command");
            };
            arguments.answer(&arguments.reference.join(" "))
        };
        assert_eq!(read("open e7"), Some(ReviewName::Latest));
        assert_eq!(
            read("open e7 --of 9c4f"),
            Some(ReviewName::Prefix("9c4f".into()))
        );
        for other in [
            "open e7 --source orders",
            "open SHOP-12",
            "open e7 --lines 1-2",
            "open e 7",
        ] {
            assert_eq!(read(other), None, "{other}");
        }
    }

    #[test]
    fn what_contradicts_itself_is_refused() {
        for wrong in [
            "ask why --no-wait --timeout 5s",
            "ask why --no-wait --no-names",
            "ask why --follow ../me",
            "answer --timeout 5s",
            "sent --step 0",
            "search",
            "search refunds --since yesterday",
            "history",
            "rows",
            "rows requests --filter Status",
            "open",
            "open e1 --of latest --lines 1-2",
            "open a --lines 9-3",
            "context SHOP-12 --most many",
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
