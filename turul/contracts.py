"""Typed contracts shared by the API, the worker and (through OpenAPI) the clients."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    model_validator,
)

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,47}$")]
REF = r"^[A-Za-z0-9@][A-Za-z0-9._/@=+-]{0,199}$"
Ref = Annotated[str, StringConstraints(pattern=REF)]
TicketKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
RepoPath = Annotated[str, StringConstraints(min_length=1, max_length=1024)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --- identity -------------------------------------------------------------


class SignIn(Contract):
    """Public sign-in metadata. Clients use it to start a device-code login."""

    method: Literal["oidc", "token"]
    issuer: str | None = None
    client_id: str | None = None
    scope: str | None = None


class Me(Contract):
    subject: str
    method: Literal["oidc", "token"]
    profiles: list[Slug]
    workspace: str
    workspace_revision: str


class BearerCredential(Contract):
    kind: Literal["bearer"] = "bearer"
    token: SecretStr
    refresh_token: SecretStr | None = None
    expires_at: AwareDatetime | None = None


class BasicCredential(Contract):
    kind: Literal["basic"] = "basic"
    username: str = Field(min_length=1, max_length=256)
    password: SecretStr
    expires_at: AwareDatetime | None = None


class AwsCredential(Contract):
    """Temporary user credentials, for example from IAM Identity Center."""

    kind: Literal["aws"] = "aws"
    access_key_id: str = Field(min_length=16, max_length=128)
    secret_access_key: SecretStr
    session_token: SecretStr
    expires_at: AwareDatetime | None = None


Credential = Annotated[
    BearerCredential | BasicCredential | AwsCredential, Field(discriminator="kind")
]


class AccountSignIn(Contract):
    """How to link a provider account: with a code, or on a page that answers this computer.

    Exactly one of ``device_url`` and ``page_url`` is set.
    """

    device_url: str | None = None
    page_url: str | None = None
    token_url: str
    client_id: str
    # Some providers demand one although every client has it, so it proves nothing.
    client_secret: str | None = None
    scope: str = ""


class Account(Contract):
    name: Slug
    kind: str
    purpose: Literal["provider", "model"]
    accepts: list[Literal["bearer", "basic", "aws"]]
    linked: bool
    expires_at: datetime | None = None
    renewable: bool = False
    sign_in: AccountSignIn | None = None


# --- workspace ------------------------------------------------------------


class ModelSummary(Contract):
    name: Slug
    sdk: Literal["anthropic", "copilot"]
    model: str


class ProfileSummary(Contract):
    name: Slug
    description: str
    source: Slug
    related: list[Slug]
    context: list[Slug]
    reviewers: list[ModelSummary]
    verifier: ModelSummary | None
    # Answers questions. Without one the profile only finds things.
    model: ModelSummary | None
    # Of everything above. A question can be asked when the account of its model is linked;
    # what the others would have shown is missing from the answer.
    missing_accounts: list[Slug]


# --- uncommitted work ---------------------------------------------------

MAX_PENDING = 5_000_000


class PendingFile(Contract):
    """An uncommitted file supplied by the client. A null text deletes the path."""

    path: RepoPath
    text: str | None = Field(default=None, max_length=1_000_000)

    @model_validator(mode="after")
    def _inside(self) -> PendingFile:
        parts = self.path.split("/")
        if {"", ".", ".."} & {*parts} or any(char in self.path for char in "\\\0\r\n"):
            raise ValueError("a pending path must be relative to the repository")
        return self


# --- reviews --------------------------------------------------------------


class Selection(Contract):
    """One side of a comparison: a change number, a base/head pair or a single ref."""

    change: int | None = Field(default=None, ge=1)
    base: Ref | None = None
    head: Ref | None = None

    @model_validator(mode="after")
    def _one_shape(self) -> Selection:
        if self.change is not None and (self.base or self.head):
            raise ValueError("use either a change number or base/head, not both")
        if self.change is None and not self.head:
            raise ValueError("a change number or a head revision is required")
        return self


class ReviewRequest(Contract):
    profile: Slug
    selection: Selection
    related: dict[Slug, Selection] = Field(default_factory=dict, max_length=20)
    tickets: list[TicketKey] = Field(default_factory=list, max_length=10)
    pending: list[PendingFile] = Field(
        default_factory=list,
        max_length=300,
        description=f"At most {MAX_PENDING:,} characters in total.",
        json_schema_extra={"x-maxTotalLength": MAX_PENDING},
    )

    @model_validator(mode="after")
    def _checks(self) -> ReviewRequest:
        if self.selection.change is None and not self.selection.base:
            raise ValueError("the primary selection needs a change number or base and head")
        paths = [item.path for item in self.pending]
        if len(paths) != len(set(paths)):
            raise ValueError("pending paths must be unique")
        if sum(len(item.text or "") for item in self.pending) > MAX_PENDING:
            raise ValueError(f"pending files exceed {MAX_PENDING:,} characters")
        return self


class ReviewState(StrEnum):
    queued = "queued"
    running = "running"
    completed = "completed"
    failed = "failed"
    interrupted = "interrupted"
    cancelled = "cancelled"

    @property
    def final(self) -> bool:
        return self not in (ReviewState.queued, ReviewState.running)


Severity = Literal["low", "medium", "high", "critical"]
Confidence = Literal["low", "medium", "high"]
Rollout = Literal["primary-first", "related-first", "combined"]
Category = Literal[
    "compatibility",
    "contracts",
    "security",
    "reliability",
    "concurrency",
    "data",
    "tests",
    "deployment",
]


class Evidence(Contract):
    role: Literal["change", "dependent", "counterpart", "context"]
    side: Literal["base", "head"]
    source: Slug
    revision: str
    path: str
    line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    symbol: str
    entity: str
    note: str


class Assessment(Contract):
    model: str
    phase: Literal["review", "verify"]
    verdict: Literal["supported", "unsupported", "uncertain", "stands", "refuted", "undetermined"]
    reason: str


class Finding(Contract):
    fingerprint: str
    rule: str
    category: Category
    severity: Severity
    confidence: Confidence
    basis: Literal["deterministic", "model"]
    disputed: bool = False
    title: str
    explanation: str
    how_to_verify: str
    rollout: list[Rollout]
    evidence: list[Evidence] = Field(min_length=1)
    assessments: list[Assessment] = Field(default_factory=list)


class Pin(Contract):
    source: Slug
    base: str
    head: str
    role: Literal["primary", "related"]


class PassReport(Contract):
    phase: Literal["review", "verify"]
    name: Category
    model: str
    status: Literal["completed", "skipped", "failed"]
    detail: str


class SourceCoverage(Contract):
    source: Slug
    side: Literal["base", "head"]
    analyzed: int
    unsupported: int
    unparsed: list[str]
    oversized: list[str]


class Coverage(Contract):
    sources: list[SourceCoverage]
    passes: list[PassReport]
    unresolved_calls: int
    context_gaps: list[str]
    limitations: list[str]


class ChangeStats(Contract):
    files: int
    entities_added: int
    entities_removed: int
    entities_changed: int
    links_checked: int


class ReviewResult(Contract):
    findings: list[Finding]
    dismissed: list[Finding]
    signals: list[Finding]
    coverage: Coverage
    stats: ChangeStats
    usage_complete: bool


class ReviewSummary(Contract):
    id: UUID
    profile: Slug
    title: str
    state: ReviewState
    created_at: datetime
    finished_at: datetime | None = None
    failure: str | None = None
    findings: int | None = None
    # True when access to the sources cannot be confirmed now, so details are left out.
    withheld: bool = False


class Review(ReviewSummary):
    request: ReviewRequest
    workspace_revision: str
    pins: list[Pin] = Field(default_factory=list)
    result: ReviewResult | None = None


class ReviewPage(Contract):
    reviews: list[ReviewSummary]
    next: str | None = None


# --- human-only detail ----------------------------------------------------


Signal = Literal[
    "work_open",
    "work_done",
    "build_passed",
    "build_failed",
    "build_running",
    "release_succeeded",
    "release_failed",
    "release_pending",
    "workload_ready",
    "workload_degraded",
]


class Party(Contract):
    """Somebody who has to do with a fact, such as its author."""

    role: str
    name: str
    # Every other name they go by: addresses and account names.
    aliases: list[str] = Field(default_factory=list)


class Fact(Contract):
    """One observation from a context provider, for the authorized person only.

    Models learn about it only what passed the tokenizer.
    """

    provider: Slug
    kind: str
    title: str
    reference: str
    attributes: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    text: str | None = None
    # When it happened, and where a person can look at it.
    at: datetime | None = None
    url: str | None = None
    # For the tokenizer, which has to know every name. No client needs this list.
    people: list[Party] = Field(default_factory=list, exclude=True)
    signal: Signal | None = None
    source: Slug | None = None
    keys: list[str] = Field(default_factory=list)
    keys_complete: bool = False
    observed_at: datetime
    sensitive: bool = False
    redacted: int = 0


# --- lookups --------------------------------------------------------------

Tool = Literal["search", "files", "open", "related", "impact", "history", "state", "rows"]
Cell = str | int | float | bool | None


class Condition(Contract):
    """What a column of a row has to be. Numbers are written as text."""

    field: str = Field(max_length=200)
    op: Literal["is", "not", "has", "over", "under"]
    value: str = Field(max_length=500)


class Lookup(Contract):
    """One thing to look up. Models, coding agents and people all use this fixed list.

    - ``search``: passages, tickets and similar things about ``about``.
    - ``files``: files whose path matches ``about``, such as ``*.sql``.
    - ``open``: the thing named by ``reference``, from line ``first`` to ``last`` or only the
      parts that have ``about``. ``revision`` opens a file as it was then.
    - ``related``: what calls, uses, sends or receives the name in ``about``. Without a name,
      what connects the source with others.
    - ``impact``: what the change in ``reference`` breaks in all repositories, such as
      ``change 102`` or ``commit 1a2b3c4 in ledger``. Changes after a comma are deployed
      together with the first one. ``revision`` is what the first one is compared with.
    - ``history``: commits, by ``about`` or for the path in ``reference``.
    - ``state``: how builds, deployments, workloads and similar things are now.
    - ``rows``: rows of ``table`` that match ``filters`` and have ``about``, or their number by
      ``group``.
    """

    tool: Tool
    about: str = Field(default="", max_length=2000)
    sources: list[str] = Field(default_factory=list, max_length=20)
    reference: str = Field(default="", max_length=1100)
    revision: str = Field(default="", max_length=200)
    first: int = Field(default=0, ge=0)
    last: int = Field(default=0, ge=0)
    table: str = Field(default="", max_length=300)
    since: str = Field(default="", max_length=40, description="ISO 8601, for example 2026-01-31")
    until: str = Field(default="", max_length=40)
    filters: list[Condition] = Field(default_factory=list, max_length=10)
    group: list[str] = Field(default_factory=list, max_length=4)


class SourceTable(Contract):
    name: str
    title: str
    fields: list[str]
    # Whether rows can be chosen by time.
    timed: bool


class Source(Contract):
    """A system that can be asked, and how."""

    name: Slug
    kind: str
    description: str
    tools: list[Tool]
    tables: list[SourceTable] = Field(default_factory=list)


class Item(Contract):
    """Something that was found, as the person who asked may see it."""

    kind: str
    source: Slug
    title: str
    # What people call it: a path or a reference such as SHOP-12.
    place: str
    details: dict[str, Cell] = Field(default_factory=dict)
    text: str = ""
    # Which lines of how many ``text`` has. Zero when it is not cut from anything.
    first: int = 0
    last: int = 0
    total: int = 0
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Cell]] = Field(default_factory=list)
    # There is more than this.
    cut: bool = False
    at: datetime | None = None
    url: str | None = None
    # Shows it again, as it is then.
    open: Lookup
    # For the tokenizer.
    people: list[Party] = Field(default_factory=list, exclude=True)
    code: bool = Field(default=False, exclude=True)
    # The sources it also says something about, such as the other end of a relationship.
    also: list[Slug] = Field(default_factory=list, exclude=True)
    # Something is broken there right now.
    problem: bool = Field(default=False, exclude=True)


class Found(Contract):
    items: list[Item] = Field(default_factory=list)
    # What could not be read, and why.
    gaps: list[str] = Field(default_factory=list)
    # There are more matches than these.
    cut: bool = False
    # The gaps are about the lookup itself, not about a system that could not be read.
    mistaken: bool = Field(default=False, exclude=True)


class Asked(Contract):
    """A lookup, and files that nobody else has yet."""

    lookup: Lookup
    # Uncommitted files of the first change of an ``impact`` lookup.
    pending: list[PendingFile] = Field(
        default_factory=list,
        max_length=300,
        description=f"At most {MAX_PENDING:,} characters in total.",
        json_schema_extra={"x-maxTotalLength": MAX_PENDING},
    )

    @model_validator(mode="after")
    def _checks(self) -> Self:
        if self.pending and self.lookup.tool != "impact":
            raise ValueError("only an impact lookup can have uncommitted files")
        paths = [item.path for item in self.pending]
        if len(paths) != len(set(paths)):
            raise ValueError("the paths of uncommitted files must be unique")
        if sum(len(item.text or "") for item in self.pending) > MAX_PENDING:
            raise ValueError(f"uncommitted files exceed {MAX_PENDING:,} characters")
        return self


class LookupRequest(Asked):
    profile: Slug


class SourceReport(Contract):
    """What a profile can look things up in."""

    sources: list[Source]
    gaps: list[str]


# --- questions ------------------------------------------------------------

EvidenceId = Annotated[str, StringConstraints(pattern=r"^e[1-9]\d{0,4}$")]


class QuestionRequest(Contract):
    profile: Slug
    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)
    ]
    # An earlier question of the same conversation.
    follows: UUID | None = None
    # What to look at first, for example what the person has open.
    lookups: list[Lookup] = Field(default_factory=list, max_length=6)


class Statement(Contract):
    """One thing an answer says, and the evidence that says so."""

    text: str
    evidence: list[EvidenceId] = Field(min_length=1)


class Citation(Contract):
    """Evidence that a model was given, without personal data. It can be opened as it is now."""

    id: EvidenceId
    kind: str
    source: Slug
    title: str
    place: str
    at: datetime | None = None


class Detail(Contract):
    name: str
    value: Cell


class Told(Citation):
    """Everything a model or a coding agent was told about one item, after the tokenizer."""

    step: int
    # A list, because two names can have the same token.
    details: list[Detail] = Field(default_factory=list)
    text: str = ""
    first: int = 0
    last: int = 0
    total: int = 0
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Cell]] = Field(default_factory=list)
    cut: bool = False


class Shown(Told):
    """What is kept of it, for the person."""

    # Shows it again, as it is then. It can have tokens.
    open: Lookup


class Answer(Contract):
    # Empty when nothing that was found answers the question.
    statements: list[Statement]
    # What the model could not find, in its own words and without evidence.
    missing: str = ""
    # The evidence that the statements cite.
    citations: list[Citation]
    # What could not be read, so the answer may lack it.
    gaps: list[str]
    # Statements that were left out because they cited nothing that was shown.
    dropped: int = 0
    # How often the model was asked, and how much it was given.
    steps: int
    shown: int
    model: str
    usage_complete: bool
    # The question as the model read it.
    asked: str


class QuestionSummary(Contract):
    id: UUID
    # The first question of the conversation.
    conversation: UUID
    profile: Slug
    title: str
    state: ReviewState
    created_at: datetime
    finished_at: datetime | None = None
    failure: str | None = None
    # How many statements the answer has. Zero means that nothing was found.
    statements: int | None = None
    # True when access to the sources cannot be confirmed now, so details are left out.
    withheld: bool = False


class Question(QuestionSummary):
    request: QuestionRequest
    workspace_revision: str
    # What is being looked up now.
    progress: str = ""
    answer: Answer | None = None


class QuestionPage(Contract):
    questions: list[QuestionSummary]
    next: str | None = None


class ShownReport(Contract):
    """Everything that the models were told for one answer."""

    shown: list[Shown]
    expires_at: datetime


class SentReport(Contract):
    """The text of one request to a model, exactly as it was sent."""

    step: int
    steps: int
    text: str
    expires_at: datetime


class NameReport(Contract):
    """What the tokens of an answer stand for, as far as the person can still read it."""

    names: dict[str, str]
    gaps: list[str]


class ContextReport(Contract):
    facts: list[Fact]
    gaps: list[str]


class DiffFile(Contract):
    path: str
    # Unchanged files are listed when a finding points at them.
    status: Literal["added", "removed", "modified", "unchanged"]
    findings: int


class DiffRow(Contract):
    kind: Literal["same", "changed", "added", "removed", "gap"]
    base_line: int | None = None
    base_text: str | None = None
    head_line: int | None = None
    head_text: str | None = None
    findings: list[str] = Field(default_factory=list)


class Diff(Contract):
    source: Slug
    files: list[DiffFile]
    selected: int | None
    rows: list[DiffRow]
    truncated: bool = False
    # Why there is less to see than expected, for example for a binary file.
    note: str | None = None


class GraphNode(Contract):
    id: str
    source: Slug
    side: Literal["base", "head"]
    kind: str
    name: str
    language: str
    path: str
    line: int
    change: Literal["added", "removed", "changed", "unchanged"]


class GraphEdge(Contract):
    kind: str
    origin: str
    target: str
    resolution: Literal["exact", "declared", "inferred"]
    path: str
    line: int


class GraphView(Contract):
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    truncated: bool = False
    expires_at: datetime


# --- usage ----------------------------------------------------------------


class UsageRow(Contract):
    call_id: UUID
    review_id: UUID
    phase: str
    sdk: str
    model: str
    started_at: datetime
    status: Literal["started", "completed", "failed", "unknown"]
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    ai_credits: float | None = None
    estimated_usd: float | None = None


class UsageTotal(Contract):
    sdk: str
    model: str
    calls: int
    calls_without_usage: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    ai_credits: float | None
    estimated_usd: float | None
    calls_without_estimate: int


class UsageReport(Contract):
    calls: list[UsageRow]
    totals: list[UsageTotal]


# --- coding agents --------------------------------------------------------

Room = Annotated[int, Field(ge=1_000, le=400_000)]


class AgentLookup(Asked):
    """One lookup of a coding agent. It can use the tokens and ids of its session."""

    profile: Slug
    # Chosen by the client. What tokens and ids stand for is kept as long as it is used.
    session: UUID
    # How many characters the evidence may have.
    most: Room = 40_000


class ContextRequest(Contract):
    """A task to prepare for: the key of a ticket, or what has to be done."""

    profile: Slug
    session: UUID
    task: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
    most: Room = 40_000


class Handed(Contract):
    """Evidence for a coding agent, after the tokenizer. The best comes first."""

    evidence: list[Told]
    # Found as well, but there was no room. Their ids can be opened.
    left_out: list[Citation] = Field(default_factory=list)
    # How many more there are, whose titles had no room either.
    omitted: int = 0
    # What could not be read, or what is wrong with the lookup.
    gaps: list[str] = Field(default_factory=list)
    # There are more matches than these.
    more: bool = False
    # The first answer of this session. Tokens and ids from before it mean something else.
    fresh: bool = False


# --- agent-safe output ----------------------------------------------------


class AgentFinding(Contract):
    finding: Annotated[str, StringConstraints(pattern=r"^n\d{1,4}$")]
    rule: str
    category: Category
    severity: Severity
    confidence: Confidence
    basis: Literal["deterministic", "model"]
    disputed: bool
    rollout: list[Rollout]
    facts: list[Annotated[str, StringConstraints(pattern=r"^f\d{1,5}$")]]


class AgentSource(Contract):
    id: Annotated[str, StringConstraints(pattern=r"^s\d{1,3}$")]
    role: Literal["primary", "related"]
    changed: bool = False


class AgentEvidence(Contract):
    """Closed-vocabulary evidence. It contains no names, paths, text or identifiers."""

    notice: Literal["names_paths_and_source_withheld"] = "names_paths_and_source_withheld"
    sources: list[AgentSource]
    findings: list[AgentFinding]
    facts: list[dict[str, str | int | bool | list[str]]]


class Health(Contract):
    status: Literal["ok", "unavailable"]
    checks: dict[str, bool] = Field(default_factory=dict)


class ErrorBody(Contract):
    code: str
    message: str


class ErrorResponse(Contract):
    error: ErrorBody
