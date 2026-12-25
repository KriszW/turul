"""Live access: what a person can reach right now, with their own accounts."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from .accounts import Accounts
from .errors import Denied, NotFound, TurulError
from .identity import Grants, Principal, authorize
from .providers.sdk import Provider, ProviderEnv, SourceProvider
from .workspace import Context

FRESH = 60.0


def named(name: str, error: TurulError) -> TurulError:
    """The same failure, saying which provider it came from."""
    if f"'{name}'" in error.message:
        return error
    return type(error)(f"{name}: {error.message}", error.code)


class Session:
    """The providers of one context, opened as one person."""

    def __init__(self, owner: str, context: Context, accounts: Accounts, env: ProviderEnv):
        self._owner = owner
        self._context = context
        self._accounts = accounts
        self._env = env
        self._opened: dict[str, Provider] = {}
        self._lock = threading.RLock()

    def provider(self, name: str) -> Provider:
        with self._lock:
            if name not in self._opened:
                self._opened[name] = self._open(name)
            return self._opened[name]

    def source(self, name: str) -> SourceProvider:
        found = self.provider(name)
        assert isinstance(found, SourceProvider)
        return found

    def _open(self, name: str) -> Provider:
        definition = self._context.providers[name]
        credential = None
        if definition.adapter.accepts:
            credential = self._accounts.open(self._owner, name, definition.sign_in)
        env = replace(self._env, credential=credential, source=self.source)
        return definition.adapter(name, definition.options, env)


class Gate:
    """Decides whether a person may see something that was derived from providers.

    Grants are read every time. Whether an account can still read a provider is asked
    live and remembered for a minute. An unknown answer is a refusal.
    """

    def __init__(
        self,
        grants: Grants,
        accounts: Accounts,
        env: ProviderEnv,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._grants = grants
        self._accounts = accounts
        self._env = env
        self._clock = clock
        self._good: dict[tuple[str, str, str], float] = {}

    def session(self, owner: str, context: Context) -> Session:
        return Session(owner, context, self._accounts, self._env)

    def authorize(self, principal: Principal, context: Context, profile: str) -> None:
        """Whether a review with this profile may start at all."""
        if profile not in context.profiles:
            raise Denied("this profile is not granted to you", "profile_denied")
        authorize(self._grants.access(principal), profile, context.profile_providers(profile))

    def allow(
        self,
        principal: Principal,
        context: Context,
        profile: str,
        contributors: Mapping[str, str],
    ) -> None:
        """``contributors`` maps each provider to its binding at the time it was read."""
        access = self._grants.access(principal)
        if profile not in access.profiles:
            raise Denied("this profile is not granted to you", "profile_denied")
        for name, binding in contributors.items():
            if name not in access.providers:
                raise Denied(f"'{name}' is not granted to you", "provider_denied")
            if name not in context.providers or context.binding(name) != binding:
                # The name may point at something else now, so access to it proves nothing.
                raise Denied(
                    f"'{name}' was changed since this review ran. Submit it again",
                    "context_changed",
                )
        now, owner = self._clock(), principal.owner
        stale = [n for n, b in contributors.items() if self._good.get((owner, n, b), -1) < now]
        if not stale:
            return
        session = self.session(owner, context)

        def check(name: str) -> None:
            try:
                session.provider(name).check()
            except NotFound:
                # Hosts answer this way when an account may not know something exists.
                raise Denied(
                    f"{name}: the linked account cannot see this provider", "upstream_denied"
                ) from None
            except TurulError as error:
                raise named(name, error) from None

        with ThreadPoolExecutor(min(8, len(stale)), thread_name_prefix="turul-gate") as pool:
            list(pool.map(check, stale))
        if len(self._good) > 10_000:
            self._good = {key: until for key, until in self._good.items() if until > now}
        for name in stale:
            self._good[(owner, name, contributors[name])] = now + FRESH

    def forget(self, owner: str) -> None:
        """Ask again after a person changed their accounts."""
        self._good = {key: until for key, until in self._good.items() if key[0] != owner}
