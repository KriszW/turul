"""Black-box journeys, executed inside the Linux client container."""

import io
import json
import os
import pty
import select
import subprocess
import termios
import time
from contextlib import contextmanager
from pathlib import Path

import pyte
from PIL import ImageGrab, ImageOps

TOKEN = Path("/token").read_text().strip()


def cli(*args, denied=False, token=TOKEN):
    result = subprocess.run(
        ["turul", *args],
        env=dict(os.environ, TURUL_TOKEN=token),
        capture_output=True,
        check=False,
        text=True,
        timeout=35,
    )
    assert TOKEN not in result.stdout + result.stderr
    if denied:
        assert result.returncode and "HTTP 403" in result.stderr and not result.stdout
        return
    assert result.returncode == 0, (args, result.stderr)
    return json.loads(result.stdout)


def wait_for(description, probe, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := probe():
            return result
        time.sleep(0.15)
    raise AssertionError("Timed out waiting for " + description)


def completed(job):
    def poll():
        review = cli("findings", job)
        assert review["id"] == job and not review["error"], review
        if review["status"] == "completed":
            return review["result"]
        assert review["status"] in ("queued", "running")

    return wait_for("completed review", poll)


def command_line():
    # Private D-Bus and a fresh keyring in this throwaway client, never the host's.
    subprocess.run(
        ["gnome-keyring-daemon", "--unlock", "--components=secrets"],
        input=os.urandom(24).hex().encode(),
        check=True,
        timeout=10,
        capture_output=True,
    )
    # Calling Secret Service too soon can auto-start a second, locked daemon.
    wait_for(
        "unlocked keyring daemon",
        lambda: (
            "boolean true"
            in subprocess.check_output(
                [
                    "dbus-send",
                    "--session",
                    "--print-reply",
                    "--dest=org.freedesktop.DBus",
                    "/org/freedesktop/DBus",
                    "org.freedesktop.DBus.NameHasOwner",
                    "string:org.freedesktop.secrets",
                ],
                text=True,
                timeout=5,
            )
        ),
        timeout=10,
    )
    for value in (TOKEN, "denied"):
        login = subprocess.run(
            ["turul", "login"], input=value, text=True, capture_output=True, timeout=15, check=False
        )
        assert TOKEN not in login.stdout + login.stderr
        assert (login.returncode == 0) == (value == TOKEN), login.stderr
        saved = subprocess.check_output(["turul", "me"], text=True, timeout=15)
        assert json.loads(saved)["sub"] == "local"
    print("Login: keyring round trip and rejected replacement passed", flush=True)
    cli("me", token="invalid", denied=True)
    cli("review", token="invalid", denied=True)
    cli("review", "--profile", "denied", denied=True)
    assert cli("me") == {"sub": "local", "profile": "default"}
    assert cli("profiles")[0]["primary"] == "app"
    assert cli("jobs") == []

    clean = cli("review", "--base", "HEAD~2", "--head", "HEAD~1")["id"]
    result = completed(clean)
    assert result["mode"] == "deterministic" and not result["findings"]
    assert any(change["kind"] == "body" for change in result["changes"])

    job = cli("review")["id"]
    regression = completed(job)
    assert regression["revisions"]["base"] == result["revisions"]["head"]
    assert regression["mode"] == "deterministic"
    (finding,) = regression["findings"]
    assert finding["rule"] == "removed_symbol"
    assert finding["path"] == "app/shop.py" and finding["line"] == 1
    diff = cli("diff", job)
    assert diff["files"] == ["app/shop.py"]
    assert diff["rows"][0]["findings"] == [0] and diff["rows"][0]["head"] is None
    cli("diff", job, token="invalid", denied=True)
    graph = cli("graph", job)
    cited = {n["id"]: (n["name"], n["revision"]) for n in graph["nodes"]}
    assert {cited[key] for key in finding["evidence"]} == {
        ("calculate", "base"),
        ("checkout", "base"),
        ("checkout", "head"),
    }
    (removed,) = cli("search", job, "calculate")
    assert cited[removed["id"]] == ("calculate", "base")
    impact = cli("impact", job, "calculate")
    (caller,) = [n for n in impact if n["name"] == "checkout"]
    assert any(
        e["kind"] == "calls" and e["source"] == caller["id"] and e["target"] == removed["id"]
        for e in graph["edges"]
    )
    for args in [("graph",), ("findings",), ("search", "calculate"), ("impact", "calculate")]:
        cli(args[0], job, *args[1:], token="invalid", denied=True)
    assert [row["id"] for row in cli("jobs")] == [job, clean]
    print("CLI: denied requests, clean change, cited regression and impact passed", flush=True)
    return job


@contextmanager
def client(binary, token, **options):
    with subprocess.Popen([binary], env=dict(os.environ, TURUL_TOKEN=token), **options) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.kill()


def terminal(previous):
    master, slave = pty.openpty()
    screen = pyte.Screen(150, 130)
    stream = pyte.ByteStream(screen)
    termios.tcsetwinsize(slave, (screen.lines, screen.columns))

    def expect(keys, text):
        os.write(master, keys)

        def rendered():
            while select.select([master], [], [], 0.03)[0]:
                stream.feed(os.read(master, 65536))
            return text in "\n".join(screen.display)

        wait_for("TUI: " + text, rendered, timeout=10)

    try:
        with client("turul", "invalid", stdin=slave, stdout=slave) as proc:
            expect(b"", "HTTP 403")
            assert previous not in "\n".join(screen.display)
            os.write(master, b"\x1b")
            assert proc.wait(timeout=5) == 0
        with client("turul", TOKEN, stdin=slave, stdout=slave) as proc:
            right = b"\x1b[C"
            expect(b"", previous)
            expect(right + b"\r", '"queued"')
            job = cli("jobs")[0]["id"]
            assert job != previous
            completed(job)
            expect(right + b"\r", "removed_symbol")
            expect(right * 2 + b"\r", '"calls"')
            expect(right, "Query:")
            expect(b"\tcalculate\r", '"name": "calculate"')
            expect(right + b"\r", '"name": "checkout"')
            expect(right + b"\r", '"sub": "local"')
            expect(right + b"\r", "local-git")
            expect(right + b"\r", "def calculate")
            os.write(master, b"\x1b")
            assert proc.wait(timeout=5) == 0
            print("TUI: denial, submit, findings, graph, search and impact passed", flush=True)
    finally:
        os.close(slave)
        os.close(master)


def desktop():
    def xdo(*args):
        return subprocess.check_output(["xdotool", *args], text=True, timeout=15).strip()

    def click(x, y):
        xdo("mousemove", str(x), str(y), "click", "1")

    def read():
        # Read rendered content, excluding navigation and the page title.
        image = ImageGrab.grab().crop((201, 30, 1000, 710))
        data = io.BytesIO()
        ImageOps.invert(image.convert("L")).resize((image.width * 2, image.height * 2)).save(
            data, format="PNG"
        )
        text = subprocess.check_output(
            ["tesseract", "stdin", "stdout", "--psm", "6"],
            input=data.getvalue(),
            timeout=10,
        ).decode()
        return text.lower()

    def expect(text):
        wait_for("desktop: " + text, lambda: text in read(), timeout=10)

    def open_window():
        window = xdo("search", "--sync", "--onlyvisible", "--name", "^Turul$")
        xdo("windowmove", window, "0", "0", "windowsize", window, "1000", "720")
        xdo("windowfocus", window)

    with client("turul-desktop", "invalid"):
        open_window()
        expect("403")

    with client("turul-desktop", TOKEN):
        open_window()
        expect("completed")
        previous = cli("jobs")[0]["id"]
        click(30, 64)  # Submit
        click(230, 104)
        expect("queued")
        job = cli("jobs")[0]["id"]
        assert job != previous
        completed(job)
        click(30, 85)  # Findings
        click(225, 62)
        expect("unchanged")
        click(30, 128)  # Graph
        click(225, 62)
        expect("calls")
        click(30, 149)  # Search
        click(275, 63)
        xdo("type", "calculate")
        click(225, 83)
        expect("function")
        click(30, 170)  # Impact
        click(225, 83)
        expect("checkout")
        print("Desktop: denial, submit, findings, graph, search and impact passed", flush=True)


if __name__ == "__main__":
    previous = command_line()
    terminal(previous)
    desktop()
    jobs = cli("jobs")
    assert len(jobs) == 4 and all(row["status"] == "completed" for row in jobs)
    assert cli("usage") == cli("usage", "--summary") == []
