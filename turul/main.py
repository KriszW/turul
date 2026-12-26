"""The ``turul-server`` command. Every role of the server is one of its subcommands."""

from __future__ import annotations

import argparse
import asyncio.constants
import json
import logging
import os
import signal
import socket
import ssl
import sys
import threading
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from pathlib import Path

import psycopg
import uvicorn

from .access import Gate
from .accounts import Accounts, client_secrets
from .api import Services, create_app
from .ask.agents import Agents
from .ask.desks import Desks
from .errors import Invalid, TurulError, Unavailable
from .identity import Authenticator, Grants, Oidc, Principal
from .inference import check_models, open_model
from .intelligence.isolated import hide_memory
from .logs import configure, failure
from .providers.sdk import ProviderEnv
from .settings import Settings, is_loopback, need
from .storage import Artifacts, Database, Files, migrate
from .vault import Vault, new_key
from .web import connect, http_client, tls
from .worker import Worker
from .workspace import Context, load_context

log = logging.getLogger("turul.server")
STOP_SECONDS = 20
STOP_SIGNALS = [
    getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGBREAK") if hasattr(signal, name)
]


@dataclass(frozen=True)
class Parts:
    """What the API and the worker have in common."""

    settings: Settings
    context: Context
    database: Database
    store: Artifacts
    grants: Grants
    accounts: Accounts
    gate: Gate

    def close(self) -> None:
        self.database.close()
        self.store.close()


def _configured(settings: Settings) -> tuple[Context, Vault, Grants, dict[str, str]]:
    """Everything that can be checked without any other system."""
    context = load_context(settings.context, settings.check_origin, settings.production)
    if settings.vault_key is None:
        raise Invalid("TURUL_VAULT_KEY_FILE is not set. 'turul-server new-key' makes a key")
    if settings.oidc_issuer:
        settings.check_origin(settings.oidc_issuer)
    grants = Grants(settings.grants)
    grants.load()
    vault = Vault.from_file(settings.vault_key)
    return context, vault, grants, client_secrets(settings, context)


def _open(settings: Settings) -> Parts:
    context, vault, grants, secrets = _configured(settings)
    retention = timedelta(days=settings.retention_days)
    store = Artifacts(settings.mongo.get_secret_value(), retention=retention)
    # Every job looks up several things at once.
    size = 8 + 2 * settings.worker_jobs
    database = Database(settings.postgres.get_secret_value(), retention, size)
    try:
        database.open()
        database.check()
        store.check()
        if settings.production:
            database.check_role()
    except BaseException:
        database.close()
        store.close()
        raise
    verify = tls(settings.ca_file)
    signing_in = http_client(verify, 15, proxy=settings.proxy)
    accounts = Accounts(database, vault, settings.check_origin, client=signing_in, secrets=secrets)
    env = ProviderEnv(
        verify=verify,
        check_origin=settings.check_origin,
        client=http_client(verify, proxy=settings.proxy),
        connect=partial(connect, verify=tls(settings.ca_file), proxy=settings.proxy),
        p4_path=settings.p4_path,
    )
    gate = Gate(grants, accounts, env)
    return Parts(settings, context, database, store, grants, accounts, gate)


# --- commands ---------------------------------------------------------------------------


def _migrate(options: argparse.Namespace) -> None:
    """The only command that needs administrator access to the databases."""
    env = os.environ
    postgres, mongo = need(env, "TURUL_POSTGRES"), need(env, "TURUL_MONGO")
    role = env.get("TURUL_RUNTIME_ROLE") or None
    password = need(env, "TURUL_RUNTIME_PASSWORD") if role else ""
    try:
        migrate(postgres, role, password)
    except psycopg.OperationalError:
        raise Unavailable("PostgreSQL cannot be reached") from None
    except psycopg.Error:
        raise Unavailable("PostgreSQL refused the migration") from None
    store = Artifacts(mongo)
    try:
        store.migrate(role, password)
    finally:
        store.close()
    log.info("the databases are up to date")


