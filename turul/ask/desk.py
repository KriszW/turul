"""Looks things up in every system of a profile, with the accounts of one person.

Models, coding agents and people use the same few lookups. What comes back is raw. It is for
the person, and the tokenizer has to clear it before anybody else sees it.
"""

from __future__ import annotations

import json
import math
import re
import threading
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, get_args

from ..access import Session, named
from ..contracts import (
    Cell,
    Fact,
    Found,
    Item,
    Lookup,
    PendingFile,
    Source,
    SourceReport,
    SourceTable,
    Tool,
)
from ..errors import Invalid, NotFound, TurulError
from ..knowledge.impact import Impact, Target
from ..knowledge.library import Document, Extract, Library, exact
from ..knowledge.passages import KEY, is_prose, keywords, plain, split, spoken
from ..knowledge.relations import End, Link, Relations
from ..providers.sdk import (
    FactProvider,
    FactQuery,
    Filter,
    History,
    RowQuery,
    Search,
    Searchable,
    Shelf,
    SourceProvider,
    Tabular,
    best,
    clip,
    iso,
    moment,
)
from ..storage import Files, storable
from ..workspace import Context
from .impact import Chosen, Named, Told, named_changes

# Characters of one opened text, of one match in a search and of one state.
PAGE = 30_000
EXCERPT = 3_000
SUMMARY = 2_000
CELL = 2_000
SNIPPET = 12
AROUND = 3

PASSAGES = 10
MATCHES = 4
LISTED = 200
LINKS = 30
COMMITS = 20
SEARCHED_COMMITS = 300
STATES = 25
ROWS = 200
# How many of the things that a text names are opened, and how many of the changes compared.
NAMED = 4
COMPARED = 2

THREADS = 8
# How things are now is asked from these. Tickets and documents are searched instead.
RUNNING = ("delivery", "cloud", "runtime", "operations")
# Lookups that everything indexed belongs to. A repository that could not be read is missing.
EVERYWHERE = ("search", "files", "related", "impact")
# The end of these texts matters most.
LOGGED = ("build", "deployment")
NOT_HERE = "there is no such thing here, or it is not visible to you"
PROBLEMS = ("build_failed", "release_failed", "workload_degraded")

_NUMBER = re.compile(r"\b(work items?|bugs?|tickets?|issues?|items?)\s+#?(\d{1,9})\b", re.I)
_CHANGE = re.compile(
    r"\b(changes?|pull requests?|merge requests?|prs?|mrs?)\s+[#!]?(\d{1,9})\b", re.I
)
_COMMIT = re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")
# Questions about how things are now, rather than about why they are so.
_NOW = re.compile(
    r"\b(now|current(ly)?|today|yesterday|broken|down|outages?|incidents?|unhealthy|slow"
    r"|running|runs|production|staging|fail(s|ed|ing|ures?)?|errors?|crash\w*|restart\w*"
    r"|time ?outs?|tim(ed|ing) out|deploy\w*|releases?|released|builds?|versions?)\b",
    re.I,
)
_NAME = re.compile(r"\b[A-Za-z]+(?:[A-Z][a-z0-9]+)+\b|\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")


@dataclass(frozen=True, slots=True)
class Page:
    """The part of a text that is shown."""

    text: str
    first: int
    last: int
    total: int
    cut: bool


class Finder(Protocol):
    """What the engine and the packs need from a desk."""

    @property
    def gaps(self) -> list[str]: ...

    def sources(self) -> tuple[list[Source], list[str]]: ...

    def run(self, lookups: Sequence[Lookup]) -> list[Found]: ...


