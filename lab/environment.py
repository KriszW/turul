"""A complete Turul installation on one machine, in production mode.

The databases run in Docker. The simulator, the API and the worker are ordinary
processes that talk to each other over TLS, exactly as they would elsewhere.
Everything lives in one state directory and disappears with it.
"""

from __future__ import annotations

import os
import secrets
import shutil
import signal
import ssl
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import yaml

from .certificates import issue
from .simulator.oidc import SECRET

ROOT = Path(__file__).parent.parent
STATE = ROOT / "lab" / ".state"
PORT = 9443
IMAGES = {"postgres": "postgres:18-alpine", "mongo": "mongo:8.0"}
WINDOWS = sys.platform == "win32"


class LabError(Exception):
    pass


def docker(*arguments: str, check: bool = True, **variables: str) -> str:
    """Values given as ``variables`` do not appear in the process list."""
    names = [part for name in variables for part in ("-e", name)]
    command = ["docker", arguments[0], *names, *arguments[1:]]
    try:
        done = subprocess.run(
            command, capture_output=True, text=True, env=os.environ | variables, timeout=300
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise LabError(f"Docker is needed for the databases: {type(error).__name__}") from None
    if check and done.returncode:
        raise LabError(f"docker {arguments[0]} failed: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()


class Environment:
    """``port`` is the simulator's. The next ones are for the API, two databases and mail."""

    def __init__(self, state: Path = STATE, port: int = PORT):
        self.state = state.resolve()
        self.port = port
        # Not "localhost", because Windows tries ::1 first and takes two seconds to give up.
        self.simulator = f"https://127.0.0.1:{port}"
        self.api = f"https://127.0.0.1:{port + 1}"
        self.running: dict[str, subprocess.Popen[bytes]] = {}
        self.changes: dict[str, str] = {}

    # --- preparation ------------------------------------------------------------------

    def prepare(self) -> None:
        """Write configuration and secrets. Any earlier state is replaced."""
        if self.state.exists():
            shutil.rmtree(self.state)
        for name in ("secrets/models", "secrets/sign-ins", "logs", "tls"):
            (self.state / name).mkdir(parents=True)
        issue(self.state / "tls")
        self.context = self.state / "context"
        shutil.copytree(ROOT / "lab" / "context", self.context)
        for path in self.context.rglob("*.yaml"):
            text = path.read_text("utf-8").replace("https://localhost:9443", self.simulator)
            text = text.replace(
                "host: localhost\n  port: 9447", f"host: 127.0.0.1\n  port: {self.port + 4}"
            )
            path.write_text(text, "utf-8")
        self.grant("engineers")
        self.passwords = {name: secrets.token_hex(16) for name in ("admin", "runtime")}
        self._addresses("runtime", "turul_app")
        self._addresses("admin", "")
        self._secret("runtime-password", self.passwords["runtime"])
        models = self.context / "models"
        for path in models.glob("*.yaml"):
            if yaml.safe_load(path.read_text("utf-8")).get("credential", "operator") == "operator":
                self._secret(f"models/{path.stem}", "sim-operator-anthropic-token")
        for path in (self.context / "providers").glob("*.yaml"):
            if yaml.safe_load(path.read_text("utf-8")).get("sign_in", {}).get("needs_secret"):
                self._secret(f"sign-ins/{path.stem}", SECRET)
        self.server("new-key", str(self.state / "secrets" / "vault.key"))

    def grant(self, *groups: str) -> None:
        """Let these groups use everything. Services read this file for every decision."""
        everything = {
            kind: sorted(path.stem for path in (self.context / kind).glob("*.yaml"))
            for kind in ("profiles", "providers")
        }
        grants = [{"group": group, **everything} for group in groups]
        fresh = self.state / "grants.new"
        fresh.write_text(yaml.safe_dump({"version": 1, "grants": grants}), "utf-8")
        os.replace(fresh, self.state / "grants.yaml")

    def _secret(self, name: str, value: str) -> None:
        path = self.state / "secrets" / name
        path.write_text(value, "utf-8")
        path.chmod(0o600)

    def _addresses(self, kind: str, user: str) -> None:
        password, options = self.passwords[kind], "" if user else "?authSource=admin"
        postgres, mongo = self.port + 2, self.port + 3
        self._secret(
            f"{kind}-postgres",
            f"postgresql://{user or 'postgres'}:{password}@127.0.0.1:{postgres}/turul",
        )
        self._secret(
            f"{kind}-mongo",
            f"mongodb://{user or 'root'}:{password}@127.0.0.1:{mongo}/turul{options}",
        )

    def variables(self, role: str) -> dict[str, str]:
        """What each service is told. Only the worker knows the model keys."""
        folder = self.state / "secrets"
        kind = "admin" if role == "migrate" else "runtime"
        found = {
            "TURUL_POSTGRES_FILE": str(folder / f"{kind}-postgres"),
            "TURUL_MONGO_FILE": str(folder / f"{kind}-mongo"),
        }
        if role == "migrate":
            return found | {
                "TURUL_RUNTIME_ROLE": "turul_app",
                "TURUL_RUNTIME_PASSWORD_FILE": str(folder / "runtime-password"),
            }
        found |= {
            "TURUL_MODE": "production",
            "TURUL_CONTEXT": str(self.context),
            "TURUL_GRANTS": str(self.state / "grants.yaml"),
            "TURUL_VAULT_KEY_FILE": str(folder / "vault.key"),
            "TURUL_OIDC_ISSUER": f"{self.simulator}/oidc",
            "TURUL_OIDC_AUDIENCE": "turul",
            "TURUL_OIDC_CLIENT_ID": "turul-lab",
            "TURUL_ALLOWED_ORIGINS": f"{self.simulator},https://127.0.0.1:{self.port + 4}",
            "TURUL_CA_FILE": str(self.state / "tls" / "ca.pem"),
            "TURUL_SIGN_IN_SECRETS": str(folder / "sign-ins"),
        }
        if role in ("worker", "check"):
            found["TURUL_SECRETS"] = str(folder / "models")
        return found | self.changes

    # --- processes --------------------------------------------------------------------

    def _environment(self, role: str) -> dict[str, str]:
        inherited = {k: v for k, v in os.environ.items() if not k.upper().startswith("TURUL_")}
        return inherited | (self.variables(role) if role not in ("simulator", "new-key") else {})

    def server(self, *arguments: str) -> str:
        """Run one ``turul-server`` command to its end."""
        done = subprocess.run(
            [sys.executable, "-m", "turul.main", *arguments],
            capture_output=True,
            text=True,
            cwd=ROOT,
            env=self._environment(arguments[0]),
            timeout=120,
        )
        if done.returncode:
            raise LabError(f"turul-server {arguments[0]}: {done.stderr.strip() or done.stdout}")
        return done.stdout

    def _command(self, name: str) -> list[str]:
        tls = self.state / "tls"
        files = ["--cert", str(tls / "server.pem"), "--key", str(tls / "server.key")]
        if name == "simulator":
            ports = ["--port", str(self.port), "--mail-port", str(self.port + 4)]
            return [sys.executable, "-m", "lab.simulator", *ports, *files]
        if name == "api":
            return [sys.executable, "-m", "turul.main", "api", "--port", str(self.port + 1), *files]
        return [sys.executable, "-m", "turul.main", "worker"]

    def start(self, name: str) -> None:
        """``name`` is ``simulator``, ``api`` or a worker, for example ``worker-2``."""
        with (self.state / "logs" / f"{name}.log").open("ab") as log:
            # A separate group lets Ctrl+C reach the lab only, which then stops them in order.
            self.running[name] = subprocess.Popen(
                self._command(name),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                cwd=ROOT,
                env=self._environment(name.split("-")[0]),
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                start_new_session=not WINDOWS,
            )

    def stop(self, name: str, kill: bool = False, wait: float = 40) -> int:
        """Ask a process to finish what it is doing, or end it as a crash would."""
        process = self.running.pop(name)
        if process.poll() is None:
            if kill:
                process.kill()
            else:
                process.send_signal(signal.CTRL_BREAK_EVENT if WINDOWS else signal.SIGTERM)
        try:
            return process.wait(wait)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise LabError(f"{name} did not stop in time") from None

    def log(self, name: str) -> str:
        return (self.state / "logs" / f"{name}.log").read_text("utf-8", errors="replace")

    def container(self, name: str) -> str:
        return f"turul-lab-{self.port}-{name}"

    def databases(self) -> None:
        self.remove_databases()
        admin = self.passwords["admin"]
        shared = ("-d", "--rm", "--label", "turul.lab=true")
        docker(
            "run",
            *shared,
            *("--name", self.container("postgres"), "--tmpfs", "/var/lib/postgresql"),
            *("-p", f"127.0.0.1:{self.port + 2}:5432", IMAGES["postgres"]),
            POSTGRES_PASSWORD=admin,
            POSTGRES_DB="turul",
        )
        docker(
            "run",
            *shared,
            *("--name", self.container("mongo"), "--tmpfs", "/data/db"),
            *("-p", f"127.0.0.1:{self.port + 3}:27017", IMAGES["mongo"]),
            MONGO_INITDB_ROOT_USERNAME="root",
            MONGO_INITDB_ROOT_PASSWORD=admin,
        )

    def remove_databases(self) -> None:
        names = [self.container(name) for name in IMAGES]
        docker("rm", "-f", "-v", *names, check=False)

    # --- the whole --------------------------------------------------------------------

    @property
    def verify(self) -> ssl.SSLContext:
        return ssl.create_default_context(cafile=self.state / "tls" / "ca.pem")

    def wait_until(self, url: str, what: str, seconds: float = 90) -> None:
        deadline = time.monotonic() + seconds
        with httpx.Client(verify=self.verify, trust_env=False, timeout=10) as client:
            while True:
                if stopped := [n for n, p in self.running.items() if p.poll() is not None]:
                    tail = self.log(stopped[0])[-800:]
                    raise LabError(f"{stopped[0]} stopped unexpectedly:\n{tail}")
                try:
                    if client.get(url).status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                if time.monotonic() > deadline:
                    raise LabError(f"{what} did not become ready")
                time.sleep(0.3)

    def migrate(self, seconds: float = 90) -> None:
        deadline = time.monotonic() + seconds
        while True:
            try:
                self.server("migrate")
                return
            except LabError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)

    def ready(self) -> None:
        self.wait_until(f"{self.api}/ready", "Turul")

    def up(self) -> None:
        self.prepare()
        self.databases()
        self.start("simulator")
        self.wait_until(f"{self.simulator}/control/health", "the simulator")
        self.migrate()
        self.server("check")
        self.start("api")
        self.start("worker")
        self.ready()

    def down(self) -> None:
        problems = []
        for name in sorted(self.running, key="simulator".__eq__):
            try:
                self.stop(name)
            except LabError as error:
                problems.append(str(error))
        self.remove_databases()
        if problems:
            raise LabError("; ".join(problems))

    def control(self, action: str, **body: Any) -> Any:
        """Change how the simulated systems behave, or read what they were asked."""
        url = f"{self.simulator}/control/{action}"
        try:
            with httpx.Client(verify=self.verify, trust_env=False, timeout=30) as client:
                read = action in ("requests", "health")
                answer = client.get(url, params=body) if read else client.post(url, json=body)
                if answer.status_code == 400:
                    raise LabError(answer.json()["message"])
                return answer.raise_for_status().json()
        except httpx.HTTPError as error:
            raise LabError(f"the simulator does not answer: {error}") from None

    def __enter__(self) -> Environment:
        try:
            self.up()
        except BaseException:
            self.down()
            raise
        return self

    def __exit__(self, *_: object) -> None:
        self.down()
