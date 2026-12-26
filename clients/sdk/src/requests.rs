//! What the client sends, and the limits the contract sets on it.

use std::collections::{BTreeMap, HashSet};
use std::fmt;

use jiff::Timestamp;
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::error::{Error, Result};
use crate::models::{Lookup, Operator, Tool};
use crate::text::{Secret, Text, clean_line};

pub const MAX_PENDING_FILES: usize = 300;
pub const MAX_PENDING_TEXT: usize = 1_000_000;
/// The server's limit for all pending files together.
pub const MAX_PENDING_TOTAL: usize = 5_000_000;
pub const MAX_PATH: usize = 1024;
pub const MAX_TICKETS: usize = 10;
pub const MAX_RELATED: usize = 20;
pub const MAX_QUESTION: usize = 8000;
/// How much a question can bring along that is looked up first.
pub const MAX_LOOKUPS: usize = 6;
pub const MAX_ABOUT: usize = 2000;
pub const MAX_REFERENCE: usize = 1100;
pub const MAX_LOOKUP_REVISION: usize = 200;
pub const MAX_TIME: usize = 40;
pub const MAX_TABLE: usize = 300;
pub const MAX_SOURCES: usize = 20;
pub const MAX_FILTERS: usize = 10;
pub const MAX_GROUP: usize = 4;
pub const MAX_FIELD: usize = 200;
pub const MAX_FIELD_VALUE: usize = 500;
pub const MAX_TASK: usize = 8000;
/// How many characters a coding agent can be given at once.
pub const MIN_ROOM: u64 = 1000;
pub const MAX_ROOM: u64 = 400_000;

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
        check_pending(&self.pending)
    }
}

pub(crate) fn check_pending(pending: &[NewPendingFile]) -> Result<()> {
    if pending.len() > MAX_PENDING_FILES {
        return Err(Error::invalid(format!(
            "{} uncommitted files are too many; at most {MAX_PENDING_FILES} can be sent",
            pending.len()
        )));
    }
    let mut paths = HashSet::new();
    let mut total = 0;
    for file in pending {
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

/// What a column has to be.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NewCondition {
    pub field: String,
    pub op: Operator,
    pub value: String,
}

/// One thing to look up. What a tool needs is only checked by the server, which also says
/// what it can do instead.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NewLookup {
    pub tool: Tool,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub about: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub reference: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub sources: Vec<String>,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub revision: String,
    #[serde(default, skip_serializing_if = "is_zero")]
    pub first: u64,
    #[serde(default, skip_serializing_if = "is_zero")]
    pub last: u64,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub since: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub until: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub table: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub filters: Vec<NewCondition>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub group: Vec<String>,
}

fn is_zero(number: &u64) -> bool {
    *number == 0
}

impl NewLookup {
    pub fn new(tool: Tool) -> Self {
        Self {
            tool,
            about: String::new(),
            reference: String::new(),
            sources: Vec::new(),
            revision: String::new(),
            first: 0,
            last: 0,
            since: String::new(),
            until: String::new(),
            table: String::new(),
            filters: Vec::new(),
            group: Vec::new(),
        }
    }

    pub fn search(about: impl Into<String>) -> Self {
        Self {
            about: about.into(),
            ..Self::new(Tool::Search)
        }
    }

    pub fn open(reference: impl Into<String>) -> Self {
        Self {
            reference: reference.into(),
            ..Self::new(Tool::Open)
        }
    }

    /// What a change breaks, such as `change 102` or `commit 1a2b3c4 in orders`.
    pub fn impact(reference: impl Into<String>) -> Self {
        Self {
            reference: reference.into(),
            ..Self::new(Tool::Impact)
        }
    }

    /// Adds changes of other repositories that are deployed together with this one.
    #[must_use]
    pub fn together_with(mut self, others: &[String]) -> Self {
        for other in others {
            self.reference += ", ";
            self.reference += other;
        }
        self
    }

