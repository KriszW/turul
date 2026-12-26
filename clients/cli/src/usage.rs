//! What the models were used for.

use std::fmt::Write as _;

use turul_sdk::describe::{ESTIMATES, NO_USAGE, short, thousands, tokens, when};
use turul_sdk::error::Result;
use turul_sdk::models::UsageReport;
use turul_sdk::{Client, QuestionName};

use crate::output::{print, print_json, table};

/// What was used for one question, or for all of them.
pub fn usage(
    client: &Client,
    question: Option<&QuestionName>,
    limit: u16,
    json: bool,
) -> Result<()> {
    let question = question.map(|name| client.find_question(name));
    let report = client.usage(question.transpose()?, limit.into())?;
    if json {
        return print_json(&report);
    }
    print(&text(&report))
}

fn text(report: &UsageReport) -> String {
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
                short(call.question_id),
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
                "STARTED", "QUESTION", "PHASE", "MODEL", "STATE", "INPUT", "OUTPUT",
            ],
            &rows,
        );
    }
    let _ = writeln!(text, "\n{ESTIMATES}");
    text
}
