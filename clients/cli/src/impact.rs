//! What a change breaks, for a person or for a script that must not go on.

use std::fmt::Write as _;
use std::path::PathBuf;

use serde::Serialize;
use turul_sdk::describe::{GAPS, MORE, NOTHING};
use turul_sdk::error::Result;
use turul_sdk::git::Uncommitted;
use turul_sdk::models::{Found, Item, Severity, Value};
use turul_sdk::requests::NewLookup;
use turul_sdk::{Client, Error, Kind, Stop, Text};

use crate::args::ImpactArguments;
use crate::look::{READING, chosen, one};
use crate::output::{BOLD, DIM, Progress, note, print, print_json, section, severity};

pub const FOUND: u8 = 7;

const COMPARISON: &str = "comparison";
const PROBLEM: &str = "impact";
const LINES: &str = "diff";

/// What was found, with the local work that was sent along.
#[derive(Serialize)]
struct Answer<'a> {
    #[serde(flatten)]
    found: &'a Found,
    #[serde(skip_serializing_if = "Option::is_none")]
    uncommitted: Option<&'a Uncommitted>,
}

pub fn impact(client: &Client, arguments: ImpactArguments, json: bool) -> Result<u8> {
    let work = match arguments.uncommitted {
        true => {
            let directory = arguments.repo.unwrap_or_else(|| PathBuf::from("."));
            Some(Uncommitted::read(&directory, None)?)
        }
        false => None,
    };
    let mut lookup = match &work {
        Some(work) => work.impact()?,
        None => NewLookup::impact(arguments.change.join(" ")),
    };
    if let Some(source) = arguments.source {
        let _ = write!(lookup.reference, " in {source}");
    }
    lookup.revision = arguments.base.unwrap_or_default();
    let lookup = lookup.together_with(&arguments.with);
    lookup.check()?;
    let profile = chosen(client, arguments.profile)?;
    if let Some(work) = work.as_ref().filter(|_| !json) {
        describe(work);
    }
    let pending = work.as_ref().map(Uncommitted::pending).unwrap_or_default();
    let mut progress = Progress::new(json);
    progress.hint(READING);
    let found = client.compare(&profile, &lookup, &pending, &Stop::default())?;
    drop(progress);
    if json {
        print_json(&Answer {
            found: &found,
            uncommitted: work.as_ref(),
        })?;
    } else {
        print(&text(&found, arguments.lines))?;
    }
    judge(&found, arguments.fail_on.map(Severity::from))
}

fn describe(work: &Uncommitted) {
    note(&format!("Sending {}:", work.summary()));
    for file in &work.files {
        note(&format!("  {}", file.about()));
    }
    for skipped in &work.skipped {
        note(&format!("  {}", skipped.about()));
    }
}

fn detail<'a>(item: &'a Item, name: &str) -> Option<&'a Value> {
    let known = |(detail, _): &(&Text, _)| detail.raw() == name;
    Some(item.details.iter().find(known)?.1)
}

fn text(found: &Found, lines: bool) -> String {
    let mut text = String::new();
    let shown = |item: &&Item| lines || item.kind.raw() != LINES;
    for item in found.items.iter().filter(shown) {
        if !text.is_empty() {
            text.push('\n');
        }
        text += &match item.kind.raw() {
            PROBLEM => problem(item),
            _ => one(item),
        };
    }
    if found.items.is_empty() {
        let _ = writeln!(text, "{NOTHING}");
    }
    let gaps: Vec<_> = found.gaps.iter().map(Text::line).collect();
    text += &section(GAPS, &gaps);
    if found.cut {
        let _ = writeln!(text, "\n{MORE}");
    }
    text
}

/// What breaks comes first, and then where.
fn problem(item: &Item) -> String {
    let mut text = format!(
        "{} {BOLD}{}{BOLD:#}\n  {} in {}",
        rank(item).map_or_else(|_| "PROBLEM".into(), severity),
        item.title.line(),
        item.place.line(),
        item.source.line(),
    );
    if let Some(certainty) = detail(item, "certainty") {
        let _ = write!(text, ", {certainty}");
    }
    text.push('\n');
    for line in item.text.lines() {
        let line = format!("  {DIM}|{DIM:#} {}", Text::from(line).code());
        let _ = writeln!(text, "{}", line.trim_end());
    }
    text
}

fn rank(item: &Item) -> Result<Severity> {
    let known = detail(item, "severity").unwrap_or(&Value::Null);
    serde_json::to_value(known)
        .and_then(serde_json::from_value)
        .map_err(|_| Error::protocol("the server gave a problem a severity that is not known"))
}

/// How the command ends. A change that was not compared never counts as harmless.
fn judge(found: &Found, fail_on: Option<Severity>) -> Result<u8> {
    let Some(level) = fail_on else { return Ok(0) };
    if !found.items.iter().any(|item| item.kind.raw() == COMPARISON) {
        return Err(Error::new(
            Kind::NotFound,
            "not_compared",
            "the change was not compared, so nobody can tell what it breaks",
        ));
    }
    let mut code = 0;
    for item in found.items.iter().filter(|item| item.kind.raw() == PROBLEM) {
        if rank(item)? >= level {
            code = FOUND;
        }
    }
    Ok(code)
}

#[cfg(test)]
mod tests {
    use serde_json::{Value, json};

    use super::*;

    fn found(items: &[(&str, Value)]) -> Found {
        let items = items.iter().map(|(kind, severity)| {
            json!({"kind": kind, "source": "shipping", "title": "it\u{1b}[2J breaks",
                "place": "src/worker.ts", "text": "Why.\n\nGaps:\n", "open": {"tool": "open"},
                "details": {"severity": severity, "certainty": "proven"}})
        });
        serde_json::from_value(json!({"items": items.collect::<Vec<_>>()})).expect("items")
    }

    #[test]
    fn only_what_is_severe_enough_ends_a_script() {
        let all = found(&[("comparison", json!(null)), ("impact", json!("medium"))]);
        assert_eq!(judge(&all, None).unwrap(), 0);
        assert_eq!(judge(&all, Some(Severity::High)).unwrap(), 0);
        assert_eq!(judge(&all, Some(Severity::Medium)).unwrap(), FOUND);
        assert_eq!(judge(&all, Some(Severity::Low)).unwrap(), FOUND);
    }

    #[test]
    fn what_nobody_knows_is_never_harmless() {
        let level = Some(Severity::Critical);
        let error = judge(&found(&[]), level).unwrap_err();
        assert_eq!((error.kind, &*error.code), (Kind::NotFound, "not_compared"));
        assert_eq!(judge(&found(&[]), None).unwrap(), 0);
        for strange in [json!("fatal"), json!(null), json!(7)] {
            let all = found(&[("comparison", json!(null)), ("impact", strange)]);
            assert_eq!(judge(&all, level).unwrap_err().kind, Kind::Protocol);
        }
    }

    #[test]
    fn what_breaks_comes_first() {
        let all = found(&[("impact", json!("high")), ("diff", json!(null))]);
        let plain = |lines| anstream::adapter::strip_str(&text(&all, lines)).to_string();
        assert_eq!(
            plain(false),
            "HIGH it\u{fffd}[2J breaks\n  src/worker.ts in shipping, proven\n  | Why.\n  |\n  \
             | Gaps:\n"
        );
        assert!(plain(true).contains("diff src/worker.ts in shipping"));
    }
}