    /// Checks the limits of the contract, so a mistake is explained before it is sent.
    pub fn check(&self) -> Result<()> {
        for (what, text, most) in [
            ("what to look for", &self.about, MAX_ABOUT),
            ("the reference", &self.reference, MAX_REFERENCE),
            ("the revision", &self.revision, MAX_LOOKUP_REVISION),
            ("the start", &self.since, MAX_TIME),
            ("the end", &self.until, MAX_TIME),
            ("the table", &self.table, MAX_TABLE),
        ] {
            check_length(what, text, most)?;
        }
        for (what, count, most) in [
            ("sources", self.sources.len(), MAX_SOURCES),
            ("filters", self.filters.len(), MAX_FILTERS),
            ("columns to group by", self.group.len(), MAX_GROUP),
        ] {
            if count > most {
                return Err(Error::invalid(format!("at most {most} {what} can be used")));
            }
        }
        for filter in &self.filters {
            check_length("the name of a column", &filter.field, MAX_FIELD)?;
            check_length("the value of a filter", &filter.value, MAX_FIELD_VALUE)?;
        }
        Ok(())
    }
}

/// Opens something that was found. Identifiers go back exactly as the server sent them.
impl From<&Lookup> for NewLookup {
    fn from(found: &Lookup) -> Self {
        let raw = |text: &Text| text.raw().to_owned();
        let all = |texts: &[Text]| texts.iter().map(raw).collect();
        let filters = found.filters.iter().map(|filter| NewCondition {
            field: raw(&filter.field),
            op: filter.op,
            value: raw(&filter.value),
        });
        Self {
            tool: found.tool,
            about: raw(&found.about),
            reference: raw(&found.reference),
            sources: all(&found.sources),
            revision: raw(&found.revision),
            first: found.first,
            last: found.last,
            since: raw(&found.since),
            until: raw(&found.until),
            table: raw(&found.table),
            filters: filters.collect(),
            group: all(&found.group),
        }
    }
}

/// Something to look up with one profile. Only an impact can have files.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub(crate) struct NewLookupRequest<'a> {
    pub profile: &'a str,
    pub lookup: &'a NewLookup,
    #[serde(skip_serializing_if = "<[_]>::is_empty")]
    pub pending: &'a [NewPendingFile],
}

/// A coding agent at work. The server remembers what the IDs and tokens of a session mean.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct AgentSession {
    pub profile: String,
    #[serde(rename = "session")]
    pub id: Uuid,
    /// How many characters it wants at once. Without it, the server decides.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub most: Option<u64>,
}

impl AgentSession {
    pub fn check(&self) -> Result<()> {
        check_name("profile", &self.profile)?;
        match self.most {
            Some(most) if !(MIN_ROOM..=MAX_ROOM).contains(&most) => Err(Error::invalid(format!(
                "an agent can be given {MIN_ROOM} to {MAX_ROOM} characters at once"
            ))),
            _ => Ok(()),
        }
    }
}

/// Something that a coding agent looks up.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub(crate) struct NewAgentLookup<'a> {
    #[serde(flatten)]
    pub session: &'a AgentSession,
    pub lookup: &'a NewLookup,
    #[serde(skip_serializing_if = "<[_]>::is_empty")]
    pub pending: &'a [NewPendingFile],
}

/// What a coding agent has to do.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub(crate) struct NewContextRequest<'a> {
    #[serde(flatten)]
    pub session: &'a AgentSession,
    pub task: &'a str,
}

impl NewContextRequest<'_> {
    pub fn check(&self) -> Result<()> {
        self.session.check()?;
        check_task(self.task)
    }
}

pub fn check_task(task: &str) -> Result<()> {
    if task.trim().is_empty() {
        return Err(Error::invalid("the task is empty"));
    }
    check_length("the task", task, MAX_TASK)
}

