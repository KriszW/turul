"""The repositories and documents of a profile, as one person can read them now.

Every listing is made with the person's own account. Text is shared between people who can
list the same content, so only new content is read. What cannot be read becomes a gap.
"""

from __future__ import annotations

import math
import re
import threading
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from ..access import Session, named
from ..contracts import REF
from ..errors import Invalid, NotFound, TooLarge, TurulError
from ..providers.sdk import FileEntry, Shelf, SourceProvider, match_any
from ..storage import Files
from ..workspace import Context
from .passages import Passage, split, terms, vector

MAX_FILE = 1_000_000
READERS = 12
# How many passages of one file a search may return.
PER_FILE = 3
# Exact text in more files than this says little about the question.
COMMON = 50

# Never read, whoever asks, because their purpose is to hold secrets.
SECRET = (
    *("**/.env", "**/.env.*", "**/*.env", "**/*.pem", "**/*.key", "**/*.pfx", "**/*.p12"),
    *("**/*.jks", "**/*.keystore", "**/*.kdbx", "**/id_rsa", "**/id_ed25519", "**/id_ecdsa"),
    *("**/.npmrc", "**/.netrc", "**/.pypirc", "**/.git-credentials", "**/*.tfstate"),
)
# Not worth searching. They can still be opened.
GENERATED = (
    *("**/node_modules/**", "**/vendor/**", "**/dist/**", "**/bin/**", "**/obj/**"),
    *("**/target/**", "**/__pycache__/**", "**/.git/**", "**/.venv/**"),
    *("**/*.min.js", "**/*.min.css", "**/*.map", "**/*.lock", "**/package-lock.json"),
    *("**/pnpm-lock.yaml", "**/go.sum", "**/packages.lock.json", "**/*.snap"),
)
BINARY = frozenset(
    "png jpg jpeg gif bmp ico webp avif svg pdf zip gz tgz bz2 xz 7z rar jar war nupkg whl dll "
    "exe so dylib a lib o pdb class pyc wasm woff woff2 ttf otf eot mp3 mp4 mov avi webm wav "
    "doc docx xls xlsx ppt pptx db sqlite parquet onnx pt bin dat iso dmg msi psd ai".split()
)

_QUOTED = re.compile(r"[\"“”`]([^\"“”`\n]{3,200})[\"“”`]")
_COMPOUND = re.compile(r"[\w{}$@#]+(?:[./:_-]+[\w{}$@#]+)+")


@dataclass(frozen=True, slots=True)
class Document:
    source: str
    revision: str
    entry: FileEntry
    # Where its text is stored. None when it cannot be searched.
    file: int | None = None


@dataclass(frozen=True, slots=True)
class Extract:
    """Some lines of a document, exactly as they are."""

    source: str
    revision: str
    path: str
    first: int
    last: int
    # How many lines the document has.
    total: int
    title: str
    text: str
    score: float = 0.0


