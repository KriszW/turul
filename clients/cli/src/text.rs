//! What people read about a review. The terminal interface shows the same words.

use std::fmt::Write as _;

use turul_sdk::Text;
use turul_sdk::describe::{count, lasted, short, thousands, when};
use turul_sdk::models::{
    ContextReport, Diff, Finding, GraphView, Review, ReviewResult, RowKind, Side, UsageReport,
};

use crate::output::{BOLD, DIM, indented, section, severity, table};

pub const SIGNALS: &str = "Possible problems that nobody could settle. They are not findings.";
pub const REFUTED: &str = "Claims that turned out to be wrong.";

pub fn review(review: &Review, all: bool) -> String {
    let mut text = format!("{BOLD}{}{BOLD:#}\n{}", review.heading(), facts(review));
    let Some(result) = &review.result else {
        return text;
    };
    for (index, found) in result.findings.iter().enumerate() {
        text += &finding(index + 1, found);
    }
    if !result.signals.is_empty() {
        let _ = writeln!(text, "\n{BOLD}Signals{BOLD:#}\n  {SIGNALS}");
        for (index, signal) in result.signals.iter().enumerate() {
            text += &finding(index + 1, signal);
        }
    }
    if all && !result.dismissed.is_empty() {
        let _ = writeln!(text, "\n{BOLD}Refuted{BOLD:#}\n  {REFUTED}");
        for (index, claim) in result.dismissed.iter().enumerate() {
            text += &finding(index + 1, claim);
        }
    }
    text += &coverage(result);
    if !all && !result.dismissed.is_empty() {
        let claims = count(result.dismissed.len() as u64, "claim");
        let _ = writeln!(text, "  - {claims} refuted; --all shows them");
    }
    text
}

/// What was asked for and what came of it.
pub fn facts(review: &Review) -> String {
    let mut text = String::new();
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
    text
}

/// How far the result can be trusted.
pub fn coverage(result: &ReviewResult) -> String {
    let mut text = section("Gaps: what went wrong or was left out", &result.gaps());
    text += &section("Limits: what this review could not know", &result.limits());
    let mut extent = result.extent();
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

pub fn finding(number: usize, finding: &Finding) -> String {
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

pub fn context(report: &ContextReport) -> String {
    if report.facts.is_empty() && report.gaps.is_empty() {
        return "This review looked at no tickets, builds, releases or telemetry.\n".into();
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
    text.trim_start_matches('\n').into()
}

pub fn diff(diff: &Diff) -> String {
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

pub fn graph(graph: &GraphView) -> String {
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

pub fn usage(report: &UsageReport) -> String {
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
