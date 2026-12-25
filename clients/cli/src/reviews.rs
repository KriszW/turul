//! Asking for reviews and showing them.

use std::fmt::Write as _;
use std::io::{IsTerminal, Write as _};
use std::path::PathBuf;
use std::time::{Duration, Instant};

use serde::Serialize;
use turul_sdk::describe::{count, lasted, short, thousands, when};
use turul_sdk::error::Result;
use turul_sdk::git::{Change, Uncommitted};
use turul_sdk::models::{
    Diff, Finding, GraphView, Review, ReviewState, RowKind, Severity, Side, UsageReport,
};
use turul_sdk::requests::{NewReview, NewSelection};
use turul_sdk::{Client, Error, Kind, ReviewName, Stop, Text};
use uuid::Uuid;

use crate::args::{Judging, ReviewArguments};
use crate::output::{BOLD, DIM, indented, note, print, print_json, section, severity, table};

pub const FAILED: u8 = 6;
pub const FOUND: u8 = 7;

// --- asking ----------------------------------------------------------------------------

/// A review, with the local work that was sent along.
#[derive(Serialize)]
struct Answer<'a> {
    #[serde(flatten)]
    review: &'a Review,
    #[serde(skip_serializing_if = "Option::is_none")]
    uncommitted: Option<&'a Uncommitted>,
}

pub fn review(client: &Client, arguments: ReviewArguments, json: bool) -> Result<u8> {
    let selection = arguments.change.unwrap_or(NewSelection {
        change: None,
        base: arguments.base,
        head: arguments.head,
    });
    if !arguments.uncommitted && selection == NewSelection::default() {
        return Err(Error::invalid(
            "say what to review: a change number, --base and --head, or --uncommitted",
        ));
    }
    let uncommitted = if arguments.uncommitted {
        let directory = arguments.repo.unwrap_or_else(|| PathBuf::from("."));
        let head = selection.head.as_deref();
        Some(Uncommitted::read(&directory, head)?)
    } else {
        None
    };
    let profile = match arguments.profile {
        Some(profile) => profile,
        None => only_profile(client)?,
    };
    let mut review = NewReview::new(profile, selection);
    review.tickets = arguments.tickets;
    for (name, selection) in arguments.related {
        if review.related.insert(name.clone(), selection).is_some() {
            return Err(Error::invalid(format!("{name} is related twice")));
        }
    }
    if let Some(work) = &uncommitted {
        if review.selection.base.is_none() {
            review.selection.base.clone_from(&review.selection.head);
        }
        if !json {
            describe_work(work);
        }
        work.add_to(&mut review)?;
    }
    let started = client.submit(&review, arguments.submission_key.as_deref())?;
    if arguments.no_wait {
        if json {
            print_json(&Answer {
                review: &started,
                uncommitted: uncommitted.as_ref(),
            })?;
        } else {
            print(&format!("{}\n", started.id))?;
        }
        return Ok(0);
    }
    if !json {
        note(&format!(
            "Review {} has been accepted. Ctrl-C stops waiting, not the review.",
            short(started.id)
        ));
    }
    let done = wait(client, started.id, arguments.judging.timeout, json)?;
    if json {
        print_json(&Answer {
            review: &done,
            uncommitted: uncommitted.as_ref(),
        })?;
    } else {
        print(&describe(&done, false))?;
    }
    judge(&done, arguments.judging.fail_on.map(Severity::from))
}

fn only_profile(client: &Client) -> Result<String> {
    let profiles = client.profiles()?;
    match &profiles[..] {
        [only] => Ok(only.name.raw().to_owned()),
        [] => Err(Error::new(
            Kind::Denied,
            "denied",
            "you may not use any profile",
        )),
        several => {
            let names: Vec<_> = several.iter().map(|profile| profile.name.line()).collect();
            Err(Error::invalid(format!(
                "choose a profile with --profile: {}",
                names.join(", ")
            )))
        }
    }
}

