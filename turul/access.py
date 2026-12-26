"""Live access: what a person can reach right now, with their own accounts."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from .accounts import Accounts
from .contracts import Credential
from .errors import Denied, NotFound, TurulError
from .identity import Access, Grants, Principal, authorize
from .providers.sdk import Provider, ProviderEnv, SourceProvider
from .workspace import Context

FRESH = 60.0


def named(name: str, error: TurulError) -> TurulError:
    """The same failure, saying which provider it came from."""
    if f"'{name}'" in error.message:
        return error
    return type(error)(f"{name}: {error.message}", error.code)


# ``Provider.check`` itself would be the one of the base class, which asks nothing.
def _check(provider: Provider) -> None:
    provider.check()


def _reach(provider: Provider) -> None:
    provider.reach()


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

        def renew(refused: Credential) -> Credential:
            return self._accounts.replace(self._owner, name, definition.sign_in, refused)

        env = replace(self._env, credential=credential, renew=renew, source=self.source)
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

    def profiles(self, principal: Principal, context: Context) -> list[str]:
        """Every profile this person may run now."""
        access = self._grants.access(principal)
        return [
            name
            for name in context.profiles
            if name in access.profiles and access.providers >= {*context.profile_providers(name)}
        ]

    def check(self, principal: Principal, context: Context, name: str) -> None:
        """Ask one provider now for everything that is configured, whatever it answered before."""
        self.forget(principal.owner)
        wanted = (name, context.binding(name))
        for error in self._verify(principal.owner, context, [wanted], _check).values():
            raise error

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
        self._granted(self._grants.access(principal), context, profile, contributors)
        for error in self._verify(principal.owner, context, contributors.items()).values():
            raise error

    def readable(
        self,
        principal: Principal,
        context: Context,
        items: Sequence[tuple[str, Mapping[str, str]]],
    ) -> list[bool]:
        """The same question for many results, asking each provider only once."""
        access = self._grants.access(principal)
        granted = []
        for profile, contributors in items:
            try:
                self._granted(access, context, profile, contributors)
                granted.append(True)
            except Denied:
                granted.append(False)
        wanted = {
            pair
            for (_, contributors), good in zip(items, granted, strict=True)
            if good
            for pair in contributors.items()
        }
        refused = self._verify(principal.owner, context, wanted)
        return [
            good and not refused.keys() & contributors.items()
            for (_, contributors), good in zip(items, granted, strict=True)
        ]

    @staticmethod
    def _granted(
        access: Access, context: Context, profile: str, contributors: Mapping[str, str]
    ) -> None:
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

    def _verify(
        self,
        owner: str,
        context: Context,
        wanted: Iterable[tuple[str, str]],
        ask: Callable[[Provider], None] = _reach,
    ) -> dict[tuple[str, str], TurulError]:
        """Ask the providers that were not asked lately. Returns those that refused."""
        now = self._clock()
        stale = [pair for pair in wanted if self._good.get((owner, *pair), -1) < now]
        if not stale:
            return {}
        session = self.session(owner, context)

        def check(pair: tuple[str, str]) -> TurulError | None:
            name = pair[0]
            try:
                ask(session.provider(name))
            except NotFound:
                # Hosts answer this way when an account may not know something exists.
                return Denied(
                    f"{name}: the linked account cannot see this provider", "upstream_denied"
                )
            except TurulError as error:
                return named(name, error)
            return None

        with ThreadPoolExecutor(min(8, len(stale)), thread_name_prefix="turul-gate") as pool:
            answers = dict(zip(stale, pool.map(check, stale), strict=True))
        if len(self._good) > 10_000:
            self._good = {key: until for key, until in self._good.items() if until > now}
        for pair, error in answers.items():
            if error is None:
                self._good[(owner, *pair)] = now + FRESH
        return {pair: error for pair, error in answers.items() if error}

    def forget(self, owner: str) -> None:
        """Ask again after a person changed their accounts."""
        self._good = {key: until for key, until in self._good.items() if key[0] != owner}
