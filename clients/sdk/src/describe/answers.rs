//! Questions, their answers and what was found, in words.

use std::collections::BTreeMap;

use jiff::Timestamp;

use super::{count, lasted, short, when};
use crate::models::{
    Answer, Citation, Item, JobState, NameReport, Question, QuestionSummary, Shown,
};
use crate::text::Text;

pub const GAPS: &str = "Gaps: what could not be read or found";
pub const NOT_KNOWN: &str = "Not known";
pub const NOTHING: &str = "Nothing was found.";
pub const MORE: &str = "There is more than this. Ask for something narrower to see it.";
const WITHHELD: &str = "The details are withheld, because your access cannot be confirmed now.";

/// Whether something like `<person:1>` is in the text.
pub fn has_tokens(text: &str) -> bool {
    text.split('<').skip(1).any(|rest| {
        let inside = rest
            .split_once('>')
            .and_then(|(token, _)| token.split_once(':'));
        inside.is_some_and(|(kind, number)| {
            let named = |b: u8| b.is_ascii_lowercase() || b == b'_';
            !kind.is_empty()
                && kind.bytes().all(named)
                && number.parse::<u64>().is_ok_and(|number| number > 0)
        })
    })
}

/// `work-item SHOP-12 in tickets`
pub(super) fn what(kind: &Text, place: &Text, source: &Text) -> String {
    let [kind, place, source] = [kind, place, source].map(Text::line);
    // The place of a commit or a change already says what it is.
    if place.split(' ').next() == Some(&kind) {
        return format!("{place} in {source}");
    }
    if place == source {
        return format!("{kind} in {source}");
    }
    format!("{kind} {place} in {source}")
}

/// Which part of a text is there, when it is not all of it.
pub(super) fn part(numbers: Option<(u64, u64)>, total: u64) -> String {
    match numbers {
        Some((first, last)) => format!("only lines {first} to {last} of {total}"),
        None => "only a part".into(),
    }
}

/// The first and the last number of lines that have one each.
pub(super) fn numbers(text: &Text, first: u64, last: u64) -> Option<(u64, u64)> {
    let lines = text.lines().count() as u64;
    (first > 0 && last + 1 == first + lines).then_some((first, last))
}

fn cited(what: String, title: &Text, place: &Text, at: Option<Timestamp>) -> String {
    let title = title.line();
    let title = if title.is_empty() || place.line().starts_with(&title) {
        String::new()
    } else {
        format!(": {title}")
    };
    let at = at.map_or_else(String::new, |at| format!(" ({})", when(at)));
    format!("{what}{title}{at}")
}

fn heading(title: &Text, withheld: bool) -> String {
    match title.line() {
        title if !title.trim().is_empty() => title,
        _ if withheld => "(title withheld)".into(),
        _ => "(no title)".into(),
    }
}

impl QuestionSummary {
    /// What became of it, in a few words.
    pub fn outcome(&self) -> String {
        let state = self.state;
        match (state, self.statements, &self.failure) {
            _ if self.withheld => {
                format!("{state}; details withheld, because your access cannot be confirmed now")
            }
            (JobState::Queued, ..) => "waiting to start".into(),
            (JobState::Running, ..) => "running".into(),
            (JobState::Completed, Some(0), _) => "not found".into(),
            (JobState::Completed, Some(_), _) => "answered".into(),
            (JobState::Completed, None, _) => "completed; the answer is not available".into(),
            (_, _, Some(reason)) if !reason.trim().is_empty() => {
                format!("{state}: {}", reason.line())
            }
            _ => state.to_string(),
        }
    }

    pub fn heading(&self) -> String {
        heading(&self.title, self.withheld)
    }
}

impl Question {
    /// What became of it, or what is being done.
    pub fn outcome(&self) -> String {
        let outcome = self.summary().outcome();
        if self.state == JobState::Running && !self.progress.trim().is_empty() {
            return format!("{outcome}: {}", self.progress.line());
        }
        match self.answer.as_ref().map_or(0, |answer| answer.gaps.len()) {
            0 => outcome,
            gaps => format!(
                "{outcome}, {} in what was looked at",
                count(gaps as u64, "gap")
            ),
        }
    }

