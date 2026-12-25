//! What people read about a review. The terminal interface shows the same words.

use std::fmt::Write as _;

use turul_sdk::Text;
use turul_sdk::describe::{ESTIMATES, FILE_CUT, NO_CONTEXT, NO_GRAPH, NO_USAGE, Rank};
use turul_sdk::describe::{count, short, thousands, tokens, when};
use turul_sdk::models::{
    ContextReport, Diff, Finding, GraphView, Review, ReviewResult, RowKind, Side, UsageReport,
};

use crate::output::{BOLD, DIM, indented, section, severity, table};

pub fn review(review: &Review, all: bool) -> String {
    let mut text = format!("{BOLD}{}{BOLD:#}\n{}", review.heading(), facts(review));
    let Some(result) = &review.result else {
        return text;
    };
    for (index, found) in result.findings.iter().enumerate() {
        text += &finding(index + 1, found);
    }
    for (rank, title, claims) in [
        (Rank::Signal, "Signals", &result.signals),
        (Rank::Refuted, "Refuted", &result.dismissed),
    ] {
        if claims.is_empty() || (rank == Rank::Refuted && !all) {
            continue;
        }
        let note = rank.note().unwrap_or_default();
        let _ = writeln!(text, "\n{BOLD}{title}{BOLD:#}\n  {note}");
        for (index, claim) in claims.iter().enumerate() {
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
    for (name, value) in review.facts() {
        let _ = writeln!(text, "  {name:<9} {value}");
    }
    text
}

/// How far the result can be trusted.
pub fn coverage(result: &ReviewResult) -> String {
    let lists = result.trust();
    lists
        .iter()
        .map(|(title, items)| section(title, items))
        .collect()
}

pub fn finding(number: usize, finding: &Finding) -> String {
    let mut text = format!(
        "\n{number}. {} {BOLD}{}{BOLD:#}\n",
        severity(finding.severity),
        finding.title.line()
    );
    let _ = writeln!(text, "   {DIM}{}{DIM:#}", finding.about());
    text += &indented(&finding.explanation, "   ");
    for evidence in &finding.evidence {
        let _ = writeln!(text, "   {:<11} {}", evidence.role, evidence.about());
    }
    if !finding.rollout.is_empty() {
        let _ = writeln!(text, "   Shows up when deployed {}", finding.rollouts());
    }
    if !finding.how_to_verify.is_empty() {
        let _ = writeln!(text, "   To check: {}", finding.how_to_verify.line());
    }
    for assessment in &finding.assessments {
        let _ = writeln!(text, "   {DIM}{}{DIM:#}", assessment.about());
    }
    text
}

pub fn context(report: &ContextReport) -> String {
    if report.facts.is_empty() && report.gaps.is_empty() {
        return format!("{NO_CONTEXT}\n");
    }
    let mut text = String::new();
    for fact in &report.facts {
        let (title, origin) = (fact.title.line(), fact.origin());
        let _ = writeln!(text, "{BOLD}{title}{BOLD:#}  {origin}");
        for detail in fact.details() {
            let _ = writeln!(text, "  {detail}");
        }
        if let Some(detail) = &fact.text {
            text += &indented(detail, "  | ");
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
        let _ = writeln!(text, "\n{FILE_CUT}");
    }
    if let Some(note) = &diff.note {
        let _ = writeln!(text, "\n{}", note.line());
    }
    text
}

pub fn graph(graph: &GraphView) -> String {
    if graph.nodes.is_empty() {
        return format!("{NO_GRAPH}\n");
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
        return format!("{NO_USAGE}\n");
    }
    let rows: Vec<_> = report
        .totals
        .iter()
        .map(|total| {
            vec![
                total.name(),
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
    if let Some(unreported) = report.unreported() {
        let _ = writeln!(text, "\n{unreported}");
    }
    let rows: Vec<_> = report
        .calls
        .iter()
        .map(|call| {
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
    let _ = writeln!(text, "\n{ESTIMATES}");
    text
}
