//! What the client sends, and the limits the contract sets on it.

use std::collections::{BTreeMap, HashSet};
use std::fmt;

use jiff::Timestamp;
use serde::Serialize;

use crate::error::{Error, Result};
use crate::text::{Secret, clean_line};

pub const MAX_PENDING_FILES: usize = 300;
pub const MAX_PENDING_TEXT: usize = 1_000_000;
/// The server's limit for all pending files together. The contract file leaves it out.
pub const MAX_PENDING_TOTAL: usize = 5_000_000;
pub const MAX_PATH: usize = 1024;
pub const MAX_TICKETS: usize = 10;
pub const MAX_RELATED: usize = 20;

/// A change number, a base and a head revision, or only a head revision.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize)]
pub struct NewSelection {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub change: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub base: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub head: Option<String>,
}

impl NewSelection {
    pub fn change(number: u64) -> Self {
        Self {
            change: Some(number),
            ..Self::default()
        }
    }

    pub fn between(base: impl Into<String>, head: impl Into<String>) -> Self {
        Self {
            change: None,
            base: Some(base.into()),
            head: Some(head.into()),
        }
    }

    /// Reads `123`, `base..head` or a single revision.
    pub fn parse(text: &str) -> Result<Self> {
        let selection = if let Ok(number) = text.parse() {
            Self::change(number)
        } else if let Some((base, head)) = text.split_once("..") {
            let head = head.trim_start_matches('.');
            if base.is_empty() || head.is_empty() {
                return Err(Error::invalid(format!(
                    "\"{}\" needs a revision on both sides of the dots",
                    clean_line(text)
                )));
            }
            Self::between(base, head)
        } else {
            Self {
                head: Some(text.into()),
                ..Self::default()
            }
        };
        selection.check()?;
        Ok(selection)
    }

    fn check(&self) -> Result<()> {
        match (self.change, &self.base, &self.head) {
            (Some(0), ..) => return Err(Error::invalid("a change number starts at 1")),
            (Some(_), None, None) | (None, _, Some(_)) => {}
            (Some(_), ..) => {
                return Err(Error::invalid(
                    "use either a change number or base and head, not both",
                ));
            }
            _ => {
                return Err(Error::invalid(
                    "a change number or a head revision is needed",
                ));
            }
        }
        match [&self.base, &self.head]
            .into_iter()
            .flatten()
            .find(|revision| !is_revision(revision))
        {
            Some(wrong) => Err(Error::invalid(format!(
                "\"{}\" is not a revision Turul accepts",
                clean_line(wrong)
            ))),
            None => Ok(()),
        }
    }
}

impl fmt::Display for NewSelection {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match (self.change, &self.base, &self.head) {
            (Some(number), ..) => write!(f, "change {number}"),
            (_, Some(base), Some(head)) => write!(f, "{base}..{head}"),
            (_, base, head) => f.write_str(head.as_ref().or(base.as_ref()).map_or("", |r| r)),
        }
    }
}

/// A file that was never committed. Without text, the path is deleted.
#[derive(Clone, PartialEq, Eq, Serialize)]
pub struct NewPendingFile {
    pub path: String,
    pub text: Option<String>,
}

impl fmt::Debug for NewPendingFile {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let size = self.text.as_ref().map(String::len);
        write!(f, "NewPendingFile({:?}, {size:?} bytes)", self.path)
    }
}

/// What to review.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct NewReview {
    pub profile: String,
    pub selection: NewSelection,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub related: BTreeMap<String, NewSelection>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub tickets: Vec<String>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub pending: Vec<NewPendingFile>,
}

impl NewReview {
    pub fn new(profile: impl Into<String>, selection: NewSelection) -> Self {
        Self {
            profile: profile.into(),
            selection,
            related: BTreeMap::new(),
            tickets: Vec::new(),
            pending: Vec::new(),
        }
    }

