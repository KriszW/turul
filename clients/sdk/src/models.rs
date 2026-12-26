//! What the server answers. `clients/openapi.json` is the contract, and the tests in
//! this module fail when these types no longer match it.
//!
//! Fields the client does not know are ignored, so a newer server keeps working. An
//! unknown value of a closed list is an error, because guessing its meaning could turn a
//! failed review into a clean one.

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
    ReviewState {
        Queued = "queued",
        Running = "running",
        Completed = "completed",
        Failed = "failed",
        Interrupted = "interrupted",
        Cancelled = "cancelled",
    }
    Severity { Low = "low", Medium = "medium", High = "high", Critical = "critical" }
    Confidence { Low = "low", Medium = "medium", High = "high" }
    /// Whether code alone proves a finding or a model judged it.
    Basis { Deterministic = "deterministic", Model = "model" }
    Rollout {
        PrimaryFirst = "primary-first",
        RelatedFirst = "related-first",
        Combined = "combined",
    }
    Category {
        Compatibility = "compatibility",
        Contracts = "contracts",
        Security = "security",
        Reliability = "reliability",
        Concurrency = "concurrency",
        Data = "data",
        Tests = "tests",
        Deployment = "deployment",
    }
    SourceRole { Primary = "primary", Related = "related" }
    Side { Base = "base", Head = "head" }
    EvidenceRole {
        Change = "change",
        Dependent = "dependent",
        Counterpart = "counterpart",
        Context = "context",
    }
    Phase { Review = "review", Verify = "verify" }
    Verdict {
        Supported = "supported",
        Unsupported = "unsupported",
        Uncertain = "uncertain",
        Stands = "stands",
        Refuted = "refuted",
        Undetermined = "undetermined",
    }
    PassStatus { Completed = "completed", Skipped = "skipped", Failed = "failed" }
    Signal {
        WorkOpen = "work_open",
        WorkDone = "work_done",
        BuildPassed = "build_passed",
        BuildFailed = "build_failed",
        BuildRunning = "build_running",
        ReleaseSucceeded = "release_succeeded",
        ReleaseFailed = "release_failed",
        ReleasePending = "release_pending",
        WorkloadReady = "workload_ready",
        WorkloadDegraded = "workload_degraded",
    }
    FileStatus {
        Added = "added",
        Removed = "removed",
        Modified = "modified",
        Unchanged = "unchanged",
    }
    RowKind {
        Same = "same",
        Changed = "changed",
        Added = "added",
        Removed = "removed",
        Gap = "gap",
    }
    NodeChange {
        Added = "added",
        Removed = "removed",
        Changed = "changed",
        Unchanged = "unchanged",
    }
    Resolution { Exact = "exact", Declared = "declared", Inferred = "inferred" }
    CallStatus {
        Started = "started",
        Completed = "completed",
        Failed = "failed",
        Unknown = "unknown",
    }
    AgentNotice { Withheld = "names_paths_and_source_withheld" }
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

impl ReviewState {
    /// True when nothing more will happen to the review.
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
        source: Text,
        related: Vec<Text>,
        context: Vec<Text>,
        reviewers: Vec<ModelSummary>,
        verifier: Option<ModelSummary>,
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
        state: ReviewState,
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
        state: ReviewState,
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

    // --- reviews ---

    Selection {
        #[serde(default)]
        change: Option<u64>,
        #[serde(default)]
        base: Option<Text>,
        #[serde(default)]
        head: Option<Text>,
    }
    PendingFile {
        path: Text,
        #[serde(default)]
        text: Option<Text>,
    }
    ReviewRequest {
        profile: Text,
        selection: Selection,
        #[serde(default)]
        related: BTreeMap<Text, Selection>,
        #[serde(default)]
        tickets: Vec<Text>,
        #[serde(default)]
        pending: Vec<PendingFile>,
    }
    ReviewSummary {
        id: Uuid,
        profile: Text,
        title: Text,
        state: ReviewState,
        created_at: Timestamp,
        #[serde(default)]
        finished_at: Option<Timestamp>,
        #[serde(default)]
        failure: Option<Text>,
        #[serde(default)]
        findings: Option<u64>,
        /// Access to the sources cannot be confirmed now, so details were left out.
        #[serde(default)]
        withheld: bool,
    }
    ReviewPage {
        reviews: Vec<ReviewSummary>,
        #[serde(default)]
        next: Option<Text>,
    }
    Pin { source: Text, base: Text, head: Text, role: SourceRole }
    Evidence {
        role: EvidenceRole,
        side: Side,
        source: Text,
        revision: Text,
        path: Text,
        line: u64,
        end_line: u64,
        symbol: Text,
        entity: Text,
        note: Text,
    }
    Assessment { model: Text, phase: Phase, verdict: Verdict, reason: Text }
    Finding {
        fingerprint: Text,
        rule: Text,
        category: Category,
        severity: Severity,
        confidence: Confidence,
        basis: Basis,
        #[serde(default)]
        disputed: bool,
        title: Text,
        explanation: Text,
        how_to_verify: Text,
        rollout: Vec<Rollout>,
        evidence: Vec<Evidence>,
        #[serde(default)]
        assessments: Vec<Assessment>,
    }
    PassReport { phase: Phase, name: Category, model: Text, status: PassStatus, detail: Text }
    SourceCoverage {
        source: Text,
        side: Side,
        analyzed: u64,
        unsupported: u64,
        unparsed: Vec<Text>,
        oversized: Vec<Text>,
    }
    Coverage {
        sources: Vec<SourceCoverage>,
        passes: Vec<PassReport>,
        unresolved_calls: u64,
        context_gaps: Vec<Text>,
        limitations: Vec<Text>,
    }
    ChangeStats {
        files: u64,
        entities_added: u64,
        entities_removed: u64,
        entities_changed: u64,
        links_checked: u64,
    }
    ReviewResult {
        findings: Vec<Finding>,
        /// Claims that the reviewers or the verifier refuted.
        dismissed: Vec<Finding>,
        /// Possible problems that the reviewers could not settle.
        signals: Vec<Finding>,
        coverage: Coverage,
        stats: ChangeStats,
        usage_complete: bool,
    }
    Review {
        id: Uuid,
        profile: Text,
        title: Text,
        state: ReviewState,
        created_at: Timestamp,
        #[serde(default)]
        finished_at: Option<Timestamp>,
        #[serde(default)]
        failure: Option<Text>,
        #[serde(default)]
        findings: Option<u64>,
        #[serde(default)]
        withheld: bool,
        request: ReviewRequest,
        workspace_revision: Text,
        #[serde(default)]
        pins: Vec<Pin>,
        #[serde(default)]
        result: Option<ReviewResult>,
    }

