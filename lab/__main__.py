"""``python -m lab``: try Turul with synthetic people, systems and models."""

from __future__ import annotations

import argparse
import contextlib
import json
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

from .clone import clone
from .environment import PORT, ROOT, STATE, WINDOWS, Environment, LabError
from .people import Person, typed
from .simulator.core import MODES

INTRODUCTION = """
The lab is ready. Everything in it is synthetic.

  Turul       {api}
  Sign-in     {simulator}/approve (choose alice, bob or eve)
  State       {state}

In another terminal, from the repository:

  {set}TURUL_SERVER={quote}{api}{quote}
  {set}TURUL_CA_FILE={quote}{ca}{quote}
  turul login
  turul accounts link
  turul ask "Why may only staff cancel an order?" --profile company
  turul impact 102 --profile company
  turul

Linking asks alice to agree once for each system, and to type three credentials:

  aws         {key}, {secret}, {session}
  personal    {model}
  suppliers   {user}, {password}

'python -m lab check' links everything for alice and tries every profile, so that only the
sign-in is left. The questions that the simulated model can answer are in lab/questions.yaml.
Changes to try: 101 to 106 in orders, and 7 in shipping.
"""

CONTROLS = """
fail path=^/jira status=503     let the paths that match answer with an error;
                                delay=4 makes them slow, times=3 ends it by itself
recover                         end every failure
deny user=alice resource=orders take a repository or a system away from a person
sign-out user=alice             end the sign-ins at the providers; with renewable=true
                                they can still be renewed
model mode=refuse               let the model misbehave. The modes are
                                {modes}
live token_lifetime=60          give new sign-ins fewer seconds
requests path=^/anthropic       print what the systems were asked
reset                           go back to the start, which also ends every sign-in
"""


CHECKS = (
    ("company", "Why may only staff cancel an order?"),
    ("backend", "What breaks when change 101 is deployed?"),
    ("operations", "Is anything broken in production right now?"),
    ("frontend", "How does the storefront place an order?"),
)


def _introduce(lab: Environment) -> str:
    aws, model, mail = (typed("alice", name) for name in ("aws", "personal", "suppliers"))
    return INTRODUCTION.format(
        key=aws["access_key_id"],
        secret=aws["secret_access_key"],
        session=aws["session_token"],
        model=model["token"],
        user=mail["username"],
        password=mail["password"],
        api=lab.api,
        simulator=lab.simulator,
        state=lab.state,
        ca=lab.state / "tls" / "ca.pem",
        set="$env:" if WINDOWS else "export ",
        quote="'" if WINDOWS else "",
    )


def _up(options: argparse.Namespace) -> None:
    lab = Environment(options.state, options.port)
    note, stop = lab.state / "lab.json", lab.state / "stop"
    if note.exists() and _answers(lab):
        raise LabError("the lab is already running. Stop it with 'python -m lab down'")
    if options.detach:
        _detach(options, note)
        print(_introduce(lab))
        return
    print("Starting the lab. The first time, Docker downloads the databases.", flush=True)

    def finish(*_: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, finish)
    with contextlib.suppress(KeyboardInterrupt), lab:
        note.write_text(json.dumps({"port": lab.port}), "utf-8")
        print(_introduce(lab), flush=True)
        while not stop.exists():
            for name, process in lab.running.items():
                if process.poll() is not None:
                    raise LabError(f"{name} stopped, see {lab.state / 'logs' / name}.log")
            time.sleep(0.5)
    note.unlink(missing_ok=True)
    stop.unlink(missing_ok=True)
    print("The lab has stopped.")


def _detach(options: argparse.Namespace, note: Path) -> None:
    note.unlink(missing_ok=True)
    place = ["--state", str(options.state), "--port", str(options.port)]
    output = options.state.with_name(options.state.name + ".log")
    with output.open("wb") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "lab", *place, "up"],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            cwd=ROOT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            start_new_session=not WINDOWS,
        )
    while not note.exists():
        if process.poll() is not None:
            raise LabError(output.read_text("utf-8", errors="replace").strip()[-1500:])
        time.sleep(0.3)


def _running(options: argparse.Namespace) -> Environment:
    note = options.state / "lab.json"
    if not note.exists():
        raise LabError("the lab is not running. Start it with 'python -m lab up'")
    return Environment(options.state, json.loads(note.read_text("utf-8"))["port"])


def _answers(lab: Environment) -> bool:
    try:
        lab.wait_until(f"{lab.simulator}/control/health", "the simulator", seconds=0)
    except (LabError, OSError):
        return False
    return True