def _api(options: argparse.Namespace) -> None:
    settings = Settings.from_env()
    if bool(options.cert) != bool(options.key):
        raise Invalid("--cert and --key belong together")
    if options.cert:
        try:
            probe = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            probe.load_cert_chain(options.cert, options.key, password="")
        except OSError:
            raise Invalid("the TLS certificate and key cannot be used") from None
    host = f"[{options.host}]" if ":" in options.host else options.host
    local = is_loopback(f"http://{host}")
    if settings.production and not (options.cert or local or options.behind_gateway):
        raise Invalid(
            "access tokens must not travel unencrypted. Use --cert and --key, or "
            "--behind-gateway when a TLS gateway is the only way to reach this port"
        )
    try:
        family = socket.AF_INET6 if ":" in options.host else socket.AF_INET
        listener = socket.create_server((options.host, options.port), family=family)
    except OSError:
        raise Invalid(f"cannot listen on {options.host} port {options.port}") from None
    parts = _open(settings)
    verify = tls(settings.ca_file)
    issuer = http_client(verify, 10, proxy=settings.proxy)
    oidc = Oidc(settings, verify, issuer) if settings.oidc_issuer else None
    desks = Desks(parts.gate, parts.context, Files(parts.database))
    services = Services(
        settings=settings,
        context=parts.context,
        database=parts.database,
        store=parts.store,
        grants=parts.grants,
        accounts=parts.accounts,
        gate=parts.gate,
        desks=desks,
        agents=Agents(desks, parts.context.names, parts.context.providers),
        authenticate=Authenticator(settings, parts.grants, oidc),
    )
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(services),
            ssl_certfile=options.cert,
            ssl_keyfile=options.key,
            log_config=None,
            access_log=False,
            server_header=False,
            proxy_headers=False,
            timeout_graceful_shutdown=STOP_SECONDS,
        )
    )
    # Idle clients rarely answer the end of a TLS connection. Each would delay a restart.
    asyncio.constants.SSL_SHUTDOWN_TIMEOUT = 2.0
    log.info("the API is starting")
    try:
        with suppress(KeyboardInterrupt):
            # Uvicorn repeats the signal that stopped it, which must not skip the cleanup.
            for name in STOP_SIGNALS:
                signal.signal(name, signal.default_int_handler)
            server.run(sockets=[listener])
    finally:
        desks.close()
        parts.close()


def _worker(options: argparse.Namespace) -> None:
    settings = Settings.from_env()
    hide_memory()
    parts = _open(settings)
    try:
        check_models(settings, parts.context)
        _work(parts)
    finally:
        parts.close()


def _work(parts: Parts) -> None:
    settings = parts.settings
    worker = Worker(
        parts.context,
        parts.database,
        parts.store,
        parts.gate,
        parts.accounts,
        partial(open_model, settings),
        timedelta(seconds=settings.lease_seconds),
        jobs=settings.worker_jobs,
    )
    for name in STOP_SIGNALS:
        signal.signal(name, lambda *_: worker.stopping.set())
    log.info("the worker is starting", extra={"worker": worker.name})
    # Signals are handled by the main thread, which must therefore never be blocked for long.
    running = threading.Thread(target=worker.run, name="turul-worker")
    running.start()
    while running.is_alive():
        running.join(0.5)
    log.info("the worker has stopped", extra={"worker": worker.name})


def _check(options: argparse.Namespace) -> None:
    settings = Settings.from_env()
    context, _, grants, _ = _configured(settings)
    check_models(settings, context)
    print(f"context {context.workspace.name} at {context.revision}")
    print(f"  providers: {', '.join(sorted(context.providers)) or 'none'}")
    print(f"  models:    {', '.join(sorted(context.models)) or 'none'}")
    print(f"  profiles:  {', '.join(sorted(context.profiles))}")
    for grant in grants.load().grants:
        who = f"subject '{grant.subject}'" if grant.subject else f"group '{grant.group}'"
        unknown = {*grant.profiles} - context.profiles.keys()
        unknown |= {*grant.providers} - context.providers.keys()
        if unknown:
            raise Invalid(f"the grant for {who} names unknown {', '.join(sorted(unknown))}")
        for profile in grant.profiles:
            if missing := {*context.profile_providers(profile)} - {*grant.providers}:
                names = ", ".join(sorted(missing))
                print(f"note: {who} needs {names} from another grant to use '{profile}'")
    print("the configuration is valid")


