"""Postgres owns job state. Mongo artifacts are visible only after SQL publication."""

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pymongo import MongoClient

from turul.config import DeploymentError, production


class GraphUnavailable(Exception):
    pass


class Store:
    def __init__(self, dsn: str, uri: str):
        self.dsn = dsn
        self.mongo = MongoClient(uri, serverSelectionTimeoutMS=5000)
        self.docs = self.mongo.get_default_database("turul").artifacts

    @classmethod
    def connect(cls):
        return cls(os.environ["TURUL_POSTGRES"], os.environ["TURUL_MONGO"])

    def sql(self):
        return psycopg.connect(self.dsn, row_factory=dict_row, connect_timeout=5)

    def initialize(self):
        mode = os.getenv("TURUL_SCHEMA", "bootstrap")
        if production() and mode != "preprovisioned":
            raise DeploymentError("Production requires preprovisioned database roles")
        if mode == "preprovisioned":
            with self.sql() as db:
                role = db.execute(
                    """SELECT rolname,
                              rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication
                              OR rolbypassrls OR has_database_privilege(current_database(), 'CREATE')
                              OR has_schema_privilege(current_user, 'public', 'CREATE')
                              OR has_any_column_privilege('usage', 'UPDATE')
                              OR has_table_privilege('usage', 'DELETE,TRUNCATE,TRIGGER,REFERENCES')
                              OR has_table_privilege('reviews', 'DELETE,TRUNCATE,TRIGGER,REFERENCES')
                              OR EXISTS (SELECT FROM pg_auth_members WHERE member=pg_roles.oid)
                              AS elevated FROM pg_roles WHERE rolname=current_user"""
                ).fetchone()
                if role["rolname"] != "turul_runtime" or role["elevated"]:
                    raise RuntimeError("Expected restricted SQL runtime role")
                for table, actions in (
                    ("reviews", ("SELECT", "INSERT", "UPDATE")),
                    ("usage", ("SELECT", "INSERT")),
                    ("worker_presence", ("SELECT", "INSERT", "UPDATE", "DELETE")),
                ):
                    if not db.execute(
                        """SELECT bool_and(has_table_privilege(%s, action)) AS granted
                           FROM unnest(%s::text[]) AS action""",
                        (table, list(actions)),
                    ).fetchone()["granted"]:
                        raise RuntimeError("Missing SQL runtime grant")
                db.execute("SELECT manifest FROM reviews LIMIT 0")
            info = self.mongo.admin.command("connectionStatus", showPrivileges=True)["authInfo"]
            permissions = info["authenticatedUserPrivileges"]
            if (
                len(permissions) != 1
                or permissions[0]["resource"]
                != {"db": self.docs.database.name, "collection": self.docs.name}
                or set(permissions[0]["actions"]) != {"find", "insert"}
            ):
                raise RuntimeError("Expected restricted document runtime role")
            self.docs.find_one({"snapshot": "readiness"}, projection={"_id": 1})
            return
        if mode != "bootstrap":
            raise RuntimeError("Unknown schema mode")
        with self.sql() as db:
            db.execute("SELECT pg_advisory_xact_lock(761929)")
            db.execute("""
              CREATE TABLE IF NOT EXISTS reviews (
                id text PRIMARY KEY, owner text NOT NULL, profile text NOT NULL,
                base text NOT NULL, head text NOT NULL, config text NOT NULL, expires bigint,
                created timestamptz NOT NULL DEFAULT now(), status text NOT NULL DEFAULT 'queued',
                lease text, deadline timestamptz, result jsonb, error text
              );
              ALTER TABLE reviews ADD COLUMN IF NOT EXISTS manifest jsonb;
              CREATE INDEX IF NOT EXISTS review_history ON reviews(owner, created DESC);
              CREATE INDEX IF NOT EXISTS pending ON reviews(created) WHERE status='queued';
              CREATE TABLE IF NOT EXISTS usage (
                review text NOT NULL REFERENCES reviews(id), phase text NOT NULL,
                event text NOT NULL, data jsonb NOT NULL, created timestamptz NOT NULL DEFAULT now(),
                PRIMARY KEY(review, event)
              );
              CREATE TABLE IF NOT EXISTS worker_presence (
                worker text PRIMARY KEY, config text NOT NULL, seen timestamptz NOT NULL
              );
            """)
        self.docs.create_index("expires", expireAfterSeconds=0)
        self.docs.create_index([("owner", 1), ("snapshot", 1), ("kind", 1)])

    def heartbeat(self, worker, config):
        with self.sql() as db:
            db.execute("DELETE FROM worker_presence WHERE seen < now() - interval '1 day'")
            db.execute(
                """INSERT INTO worker_presence VALUES (%s,%s,now())
                   ON CONFLICT(worker) DO UPDATE SET config=excluded.config,seen=excluded.seen""",
                (worker, config),
            )

    def ready(self, config):
        with self.sql() as db:
            available = db.execute(
                """SELECT 1 FROM worker_presence
                   WHERE config=%s AND seen > now() - interval '40 seconds' LIMIT 1""",
                (config,),
            ).fetchone()
        return bool(available and self.mongo.admin.command("ping").get("ok"))

    def submit(self, sub, profile, base, head, revision, expires):
        with self.sql() as db:
            return db.execute(
                """INSERT INTO reviews(id,owner,profile,base,head,config,expires)
                   VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id,status""",
                (uuid4().hex, sub, profile, base, head, revision, expires),
            ).fetchone()

    def claim(self):
        with self.sql() as db:
            # Don't retry ambiguous paid work automatically after a worker disappears.
            db.execute("""UPDATE reviews SET status='failed', error='worker timeout'
                          WHERE status='running' AND deadline < now()""")
            return db.execute(
                """UPDATE reviews SET status='running',lease=%s,deadline=now()+interval '30 minutes'
                   WHERE id=(SELECT id FROM reviews WHERE status='queued'
                             ORDER BY created FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING *""",
                (uuid4().hex,),
            ).fetchone()

    def fail(self, job, error):
        with self.sql() as db:
            db.execute(
                """UPDATE reviews SET status='failed',error=%s
                          WHERE id=%s AND lease=%s AND status='running'""",
                (error, job["id"], job["lease"]),
            )

    def finish(self, job, graph, result, source_digest):
        expires = datetime.now(UTC) + timedelta(days=7)
        manifest = {
            "sources": source_digest,
            "expires": expires.timestamp(),
            "counts": {kind: len(graph[kind]) for kind in ("nodes", "edges")},
        }
        for kind in ("nodes", "edges"):
            items = graph[kind]
            for i in range(0, len(items), 500):
                self.docs.insert_many(
                    [
                        {
                            "owner": job["owner"],
                            "snapshot": job["lease"],
                            "kind": kind,
                            "value": item,
                            "expires": expires,
                        }
                        for item in items[i : i + 500]
                    ]
                )
        with self.sql() as db:
            db.execute(
                """UPDATE reviews SET status='completed',result=%s,manifest=%s
                          WHERE id=%s AND lease=%s AND status='running' AND deadline > now()""",
                (Jsonb(result), Jsonb(manifest), job["id"], job["lease"]),
            )

    def get(self, sub, review):
        with self.sql() as db:
            return db.execute(
                "SELECT * FROM reviews WHERE owner=%s AND id=%s", (sub, review)
            ).fetchone()

    def history(self, sub):
        with self.sql() as db:
            return db.execute(
                """SELECT id,status,profile,created,config FROM reviews
                                 WHERE owner=%s ORDER BY created DESC LIMIT 100""",
                (sub,),
            ).fetchall()

    def graph(self, job):
        manifest = job.get("manifest")
        if not manifest or manifest["expires"] <= datetime.now(UTC).timestamp():
            raise GraphUnavailable
        result = {"nodes": [], "edges": []}
        for doc in self.docs.find(
            {"owner": job["owner"], "snapshot": job["lease"], "expires": {"$gt": datetime.now(UTC)}}
        ):
            result[doc["kind"]].append(doc["value"])
        if {kind: len(items) for kind, items in result.items()} != manifest["counts"]:
            raise GraphUnavailable
        return result

    def record(self, job, phase, event):
        with self.sql() as db:
            db.execute(
                """INSERT INTO usage(review,phase,event,data) VALUES(%s,%s,%s,%s)
                          ON CONFLICT DO NOTHING""",
                (job["id"], phase, event["id"], Jsonb(event)),
            )

    def usage(self, sub, review=None):
        with self.sql() as db:
            return db.execute(
                """SELECT u.review,u.phase,u.created,u.data FROM usage u
                                 JOIN reviews r ON r.id=u.review WHERE r.owner=%s
                                   AND (%s::text IS NULL OR u.review=%s)
                                 ORDER BY u.created DESC""",
                (sub, review, review),
            ).fetchall()
