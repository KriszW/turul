//! The parts of a review in words.

use super::{count, lasted, thousands, when};
use crate::models::{
    Assessment, Diff, DiffFile, DiffRow, Evidence, Fact, Finding, GraphEdge, GraphNode, GraphView,
    NodeChange, ProfileSummary, Review, ReviewResult, Side, UsageReport, UsageRow, UsageTotal,
};
use crate::text::Text;

pub const AGENT_EVIDENCE: &str = "Only this may reach a coding agent: no names, paths or source.";
pub const NO_ACCOUNTS: &str = "There are no accounts for you to link on this server.";
pub const NO_CONTEXT: &str = "This review looked at no tickets, builds, releases or telemetry.";
pub const NO_GRAPH: &str = "This change is related to nothing Turul knows.";
pub const NO_USAGE: &str = "No model was used.";
pub const ESTIMATES: &str = "Estimates are information from the providers, not an invoice.";
pub const FILE_CUT: &str = "The file is longer than what is shown.";

/// How much something that the reviewers said counts.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Rank {
    Finding,
    Signal,
    Refuted,
}

impl Rank {
    pub fn name(self) -> &'static str {
        match self {
            Self::Finding => "finding",
            Self::Signal => "signal",
            Self::Refuted => "refuted",
        }
    }

    /// Why this is not a finding.
    pub fn note(self) -> Option<&'static str> {
        match self {
            Self::Finding => None,
            Self::Signal => {
                Some("Possible problems that nobody could settle. They are not findings.")
            }
            Self::Refuted => Some("Claims that turned out to be wrong."),
        }
    }
}

impl ReviewResult {
    /// Everything the reviewers said: findings, then signals, then what was refuted.
    pub fn claims(&self) -> impl Iterator<Item = (Rank, &Finding)> {
        let ranked = |rank: Rank, claims| std::iter::repeat(rank).zip(claims);
        ranked(Rank::Finding, self.findings.iter())
            .chain(ranked(Rank::Signal, self.signals.iter()))
            .chain(ranked(Rank::Refuted, self.dismissed.iter()))
    }
}

/// Commit IDs are shortened, names are not.
fn revision(revision: &Text) -> String {
    let line = revision.line();
    let commit = line.len() == 40 && line.bytes().all(|b| b.is_ascii_hexdigit());
    if commit { line[..10].into() } else { line }
}

fn names(names: &[Text]) -> String {
    let names: Vec<_> = names.iter().map(Text::line).collect();
    names.join(", ")
}

impl Review {
    /// The claim with this fingerprint.
    pub fn claim(&self, fingerprint: &Text) -> Option<(Rank, &Finding)> {
        let mut claims = self.result.iter().flat_map(ReviewResult::claims);
        claims.find(|(_, claim)| claim.fingerprint == *fingerprint)
    }

    /// What was asked for and what came of it, as names and values.
    pub fn facts(&self) -> Vec<(&'static str, String)> {
        let mut rows = vec![
            ("Review", self.id.to_string()),
            ("Result", self.outcome()),
            ("Profile", self.profile.line()),
            ("Selected", self.request.selection.to_string()),
        ];
        for (name, selection) in &self.request.related {
            rows.push(("Related", format!("{} at {selection}", name.line())));
        }
        if !self.request.tickets.is_empty() {
            rows.push(("Tickets", names(&self.request.tickets)));
        }
        if !self.request.pending.is_empty() {
            let files = count(self.request.pending.len() as u64, "local file");
            rows.push(("Sent", format!("{files} that no commit has")));
        }
        let ended = self.finished_at.map_or_else(String::new, |end| {
            format!(", took {}", lasted(self.created_at, end))
        });
        rows.push(("Asked", format!("{}{ended}", when(self.created_at))));
        for pin in &self.pins {
            let (base, head) = (revision(&pin.base), revision(&pin.head));
            let range = if base == head {
                head
            } else {
                format!("{base}..{head}")
            };
            let place = format!("{} {range} ({})", pin.source.line(), pin.role);
            rows.push(("Compared", place));
        }
        rows
    }
}

