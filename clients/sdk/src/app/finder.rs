//! What a person fills in to look something up without a model.

use std::collections::BTreeMap;

use crate::error::{Error, Result};
use crate::models::Tool;
use crate::requests::NewLookup;
use crate::typed;

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Field {
    Text,
    File,
    Table,
    Filters,
    Group,
    Lines,
    Revision,
    Source,
    Since,
    Until,
}

impl Field {
    pub fn label(self, tool: Tool) -> &'static str {
        match self {
            Self::Text => match tool {
                Tool::Files => "Path",
                Tool::Open => "What",
                Tool::Related => "Name",
                Tool::Impact => "Change",
                Tool::Rows => "Text",
                _ => "Words",
            },
            Self::File => "File",
            Self::Table => "Table",
            Self::Filters => "Conditions",
            Self::Group => "Count by",
            Self::Lines => "Lines",
            Self::Revision if tool == Tool::Impact => "Compare with",
            Self::Revision => "Revision",
            Self::Source if tool == Tool::Impact => "Change is in",
            Self::Source => "Only in",
            Self::Since => "Since",
            Self::Until => "Until",
        }
    }

    /// What can be written there.
    pub fn example(self, tool: Tool) -> &'static str {
        match self {
            Self::Text => match tool {
                Tool::Files => "a part of the path, or *.sql",
                Tool::Open => "SHOP-12, docs/ordering.md, change 102, commit 1a2b3c4",
                Tool::Related => "what is defined, called, sent or received",
                Tool::Impact => "102, commit 1a2b3c4, or 101 in orders, 7 in shipping",
                Tool::Rows => "only rows that have this text",
                Tool::State => "optional",
                Tool::History => "what the commits are about",
                Tool::Search => "refund deadline",
            },
            Self::File => "src/OrdersController.cs",
            Self::Table => "requests",
            Self::Filters => "Status=500; Message~timeout; DurationMs>1000",
            Self::Group => "Operation; Status",
            Self::Lines => "10-40",
            Self::Revision if tool == Tool::Impact => "optional; otherwise the default branch",
            Self::Revision => "a branch, tag or commit",
            Self::Source if tool == Tool::Impact => "only needed when several have such a change",
            Self::Source => "the names of systems; empty means all",
            Self::Since => "2026-01-31, or 2h or 3d ago",
            Self::Until => "the same",
        }
    }
}

/// What a tool finds.
pub fn about(tool: Tool) -> &'static str {
    match tool {
        Tool::Search => "passages in code, documents, tickets and mails",
        Tool::Files => "files by their path",
        Tool::Open => "one file, ticket, change, commit or mail",
        Tool::Related => "what defines, calls, uses, sends or receives something",
        Tool::Impact => "what a change breaks in all repositories",
        Tool::History => "commits about something, or those of one file",
        Tool::State => "how builds, deployments, workloads and alerts are now",
        Tool::Rows => "logs, requests and measurements",
    }
}

/// The tools in the order in which people need them.
pub const TOOLS: [Tool; 8] = [
    Tool::Search,
    Tool::Open,
    Tool::Files,
    Tool::Related,
    Tool::Impact,
    Tool::History,
    Tool::State,
    Tool::Rows,
];

pub struct Finder {
    pub tool: Tool,
    values: BTreeMap<Field, String>,
    pub error: Option<Error>,
}

impl Default for Finder {
    fn default() -> Self {
        Self {
            tool: Tool::Search,
            values: BTreeMap::new(),
            error: None,
        }
    }
}

