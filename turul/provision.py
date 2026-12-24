"""One-shot bootstrap for the dedicated databases in compose.storage.yaml."""

import os
import re
from urllib.parse import urlsplit

from psycopg import sql

from turul.store import Store


def passwords():
    values = [os.environ[key] for key in ("APP_PG_PASSWORD", "APP_MONGO_PASSWORD")]
    admin = [urlsplit(os.environ[key]).password for key in ("TURUL_POSTGRES", "TURUL_MONGO")]
    credentials = values + admin
    if len(set(credentials)) != 4 or not all(
        re.fullmatch("[0-9a-fA-F]{48,128}", v or "") for v in credentials
    ):
        raise ValueError("Supply distinct high-entropy hex credentials for each database role")
    return values


def provision(store, pg_password, mongo_password):
    store.initialize()
    with store.sql() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(761929)")
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='turul_runtime'").fetchone():
            verifier = conn.pgconn.encrypt_password(
                pg_password.encode(), b"turul_runtime", b"scram-sha-256"
            ).decode()
            conn.execute(
                sql.SQL("CREATE ROLE turul_runtime LOGIN PASSWORD {}").format(sql.Literal(verifier))
            )
        conn.execute("GRANT USAGE ON SCHEMA public TO turul_runtime")
        conn.execute("GRANT SELECT, INSERT, UPDATE ON reviews TO turul_runtime")
        conn.execute("GRANT SELECT, INSERT ON usage TO turul_runtime")
        conn.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON worker_presence TO turul_runtime")

    db = store.docs.database
    if not db.command("rolesInfo", "turul_artifacts")["roles"]:
        db.command(
            "createRole",
            "turul_artifacts",
            privileges=[
                {
                    "resource": {"db": db.name, "collection": store.docs.name},
                    "actions": ["find", "insert"],
                }
            ],
            roles=[],
        )
    if not db.command("usersInfo", "turul_runtime")["users"]:
        db.command(
            "createUser",
            "turul_runtime",
            pwd=mongo_password,
            roles=[{"role": "turul_artifacts", "db": db.name}],
        )


if __name__ == "__main__":
    try:
        credentials = passwords()
        storage = Store.connect()
        try:
            provision(storage, *credentials)
        finally:
            storage.mongo.close()
    except Exception:  # noqa: BLE001 - no administrator connection details in container logs
        raise SystemExit(
            "Database provisioning failed. Check role configuration and availability."
        ) from None
