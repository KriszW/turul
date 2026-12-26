"""What somebody has to know before they start a task. No model takes part.

The task is looked up first, then what the found tickets and mails talk about, and then why
the found files are as they are. What several lookups agree on comes first.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Sequence

from ..contracts import Item, Lookup
from ..knowledge.passages import keywords, words
from .desk import Finder, opening
from .evidence import FILES, Evidence

# Things whose own words are followed, and files whose history is read.
SUBJECTS = 4
PATHS = 4
# How well something has to fit to be followed, compared with what fits best.
CLOSE = 0.6
WORDS = 2_000
# How much a lookup says about what matters. What the task names itself always comes first.
NAMED = 100.0
WEIGHTS = {
    "search": 1.0,
    "open": 1.0,
    "impact": 1.0,
    "related": 0.6,
    "state": 0.5,
    "history": 0.5,
}
# What was found because of something else that was found says less.
FURTHER = 0.6
# Lets the second match of one lookup compete with the first one of another.
EVEN = 2
# Words that are compared, and what those of a ticket count next to those of the task.
TERMS = 40
THEIRS = 0.4
# What is left of the score of something that has none of the words.
LEAST = 0.1
# What it counts that something is broken, when the task is about how things are now.
BROKEN = 0.5


class Pack:
    def __init__(self, desk: Finder, evidence: Evidence, step: int):
        self._desk = desk
        self._evidence = evidence
        self._step = step
        self._done: set[str] = set()
        self._scores: Counter[str] = Counter()
        self._gaps: dict[str, None] = {}
        # The words of the task and of what it is about, and how much each of them counts.
        self._about: Counter[str] = Counter()

    def prepare(self, task: str) -> tuple[list[str], list[str]]:
        """The ids of everything that matters, the best first, and what could not be read."""
        self._about.update(dict.fromkeys(keywords(task, TERMS), 1.0))
        first = opening(task)
        found = self._look(
            [(item, NAMED if item.tool in ("open", "impact") else 1.0) for item in first]
        )
        named = [
            name
            for item, names in zip(first, found, strict=True)
            if item.tool == "open"
            for name in names
        ]
        subjects = [*dict.fromkeys(named)][:SUBJECTS] or self._subjects()
        share = 1 if named else len(subjects)
        for name in subjects:
            for word in keywords(_words(self._evidence.item(name)), TERMS):
                self._about[word] = max(self._about[word], THEIRS / share)
        self._look(
            (lookup, FURTHER) for name in subjects for lookup in _onward(self._evidence.item(name))
        )
        files = dict.fromkeys(
            (item.source, item.place)
            for name in self._best()
            if (item := self._evidence.item(name)).kind in FILES
        )
        self._look(
            (Lookup(tool="history", reference=path, sources=[source]), FURTHER)
            for source, path in [*files][:PATHS]
        )
        self._merge()
        return self._best(), [*dict.fromkeys([*self._gaps, *self._desk.gaps])]

    def _look(self, lookups: Iterable[tuple[Lookup, float]]) -> Sequence[list[str]]:
        """Carry out what was not done before. Returns what each of them found."""
        fresh = {}
        for lookup, weight in lookups:
            key = lookup.model_dump_json()
            if key not in self._done:
                self._done.add(key)
                fresh[key] = (lookup, weight)
        answers = self._desk.run([lookup for lookup, _ in fresh.values()])
        found = self._evidence.add(answers, self._step)
        for (lookup, weight), answer, names in zip(fresh.values(), answers, found, strict=True):
            self._count(names, weight * WEIGHTS[lookup.tool])
            if not answer.mistaken:
                self._gaps.update(dict.fromkeys(answer.gaps))
        return found

    def _count(self, names: Iterable[str], weight: float) -> None:
        places: Counter[str] = Counter()
        for name in names:
            item = self._evidence.item(name)
            # Every system has its own order. The files of all repositories have one.
            system = "" if item.kind in FILES else item.source
            self._scores[name] += weight / (EVEN + places[system])
            places[system] += 1

    def _merge(self) -> None:
        """Leave out a part of something that is there as a whole."""
        places: dict[tuple[str, ...], list[str]] = {}
        for name in self._best():
            item = self._evidence.item(name)
            places.setdefault((item.source, item.kind, item.place), []).append(name)
        for names in places.values():
            names.sort(key=lambda name: -len(self._evidence.item(name).text))
            whole = self._evidence.item(names[0])
            for name in names[1:]:
                if self._evidence.item(name).text in whole.text and whole.kind != "relationship":
                    self._scores[names[0]] += self._scores.pop(name)

    def _subjects(self) -> list[str]:
        """The tickets, mails and events that a task is about, when it does not name them."""
        scores = {
            name: score
            for name, score in self._ranked().items()
            if self._evidence.item(name).kind not in ("comparison", *FILES)
        }
        least = CLOSE * max(scores.values(), default=0)
        return [name for name, score in scores.items() if score >= least][:SUBJECTS]

    def _best(self) -> list[str]:
        return [*self._ranked()]

    def _ranked(self) -> dict[str, float]:
        """Every system says what fits best there. The words make their answers comparable."""
        said = {name: _said(self._evidence.item(name)) for name in self._scores}
        counts = {}
        for word, weight in self._about.items():
            having = sum(f" {word}" in text for text in said.values())
            counts[word] = weight * math.log(1 + len(said) / (1 + having))
        most = sum(counts.values()) or 1
        scores = {}
        for name, text in said.items():
            fits = sum(count for word, count in counts.items() if f" {word}" in text) / most
            broken = BROKEN if self._evidence.item(name).problem else 0
            scores[name] = self._scores[name] * (LEAST + fits + broken)
        return dict(sorted(scores.items(), key=lambda item: -item[1]))


def _words(item: Item) -> str:
    return f"{item.title}\n{item.text}"[:WORDS]


def _said(item: Item) -> str:
    texts = (item.title, item.place, item.text, *map(str, item.details.values()))
    return " " + " ".join(words(" ".join(texts)))


def _onward(item: Item) -> list[Lookup]:
    """What to look up because of something that was found."""
    said = opening(_words(item))
    linked = opening(" ".join(str(value) for value in item.details.values()))
    return [
        *(lookup for lookup in said if lookup.tool not in ("state", "impact")),
        *(lookup for lookup in linked if lookup.tool == "open"),
    ]


__all__ = ["Pack"]
