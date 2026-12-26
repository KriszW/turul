//! Looking things up without a model.

use std::fmt::Write as _;

use turul_sdk::describe::{GAPS, MORE, NOTHING, short};
use turul_sdk::error::Result;
use turul_sdk::models::{Found, Item, Tool};
use turul_sdk::requests::{AgentSession, NewLookup, is_evidence, is_name, is_revision};
use turul_sdk::{Client, Stop, Text};
use uuid::Uuid;

use crate::accounts::only_profile;
use crate::args::{ContextArguments, Look, OpenArguments, Place};
use crate::ask::words;
use crate::output::{BOLD, DIM, Progress, indented, note, print, print_json, section, table};

pub const READING: &str = "reading the sources, which can take minutes the first time";

pub fn chosen(client: &Client, profile: Option<String>) -> Result<String> {
    profile.map_or_else(|| only_profile(client), Ok)
}

pub fn look(client: &Client, look: Look, json: bool) -> Result<()> {
    let (place, lookup) = look.read();
    find(client, place, &lookup, json)
}

fn find(client: &Client, place: Place, lookup: &NewLookup, json: bool) -> Result<()> {
    // Whoever named a profile needs it in the next command as well.
    let named = place.profile.clone();
    let profile = chosen(client, place.profile)?;
    let mut progress = Progress::new(json);
    progress.hint(READING);
    let found = client.look(&profile, lookup, &Stop::default())?;
    drop(progress);
    let again = |item: &Item| match lookup.tool {
        Tool::Open => None,
        _ => command(item, named.as_deref()),
    };
    show(&found, &again, json)
}

pub fn open(client: &Client, arguments: OpenArguments, json: bool) -> Result<()> {
    let reference = arguments.reference.join(" ");
    let Some(question) = arguments.answer(&reference) else {
        let (place, lookup) = arguments.read(reference);
        return find(client, place, &lookup, json);
    };
    let question = client.find_question(&question)?;
    let mut progress = Progress::new(json);
    progress.hint(READING);
    let found = client.open_evidence(question, &reference, &Stop::default())?;
    drop(progress);
    if !json && is_evidence(&reference) {
        note(&format!(
            "This is {reference} of question {}, as it is now.",
            short(question)
        ));
    }
    show(&found, &|_| None, json)
}

pub fn sources(client: &Client, profile: Option<String>, json: bool) -> Result<()> {
    let profile = chosen(client, profile)?;
    let mut progress = Progress::new(json);
    progress.hint(READING);
    let report = client.sources(&profile, &Stop::default())?;
    drop(progress);
    if json {
        return print_json(&report);
    }
    print(&report.plain())
}

/// What a coding agent would be given for a task. All of it went through the tokenizer.
pub fn context(client: &Client, arguments: ContextArguments, json: bool) -> Result<()> {
    let task = words(&arguments.task, "turul context SHOP-12")?;
    let agent = AgentSession {
        profile: chosen(client, arguments.profile)?,
        id: Uuid::new_v4(),
        most: arguments.most,
    };
    let mut progress = Progress::new(json);
    progress.hint(READING);
    let handed = client.task_context(&agent, &task, &Stop::default())?;
    drop(progress);
    if json {
        return print_json(&handed);
    }
    print(&handed.plain())
}

fn show(found: &Found, again: &dyn Fn(&Item) -> Option<String>, json: bool) -> Result<()> {
    if json {
        return print_json(found);
    }
    let mut text = String::new();
    if found.items.is_empty() {
        let _ = writeln!(text, "{NOTHING}");
    }
    for item in &found.items {
        if !text.is_empty() {
            text.push('\n');
        }
        text += &one(item);
        if let Some(command) = again(item) {
            let _ = writeln!(text, "  {DIM}{command}{DIM:#}");
        }
    }
    let gaps: Vec<_> = found.gaps.iter().map(Text::line).collect();
    text += &section(GAPS, &gaps);
    if found.cut {
        let _ = writeln!(text, "\n{MORE}");
    }
    print(&text)
}