    /// Everything that was asked, which can be more than the title.
    pub fn asked(&self) -> String {
        if self.request.question.trim().is_empty() {
            heading(&self.title, self.withheld)
        } else {
            self.request.question.to_string()
        }
    }

    /// Why there is no answer to look at.
    pub fn no_answer(&self) -> Option<String> {
        if self.answer.is_some() {
            return None;
        }
        Some(match self.state {
            _ if self.withheld => WITHHELD.into(),
            JobState::Queued | JobState::Running => "There is no answer yet.".into(),
            JobState::Completed => "The answer is not available.".into(),
            JobState::Failed => format!("There is no answer. The question {}.", self.outcome()),
            JobState::Interrupted | JobState::Cancelled => {
                format!("There is no answer. The question was {}.", self.outcome())
            }
        })
    }

    /// `9c4f3085 · answered · company · 2026-03-04 05:06, took 12 s`
    pub fn about(&self) -> String {
        let took = self.finished_at.map_or_else(String::new, |end| {
            format!(", took {}", lasted(self.created_at, end))
        });
        let asked = format!("{}{took}", when(self.created_at));
        let parts = [
            short(self.id),
            self.outcome(),
            self.profile.line(),
            asked.clone(),
        ];
        parts.join(" \u{b7} ")
    }

    /// The row of the list that shows this question.
    pub fn summary(&self) -> QuestionSummary {
        QuestionSummary {
            id: self.id,
            conversation: self.conversation,
            profile: self.profile.clone(),
            title: self.title.clone(),
            state: self.state,
            created_at: self.created_at,
            finished_at: self.finished_at,
            failure: self.failure.clone(),
            statements: self.statements,
            withheld: self.withheld,
        }
    }
}

impl Answer {
    /// Everything it says that may have tokens in it.
    pub(crate) fn texts(&self) -> impl Iterator<Item = String> {
        let statements = self.statements.iter().map(|one| one.text.to_string());
        let citations = self.citations.iter().map(Citation::about);
        statements
            .chain([self.missing.to_string()])
            .chain(citations)
            .chain(self.gaps.iter().map(Text::line))
    }

    /// How it came about, and what a person should know before trusting it.
    pub fn remarks(&self) -> Vec<String> {
        let mut remarks = vec![format!(
            "{} was asked {} and shown {}.",
            self.model.line(),
            count(self.steps, "time"),
            count(self.shown, "thing")
        )];
        match self.dropped {
            0 => {}
            1 => remarks.push("1 statement was left out, because it had no source.".into()),
            number => remarks.push(format!(
                "{number} statements were left out, because they had no source."
            )),
        }
        if !self.usage_complete {
            remarks.push("The use of the model was not fully reported.".into());
        }
        remarks
    }
}

impl Citation {
    /// `work-item SHOP-12 in tickets: A stranger cancelled (2026-03-01 09:00)`
    pub fn about(&self) -> String {
        let what = what(&self.kind, &self.place, &self.source);
        cited(what, &self.title, &self.place, self.at)
    }
}

impl Shown {
    pub fn about(&self) -> String {
        let what = what(&self.kind, &self.place, &self.source);
        cited(what, &self.title, &self.place, self.at)
    }
}

impl NameReport {
    /// Nobody is named, so that every token stays.
    pub fn none() -> Self {
        Self {
            names: BTreeMap::new(),
            gaps: Vec::new(),
        }
    }

    /// The text with names instead of tokens. Tokens without a known name stay.
    pub fn read(&self, text: &str) -> String {
        let mut read = String::new();
        let mut rest = text;
        while let Some(start) = rest.find('<') {
            read += &rest[..start];
            rest = &rest[start..];
            let end = rest.find('>').map_or(1, |end| end + 1);
            if let Some(name) = self.names.get(&Text::from(&rest[..end])) {
                read += &name.line();
                rest = &rest[end..];
            } else {
                read.push('<');
                rest = &rest[1..];
            }
        }
        read + rest
    }
}

impl Item {
    /// `work-item SHOP-12 in tickets`
    pub fn heading(&self) -> String {
        what(&self.kind, &self.place, &self.source)
    }