fn describe_work(work: &Uncommitted) {
    note(&format!(
        "Sending {} on top of commit {}:",
        count(work.files.len() as u64, "local file"),
        &work.start[..work.start.len().min(10)]
    ));
    for file in &work.files {
        let from = match &file.change {
            Change::Renamed { from } => format!(" (was {})", from.line()),
            _ => String::new(),
        };
        note(&format!(
            "  {:<9} {}{from}",
            file.change.name(),
            file.path.line()
        ));
    }
    if work.unpushed > 0 {
        note(&format!(
            "They include {} that no remote has.",
            count(work.unpushed as u64, "commit")
        ));
    }
    for skipped in &work.skipped {
        note(&format!(
            "  not sent  {}: {}",
            skipped.path.line(),
            skipped.reason.line()
        ));
    }
}

fn wait(client: &Client, review: Uuid, limit: Option<Duration>, json: bool) -> Result<Review> {
    let live = !json && std::io::stderr().is_terminal();
    let start = Instant::now();
    let mut shown = None;
    let result = client.wait(review, limit, &Stop::default(), &mut |review| {
        if live {
            let line = format!("{} ({} s)", review.outcome(), start.elapsed().as_secs());
            let line: String = line.chars().take(70).collect();
            let _ = write!(std::io::stderr(), "\r{line:<70}");
        } else if !json && !review.state.is_final() && shown != Some(review.state) {
            note(&review.outcome());
        }
        shown = Some(review.state);
    });
    if live && shown.is_some() {
        let _ = write!(std::io::stderr(), "\r{:70}\r", "");
    }
    result
}

/// How the command ends. A result that cannot be seen never counts as clean.
fn judge(review: &Review, fail_on: Option<Severity>) -> Result<u8> {
    if review.state != ReviewState::Completed {
        return Ok(if review.state.is_final() { FAILED } else { 0 });
    }
    let Some(level) = fail_on else { return Ok(0) };
    let Some(result) = &review.result else {
        return Err(Error::new(
            Kind::Denied,
            "withheld",
            "the findings are withheld, so nobody can tell whether there are any",
        ));
    };
    let found = result.findings.iter().any(|f| f.severity >= level);
    Ok(if found { FOUND } else { 0 })
}

// --- showing ---------------------------------------------------------------------------

pub fn list(client: &Client, limit: u16, before: Option<&str>, json: bool) -> Result<()> {
    let page = client.reviews(limit.into(), before)?;
    if json {
        return print_json(&page);
    }
    if page.reviews.is_empty() {
        return print("There are no reviews.\n");
    }
    let rows: Vec<_> = page
        .reviews
        .iter()
        .map(|review| {
            vec![
                short(review.id),
                when(review.created_at),
                review.profile.line(),
                review.heading(),
                review.outcome(),
            ]
        })
        .collect();
    print(&table(
        &["REVIEW", "ASKED", "PROFILE", "CHANGE", "RESULT"],
        &rows,
    ))?;
    if let Some(next) = page.next {
        note(&format!("More: turul reviews --before {}", next.line()));
    }
    Ok(())
}

pub fn show(
    client: &Client,
    name: &ReviewName,
    (all, waits): (bool, bool),
    judging: &Judging,
    json: bool,
) -> Result<u8> {
    let id = client.find(name)?;
    let review = if waits {
        wait(client, id, judging.timeout, json)?
    } else {
        client.review(id)?
    };
    if json {
        print_json(&review)?;
    } else {
        print(&describe(&review, all))?;
    }
    let fail_on = judging.fail_on.map(Severity::from);
    if waits || fail_on.is_some() {
        judge(&review, fail_on)
    } else {
        Ok(0)
    }
}

pub fn cancel(client: &Client, name: &ReviewName, json: bool) -> Result<()> {
    let id = client.find(name)?;
    client.cancel(id)?;
    if json {
        return print_json(&serde_json::json!({ "id": id, "cancelled": true }));
    }
    print(&format!("Review {} has been cancelled.\n", short(id)))
}

