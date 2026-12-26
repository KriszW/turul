//! Asking questions and showing the answers.

use std::fmt::Write as _;
use std::io::{IsTerminal, Read as _};
use std::time::Duration;

use serde::Serialize;
use turul_sdk::describe::{GAPS, NOT_KNOWN, count, has_tokens, short, when};
use turul_sdk::error::Result;
use turul_sdk::models::{Answer, NameReport, Question, ReviewState, Shown};
use turul_sdk::requests::{MAX_QUESTION, NewLookup, NewQuestion};
use turul_sdk::{Client, Error, Kind, ReviewName, Stop, Text};
use uuid::Uuid;

use crate::accounts::only_profile;
use crate::args::{AnswerArguments, AskArguments};
use crate::output::{BOLD, DIM, Progress, indented, note, print, print_json, section, table};
use crate::reviews::FAILED;

/// An answer exists, but this person cannot see it now.
const WITHHELD: u8 = 4;

// --- asking ----------------------------------------------------------------------------

/// The words of a command, or standard input when there are none.
pub fn words(words: &[String], example: &str) -> Result<String> {
    if !words.is_empty() {
        return Ok(words.join(" "));
    }
    let input = std::io::stdin();
    if input.is_terminal() {
        return Err(Error::invalid(format!(
            "there are no words; write for example: {example}"
        )));
    }
    // One character more than allowed is enough to be told that it is too long.
    let most = (MAX_QUESTION as u64 + 1) * 4;
    let mut text = String::new();
    input
        .lock()
        .take(most)
        .read_to_string(&mut text)
        .map_err(|_| Error::invalid("standard input is not UTF-8 text"))?;
    Ok(text.trim().to_owned())
}

pub fn ask(client: &Client, arguments: AskArguments, json: bool) -> Result<u8> {
    let text = words(&arguments.words, "turul ask Who may cancel an order?")?;
    let follows = arguments.follow.map(|name| client.find_question(&name));
    let follows = follows.transpose()?;
    let profile = match (arguments.profile, follows) {
        (Some(profile), _) => profile,
        // A conversation keeps the profile it started with.
        (None, Some(earlier)) => client.question(earlier)?.profile.raw().to_owned(),
        (None, None) => only_profile(client)?,
    };
    let mut question = NewQuestion::new(profile, text);
    question.follows = follows;
    question.lookups = arguments.with.into_iter().map(NewLookup::open).collect();
    let asked = client.ask(&question, arguments.submission_key.as_deref())?;
    if arguments.no_wait {
        if json {
            print_json(&asked)?;
        } else {
            print(&format!("{}\n", asked.id))?;
        }
        return Ok(0);
    }
    if !json {
        note(&format!(
            "Question {} has been accepted. Ctrl-C stops waiting, not the question.",
            short(asked.id)
        ));
    }
    let done = wait(client, asked.id, arguments.timeout, json)?;
    show(client, &done, !arguments.no_names, None, json)?;
    Ok(judge(&done, true))
}

fn wait(client: &Client, id: Uuid, limit: Option<Duration>, json: bool) -> Result<Question> {
    let mut progress = Progress::new(json);
    client.wait_for_answer(id, limit, &Stop::default(), &mut |question| {
        if !question.state.is_final() {
            progress.tell(&question.outcome());
        }
    })
}

/// How the command ends. An answer that cannot be seen never counts as one.
fn judge(question: &Question, waited: bool) -> u8 {
    match question.state {
        ReviewState::Completed if question.answer.is_none() => WITHHELD,
        ReviewState::Completed => 0,
        state if waited && state.is_final() => FAILED,
        _ => 0,
    }
}

// --- showing ---------------------------------------------------------------------------

