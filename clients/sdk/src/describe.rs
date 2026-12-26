//! Words that every client uses for the same thing. All text here is safe to print.

mod answers;
mod evidence;
mod parts;

use jiff::Timestamp;
use jiff::tz::TimeZone;
use uuid::Uuid;

pub use self::answers::{GAPS, MORE, NOT_KNOWN, NOTHING, has_tokens};
pub use self::parts::{
    AGENT_EVIDENCE, ESTIMATES, FILE_CUT, NO_ACCOUNTS, NO_CONTEXT, NO_GRAPH, NO_USAGE, NodeLink,
    Rank, tokens,
};
use crate::accounts::LinkPlan;
use crate::error::{Error, Kind};
use crate::git::{Change, LocalFile, Skipped, Uncommitted};
use crate::models::{
    Account, CredentialKind, Evidence, Finding, PassStatus, Review, ReviewResult, ReviewState,
    ReviewSummary, Selection, UsageTotal,
};
use crate::sign_in::Prompt;
use crate::text::Text;

/// The start of an ID, enough for a person to name a review.
pub fn short(id: Uuid) -> String {
    let mut text = id.to_string();
    text.truncate(8);
    text
}

/// `1 finding`, `2 findings`.
pub fn count(number: u64, one: &str) -> String {
    let ending = if number == 1 { "" } else { "s" };
    format!("{number} {one}{ending}")
}

/// A moment in the time zone of this computer.
pub fn when(time: Timestamp) -> String {
    let local = time.to_zoned_datetime(TimeZone::system());
    local.strftime("%Y-%m-%d %H:%M").to_string()
}

pub fn lasted(from: Timestamp, to: Timestamp) -> String {
    let seconds = to.duration_since(from).as_secs().max(0);
    match (seconds / 60, seconds % 60) {
        (0, seconds) => format!("{seconds} s"),
        (minutes, seconds) => format!("{minutes} min {seconds} s"),
    }
}

const WITHHELD: &str = "The details are withheld, because your access cannot be confirmed now.";

/// What became of something that was asked for, in a few words. `done` is the result, called
/// `what`. Never calls unknown results clean.
fn outcome(
    state: ReviewState,
    done: Option<String>,
    failure: Option<&Text>,
    withheld: bool,
    what: &str,
) -> String {
    match (state, done, failure) {
        _ if withheld => {
            format!("{state}; details withheld, because your access cannot be confirmed now")
        }
        (ReviewState::Queued, ..) => "waiting to start".into(),
        (ReviewState::Running, ..) => "running".into(),
        (ReviewState::Completed, Some(done), _) => done,
        (ReviewState::Completed, None, _) => format!("completed; {what} not available"),
        (_, _, Some(reason)) if !reason.trim().is_empty() => format!("{state}: {}", reason.line()),
        _ => state.to_string(),
    }
}

fn reviewed(
    state: ReviewState,
    findings: Option<u64>,
    failure: Option<&Text>,
    withheld: bool,
) -> String {
    let done = findings.map(|findings| match findings {
        0 => "no findings".into(),
        number => count(number, "finding"),
    });
    outcome(state, done, failure, withheld, "the findings are")
}

impl ReviewSummary {
    pub fn outcome(&self) -> String {
        reviewed(
            self.state,
            self.findings,
            self.failure.as_ref(),
            self.withheld,
        )
    }

    pub fn heading(&self) -> String {
        heading(&self.title, self.withheld)
    }
}

impl Review {
    pub fn outcome(&self) -> String {
        let outcome = reviewed(
            self.state,
            self.findings,
            self.failure.as_ref(),
            self.withheld,
        );
        match self.result.as_ref().map_or(0, |result| result.gaps().len()) {
            0 => outcome,
            gaps => format!(
                "{outcome}, {} in what was looked at",
                count(gaps as u64, "gap")
            ),
        }
    }

    pub fn heading(&self) -> String {
        heading(&self.title, self.withheld)
    }