fn describe(review: &Review, all: bool) -> String {
    let mut text = format!("{BOLD}{}{BOLD:#}\n", review.heading());
    let mut row = |name: &str, value: String| {
        let _ = writeln!(text, "  {name:<9} {value}");
    };
    row("Review", review.id.to_string());
    row("Result", review.outcome());
    row("Profile", review.profile.line());
    row("Selected", review.request.selection.to_string());
    for (name, selection) in &review.request.related {
        row("Related", format!("{} at {selection}", name.line()));
    }
    if !review.request.tickets.is_empty() {
        let tickets: Vec<_> = review.request.tickets.iter().map(Text::line).collect();
        row("Tickets", tickets.join(", "));
    }
    if !review.request.pending.is_empty() {
        let files = count(review.request.pending.len() as u64, "local file");
        row("Sent", format!("{files} that no commit has"));
    }
    let ended = review.finished_at.map_or_else(String::new, |end| {
        format!(", took {}", lasted(review.created_at, end))
    });
    row("Asked", format!("{}{ended}", when(review.created_at)));
    for pin in &review.pins {
        let (base, head) = (revision(&pin.base), revision(&pin.head));
        let range = if base == head {
            head
        } else {
            format!("{base}..{head}")
        };
        row(
            "Compared",
            format!("{} {range} ({})", pin.source.line(), pin.role),
        );
    }
    let Some(result) = &review.result else {
        return text;
    };
    for (index, finding) in result.findings.iter().enumerate() {
        text += &describe_finding(index + 1, finding);
    }
    if !result.signals.is_empty() {
        let _ = writeln!(
            text,
            "\n{BOLD}Signals{BOLD:#}\n  Possible problems that nobody could settle. They are not findings."
        );
        for (index, signal) in result.signals.iter().enumerate() {
            text += &describe_finding(index + 1, signal);
        }
    }
    if all && !result.dismissed.is_empty() {
        let _ = writeln!(
            text,
            "\n{BOLD}Refuted{BOLD:#}\n  Claims that turned out to be wrong."
        );
        for (index, claim) in result.dismissed.iter().enumerate() {
            text += &describe_finding(index + 1, claim);
        }
    }
    text += &section("Gaps: what went wrong or was left out", &result.gaps());
    text += &section("Limits: what this review could not know", &result.limits());
    let mut extent = result.extent();
    if !all && !result.dismissed.is_empty() {
        let claims = count(result.dismissed.len() as u64, "claim");
        extent.push(format!("{claims} refuted; --all shows them"));
    }
    if !result.usage_complete {
        extent.push("the use of models was not fully reported".into());
    }
    text += &section("Looked at", &extent);
    text
}

/// Commit IDs are shortened, names are not.
fn revision(revision: &Text) -> String {
    let line = revision.line();
    let commit = line.len() == 40 && line.bytes().all(|b| b.is_ascii_hexdigit());
    if commit { line[..10].into() } else { line }
}

fn describe_finding(number: usize, finding: &Finding) -> String {
    let mut text = format!(
        "\n{number}. {} {BOLD}{}{BOLD:#}\n",
        severity(finding.severity),
        finding.title.line()
    );
    let _ = writeln!(
        text,
        "   {DIM}{} · {} · {}{DIM:#}",
        finding.category,
        finding.rule.line(),
        finding.standing()
    );
    text += &indented(&finding.explanation, "   ");
    for evidence in &finding.evidence {
        let mut line = format!("   {:<11} {}", evidence.role, evidence.place());
        if !evidence.symbol.is_empty() {
            line += &format!("  {}", evidence.symbol.line());
        }
        if !evidence.note.is_empty() {
            line += &format!(" - {}", evidence.note.line());
        }
        text += &line;
        text.push('\n');
    }
    if !finding.rollout.is_empty() {
        let _ = writeln!(text, "   Shows up when deployed {}", finding.rollouts());
    }
    if !finding.how_to_verify.is_empty() {
        let _ = writeln!(text, "   To check: {}", finding.how_to_verify.line());
    }
    for assessment in &finding.assessments {
        let _ = writeln!(
            text,
            "   {DIM}{} ({}): {}. {}{DIM:#}",
            assessment.model.line(),
            assessment.phase,
            assessment.verdict,
            assessment.reason.line()
        );
    }
    text
}

