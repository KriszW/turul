//! Words that every client uses for the same thing. All text here is safe to print.

mod answers;
mod evidence;
mod steps;
mod usage;

use jiff::Timestamp;
use jiff::ZonedDateTime;
use jiff::tz::TimeZone;
use uuid::Uuid;

pub use self::answers::{GAPS, MORE, NOT_KNOWN, NOTHING, has_tokens};
pub use self::steps::wanted;
pub use self::usage::{ESTIMATES, NO_USAGE, tokens};
use crate::accounts::LinkPlan;
use crate::error::{Error, Kind};
use crate::git::{Change, LocalFile, Skipped, Uncommitted};
use crate::models::{Account, CredentialKind, ProfileSummary};
use crate::sign_in::Prompt;
use crate::text::Text;

pub const NO_ACCOUNTS: &str = "There are no accounts for you to link on this server.";

/// The start of an ID, enough for a person to name a question.
pub fn short(id: Uuid) -> String {
    let mut text = id.to_string();
    text.truncate(8);
    text
}

/// `1 file`, `2 files`.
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

/// Which part of a list belongs a moment to, seen from `now`.
pub fn day(time: Timestamp, now: &ZonedDateTime) -> &'static str {
    let that = time.to_zoned_datetime(now.time_zone().clone()).date();
    let days = that.duration_until(now.date()).as_hours() / 24;
    match days {
        ..=0 => "Today",
        1 => "Yesterday",
        2..=7 => "Previous 7 days",
        8..=30 => "Previous 30 days",
        _ => "Older",
    }
}

/// How long ago something was, in as few letters as possible.
pub fn ago(time: Timestamp, now: Timestamp) -> String {
    let minutes = now.duration_since(time).as_mins().max(0);
    match minutes {
        0 => "now".into(),
        1..=59 => format!("{minutes} min"),
        60..=1439 => format!("{} h", minutes / 60),
        1440..=43_199 => format!("{} d", minutes / 1440),
        _ => format!("{} mo", minutes / 43_200),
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

fn names(names: &[Text]) -> String {
    let names: Vec<_> = names.iter().map(Text::line).collect();
    names.join(", ")
}

impl ProfileSummary {
    /// What it reads and who answers questions.
    pub fn about(&self) -> String {
        let answers = match &self.model {
            Some(model) => format!("{} answers", model.name.line()),
            None => "no model answers questions".to_owned(),
        };
        format!("Reads {}; {answers}.", names(&self.providers))
    }

    /// Says so when it cannot read everything yet.
    pub fn missing(&self) -> Option<String> {
        (!self.missing_accounts.is_empty()).then(|| {
            let missing = names(&self.missing_accounts);
            format!("Not linked yet, so left out: {missing}.")
        })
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

    #[test]
    fn moments_are_sorted_by_the_day_of_this_place() {
        // It is already the next day there, although it is not in UTC.
        let now: ZonedDateTime = "2026-03-05T00:30:00+02:00[Europe/Helsinki]"
            .parse()
            .unwrap();
        for (time, part, long) in [
            ("2026-03-04T22:29:50Z", "Today", "now"),
            ("2026-03-04T22:10:00Z", "Today", "20 min"),
            ("2026-03-04T21:50:00Z", "Yesterday", "40 min"),
            ("2026-03-03T22:10:00Z", "Yesterday", "1 d"),
            ("2026-03-03T21:50:00Z", "Previous 7 days", "1 d"),
            ("2026-02-25T12:00:00Z", "Previous 30 days", "7 d"),
            ("2026-02-26T12:00:00Z", "Previous 7 days", "6 d"),
            ("2025-12-01T12:00:00Z", "Older", "3 mo"),
            // The clock of the server can be ahead.
            ("2026-03-06T12:00:00Z", "Today", "now"),
        ] {
            let time: Timestamp = time.parse().unwrap();
            assert_eq!(day(time, &now), part, "{time}");
            assert_eq!(ago(time, now.timestamp()), long, "{time}");
        }
    }
}