/// Anything a person wants to know.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct NewQuestion {
    pub profile: String,
    pub question: String,
    /// The answered question that this one continues.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub follows: Option<Uuid>,
    /// Shown to the model before it asks for anything itself.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub lookups: Vec<NewLookup>,
}

impl NewQuestion {
    pub fn new(profile: impl Into<String>, question: impl Into<String>) -> Self {
        Self {
            profile: profile.into(),
            question: question.into(),
            follows: None,
            lookups: Vec::new(),
        }
    }

    pub fn check(&self) -> Result<()> {
        check_name("profile", &self.profile)?;
        if self.question.trim().is_empty() {
            return Err(Error::invalid("the question is empty"));
        }
        check_length("the question", &self.question, MAX_QUESTION)?;
        if self.lookups.len() > MAX_LOOKUPS {
            return Err(Error::invalid(format!(
                "at most {MAX_LOOKUPS} things can be looked up first"
            )));
        }
        self.lookups.iter().try_for_each(NewLookup::check)
    }
}

fn check_length(what: &str, text: &str, most: usize) -> Result<()> {
    if text.contains('\0') {
        return Err(Error::invalid(format!("{what} has a null character")));
    }
    match text.chars().count() {
        size if size > most => Err(Error::invalid(format!(
            "{what} has {size} characters; at most {most} can be sent"
        ))),
        _ => Ok(()),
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

/// `^e[1-9]\d{0,4}$`
pub fn is_evidence(text: &str) -> bool {
    let digits = text.strip_prefix('e').unwrap_or_default();
    (1..=5).contains(&digits.len())
        && !digits.starts_with('0')
        && digits.bytes().all(|b| b.is_ascii_digit())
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
    fn a_question_that_the_server_would_refuse_is_never_sent() {
        let refused = |change: &dyn Fn(&mut NewQuestion)| {
            let mut question = NewQuestion::new("company", "Why?");
            question.lookups = vec![NewLookup::search("orders"), NewLookup::open("SHOP-12")];
            assert!(question.check().is_ok());
            change(&mut question);
            question.check().unwrap_err().to_string()
        };
        assert!(refused(&|q| q.profile = "Back End".into()).contains("profile"));
        assert!(refused(&|q| q.question = " \n".into()).contains("empty"));
        assert!(refused(&|q| q.question = "é".repeat(8001)).contains("8001"));
        assert!(refused(&|q| q.question = "a\0b".into()).contains("null"));
        assert!(refused(&|q| q.lookups = vec![NewLookup::open("a"); 7]).contains("6"));
        assert!(refused(&|q| q.lookups[0].about = "x".repeat(2001)).contains("2001"));
        assert!(refused(&|q| q.lookups[0].sources = vec!["a".into(); 21]).contains("20"));
        let filter = |field: &str, value: &str| NewCondition {
            field: field.into(),
            op: Operator::Is,
            value: value.into(),
        };
        let long = "x".repeat(501);
        for wrong in [filter(&long, ""), filter("", &long), filter("a\0", "")] {
            let error = refused(&|q| q.lookups[1].filters = vec![wrong.clone()]);
            assert!(error.contains("501") || error.contains("null"), "{error}");
        }
    }

    #[test]
    fn what_was_found_is_opened_by_exactly_the_name_it_was_sent_with() {
        let hostile = "a\u{202e}b.sql";
        let found: Lookup = serde_json::from_value(serde_json::json!({
            "tool": "open", "reference": hostile, "sources": ["orders"], "first": 3,
            "filters": [{"field": hostile, "op": "has", "value": hostile}],
        }))
        .unwrap();
        assert_ne!(found.reference.as_str(), hostile);
        let opened = NewLookup::from(&found);
        assert_eq!(opened.reference, hostile);
        assert_eq!((opened.first, opened.last), (3, 0));
        assert_eq!(opened.sources, ["orders"]);
        assert_eq!(opened.filters[0].value, hostile);
        assert_eq!(opened.filters[0].field, hostile);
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
