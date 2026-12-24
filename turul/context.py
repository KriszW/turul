"""Resolve a profile to pinned sources without checking out or running reviewed code."""

import asyncio
import hashlib
import os
import re
import subprocess
from pathlib import Path

from turul import providers
from turul.config import Context, Denied, Grant

REF = r"^[A-Za-z0-9_][A-Za-z0-9_./~-]{0,199}$"


def source_digest(before: dict[str, str], after: dict[str, str]) -> str:
    """A pinned revision alone does not prove the same files are still visible."""
    digest = hashlib.sha256()
    for files in (before, after):
        digest.update(len(files).to_bytes(8))
        for path in sorted(files):
            for value in (path, files[path]):
                data = value.encode()
                digest.update(len(data).to_bytes(8))
                digest.update(data)
    return digest.hexdigest()


def local_snapshot(location: str, revision: str) -> dict:
    if not re.fullmatch(REF, revision):
        raise ValueError("Unsupported Git ref")
    root = Path(location).resolve(strict=True)

    def git(*args, data=None):
        return subprocess.run(
            [
                "git",
                "--no-pager",
                "-c",
                f"safe.directory={root.as_posix()}",
                "--no-replace-objects",
                *args,
            ],
            cwd=root,
            check=True,
            input=data,
            capture_output=True,
            timeout=30,
            env={
                **{k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ},
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_ALLOW_PROTOCOL": "",
            },
        ).stdout

    if git("rev-parse", "--show-prefix").strip():
        raise ValueError("Expected a Git repository root")
    commit = (
        git("rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode().strip()
    )
    entries, total = [], 0
    for entry in git("ls-tree", "-rlz", commit).split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, _, oid, length = meta.split()
        if mode not in (b"100644", b"100755"):
            continue
        size = int(length)
        total += size
        if len(entries) >= 5000 or total > 32 * 1024**2:
            raise ValueError("Local snapshot exceeds analysis limit")
        entries.append((oid, name.decode(), size))
    raw = git("cat-file", "--batch", data=b"".join(oid + b"\n" for oid, _, _ in entries))
    files, offset = {}, 0
    for oid, path, size in entries:
        start = raw.index(b"\n", offset) + 1
        if raw[offset:start].split() != [oid, b"blob", str(size).encode()]:
            raise ValueError("Unexpected Git blob")
        blob = raw[start : start + size]
        offset = start + size + 1
        if b"\0" not in blob:
            try:
                files[path] = blob.decode("utf-8-sig")
            except UnicodeDecodeError:
                continue
    return {"revision": commit, "files": files}


async def resolve(config: Context, grant: Grant, job: dict):
    profile = config.profiles[job["profile"]]
    expected = (job.get("result") or {}).get("revisions", {})
    revisions, facts = {}, {}

    async def read(name, ref=None):
        src = config.providers[name]
        if src.kind == "local-git":
            return await asyncio.to_thread(local_snapshot, src.endpoint, ref or "HEAD")
        return await providers.fetch(
            src.kind, src.endpoint, src.options, grant.providers[name].get_secret_value(), ref
        )

    async def files(name, key, ref):
        snapshot = await read(name, expected.get(key, ref))
        revisions[key] = snapshot["revision"]
        if key in expected and revisions[key] != expected[key]:
            raise Denied
        return {f"{name}/{path}": text for path, text in snapshot["files"].items()}

    before = await files(profile.primary, "base", job["base"])
    after = await files(profile.primary, "head", job["head"])
    for name in profile.related:
        other = await files(name, "related:" + name, config.providers[name].revision)
        before.update(other)
        after.update(other)
    for name in profile.context:
        # Never put raw provider records into storage, the review prompt or logs.
        facts[name] = (await read(name))["facts"]
    return before, after, revisions, facts


def observations(facts: dict, head: str) -> list[dict]:
    """Only classify scoped operational signals; do not infer that the PR caused them."""
    signals = []
    for source, records in facts.items():
        for fact in records:
            if fact.get("kind") == "build" and head in fact["revisions"]:
                signals.append({"source": source, "signal": "head_build", "status": fact["status"]})
            elif fact.get("kind") == "deployment":
                signals.append({"source": source, "signal": "deployment", "status": fact["status"]})
            elif (
                "workload" in fact
                and fact.get("ready") is not None
                and fact.get("desired") is not None
            ) and fact["ready"] < fact["desired"]:
                signals.append(
                    {"source": source, "signal": "workload", "status": "under_replicated"}
                )
    return signals
