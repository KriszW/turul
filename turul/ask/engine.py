"""Answers one question: looks things up, lets a model ask for more, and checks the answer."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, get_args

from pydantic import ValidationError

from ..contracts import Answer, Condition, Found, Lookup, Shown, Source, Statement, Tool
from ..errors import Invalid
from ..inference import Gateway, Malformed
from ..privacy import Payload, Shield
from ..privacy.shield import TOKEN
from ..providers.sdk import iso
from .desk import opening
from .evidence import Clearing, Evidence, Seen, citation
from .prompt import SYSTEM
from .recall import Recall, Turn
from .step import Step, Wanted

STEPS = 8
LOOKUPS = 6
STATEMENTS = 50
STATEMENT = 4_000
TABLES = 50
FIELDS = 40
GAPS = 20
GAP = 300
# The words of the contract. Everything else has to be cleared.
WORDS = frozenset([*get_args(Tool), *get_args(Condition.model_fields["op"].annotation)])
INSTRUCTIONS = SYSTEM.format(most=LOOKUPS)


class Finder(Protocol):
    """What the engine needs from a desk."""

    @property
    def gaps(self) -> list[str]: ...

    def sources(self) -> tuple[list[Source], list[str]]: ...

    def run(self, lookups: Sequence[Lookup]) -> list[Found]: ...


@dataclass
class Asked:
    """A lookup that was asked for, as it may be shown, and what came of it."""

    step: int
    # A model's own lookup has tokens. Those of a person are cleared before they are shown.
    lookup: Lookup
    found: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    more: bool = False
    repeated: bool = False
    # What the desk is asked. None if it was not a lookup that can be carried out.
    order: Lookup | None = None


@dataclass(frozen=True)
class Outcome:
    statements: list[Statement]
    missing: str
    gaps: list[str]
    dropped: int
    steps: int
    asked: str
    shown: list[Shown]
    # Every request as it was sent, in order.
    sent: list[str]
    # Where the evidence is from, and whose tables a model was told about.
    sources: set[str]
    described: set[str]

    def answer(self, model: str, usage_complete: bool) -> Answer:
        cited = {name for statement in self.statements for name in statement.evidence}
        return Answer(
            statements=self.statements,
            missing=self.missing,
            citations=[citation(item) for item in self.shown if item.id in cited],
            gaps=self.gaps,
            dropped=self.dropped,
            steps=self.steps,
            shown=len(self.shown),
            model=model,
            usage_complete=usage_complete,
            asked=self.asked,
        )


class Engine:
    def __init__(
        self,
        desk: Finder,
        gateway: Gateway,
        model: str,
        shield: Shield,
        most: int,
        report: Callable[[str, set[str]], None] = lambda progress, sources: None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        """``most`` is how many characters one request may have.

        ``report`` learns what is being done and where the evidence is from so far. It always
        runs before a model is shown anything new.
        """
        self._desk = desk
        self._gateway = gateway
        self._model = model
        self._shield = shield
        self._clear = Clearing(shield)
        self._evidence = Evidence(shield, self._clear)
        self._most = most - len(INSTRUCTIONS)
        self._report = report
        self._now = now
        self._history: list[Asked] = []
        self._done: dict[str, list[str]] = {}
        self._skipped = 0
        self._sources: list[Source] = []
        self._gaps: dict[str, None] = {}
        self._recall: Recall | None = None

    def answer(
        self,
        question: str,
        lookups: Iterable[Lookup] = (),
        turns: Sequence[Turn] = (),
        keys: Sequence[bytes] = (),
        gaps: Iterable[str] = (),
    ) -> Outcome:
        """``turns`` are the earlier answers that the question follows, and ``keys`` those of
        their fingerprints. ``gaps`` are what is known to be missing already."""
        self._report("Looking at the sources", set())
        self._sources, problems = self._desk.sources()
        self._gaps.update(dict.fromkeys([*gaps, *problems]))
        recall = Recall(turns, keys, self._shield, self._clear)
        again = [Asked(1, item, order=item) for item in recall.lookups()]
        first = [Asked(1, item, order=item) for item in [*opening(question), *lookups]]
        # What the earlier answers rest on says best what the question is about.
        self._look([*again, *first], 1)
        recall.found(item.found for item in again)
        self._recall = recall if turns else None
        sent: list[str] = []
        for number in range(1, STEPS + 1):
            left = STEPS - number
            payload, seen = self._clear.settle(lambda left=left: self._payload(question, left))
            self._evidence.told(seen)
            self._report("Reading what was found", self._evidence.sources())
            sent.append(payload.text)
            step = self._ask(number, payload)
            wanted = self._wanted(step.lookups, number + 1)
            new = any(item.order and not item.repeated for item in wanted)
            if not left or not wanted or (step.answer and not new):
                break
            self._look(wanted, number + 1)
        if wanted and not step.answer:
            self._gaps["The question needed more lookups than one question may have."] = None
        return self._outcome(question, step, seen, sent)

    # --- looking up ---------------------------------------------------------------------

    def _wanted(self, lookups: Sequence[Wanted], step: int) -> list[Asked]:
        """What a model asks for, checked and with the values behind its tokens."""
        self._skipped = max(0, len(lookups) - LOOKUPS)
        found = []
        for wanted in lookups[:LOOKUPS]:
            try:
                lookup = wanted.checked()
            except ValidationError as error:
                # The input is left out. It would only repeat what the model wrote.
                gaps = [
                    f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in error.errors()
                ]
                found.append(Asked(step, Lookup(tool=wanted.tool), gaps=gaps[:3]))
                continue
            asked = Asked(step, lookup)
            try:
                asked.order = self._evidence.locate(self._resolved(lookup))
            except Invalid as error:
                asked.gaps = [error.message]
            asked.repeated = asked.order is not None and _key(asked.order) in self._done
            found.append(asked)
        return found

    def _resolved(self, lookup: Lookup) -> Lookup:
        resolve = self._shield.resolve
        filters = [
            item.model_copy(update={"value": resolve(item.value)}) for item in lookup.filters
        ]
        values = {name: resolve(getattr(lookup, name)) for name in ("about", "reference", "table")}
        resolved = lookup.model_copy(update={**values, "filters": filters})
        if unknown := TOKEN.search(resolved.model_dump_json()):
            raise Invalid(f"nobody knows what {unknown[0]} stands for, so it cannot be looked up")
        return resolved

    def _look(self, asked: Sequence[Asked], step: int) -> None:
        """Carry out what was not done before, and remember all of it."""
        fresh: dict[str, Asked] = {}
        for item in asked:
            if item.order is None:
                continue
            key = _key(item.order)
            if key in self._done or key in fresh:
                item.repeated = True
            else:
                fresh[key] = item
        orders = [item.order for item in fresh.values() if item.order]
        if orders:
            progress = self._clear.settle(
                lambda: "; ".join(self._summary(item.lookup) for item in fresh.values())
            )
            self._report(progress[:300], self._evidence.sources())
        answers = self._desk.run(orders)
        found = self._evidence.add(answers, step)
        for (key, item), answer, names in zip(fresh.items(), answers, found, strict=True):
            item.found, item.gaps, item.more = names, answer.gaps, answer.cut
            # Something that could not be read may be there the next time.
            if not answer.gaps or answer.mistaken:
                self._done[key] = names
            if not answer.mistaken:
                self._gaps.update(dict.fromkeys(answer.gaps))
        for item in asked:
            if item.repeated and item.order:
                item.found = self._done.get(_key(item.order), [])
                self._evidence.again(item.found, step)
        self._gaps.update(dict.fromkeys(self._desk.gaps))
        self._history += asked

    def _summary(self, lookup: Lookup) -> str:
        words = lookup.about or lookup.reference or lookup.table
        return f"{lookup.tool} {self._clear.text(words).cut(100).text}".strip()

    # --- asking -------------------------------------------------------------------------

    def _ask(self, number: int, payload: Payload) -> Step:
        def ask() -> Step:
            return self._gateway.step(self._model, f"ask:{number}", INSTRUCTIONS, payload, Step)

        try:
            return ask()
        except Malformed:
            # Models do this now and then, and rarely twice.
            return ask()

    def _payload(self, question: str, left: int) -> tuple[Payload, Seen]:
        asked = self._clear.text(question)
        turns, left_out = self._conversation()
        tables, sources = self._described()
        lookups, older = self._newest([self._view(item) for item in self._history], self._most // 5)
        content: dict[str, Any] = {
            "now": self._clear.code(iso(self._now())),
            "question": asked,
            "conversation": turns,
            "conversation_left_out": left_out,
            "steps_left": left,
            "sources": sources,
            "tables_left_out": tables,
            "unavailable": self._problems(self._gaps),
            "lookups": lookups,
            "lookups_left_out": older,
            "lookups_not_done": self._skipped,
        }
        content = {name: value for name, value in content.items() if value or name == "steps_left"}
        size = len(self._shield.seal(content, WORDS).text)
        seen = self._evidence.fit(self._most - size - len(',"evidence":[]'))
        return self._shield.seal({**content, "evidence": seen.views}, WORDS), seen

    def _conversation(self) -> tuple[list[dict[str, Any]], int]:
        """The earlier answers, and how many of them there was no room for."""
        if self._recall is None:
            return [], 0
        # What they are about gets its tokens first, so that they can use the same.
        self._evidence.clear()
        return self._newest(self._recall.views(), self._most // 5)

    def _described(self) -> tuple[int, list[dict[str, Any]]]:
        """The systems and their tables, and how many tables there was no room for."""
        room = self._most // 5
        left = TABLES
        omitted = 0
        found = []
        for source in self._sources:
            tables = []
            for table in source.tables:
                view = {
                    "name": self._clear.code(table.name),
                    "title": self._clear.text(table.title),
                    "fields": [self._clear.code(name) for name in table.fields[:FIELDS]],
                    "timed": table.timed,
                }
                size = len(self._shield.seal(view, WORDS).text)
                if left and size <= room:
                    tables.append(view)
                    room -= size
                    left -= 1
                else:
                    omitted += 1
            view = {
                "name": source.name,
                "kind": self._clear.code(source.kind),
                "description": self._clear.text(source.description),
                "tools": source.tools,
                "tables": tables,
            }
            found.append({name: value for name, value in view.items() if value})
        return omitted, found

    def _view(self, asked: Asked) -> dict[str, Any]:
        lookup, clear = asked.lookup, self._clear
        view = {
            "step": asked.step,
            "tool": lookup.tool,
            "about": clear.text(lookup.about).cut(GAP) if lookup.about else None,
            "sources": [clear.code(name).cut(GAP) for name in lookup.sources],
            "reference": clear.text(lookup.reference).cut(GAP) if lookup.reference else None,
            "revision": clear.code(lookup.revision) if lookup.revision else None,
            "first": lookup.first,
            "last": lookup.last,
            "table": clear.code(lookup.table) if lookup.table else None,
            "since": clear.code(lookup.since) if lookup.since else None,
            "until": clear.code(lookup.until) if lookup.until else None,
            "filters": [
                {
                    "field": clear.code(item.field),
                    "op": item.op,
                    "value": clear.field(item.field, item.value),
                }
                for item in lookup.filters
            ],
            "group": [clear.code(name).cut(GAP) for name in lookup.group],
            "found": asked.found,
            "more": asked.more,
            "repeated": asked.repeated,
            "gaps": self._problems(asked.gaps),
        }
        return {name: value for name, value in view.items() if value or name == "found"}

    def _problems(self, gaps: Iterable[str]) -> list[dict[str, Any]]:
        """What went wrong. The name of a source stands alone, so that it is not a label."""
        names = {source.name for source in self._sources}
        found = []
        for gap in [*gaps][:GAPS]:
            name, _, rest = gap.partition(": ")
            known = name in names and bool(rest)
            view: dict[str, Any] = {"source": name} if known else {}
            found.append(view | {"problem": self._clear.text(rest if known else gap).cut(GAP)})
        return found

    def _newest(
        self, views: Sequence[dict[str, Any]], room: int
    ) -> tuple[list[dict[str, Any]], int]:
        kept: list[dict[str, Any]] = []
        for view in reversed(views):
            room -= len(self._shield.seal(view, WORDS).text)
            if room < 0:
                break
            kept.insert(0, view)
        return kept, len(views) - len(kept)

    # --- answering ----------------------------------------------------------------------

    def _outcome(self, question: str, step: Step, seen: Seen, sent: list[str]) -> Outcome:
        """Only statements with evidence that the model had in front of it are kept."""

        def build() -> tuple[list[Statement], str, str]:
            statements = []
            for said in step.answer[:STATEMENTS]:
                names = [name for name in dict.fromkeys(said.evidence) if name in seen.full]
                text = self._clear.text(said.text.strip()).cut(STATEMENT).text
                if names and text:
                    statements.append(Statement(text=text, evidence=names))
            missing = self._clear.text(step.missing.strip()).cut(STATEMENT).text
            return statements, missing, self._clear.text(question).text

        statements, missing, asked = self._clear.settle(build)
        return Outcome(
            statements=statements,
            missing=missing,
            gaps=[*self._gaps],
            dropped=len(step.answer) - len(statements),
            steps=len(sent),
            asked=asked,
            shown=self._evidence.shown,
            sent=sent,
            sources=self._evidence.sources(),
            described={source.name for source in self._sources if source.tables},
        )


def _key(lookup: Lookup) -> str:
    return lookup.model_dump_json()


__all__ = ["Engine", "Outcome"]