    /// Checks what the server would refuse, so a mistake is explained before anything
    /// is sent.
    pub fn check(&self) -> Result<()> {
        check_name("profile", &self.profile)?;
        self.selection.check()?;
        if self.selection.change.is_none() && self.selection.base.is_none() {
            return Err(Error::invalid(
                "a review needs a change number, or both a base and a head revision",
            ));
        }
        if self.related.len() > MAX_RELATED {
            return Err(Error::invalid(format!(
                "at most {MAX_RELATED} related repositories can be selected"
            )));
        }
        for (name, selection) in &self.related {
            check_name("related repository", name)?;
            selection.check()?;
        }
        if self.tickets.len() > MAX_TICKETS {
            return Err(Error::invalid(format!(
                "at most {MAX_TICKETS} tickets can be named"
            )));
        }
        if let Some(wrong) = self.tickets.iter().find(|ticket| !is_ticket(ticket)) {
            return Err(Error::invalid(format!(
                "\"{}\" is not a ticket key",
                clean_line(wrong)
            )));
        }
        self.check_pending()
    }

    fn check_pending(&self) -> Result<()> {
        if self.pending.len() > MAX_PENDING_FILES {
            return Err(Error::invalid(format!(
                "{} uncommitted files are too many; at most {MAX_PENDING_FILES} can be sent",
                self.pending.len()
            )));
        }
        let mut paths = HashSet::new();
        let mut total = 0;
        for file in &self.pending {
            if !is_repository_path(&file.path) || !paths.insert(&file.path) {
                return Err(Error::invalid(format!(
                    "\"{}\" cannot be sent as an uncommitted file",
                    clean_line(&file.path)
                )));
            }
            let text = file.text.as_deref().unwrap_or("");
            if text.len() > MAX_PENDING_TEXT {
                return Err(Error::invalid(format!(
                    "{} is larger than {MAX_PENDING_TEXT} bytes",
                    clean_line(&file.path)
                )));
            }
            total += text.chars().count();
        }
        if total > MAX_PENDING_TOTAL {
            return Err(Error::invalid(format!(
                "the uncommitted files hold {total} characters; at most \
                 {MAX_PENDING_TOTAL} can be sent"
            )));
        }
        Ok(())
    }
}

/// A person's own credential for one account.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum Credential {
    Bearer {
        token: Secret,
        #[serde(skip_serializing_if = "Option::is_none")]
        refresh_token: Option<Secret>,
        #[serde(skip_serializing_if = "Option::is_none")]
        expires_at: Option<Timestamp>,
    },
    Basic {
        username: String,
        password: Secret,
        #[serde(skip_serializing_if = "Option::is_none")]
        expires_at: Option<Timestamp>,
    },
    Aws {
        access_key_id: String,
        secret_access_key: Secret,
        session_token: Secret,
        #[serde(skip_serializing_if = "Option::is_none")]
        expires_at: Option<Timestamp>,
    },
}

impl Credential {
    /// Checks the limits of the contract without repeating what was typed.
    pub fn check(&self) -> Result<()> {
        let empty = |secret: &Secret| secret.expose().is_empty();
        let problem = match self {
            Self::Bearer { token, .. } if empty(token) => "the token is empty",
            Self::Basic { username, .. } if !(1..=256).contains(&username.chars().count()) => {
                "a user name has 1 to 256 characters"
            }
            Self::Basic { password, .. } if empty(password) => "the password is empty",
            Self::Aws { access_key_id, .. }
                if !(16..=128).contains(&access_key_id.chars().count()) =>
            {
                "an access key ID has 16 to 128 characters"
            }
            Self::Aws {
                secret_access_key,
                session_token,
                ..
            } if empty(secret_access_key) || empty(session_token) => {
                "temporary AWS credentials need a secret access key and a session token"
            }
            _ => return Ok(()),
        };
        Err(Error::invalid(problem))
    }
}

// --- the contract's patterns -----------------------------------------------------------

/// Reads `storefront=12`, `storefront=next` or `storefront=main..next`.
pub fn related(text: &str) -> Result<(String, NewSelection)> {
    let (name, selection) = text
        .split_once('=')
        .ok_or_else(|| Error::invalid("write related repositories as NAME=REVISION"))?;
    check_name("related repository", name)?;
    Ok((name.into(), NewSelection::parse(selection)?))
}

/// `^[a-z][a-z0-9-]{0,47}$`, the names of profiles, accounts and repositories.
pub fn is_name(text: &str) -> bool {
    text.len() <= 48
        && text.starts_with(|c: char| c.is_ascii_lowercase())
        && text
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}