pub fn context(client: &Client, name: &ReviewName, json: bool) -> Result<()> {
    let report = client.context(client.find(name)?)?;
    if json {
        return print_json(&report);
    }
    if report.facts.is_empty() && report.gaps.is_empty() {
        return print("This review looked at no tickets, builds, releases or telemetry.\n");
    }
    let mut text = String::new();
    for fact in &report.facts {
        let _ = writeln!(
            text,
            "{BOLD}{}{BOLD:#}  {} {}  {}",
            fact.title.line(),
            fact.provider.line(),
            fact.kind.line(),
            fact.reference.line()
        );
        if let Some(signal) = fact.signal {
            let _ = writeln!(text, "  {}", signal.as_str().replace('_', " "));
        }
        for (name, value) in &fact.attributes {
            let _ = writeln!(text, "  {}: {value}", name.line());
        }
        if let Some(detail) = &fact.text {
            text += &indented(detail, "  | ");
        }
        if fact.redacted > 0 {
            let _ = writeln!(text, "  {} removed", count(fact.redacted, "secret"));
        }
        let _ = writeln!(text, "  {DIM}seen {}{DIM:#}", when(fact.observed_at));
    }
    let gaps: Vec<_> = report.gaps.iter().map(Text::line).collect();
    text += &section("Gaps: context that could not be read", &gaps);
    print(text.trim_start_matches('\n'))
}

pub fn diff(
    client: &Client,
    name: &ReviewName,
    source: Option<&str>,
    path: Option<&str>,
    json: bool,
) -> Result<()> {
    let diff = client.diff(client.find(name)?, source, path)?;
    if json {
        return print_json(&diff);
    }
    print(&describe_diff(&diff))
}

fn describe_diff(diff: &Diff) -> String {
    let mut text = format!(
        "{BOLD}{}{BOLD:#}  {}\n",
        diff.source.line(),
        count(diff.files.len() as u64, "file")
    );
    for (index, file) in diff.files.iter().enumerate() {
        let mark = if Some(index) == diff.selected {
            '>'
        } else {
            ' '
        };
        let _ = write!(text, "{mark} {:<9} {}", file.status, file.path.line());
        if file.findings > 0 {
            let _ = write!(text, "  ({})", count(file.findings, "finding"));
        }
        text.push('\n');
    }
    if !diff.rows.is_empty() {
        text.push('\n');
    }
    for row in &diff.rows {
        let number = |line: Option<u64>| line.map(|line| line.to_string()).unwrap_or_default();
        let mark = if row.findings.is_empty() { ' ' } else { '*' };
        let mut line = |sign: char, base: Option<u64>, head: Option<u64>, content: &Text| {
            let (base, head) = (number(base), number(head));
            let _ = writeln!(text, "{mark}{base:>5} {head:>5} {sign} {}", content.code());
        };
        let none = Text::from("");
        let base = row.base_text.as_ref().unwrap_or(&none);
        let head = row.head_text.as_ref().unwrap_or(&none);
        match row.kind {
            RowKind::Same => line(' ', row.base_line, row.head_line, head),
            RowKind::Changed => {
                line('-', row.base_line, None, base);
                line('+', None, row.head_line, head);
            }
            RowKind::Added => line('+', None, row.head_line, head),
            RowKind::Removed => line('-', row.base_line, None, base),
            RowKind::Gap => text += "        ...\n",
        }
    }
    if diff.rows.iter().any(|row| !row.findings.is_empty()) {
        text += "\n* a finding points at this line\n";
    }
    if diff.truncated {
        text += "\nThe file is longer than what is shown.\n";
    }
    if let Some(note) = &diff.note {
        let _ = writeln!(text, "\n{}", note.line());
    }
    text
}