impl Finder {
    /// What can be filled in for the chosen tool.
    pub fn fields(&self) -> &'static [Field] {
        use Field::{File, Filters, Group, Lines, Revision, Since, Source, Table, Text, Until};
        match self.tool {
            Tool::Search => &[Text, Source, Since, Until],
            Tool::Open => &[Text, Lines, Revision, Source],
            Tool::Files | Tool::Related | Tool::State => &[Text, Source],
            Tool::Impact => &[Text, Revision, Source],
            Tool::History => &[Text, File, Source, Since, Until],
            Tool::Rows => &[Table, Filters, Group, Text, Source, Since, Until],
        }
    }

    /// Chooses the tool that is `by` places further on, starting over at the end.
    pub fn turn(&mut self, by: isize) {
        let at = TOOLS.iter().position(|tool| *tool == self.tool);
        let at = at.unwrap_or(0).cast_signed() + by;
        self.tool = TOOLS[at.rem_euclid(TOOLS.len().cast_signed()).cast_unsigned()];
        self.error = None;
    }

    pub fn value(&self, field: Field) -> &str {
        self.values.get(&field).map_or("", String::as_str)
    }

    pub fn value_mut(&mut self, field: Field) -> &mut String {
        self.values.entry(field).or_default()
    }

    /// Only what belongs to the chosen tool is sent, also when more has been filled in.
    pub(super) fn request(&self) -> Result<NewLookup> {
        let given = |field: Field| match self.fields().contains(&field) {
            true => self.value(field).trim(),
            false => "",
        };
        let time = |field: Field| match given(field) {
            "" => Ok(String::new()),
            text => typed::moment(text),
        };
        let needed = match self.tool {
            Tool::Rows => given(Field::Table),
            Tool::History => match given(Field::Text) {
                "" => given(Field::File),
                text => text,
            },
            Tool::State => "nothing",
            _ => given(Field::Text),
        };
        if needed.is_empty() {
            return Err(Error::invalid(match self.tool {
                Tool::Rows => "name a table",
                Tool::Open => "write what to open",
                Tool::Impact => "write which change",
                _ => "write what to look for",
            }));
        }
        let mut lookup = NewLookup::new(self.tool);
        let text = given(Field::Text).to_owned();
        match self.tool {
            Tool::Open | Tool::Impact => lookup.reference = text,
            _ => lookup.about = text,
        }
        if self.tool == Tool::History {
            lookup.reference = given(Field::File).into();
        }
        if !given(Field::Lines).is_empty() {
            (lookup.first, lookup.last) = typed::lines(given(Field::Lines))?;
        }
        lookup.revision = given(Field::Revision).into();
        lookup.table = given(Field::Table).into();
        lookup.filters = typed::conditions(given(Field::Filters))?;
        lookup.group = typed::names(given(Field::Group));
        lookup.sources = typed::names(given(Field::Source));
        lookup.since = time(Field::Since)?;
        lookup.until = time(Field::Until)?;
        lookup.check()?;
        Ok(lookup)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn finder(tool: Tool, values: &[(Field, &str)]) -> Finder {
        let mut finder = Finder {
            tool,
            ..Finder::default()
        };
        for (field, value) in values {
            *finder.value_mut(*field) = (*value).to_owned();
        }
        finder
    }

    #[test]
    fn fields_become_a_lookup() {
        let rows = finder(
            Tool::Rows,
            &[
                (Field::Table, " requests "),
                (Field::Filters, "Status=500; DurationMs>10"),
                (Field::Group, "Operation"),
                (Field::Text, "timeout"),
                (Field::Source, "logs, metrics"),
                (Field::Since, "2026-01-31"),
            ],
        );
        let lookup = rows.request().unwrap();
        assert_eq!(lookup.table, "requests");
        assert_eq!((lookup.filters.len(), &*lookup.about), (2, "timeout"));
        assert_eq!(lookup.group, ["Operation"]);
        assert_eq!(lookup.sources, ["logs", "metrics"]);
        assert_eq!((&*lookup.since, &*lookup.until), ("2026-01-31", ""));

        let open = finder(
            Tool::Open,
            &[
                (Field::Text, "docs/a.md"),
                (Field::Lines, "3-9"),
                (Field::Revision, "v1"),
            ],
        );
        let lookup = open.request().unwrap();
        assert_eq!((&*lookup.reference, &*lookup.about), ("docs/a.md", ""));
        assert_eq!((lookup.first, lookup.last), (3, 9));
        assert_eq!(lookup.revision, "v1");

        let impact = finder(
            Tool::Impact,
            &[(Field::Text, "102"), (Field::Revision, "release")],
        );
        let lookup = impact.request().unwrap();
        assert_eq!((&*lookup.reference, &*lookup.about), ("102", ""));
        assert_eq!(lookup.revision, "release");

        let history = finder(Tool::History, &[(Field::File, "a.cs")]);
        let lookup = history.request().unwrap();
        assert_eq!((&*lookup.reference, &*lookup.about), ("a.cs", ""));
    }

    #[test]
    fn what_was_filled_in_for_another_tool_is_not_sent() {
        let mut finder = finder(
            Tool::Search,
            &[
                (Field::Text, "refunds"),
                (Field::Since, "2h"),
                (Field::Lines, "wrong"),
                (Field::Table, "requests"),
            ],
        );
        let lookup = finder.request().unwrap();
        assert_eq!((&*lookup.table, lookup.first), ("", 0));
        assert_ne!(lookup.since, "");
        finder.tool = Tool::Files;
        assert_eq!(finder.request().unwrap().since, "");
    }

    #[test]
    fn mistakes_are_found_before_anything_is_sent() {
        for (tool, field, value) in [
            (Tool::Search, Field::Text, " "),
            (Tool::Open, Field::Text, ""),
            (Tool::Impact, Field::Text, ""),
            (Tool::History, Field::Text, ""),
            (Tool::Rows, Field::Text, "timeout"),
            (Tool::Open, Field::Lines, "9-3"),
            (Tool::Search, Field::Since, "yesterday"),
            (Tool::Rows, Field::Filters, "Status"),
        ] {
            let mut finder = finder(tool, &[(field, value)]);
            if field != Field::Text {
                *finder.value_mut(Field::Text) = "x".into();
                *finder.value_mut(Field::Table) = "x".into();
            }
            assert!(finder.request().is_err(), "{tool} {field:?} {value:?}");
        }
        assert!(finder(Tool::State, &[]).request().is_ok());
    }

    #[test]
    fn every_tool_can_be_reached() {
        let mut finder = Finder::default();
        let mut seen = Vec::new();
        for _ in TOOLS {
            seen.push(finder.tool);
            assert!(!finder.fields().is_empty() && !about(finder.tool).is_empty());
            finder.turn(1);
        }
        assert_eq!((seen.as_slice(), finder.tool), (&TOOLS[..], Tool::Search));
        for tool in Tool::ALL {
            assert!(seen.contains(tool), "{tool}");
        }
        finder.turn(-1);
        assert_eq!(finder.tool, Tool::Rows);
    }
}