def _down(options: argparse.Namespace) -> None:
    lab = _running(options)
    if not _answers(lab):
        # Whoever started it is gone, and only the databases can have survived.
        lab.remove_databases()
        (lab.state / "lab.json").unlink()
        print("The lab had already stopped.")
        return
    (lab.state / "stop").touch()
    deadline = time.monotonic() + 90
    while (lab.state / "lab.json").exists():
        if time.monotonic() > deadline:
            raise LabError("the lab did not stop in time")
        time.sleep(0.3)
    print("The lab has stopped.")


def _status(options: argparse.Namespace) -> None:
    lab = _running(options)
    if not _answers(lab):
        raise LabError("the lab stopped unexpectedly. Clean up with 'python -m lab down'")
    lab.wait_until(f"{lab.api}/ready", "Turul", seconds=0)
    print(_introduce(lab))


def _control(options: argparse.Namespace) -> None:
    body = {}
    for item in options.values:
        name, _, value = item.partition("=")
        try:
            body[name] = json.loads(value)
        except ValueError:
            body[name] = value
    print(json.dumps(_running(options).control(options.action, **body), indent=2))


def _clone(options: argparse.Namespace) -> None:
    clone(options.repository, options.folder.resolve())
    print(f"{options.folder} has {options.repository} on its branch main.")


def _check(options: argparse.Namespace) -> None:
    """Ask something in every profile of the running lab, and check a change without a model."""
    lab = _running(options)
    alice = Person("alice", lab.api, lab.verify).sign_in()
    print(f"signed in as {alice.get('/v1/me')['subject']}")
    print(f"linked: {', '.join(alice.link()) or 'nothing was missing'}")
    failed = False
    for profile, question in CHECKS:
        done = alice.question(question, profile)
        print(f"\n{profile}: {question}")
        if done["state"] != "completed" or not done["answer"]["statements"]:
            print(f"  FAILED: {done['state']}, {done['failure']}")
            failed = True
            continue
        answer = done["answer"]
        for statement in answer["statements"]:
            print(f"  {statement['text']}")
        print(f"  {len(answer['citations'])} citations, {len(answer['gaps'])} gaps")
    found = alice.look("impact", "rules-only", reference="change 101")
    print("\nrules-only: what change 101 breaks")
    broken = [item for item in found["items"] if item["kind"] == "impact"]
    for item in broken:
        print(f"  {item['title']}")
    failed = failed or not broken
    if failed:
        raise LabError("the check failed")
    print("\nThe lab works.")


def main() -> int:
    parser = argparse.ArgumentParser("python -m lab", description=__doc__)
    parser.add_argument("--state", type=Path, default=STATE)
    parser.add_argument("--port", type=int, default=PORT, help="the first of five ports")
    commands = parser.add_subparsers(required=True, metavar="command")
    up = commands.add_parser("up", help="start everything and keep it running until Ctrl+C")
    up.add_argument("--detach", action="store_true", help="run in the background")
    up.set_defaults(run=_up)
    for name, run, text in (
        ("down", _down, "stop everything and forget it"),
        ("status", _status, "show whether it is running and how to use it"),
        ("check", _check, "sign in, link accounts, ask questions and check a change"),
    ):
        commands.add_parser(name, help=text).set_defaults(run=run)
    copy = commands.add_parser("clone", help="make a Git checkout of a synthetic repository")
    copy.add_argument("repository", help="such as orders")
    copy.add_argument("folder", type=Path)
    copy.set_defaults(run=_clone)
    control = commands.add_parser(
        "control",
        help="change how the simulated systems behave",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=CONTROLS.format(modes=", ".join(MODES)).strip(),
    )
    control.add_argument(
        "action",
        choices=["fail", "recover", "deny", "sign-out", "model", "live", "requests", "reset"],
    )
    control.add_argument("values", nargs="*", metavar="name=value")
    control.set_defaults(run=_control)
    options = parser.parse_args()
    options.state = options.state.resolve()
    try:
        options.run(options)
    except LabError as error:
        print(f"lab: {error}", file=sys.stderr)
        return 1
    except httpx.HTTPStatusError as error:
        answer = error.response
        print(
            f"lab: {answer.url.path} answered {answer.status_code}: {answer.text}", file=sys.stderr
        )
        return 1
    except httpx.HTTPError as error:
        print(f"lab: {error}. 'python -m lab status' tells whether it runs", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