pub fn list(client: &Client, limit: u16, before: Option<&str>, json: bool) -> Result<()> {
    let page = client.questions(limit.into(), before, None)?;
    if json {
        return print_json(&page);
    }
    if page.questions.is_empty() {
        return print("There are no questions.\n");
    }
    let row = |question: &turul_sdk::models::QuestionSummary| {
        vec![
            short(question.id),
            when(question.created_at),
            question.profile.line(),
            question.heading(),
            question.outcome(),
        ]
    };
    let rows: Vec<_> = page.questions.iter().map(row).collect();
    print(&table(
        &["ID", "ASKED", "PROFILE", "QUESTION", "RESULT"],
        &rows,
    ))?;
    if let Some(next) = page.next {
        note(&format!("More: turul questions --before {}", next.line()));
    }
    Ok(())
}

pub fn answer(client: &Client, arguments: &AnswerArguments, json: bool) -> Result<u8> {
    let id = client.find_question(&arguments.question)?;
    let question = if arguments.wait {
        wait(client, id, arguments.timeout, json)?
    } else {
        client.question(id)?
    };
    let shown = if arguments.shown && question.answer.is_some() {
        Some(client.shown(id)?.shown)
    } else {
        None
    };
    show(
        client,
        &question,
        !arguments.no_names,
        shown.as_deref(),
        json,
    )?;
    Ok(judge(&question, arguments.wait))
}

/// An answer, with what its tokens stand for.
#[derive(Serialize)]
struct Report<'a> {
    #[serde(flatten)]
    question: &'a Question,
    #[serde(skip_serializing_if = "Option::is_none")]
    names: Option<&'a NameReport>,
    #[serde(skip_serializing_if = "Option::is_none")]
    shown: Option<&'a [Shown]>,
}

fn show(
    client: &Client,
    question: &Question,
    named: bool,
    shown: Option<&[Shown]>,
    json: bool,
) -> Result<()> {
    let answer = question.answer.as_ref();
    let mut body = answer.map_or_else(String::new, |answer| text(question, answer));
    let names = (named && answer.is_some()).then(|| {
        if has_tokens(&body) {
            read_names(client, question.id, json)
        } else {
            NameReport::none()
        }
    });
    if json {
        return print_json(&Report {
            question,
            names: names.as_ref(),
            shown,
        });
    }
    if let Some(names) = &names {
        body = names.read(&body);
    }
    if let Some(shown) = shown {
        body += &list_of(shown);
    }
    let asked = question.asked();
    let heading: String = asked
        .lines()
        .map(|line| format!("{BOLD}{line}{BOLD:#}\n"))
        .collect();
    print(&format!("{heading}  {}\n{body}", question.about()))?;
    if let Some(names) = names.filter(|names| !names.gaps.is_empty() && has_tokens(&body)) {
        let gaps: Vec<_> = names.gaps.iter().map(Text::line).collect();
        note(&format!(
            "Some names could not be read. {}",
            gaps.join("; ")
        ));
    }
    Ok(())
}

/// What the tokens stand for. An answer without names is still an answer, so a failure only
/// leaves the tokens where they are.
fn read_names(client: &Client, question: Uuid, json: bool) -> NameReport {
    let mut progress = Progress::new(json);
    progress.hint("reading the names again");
    match client.names(question, &Stop::default()) {
        Ok(names) => names,
        Err(error) => {
            let mut names = NameReport::none();
            names.gaps.push(error.message);
            names
        }
    }
}

/// What the answer says, each statement with its sources, and what is not known.
pub fn said(answer: &Answer) -> String {
    let mut text = String::new();
    if answer.statements.is_empty() {
        text += "  What was found does not answer this.\n";
    }
    for statement in &answer.statements {
        let evidence: Vec<_> = statement.evidence.iter().map(Text::line).collect();
        let said = format!("{} [{}]", statement.text.trim(), evidence.join(", "));
        text += &indented(&said, "  ");
    }
    if !answer.missing.trim().is_empty() {
        let _ = writeln!(text, "\n{BOLD}{NOT_KNOWN}{BOLD:#}");
        text += &indented(&answer.missing, "  ");
    }
    text
}

