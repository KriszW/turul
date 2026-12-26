//! What was looked up for a question, in words.

use super::count;
use crate::models::{LookedUp, Tool};
use crate::requests::NewLookup;
use crate::text::clean_line;

/// `search refund deadline`
pub fn wanted(lookup: &NewLookup) -> String {
    let words = [&lookup.table, &lookup.reference, &lookup.about];
    let words = words.into_iter().map(|word| clean_line(word));
    let words: Vec<_> = words.filter(|word| !word.is_empty()).collect();
    format!("{} {}", lookup.tool, words.join(" "))
        .trim_end()
        .to_owned()
}

/// What a tool does while it is at work, and what it has done afterwards.
fn verbs(tool: Tool) -> [&'static str; 2] {
    match tool {
        Tool::Search => ["Searching for", "Searched for"],
        Tool::Files => ["Looking for files", "Looked for files"],
        Tool::Open => ["Opening", "Opened"],
        Tool::Related => ["Tracing", "Traced"],
        Tool::Impact => ["Comparing", "Compared"],
        Tool::History => ["Looking through commits for", "Looked through commits for"],
        Tool::State => ["Checking the state of", "Checked the state of"],
        Tool::Rows => ["Querying", "Queried"],
    }
}

impl LookedUp {
    /// What is being done, or what was done, and with what.
    pub fn doing(&self) -> (&'static str, String) {
        let what = match self.about.line() {
            what if !what.trim().is_empty() => what,
            _ if self.tool == Tool::State => "everything".into(),
            _ => "something".into(),
        };
        (verbs(self.tool)[usize::from(self.done)], what)
    }

    /// How much it has found, once it is done.
    pub fn outcome(&self) -> Option<String> {
        if !self.done {
            return None;
        }
        Some(match self.found.len() as u64 {
            0 if self.gaps.is_empty() => "nothing found".into(),
            0 => "nothing could be read".into(),
            found if self.more => format!("{} of more", count(found, "result")),
            found => count(found, "result"),
        })
    }

    /// `Searched for refund deadline: 2 results`
    pub fn about(&self) -> String {
        let (verb, what) = self.doing();
        let outcome = self.outcome();
        let outcome = outcome.map_or_else(|| "\u{2026}".into(), |outcome| format!(": {outcome}"));
        format!("{verb} {what}{outcome}")
    }
}

#[cfg(test)]
mod tests {
    use serde_json::{Value, json};

    use super::*;

    #[test]
    fn a_lookup_is_named_on_one_line() {
        let search = NewLookup::search("refund\nlaw\u{1b}");
        assert_eq!(wanted(&search), "search refund law\u{fffd}");
        assert_eq!(wanted(&NewLookup::open("SHOP-12")), "open SHOP-12");
        assert_eq!(wanted(&NewLookup::new(Tool::State)), "state");
        let mut rows = NewLookup::new(Tool::Rows);
        rows.table = "requests".into();
        rows.about = "timeout".into();
        assert_eq!(wanted(&rows), "rows requests timeout");
    }

    fn step(changes: Value) -> String {
        let mut step = json!({"step": 1, "tool": "search", "about": "refund\ndeadline",
            "done": true});
        for (name, value) in changes.as_object().expect("an object") {
            step[name] = value.clone();
        }
        let step: LookedUp = serde_json::from_value(step).expect("a step");
        step.about()
    }

    #[test]
    fn a_step_says_what_it_did_and_what_came_of_it() {
        for (changes, about) in [
            (
                json!({"done": false}),
                "Searching for refund deadline\u{2026}",
            ),
            (json!({}), "Searched for refund deadline: nothing found"),
            (
                json!({"found": ["e1"]}),
                "Searched for refund deadline: 1 result",
            ),
            (
                json!({"found": ["e1", "e2"], "more": true}),
                "Searched for refund deadline: 2 results of more",
            ),
            (
                json!({"tool": "open", "about": "SHOP-12", "gaps": ["it is gone"]}),
                "Opened SHOP-12: nothing could be read",
            ),
            (
                json!({"tool": "state", "about": " ", "found": ["e1"]}),
                "Checked the state of everything: 1 result",
            ),
            (
                json!({"tool": "rows", "about": "", "done": false}),
                "Querying something\u{2026}",
            ),
        ] {
            assert_eq!(step(changes), about);
        }
        for tool in Tool::ALL {
            let [now, then] = verbs(*tool);
            assert_ne!(now, then, "{tool}");
        }
    }
}