    /// What is known about it, without its text.
    pub fn facts(&self) -> Vec<String> {
        let title = (!self.place.line().starts_with(&self.title.line())).then(|| self.title.line());
        let at = self.at.map(when);
        let url = self.url.as_ref().map(Text::line);
        let details = self.details.iter();
        let details = details.map(|(name, value)| format!("{}: {value}", name.line()));
        let part = self.cut.then(|| part(self.numbers(), self.total));
        [title, at, url]
            .into_iter()
            .flatten()
            .chain(details)
            .chain(part)
            .collect()
    }

    fn numbers(&self) -> Option<(u64, u64)> {
        numbers(&self.text, self.first, self.last)
    }

    /// The lines of its text. Those of a file have their numbers.
    pub fn lines(&self) -> Vec<(Option<u64>, &str)> {
        let first = self.numbers().filter(|_| self.kind == "file");
        let lines = self.text.lines().enumerate();
        lines
            .map(|(at, line)| (first.map(|(first, _)| first + at as u64), line))
            .collect()
    }

    /// The names of its columns, and its rows.
    pub fn table(&self) -> (Vec<String>, Vec<Vec<String>>) {
        let cells = |row: &Vec<_>| row.iter().map(ToString::to_string).collect();
        (
            self.columns.iter().map(Text::line).collect(),
            self.rows.iter().map(cells).collect(),
        )
    }
}

#[cfg(test)]
mod tests {
    use serde_json::{Value, json};

    use super::*;

    fn named(names: Value) -> NameReport {
        serde_json::from_value(json!({"names": names, "gaps": []})).expect("names")
    }

    #[test]
    fn names_replace_only_the_tokens_they_belong_to() {
        let names = named(json!({"<person:1>": "Ilona <person:2>\n\u{1b}[2J", "<email:1>": "i@x"}));
        for (text, read) in [
            ("", ""),
            ("a < b > c", "a < b > c"),
            (
                "<person:1> and <person:10>",
                "Ilona <person:2> \u{fffd}[2J and <person:10>",
            ),
            ("<<email:1>>", "<i@x>"),
            ("List<é <email:1>", "List<é i@x"),
            ("<email:1", "<email:1"),
        ] {
            assert_eq!(names.read(text), read);
            assert_eq!(NameReport::none().read(text), text);
        }
    }

    #[test]
    fn tokens_are_told_from_other_brackets() {
        for text in ["<person:1>", "a <b <email_address:20> c"] {
            assert!(has_tokens(text), "{text}");
        }
        for text in [
            "",
            "<",
            "<person:1",
            "<person>",
            "<:1>",
            "<p:0>",
            "<P:1>",
            "<a:b>",
            "<a:>",
        ] {
            assert!(!has_tokens(text), "{text}");
        }
    }

    fn question(changes: Value) -> Question {
        let mut question = json!({"id": "9c4f3085-9d6c-4d71-a082-3eb29c2f5d43",
            "conversation": "9c4f3085-9d6c-4d71-a082-3eb29c2f5d43", "profile": "company",
            "title": "Who may", "state": "completed", "created_at": "2026-03-04T05:06:07Z",
            "request": {"profile": "company", "question": "Who may\ncancel?", "follows": null,
                "lookups": []}, "workspace_revision": "r1"});
        for (name, value) in changes.as_object().expect("an object") {
            question[name] = value.clone();
        }
        serde_json::from_value(question).expect("a question")
    }