impl ReviewResult {
    /// How far the result can be trusted, as titled lists. Empty ones are left out.
    pub fn trust(&self) -> Vec<(&'static str, Vec<String>)> {
        let mut extent = self.extent();
        if !self.usage_complete {
            extent.push("the use of models was not fully reported".into());
        }
        let mut lists = vec![
            ("Gaps: what went wrong or was left out", self.gaps()),
            ("Limits: what this review could not know", self.limits()),
            ("Looked at", extent),
        ];
        lists.retain(|(_, items)| !items.is_empty());
        lists
    }
}

impl Finding {
    /// `security · authorization_removed · proven from code`
    pub fn about(&self) -> String {
        let (rule, standing) = (self.rule.line(), self.standing());
        format!("{} \u{b7} {rule} \u{b7} {standing}", self.category)
    }
}

impl Evidence {
    /// The place, with what is there and why it matters.
    pub fn about(&self) -> String {
        let mut line = self.place();
        if !self.symbol.is_empty() {
            line += &format!("  {}", self.symbol.line());
        }
        if !self.note.is_empty() {
            line += &format!(" - {}", self.note.line());
        }
        line
    }
}

impl Assessment {
    /// Which model said what about a claim.
    pub fn about(&self) -> String {
        format!(
            "{} ({}): {}. {}",
            self.model.line(),
            self.phase,
            self.verdict,
            self.reason.line()
        )
    }
}

impl Fact {
    /// Where it comes from.
    pub fn origin(&self) -> String {
        let (provider, kind) = (self.provider.line(), self.kind.line());
        format!("{provider} {kind}  {}", self.reference.line())
    }

    /// What is known about it, without its text.
    pub fn details(&self) -> Vec<String> {
        let mut lines = Vec::new();
        lines.extend(self.signal.map(|signal| signal.as_str().replace('_', " ")));
        let attributes = self.attributes.iter();
        lines.extend(attributes.map(|(name, value)| format!("{}: {value}", name.line())));
        if self.redacted > 0 {
            lines.push(format!("{} removed", count(self.redacted, "secret")));
        }
        lines
    }
}

impl Diff {
    /// The first row after `from` that a claim points at, starting over at the end.
    pub fn next_claim(&self, from: usize) -> Option<usize> {
        let marked = |(_, row): &(usize, &DiffRow)| !row.findings.is_empty();
        let mut marked = self
            .rows
            .iter()
            .enumerate()
            .filter(marked)
            .map(|(at, _)| at);
        let first = marked.next()?;
        Some(if first > from {
            first
        } else {
            marked.find(|at| *at > from).unwrap_or(first)
        })
    }

    /// The first row that this claim points at.
    pub fn place_of(&self, fingerprint: &Text) -> Option<usize> {
        let points = |row: &DiffRow| row.findings.contains(fingerprint);
        self.rows.iter().position(points)
    }
}

impl DiffFile {
    /// `src/api.cs (modified, 1 finding)`
    pub fn about(&self) -> String {
        let found = match self.findings {
            0 => String::new(),
            number => format!(", {}", count(number, "finding")),
        };
        format!("{} ({}{found})", self.path.line(), self.status)
    }
}

impl GraphNode {
    pub fn sign(&self) -> char {
        match self.change {
            NodeChange::Added => '+',
            NodeChange::Removed => '-',
            NodeChange::Changed => '~',
            NodeChange::Unchanged => ' ',
        }
    }

    /// `endpoint in orders, before the change`
    pub fn about(&self) -> String {
        let side = match self.side {
            Side::Base => ", before the change",
            Side::Head => "",
        };
        format!("{} in {}{side}", self.kind.line(), self.source.line())
    }

    /// `src/api.cs:3`
    pub fn place(&self) -> String {
        format!("{}:{}", self.path.line(), self.line)
    }
}

/// A link of a node, seen from that node: the other end and what kind of link it is.
pub struct NodeLink<'a> {
    pub other: Option<&'a GraphNode>,
    pub about: String,
}