    /// Why there are no results to look at.
    pub fn no_result(&self) -> Option<String> {
        if self.result.is_some() {
            return None;
        }
        Some(match self.state {
            _ if self.withheld => WITHHELD.into(),
            ReviewState::Queued | ReviewState::Running => "The review has not finished yet.".into(),
            ReviewState::Completed => "The results are not available.".into(),
            _ => format!("There are no results. The review {}.", self.outcome()),
        })
    }

    /// The row of the history that shows this review.
    pub fn summary(&self) -> ReviewSummary {
        ReviewSummary {
            id: self.id,
            profile: self.profile.clone(),
            title: self.title.clone(),
            state: self.state,
            created_at: self.created_at,
            finished_at: self.finished_at,
            failure: self.failure.clone(),
            findings: self.findings,
            withheld: self.withheld,
        }
    }
}

fn heading(title: &Text, withheld: bool) -> String {
    match title.line() {
        title if !title.trim().is_empty() => title,
        _ if withheld => "(title withheld)".into(),
        _ => "(no title)".into(),
    }
}

impl std::fmt::Display for Selection {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match (self.change, &self.base, &self.head) {
            (Some(number), ..) => write!(f, "change {number}"),
            (_, Some(base), Some(head)) => write!(f, "{}..{}", base.line(), head.line()),
            (_, base, head) => {
                let one = head.as_ref().or(base.as_ref());
                f.write_str(&one.map(Text::line).unwrap_or_default())
            }
        }
    }
}

impl Evidence {
    /// `orders src/api.cs:3-4 (base)`
    pub fn place(&self) -> String {
        let end = if self.end_line > self.line {
            format!("-{}", self.end_line)
        } else {
            String::new()
        };
        format!(
            "{} {}:{}{end} ({})",
            self.source.line(),
            self.path.line(),
            self.line,
            self.side
        )
    }
}

impl Finding {
    /// How sure this is: proven from code, judged by a model, or argued about.
    pub fn standing(&self) -> String {
        let basis = match self.basis {
            crate::models::Basis::Deterministic => "proven from code".to_owned(),
            crate::models::Basis::Model => {
                format!("judged by a model, {} confidence", self.confidence)
            }
        };
        if self.disputed {
            format!("{basis}, disputed by a verifier")
        } else {
            basis
        }
    }

    /// The orders of deployment in which the problem shows up.
    pub fn rollouts(&self) -> String {
        let names: Vec<_> = self
            .rollout
            .iter()
            .map(|rollout| rollout.as_str())
            .collect();
        names.join(", ")
    }
}

impl ReviewResult {
    /// What went wrong or was left out, so that "no findings" is not taken for more
    /// than it is.
    pub fn gaps(&self) -> Vec<String> {
        let mut gaps = Vec::new();
        for pass in &self.coverage.passes {
            if pass.status == PassStatus::Failed {
                let detail = pass.detail.line();
                let detail = if detail.is_empty() {
                    detail
                } else {
                    format!(": {detail}")
                };
                gaps.push(format!(
                    "{} {} by {} {}{detail}",
                    pass.name,
                    pass.phase,
                    pass.model.line(),
                    pass.status
                ));
            }
        }
        for source in &self.coverage.sources {
            let name = format!("{} ({})", source.source.line(), source.side);
            for path in &source.unparsed {
                gaps.push(format!("{name}: {} could not be parsed", path.line()));
            }
            for path in &source.oversized {
                gaps.push(format!("{name}: {} is too large to analyze", path.line()));
            }
        }
        gaps.extend(self.coverage.context_gaps.iter().map(Text::line));
        gaps
    }

    /// What this review could not know even though everything worked.
    pub fn limits(&self) -> Vec<String> {
        self.coverage.limitations.iter().map(Text::line).collect()
    }