def decoded(data: bytes) -> str | None:
    """The text of a file with plain line ends, or None if it is not text."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16", "replace")
    elif b"\0" in data:
        return None
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            # Older files. Replacing characters would hide names from the tokenizer.
            text = data.decode("cp1252", "replace")
    return text.replace("\r\n", "\n").replace("\0", "")


def exact(question: str) -> list[str]:
    """Quoted text and names such as ``order.placed`` that must be found as they are."""
    found = [match.strip() for match in _QUOTED.findall(question)]
    found += [match for match in _COMPOUND.findall(question) if len(match) >= 5]
    return list(dict.fromkeys(item for item in found if len(item) >= 3))[:8]


class Library:
    def __init__(
        self,
        session: Session,
        context: Context,
        profile: str,
        files: Files,
        alive: Callable[[], None] = lambda: None,
        names: Collection[str] | None = None,
    ):
        """``alive`` raises when the work should stop. ``names`` limits what is listed."""
        self._session = session
        self._context = context
        self._files = files
        self._alive = alive
        self._exclude = context.profiles[profile].exclude
        self.gaps: list[str] = []
        self.documents: dict[tuple[str, str], Document] = {}
        self.revisions: dict[str, str] = {}
        self._by_file: dict[int, Document] = {}
        self._scopes = {
            name: paths
            for name, paths in _scopes(context, profile).items()
            if names is None or name in names
        }
        self._refresh()

    @property
    def contributors(self) -> dict[str, str]:
        """The sources that were listed, and what their names point at."""
        return {name: self._context.binding(name) for name in self.revisions}

    # --- reading ------------------------------------------------------------------------

    def _refresh(self) -> None:
        with ThreadPoolExecutor(READERS, thread_name_prefix="turul-read") as pool:
            for name, answer in zip(self._scopes, pool.map(self._list, self._scopes), strict=True):
                if isinstance(answer, TurulError):
                    self.gaps.append(answer.message)
                    continue
                revision, entries = answer
                self.revisions[name] = revision
                documents, gaps = self._load(pool, name, revision, entries)
                self.documents |= {(name, item.entry.path): item for item in documents}
                self.gaps += gaps
        self._by_file = {doc.file: doc for doc in self.documents.values() if doc.file is not None}

    def _list(self, name: str) -> tuple[str, list[FileEntry]] | TurulError:
        self._alive()
        kind = self._context.providers[name].adapter
        try:
            shelf = self._shelf(name)
            revision = shelf.current()
            entries = shelf.files(revision)
        except NotFound:
            # Hosts answer this way when an account may not know that something exists.
            part = "its default branch" if issubclass(kind, SourceProvider) else "one of its pages"
            return NotFound(f"{name}: your account cannot see it, or {part} is gone")
        except TurulError as error:
            return named(name, error)
        return revision, [entry for entry in entries if self.offered(name, entry.path)]

    def version(self, name: str, revision: str) -> tuple[list[Document], list[str]]:
        """The files of a repository at another complete revision, and what is missing of them.

        They can be read and compared, but a search does not find them.
        """
        if revision == self.revisions.get(name):
            return [item for (source, _), item in self.documents.items() if source == name], []
        self._alive()
        try:
            entries = self._shelf(name).files(revision)
        except TurulError as error:
            raise named(name, error) from None
        offered = [entry for entry in entries if self.offered(name, entry.path)]
        with ThreadPoolExecutor(READERS, thread_name_prefix="turul-read") as pool:
            return self._load(pool, name, revision, offered)

    def offered(self, name: str, path: str) -> bool:
        """Whether a file may be shown at all, if the person can read it."""
        scope = self._scopes[name]
        return (
            not match_any(path, SECRET)
            and not match_any(path, self._exclude)
            and (scope is None or match_any(path, scope))
        )

    def _shelf(self, name: str) -> Shelf:
        found = self._session.provider(name)
        assert isinstance(found, Shelf)
        return found

    def _load(
        self, pool: ThreadPoolExecutor, name: str, revision: str, entries: list[FileEntry]
    ) -> tuple[list[Document], list[str]]:
        """Where the text of these files is stored. What was not there before is read now."""
        wanted = [entry for entry in entries if searchable(entry.path)]
        known = self._files.known(
            self._context.binding(name), [(entry.path, entry.digest) for entry in wanted]
        )
        refused = threading.Event()
        lost: list[TurulError] = []

        def store(entry: FileEntry) -> int | None:
            self._alive()
            if refused.is_set():
                return None
            try:
                return self._store(name, revision, entry)
            except TurulError as error:
                lost.append(error)
                if len(lost) >= READERS:
                    # The host is down or the account was revoked. The rest would fail too.
                    refused.set()
                return None

        fresh = [entry for entry in wanted if (entry.path, entry.digest) not in known]
        stored = dict(zip(fresh, pool.map(store, fresh), strict=True))
        documents = [
            Document(
                name,
                revision,
                entry,
                known.get((entry.path, entry.digest)) or stored.get(entry),
            )
            for entry in entries
        ]
        if missing := sum(number is None for number in stored.values()):
            files = "1 file" if missing == 1 else f"{missing} files"
            return documents, [f"{name}: {files} could not be read. {lost[0].message}"]
        return documents, []

    def _store(self, name: str, revision: str, entry: FileEntry) -> int:
        binding = self._context.binding(name)
        text = self._read(name, revision, entry)
        if text is None:
            return self._files.add(binding, entry.path, entry.digest, None)
        rows = [
            (part.first, part.last, part.title, vector(entry.path, part.title, part.text))
            for part in split(entry.path, text)
        ]
        return self._files.add(binding, entry.path, entry.digest, text, rows)

    def _read(self, name: str, revision: str, entry: FileEntry) -> str | None:
        """The text of a file as this person reads it, or None if there is none to show."""
        if entry.size is not None and entry.size > MAX_FILE:
            return None
        try:
            data = self._shelf(name).read(revision, entry)
        except TooLarge:
            return None
        return decoded(data) if len(data) <= MAX_FILE else None

    # --- finding ------------------------------------------------------------------------

    def search(self, question: str, sources: Collection[str] = (), most: int = 12) -> list[Extract]:
        """The passages that are most about a question."""
        files = [
            number
            for number, document in self._by_file.items()
            if not sources or document.source in sources
        ]
        scores: Counter[tuple[int, int, int, str]] = Counter()
        for found in self._files.search(files, terms(question)):
            scores[(found.file, found.first, found.last, found.title)] += found.score
        for text in exact(question):
            holders = self._files.containing(files, text, COMMON)
            if len(holders) == COMMON:
                continue
            weight = 1.5 * math.log(1 + len(files) / max(1, len(holders)))
            for number, body in self._files.bodies(holders).items():
                path = self._by_file[number].entry.path
                for part in _holding(split(path, body), text):
                    scores[(number, part.first, part.last, part.title)] += weight

        chosen: list[tuple[tuple[int, int, int, str], float]] = []
        per_file: Counter[int] = Counter()
        order = sorted(scores.items(), key=lambda item: (-item[1], self._place(item[0])))
        for key, score in order:
            if per_file[key[0]] < PER_FILE and len(chosen) < most:
                per_file[key[0]] += 1
                chosen.append((key, score))
        bodies = self._files.bodies({key[0] for key, _ in chosen})
        return [
            _extract(self._by_file[number], bodies[number], first, last, title, score)
            for (number, first, last, title), score in chosen
        ]

    def _place(self, key: tuple[int, int, int, str]) -> tuple[str, str, int]:
        document = self._by_file[key[0]]
        return document.source, document.entry.path, key[1]

    def find(self, pattern: str, sources: Collection[str] = ()) -> list[Document]:
        """Files by name. A pattern without ``*`` matches any part of the path."""
        wanted = pattern.strip().lower()
        if not wanted:
            raise Invalid("say which files to look for")
        glob = wanted if "*" in wanted else f"*{wanted}*"
        return [
            document
            for (source, path), document in sorted(self.documents.items())
            if (not sources or source in sources) and match_any(path.lower(), [glob])
        ]

    def open(self, source: str, path: str, first: int = 1, last: int | None = None) -> Extract:
        """Some lines of one file, or all of them."""
        document = self.documents.get((source, path))
        if document is None:
            raise NotFound("no such file, or it is not visible to you")
        text = self.texts([document]).get((source, path))
        if text is None:
            self._alive()
            try:
                text = self._read(source, document.revision, document.entry)
            except TurulError as error:
                raise named(source, error) from None
        if text is None:
            raise Invalid("this file is not text or is too large to show")
        total = _lines(text)
        last = min(last or total, total)
        if not 1 <= first <= last:
            raise Invalid(f"this file has {total} lines")
        return _extract(document, text, first, last)

    def past(self, source: str, path: str, revision: str) -> Extract:
        """A whole file as it was at another revision."""
        if source not in self._scopes or not self.offered(source, path):
            raise NotFound("no such file, or it is not visible to you")
        if not re.fullmatch(REF, revision):
            raise Invalid("this is not a revision")
        self._alive()
        try:
            shelf = self._shelf(source)
            if not isinstance(shelf, SourceProvider):
                raise Invalid("this source does not keep earlier revisions")
            pinned = shelf.resolve(revision)
            entry = next((item for item in shelf.files(pinned) if item.path == path), None)
            if entry is None:
                raise NotFound("this file did not exist at that revision")
            text = self._read(source, pinned, entry)
        except TurulError as error:
            raise named(source, error) from None
        if text is None:
            raise Invalid("this file is not text or is too large to show")
        return _extract(Document(source, pinned, entry), text, 1, _lines(text))

    def texts(self, documents: Iterable[Document]) -> dict[tuple[str, str], str]:
        """The stored text of documents that have any."""
        wanted = {doc.file: doc for doc in documents if doc.file is not None}
        found = self._files.bodies(wanted)
        return {(wanted[n].source, wanted[n].entry.path): text for n, text in found.items()}


def _scopes(context: Context, profile: str) -> dict[str, list[str] | None]:
    """What to list. A source used only for its documents is limited to those."""
    chosen = context.profiles[profile]
    found: dict[str, list[str] | None] = {
        name: None for name in dict.fromkeys([chosen.source, *chosen.related])
    }
    for name in chosen.context:
        options = context.providers[name].options
        if issubclass(context.providers[name].adapter, Shelf):
            found[name] = None
        backing = getattr(options, "source", None)
        if backing and found.get(backing, ()) is not None:
            found[backing] = [*(found.get(backing) or ()), *getattr(options, "paths", ())]
    return found


def _lines(text: str) -> int:
    return len(text.removesuffix("\n").split("\n"))


def searchable(path: str) -> bool:
    """Whether the text of a file is kept. Others are only listed."""
    name = path.rsplit("/", 1)[-1].lower()
    ending = name.rsplit(".", 1)[-1] if "." in name else ""
    return ending not in BINARY and not match_any(path, GENERATED)


def _holding(parts: Sequence[Passage], text: str) -> list[Passage]:
    wanted = text.casefold()
    return [part for part in parts if wanted in part.text.casefold()]


def _extract(
    document: Document, text: str, first: int, last: int, title: str = "", score: float = 0.0
) -> Extract:
    return Extract(
        document.source,
        document.revision,
        document.entry.path,
        first,
        last,
        _lines(text),
        title,
        "\n".join(text.split("\n")[first - 1 : last]),
        score,
    )


__all__ = ["MAX_FILE", "Document", "Extract", "Library", "decoded", "exact", "searchable"]