def _forget(options: argparse.Namespace) -> None:
    settings = Settings.from_env()
    if not (settings.oidc_issuer and settings.oidc_audience):
        raise Invalid("TURUL_OIDC_ISSUER is not set, so nobody can be identified")
    person = Principal(
        issuer=settings.oidc_issuer,
        audience=settings.oidc_audience,
        subject=options.subject,
        method="oidc",
    )
    database = Database(settings.postgres.get_secret_value())
    try:
        database.open()
        database.check()
        accounts, jobs = database.forget(person.owner)
    finally:
        database.close()
    print(f"removed {accounts} linked accounts and {jobs} questions and reviews")


def _new_key(options: argparse.Namespace) -> None:
    """Create a vault key file, or put a new key in front of the ones it has."""
    path: Path = options.file
    try:
        older = path.read_text("ascii").split() if path.exists() else []
        fresh = path.with_name(path.name + ".new")
        descriptor = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="ascii") as file:
            file.write("\n".join([new_key(), *older]) + "\n")
        os.replace(fresh, path)
    except (OSError, UnicodeDecodeError):
        raise Invalid("the vault key file could not be written") from None
    print("rotated" if older else "created")


def _openapi(options: argparse.Namespace) -> None:
    schema = create_app().openapi()
    components = schema["components"]["schemas"]
    # A type that only fields outside every answer use is still described, but nobody needs it.
    while unused := [
        name for name in components if f'"#/components/schemas/{name}"' not in json.dumps(schema)
    ]:
        for name in unused:
            del components[name]
    print(json.dumps(schema, indent=2, sort_keys=True))


def parser() -> argparse.ArgumentParser:
    found = argparse.ArgumentParser("turul-server", description="Run the Turul server.")
    commands = found.add_subparsers(required=True, metavar="command")
    api = commands.add_parser("api", help="serve the HTTP API")
    api.add_argument("--host", default="127.0.0.1")
    api.add_argument("--port", type=int, default=8080)
    api.add_argument("--cert", type=Path, help="TLS certificate chain")
    api.add_argument("--key", type=Path, help="TLS private key")
    api.add_argument(
        "--behind-gateway",
        action="store_true",
        help="a TLS gateway is the only way to reach this port",
    )
    api.set_defaults(run=_api)
    worker = commands.add_parser("worker", help="answer questions and carry out reviews")
    worker.set_defaults(run=_worker)
    prepare = commands.add_parser("migrate", help="prepare the databases, as an administrator")
    prepare.set_defaults(run=_migrate)
    check = commands.add_parser("check", help="check the configuration without using it")
    check.set_defaults(run=_check)
    forget = commands.add_parser(
        "forget", help="remove a person's linked accounts, questions and reviews"
    )
    forget.add_argument("subject", help="the person's subject, as in the grants")
    forget.set_defaults(run=_forget)
    key = commands.add_parser("new-key", help="create or rotate the key for linked accounts")
    key.add_argument("file", type=Path)
    key.set_defaults(run=_new_key)
    schema = commands.add_parser("openapi", help="print the API description")
    schema.set_defaults(run=_openapi)
    return found


def main(arguments: Sequence[str] | None = None) -> int:
    options = parser().parse_args(arguments)
    level = os.environ.get("TURUL_LOG_LEVEL", "INFO").upper()
    try:
        if level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
            raise Invalid("TURUL_LOG_LEVEL is DEBUG, INFO, WARNING or ERROR")
        configure(level)
        options.run(options)
    except TurulError as error:
        print(f"turul-server: {error.message}", file=sys.stderr)
        return 1
    except Exception as error:
        # Its text could repeat a connection string.
        log.critical("the command failed unexpectedly", extra=failure(error))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