class Desk:
    def __init__(
        self,
        session: Session,
        context: Context,
        profile: str,
        files: Files,
        *,
        for_models: bool = False,
        alive: Callable[[], None] = lambda: None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        """``for_models`` leaves out every provider that models may not be shown."""
        self._session = session
        self._context = context
        self._files = files
        self._alive = alive
        self._now = now
        self._names = [
            name
            for name in context.profile_providers(profile)
            if not for_models or context.providers[name].models
        ]
        self.library = Library(session, context, profile, files, alive, self._names)
        self._relations: Relations | None = None
        self._relating = threading.Lock()

    @property
    def gaps(self) -> list[str]:
        """What could not be read, for every lookup."""
        return [*self.library.gaps, *(self._relations.gaps if self._relations else [])]

    # --- what there is ------------------------------------------------------------------

    def sources(self) -> tuple[list[Source], list[str]]:
        """Every system that can be asked, and what could not be found out about them."""
        names = [name for name in self._names if not self._backing(name)]
        answers = self._each(names, self._tables)
        gaps = [answer.message for answer in answers if isinstance(answer, TurulError)]
        return [
            Source(
                name=name,
                kind=self._context.providers[name].kind,
                description=self._context.providers[name].description,
                tools=self._tools(name),
                tables=[] if isinstance(answer, TurulError) else answer,
            )
            for name, answer in zip(names, answers, strict=True)
        ], gaps

    def _tools(self, name: str) -> list[Tool]:
        adapter = self._context.providers[name].adapter
        found: set[Tool] = {"open"}
        if issubclass(adapter, Shelf):
            found |= {"search", "files"}
        if issubclass(adapter, SourceProvider):
            found |= {"related", "impact", "history"}
        if issubclass(adapter, Searchable):
            found.add("search")
        if issubclass(adapter, FactProvider) and adapter.family in RUNNING:
            found.add("state")
        if issubclass(adapter, Tabular):
            found.add("rows")
        return [tool for tool in get_args(Tool) if tool in found]

    def _tables(self, name: str) -> list[SourceTable]:
        if not issubclass(self._context.providers[name].adapter, Tabular):
            return []
        provider = self._session.provider(name)
        assert isinstance(provider, Tabular)
        return [
            SourceTable(name=item.name, title=item.title, fields=[*item.fields], timed=item.timed)
            for item in provider.tables()
        ]

    def _backing(self, name: str) -> str | None:
        """The repository that a document provider reads."""
        return getattr(self._context.providers[name].options, "source", None)

    def _able(self, lookup: Lookup, kind: type, families: Sequence[str] = ()) -> list[str]:
        """The systems a lookup is about that can do something."""
        known = dict.fromkeys(self._backing(name) or name for name in self._names)
        if any(name not in self._names for name in lookup.sources):
            raise Invalid(f"there is no such source here. There are: {', '.join(known)}")
        chosen = {self._backing(name) or name for name in lookup.sources} or known.keys()
        return [
            name
            for name in known
            if name in chosen
            and issubclass(adapter := self._context.providers[name].adapter, kind)
            and (not families or adapter.family in families)
        ]

    def _repositories(self, lookup: Lookup) -> list[str]:
        """The repositories a lookup is about. A profile does not need to have any."""
        if names := self._able(lookup, SourceProvider):
            return names
        raise Invalid(
            "none of these sources is a repository"
            if lookup.sources
            else "there is no repository here"
        )

    # --- looking up ---------------------------------------------------------------------

    def run(self, lookups: Sequence[Lookup]) -> list[Found]:
        """Carry out several lookups at once."""
        if not lookups:
            return []
        opened = {lookup.reference for lookup in lookups if lookup.tool == "open"}
        with ThreadPoolExecutor(min(THREADS, len(lookups)), thread_name_prefix="turul-ask") as pool:
            return [*pool.map(lambda lookup: self.look(lookup, opened), lookups)]

    def look(
        self,
        lookup: Lookup,
        opened: Collection[str] = (),
        pending: Sequence[PendingFile] = (),
    ) -> Found:
        """What was found. Something that cannot be read is a gap, never an error.

        A search leaves out what is ``opened`` next to it, so that nothing is read or counted twice.
        ``pending`` are files of a change that are not committed yet.
        """
        self._alive()
        try:
            asked = lookup.model_dump()
            if storable(asked) != asked:
                raise Invalid("a lookup cannot have a null character")
            return self._lookup(lookup, opened, pending)
        except TurulError as error:
            self._alive()
            return Found(gaps=[error.message], mistaken=isinstance(error, Invalid | NotFound))

    def alone(self, lookup: Lookup, pending: Sequence[PendingFile] = ()) -> Found:
        """One lookup on its own, which also says what it could not look through."""
        found = self.look(lookup, pending=pending)
        looked = lookup.tool in EVERYWHERE and not found.mistaken
        # A file of a repository that could not be read is not known either.
        if not looked and NOT_HERE not in found.gaps:
            return found
        return found.model_copy(update={"gaps": [*dict.fromkeys([*found.gaps, *self.gaps])]})

    def report(self) -> SourceReport:
        """What there is, for whoever wants to look something up."""
        sources, gaps = self.sources()
        return SourceReport(sources=sources, gaps=[*dict.fromkeys([*self.gaps, *gaps])])

    def _lookup(
        self, lookup: Lookup, opened: Collection[str], pending: Sequence[PendingFile]
    ) -> Found:
        match lookup.tool:
            case "search":
                return self._search(lookup, opened)
            case "files":
                return self._list(lookup)
            case "open":
                return self._open(lookup)
            case "related":
                return self._related(lookup)
            case "impact":
                return self._impact(lookup, {item.path: item.text for item in pending})
            case "history":
                return self._history(lookup)
            case "state":
                return self._state(lookup)
            case "rows":
                return self._rows(lookup)

    def _each[T](self, names: Iterable[str], ask: Callable[[str], T]) -> list[T | TurulError]:
        """Ask several systems at once. One that does not answer does not stop the others."""
        names = [*names]

        def safely(name: str) -> T | TurulError:
            self._alive()
            try:
                return ask(name)
            except NotFound as error:
                return error
            except TurulError as error:
                return named(name, error)

        if len(names) < 2:
            return [safely(name) for name in names]
        with ThreadPoolExecutor(min(THREADS, len(names)), thread_name_prefix="turul-ask") as pool:
            return [*pool.map(safely, names)]

    def _facts(
        self, names: Iterable[str], ask: Callable[[Any], Iterable[Fact]]
    ) -> tuple[list[Fact], list[str]]:
        answers = self._each(names, lambda name: [*ask(self._session.provider(name))])
        return (
            [fact for answer in answers if isinstance(answer, list) for fact in answer],
            [
                answer.message
                for answer in answers
                if isinstance(answer, TurulError) and not isinstance(answer, NotFound)
            ],
        )

    # --- search -------------------------------------------------------------------------

    def _search(self, lookup: Lookup, opened: Collection[str]) -> Found:
        words = keywords(lookup.about)
        if not words:
            raise Invalid("say what to search for")
        since, until = self._range(lookup)
        shelves = self._able(lookup, Shelf)
        passages = self.library.search(lookup.about, shelves, PASSAGES + 1) if shelves else []
        query = Search(tuple(words[:8]), since, until, MATCHES + 1, spoken(lookup.about))
        live = self._able(lookup, Searchable)
        answers = self._each(live, lambda name: self._matches(name, query))
        # Few systems find a thing by its own key, so that is read as well. It comes first.
        keys = [] if since or until else references(lookup.about)[:NAMED]
        read = [self._find(key, lookup) for key in keys if key not in opened]
        facts = {(fact.provider, fact.reference): fact for found, _ in read for fact in found}
        gaps = [gap for _, missing in read for gap in missing]
        items = [self._fact(fact, passage(fact.text or "", words)) for fact in facts.values()]
        items += [self._extract(found) for found in passages[:PASSAGES]]
        cut = len(passages) > PASSAGES
        for answer in answers:
            if isinstance(answer, TurulError):
                gaps.append(answer.message)
                continue
            cut = cut or len(answer) > MATCHES
            items += [
                self._fact(fact, passage(fact.text or "", words))
                for fact in answer[:MATCHES]
                if (fact.provider, fact.reference) not in facts
            ]
        return Found(items=items, gaps=[*dict.fromkeys(gaps)], cut=cut)

    def _matches(self, name: str, query: Search) -> list[Fact]:
        """What a system finds. The best match comes with its remarks and links."""
        provider: Any = self._session.provider(name)
        found = provider.search(query)
        if found:
            # It may be gone a moment later. What was found is still true.
            with suppress(TurulError):
                found[0] = provider.item(found[0].reference)
        return found

    def _extract(self, found: Extract) -> Item:
        return Item(
            kind="file",
            source=found.source,
            title=found.title or found.path,
            place=found.path,
            details={"revision": found.revision[:12]},
            text=found.text,
            first=found.first,
            last=found.last,
            total=found.total,
            cut=found.first > 1 or found.last < found.total,
            open=Lookup(
                tool="open",
                reference=found.path,
                sources=[found.source],
                first=found.first,
                last=found.last,
            ),
            code=not is_prose(found.path),
        )

    @staticmethod
    def _fact(fact: Fact, page: Page) -> Item:
        return Item(
            kind=fact.kind,
            source=fact.provider,
            title=fact.title,
            place=fact.reference,
            details={name: value for name, value in fact.attributes.items() if value != ""},
            text=page.text,
            first=page.first,
            last=page.last,
            total=page.total,
            cut=page.cut,
            at=fact.at,
            url=fact.url,
            people=fact.people,
            open=Lookup(tool="open", reference=fact.reference, sources=[fact.provider]),
            problem=fact.signal in PROBLEMS,
        )

    def _list(self, lookup: Lookup) -> Found:
        names = self._able(lookup, Shelf)
        documents = self.library.find(lookup.about, names) if names else []
        return Found(items=self._listing(documents, lookup), cut=len(documents) > LISTED)

    def _listing(self, documents: Sequence[Document], lookup: Lookup) -> list[Item]:
        """The names of files, as one list for each source."""
        found: dict[str, list[Document]] = {}
        for document in documents:
            found.setdefault(document.source, []).append(document)
        share = LISTED // max(1, len(found))
        return [
            Item(
                kind="files",
                source=source,
                title=f"{len(some)} files in {source}" if len(some) > 1 else f"A file in {source}",
                place=source,
                columns=["path", "size"],
                rows=[[item.entry.path, item.entry.size] for item in some[:share]],
                total=len(some),
                cut=len(some) > share,
                open=lookup.model_copy(update={"sources": [source]}),
                code=True,
            )
            for source, some in found.items()
        ]

    # --- open ---------------------------------------------------------------------------

    def _open(self, lookup: Lookup) -> Found:
        reference = lookup.reference.strip()
        if not reference:
            raise Invalid("say what to open")
        shelves = self._able(lookup, Shelf)
        documents = self._documents(reference, shelves)
        if len(documents) == 1 and documents[0].entry.path != reference and lookup.revision:
            reference = documents[0].entry.path
        if lookup.revision:
            places = [doc.source for doc in documents] or shelves
            return self._past(reference, places, lookup)
        if len(documents) == 1:
            document = documents[0]
            whole = self.library.open(document.source, document.entry.path)
            return Found(items=[self._page(whole, lookup)])
        if documents:
            return Found(
                items=self._listing(documents, Lookup(tool="files", about=reference)),
                gaps=["several files have this name. Say which source and path to open"],
                mistaken=True,
            )
        return self._thing(reference, lookup)

    def _documents(self, reference: str, names: Collection[str]) -> list[Document]:
        """The file with exactly this path, or else all whose path ends like this."""
        path = reference.replace("\\", "/").lstrip("/").casefold()
        known = [doc for (name, _), doc in sorted(self.library.documents.items()) if name in names]
        same = [doc for doc in known if doc.entry.path == reference]
        same = same or [doc for doc in known if doc.entry.path.casefold() == path]
        return same or [doc for doc in known if doc.entry.path.casefold().endswith("/" + path)]

    def _page(self, whole: Extract, lookup: Lookup, revision: str = "") -> Item:
        page = paged(whole.text, lookup.first, lookup.last, lookup.about)
        found = self._extract(whole)
        return found.model_copy(
            update={
                "text": page.text,
                "first": page.first,
                "last": page.last,
                "cut": page.cut,
                "open": Lookup(
                    tool="open",
                    reference=whole.path,
                    sources=[whole.source],
                    revision=revision,
                    first=page.first,
                    last=page.last,
                ),
            }
        )

    def _past(self, path: str, names: Sequence[str], lookup: Lookup) -> Found:
        answers = self._each(names, lambda name: self.library.past(name, path, lookup.revision))
        found = [answer for answer in answers if isinstance(answer, Extract)]
        if not found:
            errors = [answer for answer in answers if isinstance(answer, TurulError)]
            raise (
                errors[0]
                if len(errors) == 1
                else NotFound(
                    "no source has this file at that revision, or it is not visible to you"
                )
            )
        return Found(items=[self._page(item, lookup, item.revision) for item in found])

    def _thing(self, reference: str, lookup: Lookup) -> Found:
        """A ticket, change, build or similar thing, by the reference that people use."""
        facts, gaps = self._find(reference, lookup)
        if not facts:
            return Found(gaps=gaps or [NOT_HERE], mistaken=not gaps)
        most = PAGE // len(facts)
        items = []
        for fact in facts:
            end = fact.kind in LOGGED
            page = paged(fact.text or "", lookup.first, lookup.last, lookup.about, end, most)
            items.append(self._fact(fact, page))
        return Found(items=items, gaps=gaps)

    def _find(self, reference: str, lookup: Lookup) -> tuple[list[Fact], list[str]]:
        """The things with a reference. If there are none, also who could not say so."""
        kind = reference.partition(" ")[0]
        unknown: list[str] = []
        if kind in ("commit", "change"):
            names = self._able(lookup, SourceProvider)
        else:
            names = [
                name
                for name in self._able(lookup, FactProvider)
                if not issubclass(self._context.providers[name].adapter, Shelf)
            ]
            claiming, unknown = self._claiming(reference, names)
            names = claiming or [
                name for name in names if self._context.providers[name].adapter.family in RUNNING
            ]
        facts, gaps = self._facts(names, lambda provider: [provider.item(reference)])
        return facts, gaps if facts else [*dict.fromkeys([*gaps, *unknown])]

    def _claiming(self, key: str, names: Iterable[str]) -> tuple[list[str], list[str]]:
        """The systems that are the authority for a ticket key, and why others cannot say."""

        def claims(name: str) -> bool:
            provider = self._session.provider(name)
            return isinstance(provider, FactProvider) and provider.claims(key)

        names = [*names]
        answers = self._each(names, claims)
        return (
            [name for name, yes in zip(names, answers, strict=True) if yes is True],
            [answer.message for answer in answers if isinstance(answer, TurulError)],
        )

    # --- relationships ------------------------------------------------------------------

    def _connected(self) -> Relations:
        with self._relating:
            if self._relations is None:
                self._relations = Relations(self.library, self._files, self._alive)
            return self._relations

    def _related(self, lookup: Lookup) -> Found:
        names = self._repositories(lookup)
        relations = self._connected()
        if lookup.about.strip():
            links = relations.about(lookup.about)
        else:
            links = relations.between(names[0] if len(names) == 1 else None)
        if lookup.sources:
            links = [
                link
                for link in links
                if any(end and end.source in names for end in (link.origin, link.target))
            ]
        chosen = links[:LINKS]
        spots = {(end.source, end.path) for link in chosen if (end := link.origin or link.target)}
        texts = self.library.texts(self.library.documents[spot] for spot in spots)
        return Found(
            items=[self._link(link, texts) for link in chosen],
            gaps=relations.gaps,
            cut=len(links) > LINKS,
        )

    @staticmethod
    def _link(link: Link, texts: dict[tuple[str, str], str]) -> Item:
        spot = link.origin or link.target
        assert spot
        lines = texts.get((spot.source, spot.path), "").removesuffix("\n").split("\n")
        last = min(spot.last, spot.first + SNIPPET - 1)
        details: dict[str, Cell] = {"link": link.kind, "certainty": link.quality}
        for name, end in (("from", link.origin), ("to", link.target)):
            if end:
                details[name] = f"{end.source}/{end.path}:{end.first} {end.name}"
        if spot.test:
            details["test"] = True
        return Item(
            kind="relationship",
            source=spot.source,
            title=sentence(link),
            place=spot.path,
            details=details,
            text="\n".join(lines[spot.first - 1 : last]),
            first=spot.first,
            last=last,
            total=len(lines),
            cut=True,
            open=Lookup(
                tool="open",
                reference=spot.path,
                sources=[spot.source],
                first=max(1, spot.first - 10),
                last=min(len(lines), spot.last + 30),
            ),
            code=True,
            also=[end.source for end in (link.origin, link.target) if end],
        )

    # --- impact -------------------------------------------------------------------------

    def _impact(self, lookup: Lookup, pending: Mapping[str, str | None]) -> Found:
        """What a change breaks in any repository. ``sources`` say where the change is."""
        wanted = named_changes(lookup.reference)
        chosen: list[Chosen] = []
        gaps: list[str] = []
        for index, named_change in enumerate(wanted):
            place = [named_change.source] if named_change.source else lookup.sources
            names = self._repositories(Lookup(tool="impact", sources=place))
            revision = "" if index else lookup.revision.strip()
            work = pending if index == 0 else {}
            found, missing = self._change(names, named_change, revision, bool(work))
            if found is None:
                nothing = (
                    f"{named_change.kind} {named_change.value} is not here, or not visible to you"
                )
                return Found(gaps=missing or [nothing], mistaken=not missing)
            chosen.append(found)
            gaps += missing
        places = [item.target.source for item in chosen]
        if len({*places}) < len(places):
            raise Invalid("name only one change for each source")
        relations = self._connected()
        impact = Impact(
            self.library, relations, [item.target for item in chosen], pending, self._alive
        )
        facts, unknown = self._settings(impact, chosen)
        told = Told(impact, chosen, facts, lookup.revision and chosen[0].target.base, pending)
        report = told.report()
        return Found(
            items=report.items,
            gaps=[*dict.fromkeys([*gaps, *impact.gaps, *relations.gaps, *unknown])],
            cut=report.cut,
        )

    def _change(
        self, names: Sequence[str], wanted: Named, revision: str, has_work: bool
    ) -> tuple[Chosen | None, list[str]]:
        """The one change with this name, or why nobody can say that there is none."""

        def ask(name: str) -> Chosen:
            provider = self._session.provider(name)
            assert isinstance(provider, SourceProvider)
            return _version(provider, name, wanted, revision)

        answers = self._each(names, ask)
        found = [answer for answer in answers if isinstance(answer, Chosen)]
        gaps = [
            answer.message
            for answer in answers
            if isinstance(answer, TurulError) and not isinstance(answer, NotFound)
        ]
        if len(found) > 1:
            sources = ", ".join(item.target.source for item in found)
            raise Invalid(
                f"several sources have {wanted.kind} {wanted.value}. Say which one, for example "
                f"{wanted.kind} {wanted.value} in {found[0].target.source}. There are: {sources}"
            )
        if not found:
            return None, gaps
        target = found[0].target
        if target.base == target.head and not has_work:
            raise Invalid(
                f"{found[0].whole} has nothing that is not in {revision or 'the default branch'} "
                "already. Say which revision to compare it with"
            )
        return found[0], gaps

    def _settings(self, impact: Impact, chosen: Sequence[Chosen]) -> tuple[list[Fact], list[str]]:
        """How the changed services run, if they need a setting that they did not need before."""
        if not any(impact.comparison.new_settings()):
            return [], []
        revisions = {item.target.source: item.target.head for item in chosen}
        query = FactQuery((), revisions, tuple(revisions.values()))
        names = self._able(Lookup(tool="state"), FactProvider, ("runtime",))
        return self._facts(names, lambda provider: provider.facts(query))

    # --- history and state --------------------------------------------------------------

    def _history(self, lookup: Lookup) -> Found:
        names = self._repositories(lookup)
        path = lookup.reference.strip()
        if path:
            documents = self._documents(path, names)
            if len(documents) == 1:
                names, path = [documents[0].source], documents[0].entry.path
            elif len(names) != 1:
                # A file that was removed can only be named together with its source.
                raise Invalid("say which source and path to look at")
        since, until = self._range(lookup)
        words = keywords(lookup.about)
        most = SEARCHED_COMMITS if words else COMMITS + 1
        query = History(path, since, until, most)
        facts, gaps = self._facts(names, lambda provider: provider.history(query))
        if words:
            facts = _about(facts, words, COMMITS + 1)
        else:
            facts.sort(key=lambda fact: fact.at.timestamp() if fact.at else 0.0, reverse=True)
        return Found(
            items=[
                self._fact(fact, paged(fact.text or "", most=EXCERPT)) for fact in facts[:COMMITS]
            ],
            gaps=gaps,
            cut=len(facts) > COMMITS,
        )

    def _state(self, lookup: Lookup) -> Found:
        names = self._able(lookup, FactProvider, RUNNING)
        if not names:
            raise Invalid("there is no source here that can say how things are now")
        facts, gaps = self._facts(names, lambda provider: provider.facts(FactQuery()))
        if words := keywords(lookup.about):
            facts = _about(facts, words, STATES + 1)
        else:
            facts.sort(
                key=lambda fact: (
                    fact.signal not in PROBLEMS,
                    -fact.at.timestamp() if fact.at else math.inf,
                )
            )
        return Found(
            items=[
                self._fact(fact, paged(fact.text or "", end=True, most=SUMMARY))
                for fact in facts[:STATES]
            ],
            gaps=gaps,
            cut=len(facts) > STATES,
        )

    # --- rows ---------------------------------------------------------------------------

    def _rows(self, lookup: Lookup) -> Found:
        names = self._able(lookup, Tabular)
        if not lookup.table:
            raise Invalid("say which table to read")
        answers = self._each(names, self._tables)
        holders = [
            (name, table)
            for name, answer in zip(names, answers, strict=True)
            if not isinstance(answer, TurulError)
            for table in answer
            if table.name == lookup.table
        ]
        if not holders:
            errors = [answer.message for answer in answers if isinstance(answer, TurulError)]
            return Found(gaps=errors or ["there is no table with this name"], mistaken=not errors)
        if len(holders) > 1:
            sources = ", ".join(name for name, _ in holders)
            raise Invalid(f"several sources have this table. Name one of: {sources}")
        name, table = holders[0]
        since, until = self._range(lookup)
        until = until or self._now()
        since = since or until - timedelta(days=1)
        query = RowQuery(
            table.name,
            since,
            until,
            tuple(Filter(item.field, item.op, item.value) for item in lookup.filters),
            lookup.about.strip(),
            tuple(lookup.group),
            ROWS,
        )
        provider = self._session.provider(name)
        assert isinstance(provider, Tabular)
        try:
            found = provider.rows(query)
        except TurulError as error:
            raise named(name, error) from None
        span = {"since": iso(since), "until": iso(until)} if table.timed else {}
        return Found(
            items=[
                Item(
                    kind="rows",
                    source=name,
                    title=found.title,
                    place=table.name,
                    details={"rows": len(found.rows), **span},
                    columns=[*found.columns],
                    rows=[[cell(value) for value in row] for row in found.rows],
                    cut=found.cut,
                    at=until if table.timed else self._now(),
                    open=lookup.model_copy(update={"sources": [name], **span}),
                )
            ],
            cut=found.cut,
        )

    # --- times --------------------------------------------------------------------------

    @staticmethod
    def _range(lookup: Lookup) -> tuple[datetime | None, datetime | None]:
        found = []
        for text, end in ((lookup.since, False), (lookup.until, True)):
            at = moment(text) if text else None
            if text and (at is None or text.isdecimal()):
                raise Invalid("write times as 2026-01-31 or 2026-01-31T09:30:00Z")
            # A day includes all of its hours.
            whole = at and end and len(text) == 10
            found.append(at + timedelta(days=1, seconds=-1) if at and whole else at)
        since, until = found
        if since and until and until <= since:
            raise Invalid("a time range must end after it starts")
        return since, until


def _version(provider: SourceProvider, name: str, wanted: Named, revision: str) -> Chosen:
    """What a change is made of. Without a base of its own it is compared with the default
    branch as it was when the change was started."""
    base = title = ""
    number = int(wanted.value) if wanted.kind == "change" else 0
    head = "" if number else provider.resolve(wanted.value)
    if wanted.kind == "commit" and head == wanted.value and head.isdecimal() and len(head) < 10:
        # Where revisions are numbers, each of them is a change of its own.
        number = int(head)
    if number:
        change = provider.change(number)
        base, head, title = change.base, change.head, change.title
    if revision or not base:
        base = provider.common(provider.resolve(revision or provider.default_ref), head)
    reference = f"change {number}" if number else f"commit {head}"
    return Chosen(Target(name, base, head), reference, title)


# --- what to look at first --------------------------------------------------------------


def references(text: str) -> list[str]:
    """The tickets, changes and commits that a text names."""
    found = KEY.findall(text)
    found += [match[2] for match in _NUMBER.finditer(text)]
    found += [f"change {match[2]}" for match in _CHANGE.finditer(text)]
    found += [f"commit {match.group()}" for match in _COMMIT.finditer(text)]
    return [*dict.fromkeys(found)]


def opening(question: str) -> list[Lookup]:
    """What is always looked up for a question, before anybody thinks about it."""
    known = references(question)
    found = [Lookup(tool="search", about=question[:2000])]
    found += [Lookup(tool="open", reference=item) for item in known[:NAMED]]
    changes = [item for item in known if item.startswith("change ")]
    found += [Lookup(tool="impact", reference=item) for item in changes[:COMPARED]]
    if _NOW.search(question):
        found.append(Lookup(tool="state"))
    names = [*exact(question), *(match.group() for match in _NAME.finditer(question))]
    names = [name for name in dict.fromkeys(names) if name not in known and " " not in name]
    return found + [Lookup(tool="related", about=name) for name in names[:3]]


# --- parts of texts ---------------------------------------------------------------------


def paged(
    text: str, first: int = 0, last: int = 0, about: str = "", end: bool = False, most: int = PAGE
) -> Page:
    """Some lines of a text: the chosen ones, those with ``about``, or as many as fit."""
    if not text:
        return Page("", 0, 0, 0, False)
    lines = text.removesuffix("\n").split("\n")
    total = len(lines)
    if first > total or (last and last < first):
        raise Invalid(f"this has {total} lines")
    start, stop = max(first, 1), min(last or total, total)
    if about.strip():
        return _around(lines, start, stop, about.strip(), most)
    chosen, size = [], 0
    order = range(start, stop + 1)
    backwards = end and not first
    for number in reversed(order) if backwards else order:
        size += len(lines[number - 1]) + 1
        if size > most and chosen:
            break
        chosen.append(number)
    low, high = min(chosen), max(chosen)
    body = "\n".join(lines[low - 1 : high])
    if len(body) > most:
        body = f"{body[-most:]}" if backwards else body[:most]
        return Page(body, low, high, total, True)
    return Page(body, low, high, total, low > 1 or high < total)


def _around(lines: list[str], start: int, stop: int, about: str, most: int) -> Page:
    """The lines that have a text, or else some of its words, with a few lines around them."""
    wanted = about.casefold()
    numbers = [n for n in range(start, stop + 1) if wanted in lines[n - 1].casefold()]
    if not numbers and (words := keywords(about)):
        begins = _beginning(words)
        numbers = [n for n in range(start, stop + 1) if begins.search(plain(lines[n - 1]))]
    if not numbers:
        raise NotFound("it was opened, but nothing in it matches")
    shown: list[int] = []
    parts: list[str] = []
    size = 0
    for number in numbers:
        near = range(max(start, number - AROUND), min(stop, number + AROUND) + 1)
        fresh = [n for n in near if not shown or n > shown[-1]]
        size += sum(len(lines[n - 1]) + 1 for n in fresh)
        if size > most and shown:
            break
        for n in fresh:
            if not shown or n != shown[-1] + 1:
                parts.append(f"[line {n}]")
            parts.append(lines[n - 1][:most])
            shown.append(n)
    return Page("\n".join(parts), shown[0], shown[-1], len(lines), True)


def passage(text: str, words: Sequence[str], most: int = EXCERPT) -> Page:
    """The part of a longer text with the most of these words."""
    if len(text) <= most:
        return paged(text)
    begins = _beginning(words)

    def score(part: Any) -> int:
        return len({match.group().casefold() for match in begins.finditer(plain(part.text))})

    part = max(split("", text), key=lambda item: (score(item), -item.first))
    return paged(text, part.first, part.last, most=most)


def _beginning(words: Iterable[str]) -> re.Pattern[str]:
    return re.compile(rf"(?<![^\W_])(?:{'|'.join(map(re.escape, words))})", re.I)


def _about(facts: Iterable[Fact], words: Sequence[str], most: int) -> list[Fact]:
    """The facts that have any of these words, the best first."""
    begins = _beginning(words)
    return best(
        (
            fact
            for fact in facts
            if begins.search(
                plain(" ".join([fact.title, fact.reference, *map(str, fact.attributes.values())]))
            )
            or begins.search(plain(fact.text or ""))
        ),
        Search(tuple(words), most=most),
    )


def cell(value: Any) -> Cell:
    """One value of a row, as something that every client can show."""
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, datetime):
        return iso(value)
    if isinstance(value, dict | list | tuple):
        value = json.dumps(value, ensure_ascii=False, default=str)
    return clip(str(value), CELL)


def sentence(link: Link) -> str:
    """A relationship in words."""

    def named_end(end: End | None) -> str:
        return f"{end.name} in {end.source}" if end else "nothing in this profile"

    origin, target = named_end(link.origin), named_end(link.target)
    match link.kind:
        case "definition":
            return f"{link.name} is defined in {link.target.source if link.target else ''}"
        case "message":
            if link.origin is None:
                return f"{target} receives {link.name}, which nothing in this profile sends"
            return f"{origin} sends {link.name}, received by {target}"
        case "request":
            return f"{origin} requests {link.name}, served by {target}"
        case "setting":
            return f"{origin} reads the setting {link.name}"
        case "extends":
            return f"{origin} extends {target}"
        case "call":
            return f"{origin} calls {target}"
        case "read":
            return f"{origin} reads {target}"
        case "use":
            return f"{origin} uses {target}"


__all__ = ["Desk", "Finder", "Page", "cell", "opening", "paged", "passage", "sentence"]