    // --- details for people ---

    /// One observation from a ticket, build, release or telemetry provider.
    Fact {
        provider: Text,
        kind: Text,
        title: Text,
        reference: Text,
        #[serde(default)]
        attributes: BTreeMap<Text, Value>,
        #[serde(default)]
        text: Option<Text>,
        /// When it happened. `observed_at` says when Turul read it.
        #[serde(default)]
        at: Option<Timestamp>,
        #[serde(default)]
        url: Option<Text>,
        #[serde(default)]
        signal: Option<Signal>,
        #[serde(default)]
        source: Option<Text>,
        #[serde(default)]
        keys: Vec<Text>,
        #[serde(default)]
        keys_complete: bool,
        observed_at: Timestamp,
        #[serde(default)]
        sensitive: bool,
        #[serde(default)]
        redacted: u64,
    }
    ContextReport { facts: Vec<Fact>, gaps: Vec<Text> }
    DiffFile { path: Text, status: FileStatus, findings: u64 }
    DiffRow {
        kind: RowKind,
        #[serde(default)]
        base_line: Option<u64>,
        #[serde(default)]
        base_text: Option<Text>,
        #[serde(default)]
        head_line: Option<u64>,
        #[serde(default)]
        head_text: Option<Text>,
        /// Fingerprints of the findings that point at this row.
        #[serde(default)]
        findings: Vec<Text>,
    }
    Diff {
        source: Text,
        files: Vec<DiffFile>,
        selected: Option<usize>,
        rows: Vec<DiffRow>,
        #[serde(default)]
        truncated: bool,
        /// Why there is less to see than expected.
        #[serde(default)]
        note: Option<Text>,
    }
    GraphNode {
        id: Text,
        source: Text,
        side: Side,
        kind: Text,
        name: Text,
        language: Text,
        path: Text,
        line: u64,
        change: NodeChange,
    }
    GraphEdge {
        origin: Text,
        target: Text,
        kind: Text,
        resolution: Resolution,
        path: Text,
        line: u64,
    }
    GraphView {
        nodes: Vec<GraphNode>,
        edges: Vec<GraphEdge>,
        #[serde(default)]
        truncated: bool,
        expires_at: Timestamp,
    }

    // --- usage; cost is information only ---

    UsageRow {
        review_id: Uuid,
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

/// A value of an attribute that a context provider reported.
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

// --- what coding agents may see --------------------------------------------------------

/// A value of a fact in agent evidence.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum FactValue {
    Bool(bool),
    Integer(i64),
    Text(Text),
    List(Vec<Text>),
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AgentSource {
    pub id: Text,
    pub role: SourceRole,
    #[serde(default)]
    pub changed: bool,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AgentFinding {
    pub finding: Text,
    pub rule: Text,
    pub category: Category,
    pub severity: Severity,
    pub confidence: Confidence,
    pub basis: Basis,
    pub disputed: bool,
    pub rollout: Vec<Rollout>,
    pub facts: Vec<Text>,
}

/// The only part of a review that may reach a coding agent. Unknown fields are refused,
/// so nothing the server might add by mistake is passed on.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AgentEvidence {
    pub findings: Vec<AgentFinding>,
    pub facts: Vec<BTreeMap<Text, FactValue>>,
    pub sources: Vec<AgentSource>,
    #[serde(default = "withheld")]
    pub notice: AgentNotice,
}

fn withheld() -> AgentNotice {
    AgentNotice::Withheld
}