/// `^[A-Za-z0-9@][A-Za-z0-9._/@=+-]{0,199}$`
pub fn is_revision(text: &str) -> bool {
    text.len() <= 200
        && text.starts_with(|c: char| c.is_ascii_alphanumeric() || c == '@')
        && text
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._/@=+-".contains(&b))
}

/// `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`
pub fn is_ticket(text: &str) -> bool {
    text.len() <= 64
        && text.starts_with(|c: char| c.is_ascii_alphanumeric())
        && text
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b))
}

/// `^[A-Za-z0-9_-]{8,100}$`
pub fn is_submission_key(text: &str) -> bool {
    (8..=100).contains(&text.len())
        && text
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b))
}

/// A relative path with `/` between its parts that stays inside the repository.
pub fn is_repository_path(path: &str) -> bool {
    (1..=MAX_PATH).contains(&path.chars().count())
        && !path.contains(['\\', '\0', '\r', '\n'])
        && !path.split('/').any(|part| matches!(part, "" | "." | ".."))
}

pub(crate) fn check_name(what: &str, name: &str) -> Result<()> {
    if is_name(name) {
        return Ok(());
    }
    Err(Error::invalid(format!(
        "\"{}\" is not a {what} name",
        clean_line(name)
    )))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn refused(change: impl FnOnce(&mut NewReview)) -> String {
        let mut review = NewReview::new("backend", NewSelection::change(1));
        assert!(review.check().is_ok());
        change(&mut review);
        review.check().unwrap_err().to_string()
    }

    fn pending(path: &str, text: &str) -> NewPendingFile {
        NewPendingFile {
            path: path.into(),
            text: Some(text.into()),
        }
    }

    #[test]
    fn selections_are_read_from_one_word() {
        assert_eq!(
            NewSelection::parse("102").unwrap(),
            NewSelection::change(102)
        );
        for text in ["main..topic/x", "main...topic/x"] {
            let between = NewSelection::between("main", "topic/x");
            assert_eq!(NewSelection::parse(text).unwrap(), between);
        }
        assert_eq!(NewSelection::parse("v1.2").unwrap().head.unwrap(), "v1.2");
        for wrong in ["", "0", "..", "main..", "-x", "a b", "a\u{1b}[2J"] {
            let error = NewSelection::parse(wrong).unwrap_err().to_string();
            assert!(!error.contains('\u{1b}'), "{error:?}");
        }
    }

    #[test]
    fn a_review_that_the_server_would_refuse_is_never_sent() {
        assert!(refused(|r| r.profile = "Back End".into()).contains("profile"));
        assert!(refused(|r| r.selection.head = Some("x".into())).contains("not both"));
        assert!(refused(|r| r.selection = NewSelection::default()).contains("needed"));
        let only_head = NewSelection::parse("main").unwrap();
        assert!(refused(|r| r.selection = only_head).contains("both a base"));
        assert!(refused(|r| r.tickets = vec!["A 1".into()]).contains("ticket"));
        assert!(refused(|r| r.tickets = vec!["A-1".into(); 11]).contains("10"));
        let many = (0..301).map(|n| pending(&format!("f{n}"), "")).collect();
        assert!(refused(|r| r.pending = many).contains("301"));
        for path in ["../x", "/x", "a//b", "a\\b", "", "./a"] {
            assert!(refused(|r| r.pending = vec![pending(path, "")]).contains("cannot"));
        }
        let twice = vec![pending("a", ""), pending("a", "")];
        assert!(refused(|r| r.pending = twice).contains("cannot"));
        let big = "x".repeat(MAX_PENDING_TEXT + 1);
        assert!(refused(|r| r.pending = vec![pending("a", &big)]).contains("larger"));
        let full = "x".repeat(MAX_PENDING_TEXT);
        let six = (0..6).map(|n| pending(&format!("f{n}"), &full)).collect();
        assert!(refused(|r| r.pending = six).contains("6000000"));
    }

    #[test]
    fn credentials_are_checked_without_repeating_them() {
        let aws = Credential::Aws {
            access_key_id: "short-secret".into(),
            secret_access_key: Secret::new("s"),
            session_token: Secret::new("t"),
            expires_at: None,
        };
        let error = aws.check().unwrap_err().to_string();
        assert!(!error.contains("short-secret"));
        let empty = Credential::Bearer {
            token: Secret::new(""),
            refresh_token: None,
            expires_at: None,
        };
        assert!(empty.check().is_err());
    }
}