/// What could not be looked at, and how the answer came about.
pub fn limits(answer: &Answer) -> String {
    let gaps: Vec<_> = answer.gaps.iter().map(Text::line).collect();
    let mut text = section(GAPS, &gaps) + "\n";
    for remark in answer.remarks() {
        let _ = writeln!(text, "  {DIM}{remark}{DIM:#}");
    }
    text
}

fn text(question: &Question, answer: &Answer) -> String {
    let mut text = format!("\n{}", said(answer));
    if !answer.citations.is_empty() {
        let _ = writeln!(text, "\n{BOLD}Sources{BOLD:#}");
    }
    for citation in &answer.citations {
        let _ = writeln!(text, "  {:<3} {}", citation.id.line(), citation.about());
    }
    text += &limits(answer);
    let id = short(question.id);
    if let Some(citation) = answer.citations.first() {
        let first = citation.id.line();
        let _ = writeln!(
            text,
            "  {DIM}Open a source: turul open {first} --of {id}{DIM:#}"
        );
    }
    let _ = writeln!(
        text,
        "  {DIM}See what the model was sent: turul sent {id}{DIM:#}"
    );
    text
}

/// What the model was shown, with its tokens, because the model saw nothing else.
pub fn list_of(shown: &[Shown]) -> String {
    let title = format!(
        "\n{BOLD}Shown to the model{BOLD:#}  {}\n",
        count(shown.len() as u64, "thing")
    );
    let line = |item: &Shown| {
        let id = item.id.line();
        format!("  {id:<3} step {}: {}\n", item.step, item.about())
    };
    title + &shown.iter().map(line).collect::<String>()
}

/// One request to the model, or the last one, which has everything.
pub fn sent(client: &Client, name: &ReviewName, step: Option<u64>, json: bool) -> Result<()> {
    let id = client.find_question(name)?;
    let mut report = client.sent(id, step.unwrap_or(1))?;
    if step.is_none() && report.steps > 1 {
        report = client.sent(id, report.steps)?;
    }
    if json {
        return print_json(&report);
    }
    print(&format!("{}\n", report.text.trim_end()))?;
    note(&format!(
        "This was request {} of {} for question {}. The server keeps it until {}.",
        report.step,
        report.steps,
        short(id),
        when(report.expires_at)
    ));
    Ok(())
}

// --- questions and reviews -------------------------------------------------------------

/// Something that a worker does.
#[derive(Clone, Copy)]
pub enum Job {
    Question(Uuid),
    Review(Uuid),
}

impl Job {
    /// A question if there is one with this name, or else a review.
    pub fn find(client: &Client, name: &ReviewName) -> Result<Self> {
        if *name == ReviewName::Latest {
            let question = client
                .questions(1, None, None)?
                .questions
                .into_iter()
                .next();
            let review = client.reviews(1, None)?.reviews.into_iter().next();
            return match (question, review) {
                (Some(question), Some(review)) if review.created_at > question.created_at => {
                    Ok(Self::Review(review.id))
                }
                (Some(question), _) => Ok(Self::Question(question.id)),
                (None, Some(review)) => Ok(Self::Review(review.id)),
                (None, None) => Err(Error::new(
                    Kind::NotFound,
                    "not_found",
                    "there is no question and no review",
                )),
            };
        }
        let question = client.find_question(name);
        match question.and_then(|id| client.question(id)) {
            Ok(question) => Ok(Self::Question(question.id)),
            Err(error) if error.kind == Kind::NotFound => client.find(name).map(Self::Review),
            Err(error) => Err(error),
        }
    }

    pub fn id(self) -> Uuid {
        match self {
            Self::Question(id) | Self::Review(id) => id,
        }
    }
}

pub fn cancel(client: &Client, name: &ReviewName, json: bool) -> Result<()> {
    let job = Job::find(client, name)?;
    let what = match job {
        Job::Question(id) => client.cancel_question(id).map(|()| "Question")?,
        Job::Review(id) => client.cancel(id).map(|()| "Review")?,
    };
    if json {
        return print_json(&serde_json::json!({ "id": job.id(), "cancelled": true }));
    }
    print(&format!("{what} {} has been cancelled.\n", short(job.id())))
}