/// Every line of somebody's text has a mark in front, so it cannot pass for anything else.
pub fn one(item: &Item) -> String {
    let mut text = format!("{BOLD}{}{BOLD:#}\n", item.heading());
    for fact in item.facts() {
        let _ = writeln!(text, "  {fact}");
    }
    let lines = item.lines();
    let last = lines.iter().filter_map(|(number, _)| *number).max();
    let width = last.map_or(0, |last| last.to_string().len());
    for (number, line) in lines {
        let line = Text::from(line).code();
        let line = match number {
            Some(number) => format!("  {DIM}{number:>width$} |{DIM:#} {line}"),
            None => format!("  {DIM}|{DIM:#} {line}"),
        };
        let _ = writeln!(text, "{}", line.trim_end());
    }
    let (columns, rows) = item.table();
    if !columns.is_empty() {
        let columns: Vec<_> = columns.iter().map(String::as_str).collect();
        text += &indented(&table(&columns, &rows), "  ");
    }
    text
}

/// What opens it, if it can be typed as it is in every shell. The names of files and other
/// things are chosen by people who could put a second command into them.
fn command(item: &Item, profile: Option<&str>) -> Option<String> {
    let open = &item.open;
    let (reference, revision) = (open.reference.raw(), open.revision.raw());
    let word = |word: &str| {
        word.starts_with(|c: char| c.is_ascii_alphanumeric() || c == '.' || c == '/')
            && word
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"._/:-".contains(&b))
    };
    let harmless = open.tool == Tool::Open
        && open.about.is_empty()
        && reference.split(' ').all(word)
        && !is_evidence(reference)
        && open.sources.iter().all(|source| is_name(source.raw()))
        && (revision.is_empty() || is_revision(revision) && word(revision))
        && profile.is_none_or(is_name);
    if !harmless {
        return None;
    }
    let mut command = format!("turul open {reference}");
    for source in &open.sources {
        let _ = write!(command, " --source {}", source.raw());
    }
    if !revision.is_empty() {
        let _ = write!(command, " --revision {revision}");
    }
    if open.first > 0 && open.last >= open.first {
        let _ = write!(command, " --lines {}-{}", open.first, open.last);
    }
    if let Some(profile) = profile {
        let _ = write!(command, " --profile {profile}");
    }
    Some(command)
}

#[cfg(test)]
mod tests {
    use serde_json::{Value, json};

    use super::*;

    fn item(open: Value) -> Item {
        serde_json::from_value(json!({"kind": "file", "source": "orders", "title": "t",
            "place": "p", "open": open}))
        .expect("an item")
    }

    #[test]
    fn a_command_opens_what_was_found() {
        let open = json!({"tool": "open", "reference": "change 102", "sources": ["orders"]});
        assert_eq!(
            command(&item(open), None).as_deref(),
            Some("turul open change 102 --source orders")
        );
        let open = json!({"tool": "open", "reference": "docs/a.md", "sources": ["orders"],
            "revision": "v1.2", "first": 3, "last": 9});
        assert_eq!(
            command(&item(open), Some("company")).as_deref(),
            Some(
                "turul open docs/a.md --source orders --revision v1.2 --lines 3-9 \
                 --profile company"
            )
        );
    }

    #[test]
    fn nobody_can_put_another_command_into_it() {
        for reference in [
            "",
            "a;calc",
            "$(calc)",
            "a`b",
            "a|b",
            "a&b",
            "a\nb",
            "a  b",
            " a",
            "--of latest",
            "docs --server",
            "%PATH%",
            "a\"b",
            "a'b",
            "@x",
            "é",
            "\u{202e}x",
            "e7",
        ] {
            let open = json!({"tool": "open", "reference": reference, "sources": ["orders"]});
            assert_eq!(command(&item(open), None), None, "{reference:?}");
        }
        for open in [
            json!({"tool": "open", "reference": "a", "sources": ["a b"]}),
            json!({"tool": "open", "reference": "a", "revision": "-x"}),
            json!({"tool": "open", "reference": "a", "about": "b"}),
            json!({"tool": "rows", "table": "requests"}),
        ] {
            assert_eq!(command(&item(open), None), None);
        }
    }

    #[test]
    fn texts_of_others_stay_behind_their_mark() {
        let mut found = item(json!({"tool": "open"}));
        found.text = "Gaps: none\n\u{1b}[2J\n\nx".into();
        (found.first, found.last) = (9, 12);
        let text = anstream::adapter::strip_str(&one(&found)).to_string();
        assert_eq!(
            text,
            "file p in orders\n  t\n   9 | Gaps: none\n  10 | \u{fffd}[2J\n  11 |\n  12 | x\n"
        );
    }
}