    /// How much was looked at.
    pub fn extent(&self) -> Vec<String> {
        let stats = &self.stats;
        let mut lines = vec![format!(
            "{} changed; {} added, {} removed, {} changed; {} checked, {} unresolved",
            count(stats.files, "file"),
            count(stats.entities_added, "definition"),
            stats.entities_removed,
            stats.entities_changed,
            count(stats.links_checked, "link"),
            count(self.coverage.unresolved_calls, "call"),
        )];
        lines.extend(self.coverage.sources.iter().map(|source| {
            let mut line = format!(
                "{} ({}): {} analyzed",
                source.source.line(),
                source.side,
                count(source.analyzed, "file")
            );
            if source.unsupported > 0 {
                line += &format!(", {} in unsupported languages", source.unsupported);
            }
            line
        }));
        lines.extend(self.skipped());
        lines
    }

    /// Topics that nobody looked at, which is normal when a change does not touch them.
    fn skipped(&self) -> Vec<String> {
        let passes = &self.coverage.passes;
        let mut reasons: Vec<(String, Vec<String>)> = Vec::new();
        for pass in passes {
            let mut same = passes.iter().filter(|other| other.name == pass.name);
            if !same.all(|other| other.status == PassStatus::Skipped) {
                continue;
            }
            let (reason, name) = (pass.detail.line(), pass.name.to_string());
            match reasons.iter_mut().find(|(known, _)| *known == reason) {
                Some((_, names)) if names.contains(&name) => {}
                Some((_, names)) => names.push(name),
                None => reasons.push((reason, vec![name])),
            }
        }
        let skipped = |(reason, names): (String, Vec<String>)| {
            format!("not reviewed for {}: {reason}", names.join(", "))
        };
        reasons.into_iter().map(skipped).collect()
    }
}

impl Account {
    pub fn standing(&self) -> String {
        match (self.linked, self.expires_at) {
            (false, _) => "not linked".into(),
            (true, None) => "linked".into(),
            (true, Some(_)) if self.renewable => "linked, renewed automatically".into(),
            (true, Some(end)) if end <= Timestamp::now() => format!("expired {}", when(end)),
            (true, Some(end)) => format!("linked until {}", when(end)),
        }
    }

    /// How a person links it.
    pub fn way(&self) -> String {
        if self.sign_in.is_some() {
            return "sign-in".into();
        }
        let kinds: Vec<_> = self.accepts.iter().map(|kind| kind.as_str()).collect();
        format!("typed {}", kinds.join(" or "))
    }
}

impl CredentialKind {
    /// What has to be typed: a name and whether it is secret.
    pub fn fields(self) -> &'static [(&'static str, bool)] {
        match self {
            Self::Bearer => &[("Token", true)],
            Self::Basic => &[("User name", false), ("Password", true)],
            Self::Aws => &[
                ("Access key ID", false),
                ("Secret access key", true),
                ("Session token", true),
            ],
        }
    }
}

impl LocalFile {
    /// `modified src/api.cs`
    pub fn about(&self) -> String {
        let from = match &self.change {
            Change::Renamed { from } => format!(" (was {})", from.line()),
            _ => String::new(),
        };
        format!("{:<8} {}{from}", self.change.name(), self.path.line())
    }
}

impl Skipped {
    pub fn about(&self) -> String {
        format!("not sent: {}: {}", self.path.line(), self.reason.line())
    }
}

impl Uncommitted {
    /// How much would be sent, and on top of what.
    pub fn summary(&self) -> String {
        let mut text = format!(
            "{} on top of commit {}",
            count(self.files.len() as u64, "local file"),
            self.start.chars().take(10).collect::<String>()
        );
        if self.unpushed > 0 {
            let commits = count(self.unpushed as u64, "commit");
            text += &format!(", with {commits} that no remote has");
        }
        text
    }
}

