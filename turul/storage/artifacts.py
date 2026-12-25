"""MongoDB: the details behind reviews and answers, scoped to one owner. They expire."""

from __future__ import annotations

from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pymongo
from pymongo.errors import PyMongoError

from ..errors import Expired, Invalid, Unavailable

# The first four belong to reviews, the others to questions.
KINDS = ("nodes", "edges", "changes", "evidence", "shown", "sent", "marks")
BATCH = 1000


class Artifacts:
    """Items are written first and the manifest last.

    A manifest records how many items belong to the artifact, so an interrupted
    write is invisible and a partly expired one is reported instead of truncated.
    Every attempt at a job writes its own artifact. PostgreSQL names the one that
    was published, so a worker that lost its job cannot replace it.
    """

    def __init__(
        self, uri: str, database: str = "turul", retention: timedelta = timedelta(days=14)
    ):
        try:
            self._client: Any = pymongo.MongoClient(
                uri, tz_aware=True, serverSelectionTimeoutMS=5000, appname="turul"
            )
            self._db = self._client.get_default_database(database)
        except (PyMongoError, ValueError):
            raise Invalid("the MongoDB address is not valid") from None
        self._retention = retention

    def close(self) -> None:
        self._client.close()

    def check(self) -> None:
        try:
            self._db.command("ping")
        except PyMongoError:
            raise Unavailable("MongoDB is not ready") from None

    def migrate(self, runtime_role: str | None = None, runtime_password: str = "") -> None:
        """Create the indexes, and a user who can only read and write this database."""
        try:
            for name in ("manifests", *KINDS):
                self._db[name].create_index("expires_at", expireAfterSeconds=0)
                self._db[name].create_index([("owner", 1), ("artifact", 1), ("order", 1)])
            if runtime_role:
                known = self._db.command("usersInfo", runtime_role)["users"]
                self._db.command(
                    "updateUser" if known else "createUser",
                    runtime_role,
                    pwd=runtime_password,
                    roles=[{"role": "readWrite", "db": self._db.name}],
                )
        except PyMongoError:
            raise Unavailable("MongoDB could not be prepared") from None

    def write(self, owner: str, artifact: UUID, items: dict[str, list[dict]]) -> None:
        expires = datetime.now(UTC) + self._retention
        try:
            for kind in KINDS:
                values = items.get(kind, [])
                for start in range(0, len(values), BATCH):
                    self._db[kind].insert_many(
                        {
                            "owner": owner,
                            "artifact": str(artifact),
                            "order": start + offset,
                            "expires_at": expires,
                            "value": value,
                        }
                        for offset, value in enumerate(values[start : start + BATCH])
                    )
            self._db.manifests.replace_one(
                {"owner": owner, "artifact": str(artifact)},
                {
                    "owner": owner,
                    "artifact": str(artifact),
                    "expires_at": expires,
                    "counts": {kind: len(items.get(kind, [])) for kind in KINDS},
                },
                upsert=True,
            )
        except PyMongoError:
            raise Unavailable("the details of this result could not be stored") from None

    def manifest(self, owner: str, artifact: UUID) -> dict[str, Any]:
        try:
            found = self._db.manifests.find_one({"owner": owner, "artifact": str(artifact)})
        except PyMongoError:
            raise Unavailable("the details of this result cannot be read") from None
        if not found or found["expires_at"] < datetime.now(UTC):
            raise Expired("the details of this result have expired")
        return found

    def read(self, owner: str, artifact: UUID, kind: str) -> tuple[list[dict], datetime]:
        manifest = self.manifest(owner, artifact)
        query = {"owner": owner, "artifact": str(artifact)}
        try:
            values = [row["value"] for row in self._db[kind].find(query).sort("order", 1)]
        except PyMongoError:
            raise Unavailable("the details of this result cannot be read") from None
        if len(values) != manifest["counts"].get(kind, 0):
            raise Expired("the details of this result have expired")
        return values, manifest["expires_at"]

    def discard(self, owner: str, artifact: UUID) -> None:
        """Remove what nobody will read. If that fails, it expires by itself."""
        with suppress(PyMongoError):
            for name in ("manifests", *KINDS):
                self._db[name].delete_many({"owner": owner, "artifact": str(artifact)})
