"""Run the native-client journey in its own disposable Compose project."""

import os
import secrets
import shutil
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def remove_readonly(function, path, error):
    # Windows Git writes read-only objects.
    if not isinstance(error, PermissionError):
        raise error
    os.chmod(path, stat.S_IWRITE)
    function(path)


def fixture(repo):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("GIT_", "TURUL_", "COMPOSE_"))
    }
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, env=env, check=True)

    repo.mkdir()
    git("init", "-q", "--template=", "-b", "main")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    caller = "def checkout():\n    return calculate()\n"
    for message, source in [
        ("base", "def calculate():\n    return 1\n\n\n" + caller),
        ("clean", "def calculate():\n    return 2\n\n\n" + caller),
        ("regression", caller),
    ]:
        (repo / "shop.py").write_text(source, encoding="utf-8", newline="\n")
        git("add", "shop.py")
        git("commit", "-qm", message)


def run():
    endpoint = subprocess.check_output(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], text=True
    ).strip()
    if not endpoint.startswith(("unix://", "npipe://")) or os.getenv("DOCKER_HOST"):
        raise RuntimeError("Use a local Docker engine for the disposable stack")
    project = "turul-e2e-" + secrets.token_hex(8)
    directory = ROOT / "e2e" / (".run-" + project)
    directory.mkdir(mode=0o700)
    try:
        subprocess.run(
            [sys.executable, "-I", ROOT / "turul" / "bootstrap.py"], cwd=directory, check=True
        )
        fixture(directory / "repo")
        state = directory / ".turul-state"
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(("TURUL_", "COMPOSE_", "PG_PASSWORD", "MONGO_PASSWORD"))
        }
        env.update(
            APP_PG_PASSWORD=secrets.token_hex(32),
            APP_MONGO_PASSWORD=secrets.token_hex(32),
            RUN_DIR=str(directory),
            TURUL_GRANTS_FILE=str(state / "grants.json"),
            TURUL_GIT_DIR=str(directory / "repo" / ".git"),
        )

        def compose(*args):
            subprocess.run(
                [
                    "docker",
                    "compose",
                    "--progress",
                    "quiet",
                    "-p",
                    project,
                    "--env-file",
                    state / "compose.env",
                    "-f",
                    ROOT / "compose.yaml",
                    "-f",
                    ROOT / "compose.storage.yaml",
                    "-f",
                    ROOT / "e2e" / "compose.yaml",
                    *args,
                ],
                env=env,
                cwd=ROOT,
                check=True,
            )

        print("Running disposable project", project, flush=True)
        try:
            compose("build", "--quiet", "api", "worker", "journey", "delegated", "migrate")
            compose("up", "-d", "--wait", "--wait-timeout", "120", "pg", "docs")
            compose("run", "--rm", "--no-deps", "-T", "migrate")
            # The signed-identity simulator starts its own worker. Never race the local worker.
            compose("run", "--rm", "--no-deps", "-T", "delegated")
            compose("up", "-d", "--wait", "--wait-timeout", "120", "api", "worker")
            compose("run", "--rm", "--no-deps", "-T", "journey")
        finally:
            compose("down", "--volumes", "--rmi", "local", "--timeout", "5")
    finally:
        shutil.rmtree(directory, onexc=remove_readonly)


if __name__ == "__main__":
    run()