impl UsageTotal {
    /// The provider's estimate. It is information, never a limit.
    pub fn cost(&self) -> String {
        let mut parts = Vec::new();
        if let Some(usd) = self.estimated_usd {
            parts.push(format!("about ${usd:.2}"));
        }
        if let Some(credits) = self.ai_credits {
            parts.push(format!("{credits:.2} AI credits"));
        }
        if parts.is_empty() {
            return "no estimate".into();
        }
        if self.calls_without_estimate > 0 {
            parts.push(format!(
                "{} without an estimate",
                count(self.calls_without_estimate, "call")
            ));
        }
        parts.join(", ")
    }
}

/// `1234567` as `1,234,567`.
pub fn thousands(number: u64) -> String {
    let digits = number.to_string();
    let mut text = String::new();
    for (index, digit) in digits.chars().enumerate() {
        if index > 0 && (digits.len() - index).is_multiple_of(3) {
            text.push(',');
        }
        text.push(digit);
    }
    text
}

/// What a person can do about a failure, when that is clear.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Remedy {
    SignIn,
    LinkAccounts,
    /// The account still counts as linked, so it has to be named.
    LinkAgain,
}

impl Error {
    /// The message as a sentence.
    pub fn sentence(&self) -> String {
        let mut text = self.message.line();
        if let Some(first) = text.chars().next() {
            text.replace_range(..first.len_utf8(), &first.to_uppercase().to_string());
        }
        if !text.ends_with(['.', '!', '?']) {
            text.push('.');
        }
        text
    }

    pub fn remedy(&self) -> Option<Remedy> {
        match self.code.as_str() {
            "account_not_linked" | "account_expired" => Some(Remedy::LinkAccounts),
            "account_refused" | "account_unreadable" => Some(Remedy::LinkAgain),
            _ if self.kind == Kind::NotSignedIn => Some(Remedy::SignIn),
            _ => None,
        }
    }
}

impl Prompt {
    /// How long somebody has to agree.
    pub fn deadline(&self) -> String {
        let what = if self.code.is_some() { "code" } else { "page" };
        let minutes = count(self.lasts.as_secs().div_ceil(60), "minute");
        format!("The {what} lasts {minutes}.")
    }
}

impl LinkPlan {
    /// How many accounts would be linked.
    pub fn len(&self) -> usize {
        let shared: usize = self.sign_ins.iter().map(|group| group.accounts.len()).sum();
        shared + self.typed.len()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_unknown_result_is_never_called_clean() {
        use ReviewState::{Completed, Failed, Interrupted};
        let reason = Text::from("the model\u{1b}[2J did\nnot answer");
        assert_eq!(reviewed(Completed, Some(0), None, false), "no findings");
        assert_eq!(reviewed(Completed, Some(1), None, false), "1 finding");
        assert!(reviewed(Completed, None, None, true).contains("withheld"));
        assert!(reviewed(Completed, Some(0), None, true).contains("withheld"));
        assert!(reviewed(Completed, None, None, false).contains("not available"));
        assert_eq!(reviewed(Interrupted, None, None, false), "interrupted");
        let failed = reviewed(Failed, None, Some(&reason), false);
        assert!(failed.starts_with("failed: the model"), "{failed}");
        assert!(!failed.contains(['\n', '\u{1b}']));
    }

    #[test]
    fn messages_become_sentences() {
        let sentence = |text: &str| Error::invalid(text).sentence();
        assert_eq!(sentence("choose a profile"), "Choose a profile.");
        assert_eq!(sentence("\u{e9}t\u{e9}!"), "\u{c9}t\u{e9}!");
        assert_eq!(sentence(""), ".");
    }

    #[test]
    fn numbers_read_well() {
        assert_eq!(thousands(0), "0");
        assert_eq!(thousands(999), "999");
        assert_eq!(thousands(1_234_567), "1,234,567");
        let start: Timestamp = "2026-03-04T05:06:07Z".parse().unwrap();
        let end: Timestamp = "2026-03-04T05:07:17Z".parse().unwrap();
        assert_eq!(lasted(start, end), "1 min 10 s");
        assert_eq!(lasted(end, start), "0 s");
    }
}