pub fn graph(
    client: &Client,
    name: &ReviewName,
    focus: Option<&str>,
    depth: Option<u8>,
    json: bool,
) -> Result<()> {
    let graph = client.graph(client.find(name)?, focus, depth)?;
    if json {
        return print_json(&graph);
    }
    print(&describe_graph(&graph))
}

fn describe_graph(graph: &GraphView) -> String {
    if graph.nodes.is_empty() {
        return "This change is related to nothing Turul knows.\n".into();
    }
    let rows: Vec<_> = graph
        .nodes
        .iter()
        .map(|node| {
            let side = match node.side {
                Side::Base => " (base)",
                Side::Head => "",
            };
            vec![
                node.id.line(),
                node.change.to_string(),
                format!("{}{side}", node.source.line()),
                node.kind.line(),
                node.name.line(),
                format!("{}:{}", node.path.line(), node.line),
            ]
        })
        .collect();
    let mut text = table(
        &["NODE", "CHANGE", "SOURCE", "KIND", "NAME", "PLACE"],
        &rows,
    );
    let named = |id: &Text| {
        let node = graph.nodes.iter().find(|node| node.id == *id);
        node.map_or_else(|| id.line(), |node| node.name.line())
    };
    let links: Vec<_> = graph
        .edges
        .iter()
        .map(|edge| {
            format!(
                "{} {} {} ({}, {}:{})",
                named(&edge.origin),
                edge.kind.line(),
                named(&edge.target),
                edge.resolution,
                edge.path.line(),
                edge.line
            )
        })
        .collect();
    text += &section("Links", &links);
    if graph.truncated {
        text += "\nThere is more than what is shown. Look closer with --focus NODE.\n";
    }
    let _ = writeln!(
        text,
        "\nThe server keeps this until {}.",
        when(graph.expires_at)
    );
    text
}

pub fn usage(client: &Client, name: Option<&ReviewName>, limit: u16, json: bool) -> Result<()> {
    let review = name.map(|name| client.find(name)).transpose()?;
    let report = client.usage(review, limit.into())?;
    if json {
        return print_json(&report);
    }
    print(&describe_usage(&report))
}

fn describe_usage(report: &UsageReport) -> String {
    if report.totals.is_empty() {
        return "No model was used.\n".into();
    }
    let rows: Vec<_> = report
        .totals
        .iter()
        .map(|total| {
            vec![
                format!("{} ({})", total.model.line(), total.sdk.line()),
                thousands(total.calls),
                thousands(total.input_tokens),
                thousands(total.output_tokens),
                thousands(total.cache_read_tokens),
                thousands(total.cache_write_tokens),
                total.cost(),
            ]
        })
        .collect();
    let mut text = table(
        &[
            "MODEL",
            "CALLS",
            "INPUT",
            "OUTPUT",
            "CACHE READ",
            "CACHE WRITE",
            "ESTIMATE",
        ],
        &rows,
    );
    let unreported: u64 = report.totals.iter().map(|t| t.calls_without_usage).sum();
    if unreported > 0 {
        let _ = writeln!(
            text,
            "\n{} did not report tokens, so the totals are too low.",
            count(unreported, "call")
        );
    }
    let rows: Vec<_> = report
        .calls
        .iter()
        .map(|call| {
            let tokens = |number: Option<u64>| number.map_or_else(|| "?".into(), thousands);
            vec![
                when(call.started_at),
                short(call.review_id),
                call.phase.line(),
                call.model.line(),
                call.status.to_string(),
                tokens(call.input_tokens),
                tokens(call.output_tokens),
            ]
        })
        .collect();
    if !rows.is_empty() {
        text.push('\n');
        text += &table(
            &[
                "STARTED", "REVIEW", "PHASE", "MODEL", "STATE", "INPUT", "OUTPUT",
            ],
            &rows,
        );
    }
    text += "\nEstimates are information from the providers, not an invoice.\n";
    text
}