impl GraphEdge {
    /// What the origin does with the target, so that the three read as a sentence.
    pub fn relation(&self) -> String {
        let kind = self.kind.line();
        let relation = match kind.as_str() {
            "call" | "construct" | "read" | "request" | "use" => return kind + "s",
            "publish" => "publishes",
            // Messages flow from the topic to whoever subscribes.
            "subscribe" => "reaches",
            _ => return kind,
        };
        relation.into()
    }
}

impl NodeLink<'_> {
    pub fn name(&self) -> String {
        let name = self.other.map(|node| node.name.line());
        name.unwrap_or_else(|| "something not shown".into())
    }
}

impl GraphView {
    /// What points at a node and what it points to, under a title each.
    pub fn links(&self, id: &Text) -> [(&'static str, Vec<NodeLink<'_>>); 2] {
        let links = |other: fn(&GraphEdge) -> (&Text, &Text)| {
            let ends = self.edges.iter().map(move |edge| (other(edge), edge));
            ends.filter(|((own, _), _)| *own == id)
                .map(|((_, other), edge)| NodeLink {
                    other: self.nodes.iter().find(|node| node.id == *other),
                    about: format!("{} ({})", edge.relation(), edge.resolution),
                })
                .collect()
        };
        [
            ("Points here", links(|edge| (&edge.target, &edge.origin))),
            ("Points to", links(|edge| (&edge.origin, &edge.target))),
        ]
    }
}

impl UsageTotal {
    /// The model and the program that called it.
    pub fn name(&self) -> String {
        format!("{} ({})", self.model.line(), self.sdk.line())
    }

    pub fn tokens(&self) -> String {
        format!(
            "{}: {} tokens in, {} out; cache: {} read, {} written",
            count(self.calls, "call"),
            thousands(self.input_tokens),
            thousands(self.output_tokens),
            thousands(self.cache_read_tokens),
            thousands(self.cache_write_tokens),
        )
    }
}

impl UsageRow {
    pub fn about(&self) -> String {
        format!(
            "{} {} by {}: {}, {} in, {} out",
            when(self.started_at),
            self.phase.line(),
            self.model.line(),
            self.status,
            tokens(self.input_tokens),
            tokens(self.output_tokens),
        )
    }
}

/// A number of tokens that may not have been reported.
pub fn tokens(number: Option<u64>) -> String {
    number.map_or_else(|| "?".into(), thousands)
}

impl UsageReport {
    /// Says so when the totals leave something out.
    pub fn unreported(&self) -> Option<String> {
        let calls = self.totals.iter().map(|t| t.calls_without_usage).sum();
        (calls > 0).then(|| {
            let calls = count(calls, "call");
            format!("{calls} did not report tokens, so these numbers are too low.")
        })
    }
}

impl ProfileSummary {
    /// What it reads, who reviews and who answers questions.
    pub fn about(&self) -> String {
        let mut text = format!("Reviews {}", self.source.line());
        if !self.related.is_empty() {
            text += &format!(" with {}", names(&self.related));
        }
        if !self.context.is_empty() {
            text += &format!("; reads {}", names(&self.context));
        }
        let models: Vec<_> = self.reviewers.iter().map(|m| m.name.line()).collect();
        text += &if models.is_empty() {
            "; rules only, no model".to_owned()
        } else {
            format!("; asks {}", models.join(", "))
        };
        if let Some(verifier) = &self.verifier {
            text += &format!("; {} checks what they say", verifier.name.line());
        }
        text += &match &self.model {
            Some(model) => format!("; {} answers questions", model.name.line()),
            None => "; no model answers questions".to_owned(),
        };
        text + "."
    }

    /// Says so when it cannot be used yet.
    pub fn missing(&self) -> Option<String> {
        (!self.missing_accounts.is_empty()).then(|| {
            let missing = names(&self.missing_accounts);
            format!("It needs accounts that are not linked: {missing}.")
        })
    }
}
