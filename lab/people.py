"""Synthetic people who use Turul the way its clients do: sign in, link, ask, review."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import ssl
import time
from typing import Any

import httpx

FINAL = ("completed", "failed", "interrupted", "cancelled")
DEVICE = "urn:ietf:params:oauth:grant-type:device_code"


def typed(name: str, account: str) -> dict[str, str]:
    """What a person types for an account that offers no sign-in."""
    if account == "aws":
        return {
            "kind": "aws",
            "access_key_id": f"sim-{name}-aws-token",
            "secret_access_key": "simulated-aws-secret",
            "session_token": "simulated-session",
        }
    if account == "suppliers":
        return {"kind": "basic", "username": name, "password": f"sim-{name}-imap-token"}
    return {"kind": "bearer", "token": f"sim-{name}-anthropic-token"}


class Person:
    """``name`` is alice (reads everything), bob (not the storefront) or eve (nothing)."""

    def __init__(self, name: str, api: str, verify: ssl.SSLContext | bool = True):
        self.name = name
        self.api = api
        self.web = httpx.Client(verify=verify, trust_env=False, timeout=60)
        self.token = ""

    def close(self) -> None:
        self.web.close()

    # --- signing in -------------------------------------------------------------------

    def _device(self, start: str, exchange: str, client: str, scope: str) -> dict[str, Any]:
        """A device sign-in, where the person also visits the page and agrees."""
        asked = self.web.post(start, data={"client_id": client, "scope": scope})
        code = asked.raise_for_status().json()
        page = code["verification_uri"]
        agreed = self.web.post(page, data={"user_code": code["user_code"], "user": self.name})
        agreed.raise_for_status()
        form = {"grant_type": DEVICE, "device_code": code["device_code"], "client_id": client}
        return self.web.post(exchange, data=form).raise_for_status().json()

    def _page(self, details: dict[str, Any]) -> dict[str, Any]:
        """A sign-in on a page, whose answer this person reads instead of a listening client."""
        verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(16)
        digest = hashlib.sha256(verifier.encode()).digest()
        about = {"client_id": details["client_id"], "redirect_uri": "http://127.0.0.1:9"}
        asked = about | {
            "response_type": "code",
            "scope": details["scope"],
            "state": state,
            "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
            "code_challenge_method": "S256",
        }
        page = self.web.get(details["page_url"], params=asked).raise_for_status()
        agreed = self.web.post(page.url, data={"user": self.name})
        answer = httpx.URL(agreed.headers["location"]).params
        assert answer["state"] == state
        form = about | {
            "grant_type": "authorization_code",
            "code": answer["code"],
            "code_verifier": verifier,
            "client_secret": details["client_secret"],
        }
        return self.web.post(details["token_url"], data=form).raise_for_status().json()

    def sign_in(self) -> Person:
        about = self.web.get(f"{self.api}/v1/auth").raise_for_status().json()
        well_known = f"{about['issuer']}/.well-known/openid-configuration"
        issuer = self.web.get(well_known).raise_for_status().json()
        answer = self._device(
            issuer["device_authorization_endpoint"],
            issuer["token_endpoint"],
            about["client_id"],
            about["scope"],
        )
        self.token = answer["access_token"]
        return self

    # --- using the API ----------------------------------------------------------------

    def ask(self, method: str, path: str, **options: Any) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.token}"} | options.pop("headers", {})
        return self.web.request(method, f"{self.api}{path}", headers=headers, **options)

    def get(self, url: str, **params: Any) -> Any:
        return self.ask("GET", url, params=params).raise_for_status().json()

    def link(self) -> list[str]:
        """Link what is missing or has ended. One sign-in serves all that share it."""
        answers: dict[str, dict[str, Any]] = {}
        linked = []
        for account in self.get("/v1/accounts"):
            if account["linked"] and (account["renewable"] or not account["expires_at"]):
                continue
            if details := account["sign_in"]:
                key = json.dumps(details)
                if key not in answers and details["page_url"]:
                    answers[key] = self._page(details)
                elif key not in answers:
                    answers[key] = self._device(
                        details["device_url"],
                        details["token_url"],
                        details["client_id"],
                        details["scope"],
                    )
                body = {
                    "kind": "bearer",
                    "token": answers[key]["access_token"],
                    "refresh_token": answers[key]["refresh_token"],
                    "expires_at": time.strftime(
                        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + answers[key]["expires_in"])
                    ),
                }
            else:
                body = typed(self.name, account["name"])
            self.ask("PUT", f"/v1/accounts/{account['name']}", json=body).raise_for_status()
            linked.append(account["name"])
        return linked

    def submit(self, profile: str = "backend", change: int = 101, **more: Any) -> str:
        body = {"profile": profile, "selection": {"change": change}, **more}
        return self.ask("POST", "/v1/reviews", json=body).raise_for_status().json()["id"]

    def submit_pending(self, profile: str, base: str, files: dict[str, str | None]) -> str:
        """Ask for a review of files that were never committed, on top of ``base``."""
        body = {
            "profile": profile,
            "selection": {"base": base, "head": base},
            "pending": [{"path": path, "text": text} for path, text in files.items()],
        }
        return self.ask("POST", "/v1/reviews", json=body).raise_for_status().json()["id"]

    def submit_question(self, question: str, profile: str = "company", **more: Any) -> str:
        body = {"profile": profile, "question": question, **more}
        return self.ask("POST", "/v1/questions", json=body).raise_for_status().json()["id"]

    def question(self, *arguments: Any, **options: Any) -> dict[str, Any]:
        """Ask something and wait for the answer."""
        return self.wait(self.submit_question(*arguments, **options), kind="questions")

    def look(self, tool: str, profile: str = "company", **lookup: Any) -> dict[str, Any]:
        """Look something up, as often as the server says that it still reads."""
        body = {"profile": profile, "lookup": {"tool": tool, **lookup}}
        for _ in range(20):
            answer = self.ask("POST", "/v1/lookups", json=body)
            if answer.status_code != 503:
                break
            time.sleep(1)
        return answer.raise_for_status().json()

    def wait(self, job: str, seconds: float = 120, kind: str = "reviews") -> dict[str, Any]:
        deadline = time.monotonic() + seconds
        while True:
            found = self.get(f"/v1/{kind}/{job}")
            if found["state"] in FINAL:
                return found
            if time.monotonic() > deadline:
                raise TimeoutError(f"{job} is still {found['state']}")
            time.sleep(0.2)

    def review(self, *arguments: Any, **options: Any) -> dict[str, Any]:
        return self.wait(self.submit(*arguments, **options))
