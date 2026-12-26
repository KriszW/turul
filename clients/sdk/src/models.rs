//! What the server answers. `clients/openapi.json` is the contract, and the tests in
//! this module fail when these types no longer match it.
//!
//! Fields the client does not know are ignored, so a newer server keeps working. An
//! unknown value of a closed list is an error, because guessing its meaning could turn a
//! failure into an answer.

use std::collections::BTreeMap;
use std::fmt;

use jiff::Timestamp;
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::text::{Secret, Text};

/// A closed list of values, spelled as the contract spells them.
macro_rules! values {
    ($($(#[$meta:meta])* $name:ident { $($variant:ident = $text:literal),+ $(,)? })+) => {$(
        $(#[$meta])*
        #[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
        pub enum $name { $(#[serde(rename = $text)] $variant),+ }

        impl $name {
            pub const ALL: &'static [Self] = &[$(Self::$variant),+];

            pub fn as_str(self) -> &'static str {
                match self { $(Self::$variant => $text),+ }
            }
        }

        impl fmt::Display for $name {
            fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.pad(self.as_str())
            }
        }
    )+};
}

/// An object in an answer.
macro_rules! answers {
    ($($(#[$meta:meta])* $name:ident {
        $($(#[$field_meta:meta])* $field:ident: $type:ty),+ $(,)?
    })+) => {$(
        $(#[$meta])*
        #[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
        #[cfg_attr(test, serde(deny_unknown_fields))]
        pub struct $name { $($(#[$field_meta])* pub $field: $type),+ }
    )+};
}

values! {
    SignInMethod { Oidc = "oidc", Token = "token" }
    HealthStatus { Ok = "ok", Unavailable = "unavailable" }
    AccountPurpose { Provider = "provider", Model = "model" }
    CredentialKind { Bearer = "bearer", Basic = "basic", Aws = "aws" }
    ModelSdk { Anthropic = "anthropic", Copilot = "copilot" }
    JobState {
        Queued = "queued",
        Running = "running",
        Completed = "completed",
        Failed = "failed",
        Interrupted = "interrupted",
        Cancelled = "cancelled",
    }
    Severity { Low = "low", Medium = "medium", High = "high", Critical = "critical" }
    CallStatus {
        Started = "started",
        Completed = "completed",
        Failed = "failed",
        Unknown = "unknown",
    }
    /// How something is looked up. Models, coding agents and people use the same list.
    Tool {
        Search = "search",
        Files = "files",
        Open = "open",
        Related = "related",
        Impact = "impact",
        History = "history",
        State = "state",
        Rows = "rows",
    }
    /// How a column is compared.
    Operator { Is = "is", Not = "not", Has = "has", Over = "over", Under = "under" }
}

impl JobState {
    /// True when nothing more will happen to the question.
    pub fn is_final(self) -> bool {
        !matches!(self, Self::Queued | Self::Running)
    }
}

answers! {
    // --- the server and the person ---

    SignIn {
        method: SignInMethod,
        #[serde(default)]
        issuer: Option<Text>,
        #[serde(default)]
        client_id: Option<Text>,
        #[serde(default)]
        scope: Option<Text>,
    }
    Health {
        status: HealthStatus,
        #[serde(default)]
        checks: BTreeMap<Text, bool>,
    }
    Me {
        subject: Text,
        method: SignInMethod,
        workspace: Text,
        workspace_revision: Text,
        profiles: Vec<Text>,
    }

    // --- accounts and profiles ---

    /// How to link an account: with a code, or on a page that answers this computer.
    #[derive(Eq)]
    AccountSignIn {
        #[serde(default)]
        device_url: Option<Text>,
        #[serde(default)]
        page_url: Option<Text>,
        token_url: Text,
        client_id: Text,
        /// Never written, so that it is not printed together with the accounts.
        #[serde(default, skip_serializing)]
        client_secret: Option<Secret>,
        #[serde(default)]
        scope: Text,
    }
    Account {
        name: Text,
        kind: Text,
        purpose: AccountPurpose,
        accepts: Vec<CredentialKind>,
        linked: bool,
        #[serde(default)]
        expires_at: Option<Timestamp>,
        #[serde(default)]
        renewable: bool,
        #[serde(default)]
        sign_in: Option<AccountSignIn>,
    }
    ModelSummary { name: Text, sdk: ModelSdk, model: Text }
    ProfileSummary {
        name: Text,
        description: Text,
        /// Questions to begin with. An older server does not send any.
        #[serde(default)]
        examples: Vec<Text>,
        providers: Vec<Text>,
        /// Answers questions. Without one, things can only be looked up.
        model: Option<ModelSummary>,
        missing_accounts: Vec<Text>,
    }

    // --- looking things up ---

    Condition { field: Text, op: Operator, value: Text }
    Lookup {
        tool: Tool,
        #[serde(default)]
        about: Text,
        #[serde(default)]
        reference: Text,
        #[serde(default)]
        sources: Vec<Text>,
        #[serde(default)]
        revision: Text,
        #[serde(default)]
        first: u64,
        #[serde(default)]
        last: u64,
        #[serde(default)]
        since: Text,
        #[serde(default)]
        until: Text,
        #[serde(default)]
        table: Text,
        #[serde(default)]
        filters: Vec<Condition>,
        #[serde(default)]
        group: Vec<Text>,
    }
    SourceTable { name: Text, title: Text, fields: Vec<Text>, timed: bool }
    /// A system that can be asked, and how.
    Source {
        name: Text,
        kind: Text,
        description: Text,
        tools: Vec<Tool>,
        #[serde(default)]
        tables: Vec<SourceTable>,
    }
    SourceReport { sources: Vec<Source>, gaps: Vec<Text> }
    /// Something that was found, as the person who asked may see it.
    Item {
        kind: Text,
        source: Text,
        title: Text,
        place: Text,
        #[serde(default)]
        text: Text,
        #[serde(default)]
        first: u64,
        #[serde(default)]
        last: u64,
        #[serde(default)]
        total: u64,
        #[serde(default)]
        cut: bool,
        #[serde(default)]
        details: BTreeMap<Text, Value>,
        #[serde(default)]
        columns: Vec<Text>,
        #[serde(default)]
        rows: Vec<Vec<Value>>,
        #[serde(default)]
        at: Option<Timestamp>,
        #[serde(default)]
        url: Option<Text>,
        /// Finds the whole thing again.
        open: Lookup,
    }
    Found {
        #[serde(default)]
        items: Vec<Item>,
        #[serde(default)]
        gaps: Vec<Text>,
        #[serde(default)]
        cut: bool,
    }

    // --- questions ---

    QuestionRequest {
        profile: Text,
        question: Text,
        #[serde(default)]
        follows: Option<Uuid>,
        #[serde(default)]
        lookups: Vec<Lookup>,
    }
    /// Something that was looked up for a question, without personal data.
    LookedUp {
        /// The request to a model that it was for.
        step: u64,
        tool: Tool,
        #[serde(default)]
        about: Text,
        /// False while it is still being looked up.
        #[serde(default)]
        done: bool,
        #[serde(default)]
        found: Vec<Text>,
        /// There were more matches than these.
        #[serde(default)]
        more: bool,
        #[serde(default)]
        gaps: Vec<Text>,
    }
    /// One thing an answer says, and the evidence that says so.
    Statement { text: Text, evidence: Vec<Text> }
    /// Evidence that the model was given, without personal data.
    Citation {
        id: Text,
        kind: Text,
        source: Text,
        title: Text,
        place: Text,
        #[serde(default)]
        at: Option<Timestamp>,
    }
    Answer {
        statements: Vec<Statement>,
        /// What the evidence does not say.
        #[serde(default)]
        missing: Text,
        citations: Vec<Citation>,
        gaps: Vec<Text>,
        /// Statements that were left out, because no evidence was given for them.
        #[serde(default)]
        dropped: u64,
        steps: u64,
        shown: u64,
        model: Text,
        usage_complete: bool,
        /// The question as the model was asked it.
        asked: Text,
    }
    QuestionSummary {
        id: Uuid,
        conversation: Uuid,
        profile: Text,
        title: Text,
        state: JobState,
        created_at: Timestamp,
        #[serde(default)]
        finished_at: Option<Timestamp>,
        #[serde(default)]
        failure: Option<Text>,
        #[serde(default)]
        statements: Option<u64>,
        /// Access to the sources cannot be confirmed now, so details were left out.
        #[serde(default)]
        withheld: bool,
    }
    QuestionPage {
        questions: Vec<QuestionSummary>,
        #[serde(default)]
        next: Option<Text>,
    }
    Question {
        id: Uuid,
        conversation: Uuid,
        profile: Text,
        title: Text,
        state: JobState,
        created_at: Timestamp,
        #[serde(default)]
        finished_at: Option<Timestamp>,
        #[serde(default)]
        failure: Option<Text>,
        #[serde(default)]
        statements: Option<u64>,
        #[serde(default)]
        withheld: bool,
        request: QuestionRequest,
        workspace_revision: Text,
        /// What is being done right now.
        #[serde(default)]
        progress: Text,
        /// Everything that was looked up so far, in order.
        #[serde(default)]
        looked_up: Vec<LookedUp>,
        #[serde(default)]
        answer: Option<Answer>,
    }
    Detail { name: Text, value: Value }
    /// Everything a model was told about one item, after the tokenizer.
    Shown {
        id: Text,
        kind: Text,
        source: Text,
        title: Text,
        place: Text,
        #[serde(default)]
        at: Option<Timestamp>,
        step: u64,
        #[serde(default)]
        text: Text,
        #[serde(default)]
        first: u64,
        #[serde(default)]
        last: u64,
        #[serde(default)]
        total: u64,
        #[serde(default)]
        cut: bool,
        #[serde(default)]
        details: Vec<Detail>,
        #[serde(default)]
        columns: Vec<Text>,
        #[serde(default)]
        rows: Vec<Vec<Value>>,
        open: Lookup,
    }
    ShownReport { shown: Vec<Shown>, expires_at: Timestamp }
    /// Everything a coding agent is told about one item, after the tokenizer.
    Told {
        id: Text,
        kind: Text,
        source: Text,
        title: Text,
        place: Text,
        #[serde(default)]
        at: Option<Timestamp>,
        step: u64,
        #[serde(default)]
        text: Text,
        #[serde(default)]
        first: u64,
        #[serde(default)]
        last: u64,
        #[serde(default)]
        total: u64,
        #[serde(default)]
        cut: bool,
        #[serde(default)]
        details: Vec<Detail>,
        #[serde(default)]
        columns: Vec<Text>,
        #[serde(default)]
        rows: Vec<Vec<Value>>,
    }
    /// Evidence for a coding agent. The best comes first.
    Handed {
        evidence: Vec<Told>,
        /// What did not fit, by its title only.
        #[serde(default)]
        left_out: Vec<Citation>,
        /// How many more things did not even fit with their title.
        #[serde(default)]
        omitted: u64,
        #[serde(default)]
        gaps: Vec<Text>,
        /// The systems have more than they gave.
        #[serde(default)]
        more: bool,
        /// The server knows nothing from before, so earlier IDs and tokens mean nothing.
        #[serde(default)]
        fresh: bool,
    }
    /// The text of one request to a model, exactly as it was sent.
    SentReport { step: u64, steps: u64, text: Text, expires_at: Timestamp }
    /// What the tokens of an answer stand for, as far as the person can still read it.
    NameReport { names: BTreeMap<Text, Text>, gaps: Vec<Text> }

    // --- usage; cost is information only ---

    UsageRow {
        question_id: Uuid,
        call_id: Uuid,
        phase: Text,
        sdk: Text,
        model: Text,
        status: CallStatus,
        started_at: Timestamp,
        #[serde(default)]
        input_tokens: Option<u64>,
        #[serde(default)]
        output_tokens: Option<u64>,
        #[serde(default)]
        cache_read_tokens: Option<u64>,
        #[serde(default)]
        cache_write_tokens: Option<u64>,
        #[serde(default)]
        estimated_usd: Option<f64>,
        #[serde(default)]
        ai_credits: Option<f64>,
    }
    UsageTotal {
        sdk: Text,
        model: Text,
        calls: u64,
        calls_without_usage: u64,
        calls_without_estimate: u64,
        input_tokens: u64,
        output_tokens: u64,
        cache_read_tokens: u64,
        cache_write_tokens: u64,
        estimated_usd: Option<f64>,
        ai_credits: Option<f64>,
    }
    UsageReport { totals: Vec<UsageTotal>, calls: Vec<UsageRow> }

    // --- failures ---

    ErrorBody { code: Text, message: Text }
    ErrorResponse { error: ErrorBody }
}

/// A value that a provider reported.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum Value {
    Null,
    Bool(bool),
    Integer(i64),
    Number(f64),
    Text(Text),
}

impl fmt::Display for Value {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Null => f.write_str("none"),
            Self::Bool(value) => write!(f, "{value}"),
            Self::Integer(value) => write!(f, "{value}"),
            Self::Number(value) => write!(f, "{value}"),
            Self::Text(value) => f.write_str(&value.line()),
        }
    }
}