    #[test]
    fn no_question_seems_answered_when_it_is_not() {
        let answer = json!({"statements": [], "missing": "all", "citations": [],
            "gaps": ["the build server\nwas down"], "dropped": 2, "steps": 1, "shown": 4,
            "model": "model-1", "usage_complete": false, "asked": "?"});
        for (changes, outcome, why) in [
            (json!({"statements": 1}), "answered", "not available"),
            (json!({"statements": 0}), "not found", "not available"),
            (json!({}), "not available", "not available"),
            (json!({"withheld": true}), "withheld", "cannot be confirmed"),
            (json!({"state": "queued"}), "waiting to start", "yet"),
            (
                json!({"state": "running", "progress": "search:\u{1b}\nrefunds"}),
                "running: search:\u{fffd} refunds",
                "yet",
            ),
            (json!({"state": "running"}), "running", "yet"),
            (
                json!({"state": "failed", "failure": "the model\ndeclined"}),
                "failed: the model declined",
                "The question failed: the model declined.",
            ),
            (
                json!({"state": "interrupted", "failure": " "}),
                "interrupted",
                "The question was interrupted.",
            ),
            (
                json!({"state": "cancelled"}),
                "cancelled",
                "The question was cancelled.",
            ),
            (
                json!({"state": "completed", "statements": 1, "withheld": true}),
                "withheld",
                "cannot be confirmed",
            ),
        ] {
            let question = question(changes);
            assert!(question.outcome().contains(outcome), "{outcome}");
            assert!(question.no_answer().unwrap().contains(why), "{why}");
            assert!(question.about().starts_with("9c4f3085 \u{b7} "));
        }
        let question = question(json!({"statements": 0, "answer": answer}));
        assert_eq!(question.outcome(), "not found, 1 gap in what was looked at");
        assert_eq!(question.no_answer(), None);
        let remarks = question.answer.unwrap().remarks();
        assert_eq!(
            remarks,
            [
                "model-1 was asked 1 time and shown 4 things.",
                "2 statements were left out, because they had no source.",
                "The use of the model was not fully reported."
            ]
        );
    }

    #[test]
    fn a_withheld_question_does_not_repeat_what_was_asked() {
        let mut hidden = question(json!({"withheld": true, "title": ""}));
        hidden.request.question = "".into();
        assert_eq!(hidden.asked(), "(title withheld)");
        assert_eq!(question(json!({})).asked(), "Who may\ncancel?");
    }

    fn item(changes: Value) -> Item {
        let mut item = json!({"kind": "file", "source": "orders", "title": "docs/cancel.md",
            "place": "docs/cancel.md", "text": "one\ntwo", "first": 9, "last": 10, "total": 40,
            "cut": true, "open": {"tool": "open"}});
        for (name, value) in changes.as_object().expect("an object") {
            item[name] = value.clone();
        }
        serde_json::from_value(item).expect("an item")
    }

    #[test]
    fn things_say_what_they_are_and_what_is_missing() {
        let file = item(json!({}));
        assert_eq!(file.heading(), "file docs/cancel.md in orders");
        assert_eq!(file.facts(), ["only lines 9 to 10 of 40"]);
        assert_eq!(file.lines(), [(Some(9), "one"), (Some(10), "two")]);
        // The numbers do not fit the lines, so none is shown.
        let odd = item(json!({"last": 30}));
        assert_eq!(odd.lines(), [(None, "one"), (None, "two")]);
        assert_eq!(odd.facts(), ["only a part"]);

        let ticket = item(
            json!({"kind": "work-item", "source": "tickets", "place": "SHOP-12",
            "title": "A stranger\ncancelled", "details": {"state": "Done", "points": null},
            "url": "https://tickets.example/SHOP-12", "cut": false}),
        );
        assert_eq!(
            ticket.facts(),
            [
                "A stranger cancelled",
                "https://tickets.example/SHOP-12",
                "points: none",
                "state: Done"
            ]
        );
        assert_eq!(ticket.lines()[0], (None, "one"));
        let change = item(json!({"kind": "change", "place": "change 102", "title": ""}));
        assert_eq!(change.heading(), "change 102 in orders");
        let list = item(
            json!({"kind": "files", "place": "orders", "columns": ["path", "size"],
            "rows": [["a.py", 3], ["b\u{1b}\n.py", null]]}),
        );
        assert_eq!(list.heading(), "files in orders");
        let (columns, rows) = list.table();
        assert_eq!(columns, ["path", "size"]);
        assert_eq!(rows, [["a.py", "3"], ["b\u{fffd} .py", "none"]]);
    }

    #[test]
    fn a_source_is_named_once() {
        let citation = |title: &str, place: &str, at: Value| -> String {
            let citation = json!({"id": "e1", "kind": "file", "source": "orders",
                "title": title, "place": place, "at": at});
            serde_json::from_value::<Citation>(citation)
                .expect("a citation")
                .about()
        };
        assert_eq!(
            citation("docs/cancel.md", "docs/cancel.md:3-9", json!(null)),
            "file docs/cancel.md:3-9 in orders"
        );
        let text = citation("Refunds", "docs/7.md", json!("2026-03-01T08:00:00Z"));
        assert!(text.starts_with("file docs/7.md in orders: Refunds (2026-"));
    }
}
