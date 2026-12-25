"""Typed contracts shared by the API, the worker and (through OpenAPI) the clients."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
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
Ref = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9@][A-Za-z0-9._/@=+-]{0,199}$")]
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


class DeviceSignIn(Contract):
    """Public OAuth client details for linking a provider account by device code."""

    device_url: str
    token_url: str
    client_id: str
    scope: str = ""


class Account(Contract):
    name: Slug
    kind: str
    purpose: Literal["provider", "model"]
    accepts: list[Literal["bearer", "basic", "aws"]]
    linked: bool
    expires_at: datetime | None = None
    renewable: bool = False
    sign_in: DeviceSignIn | None = None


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
    missing_accounts: list[Slug]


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
