"""The OAuth 2.0 client-credentials token source (FR-3 through FR-8).

Owns one job: hand out a currently-valid access token. It exchanges credentials
with the identity provider, caches the result, refreshes it before expiry, and
serialises concurrent refreshes so a burst of requests cannot stampede the
identity provider.

This module imports nothing from Hermes Agent, so it is fully unit-testable
without the host process and survives a change to the injection seam.

Three notes on decisions that are easy to get wrong:

* **Expiry order is strict** — ``expires_in``, then an unverified JWT ``exp``, then
  a configured default. Deriving expiry from a JWT claim alone (as the reference
  implementation did) makes an *opaque* token look permanently expired and causes
  a token fetch on every single request.
* **Wall-clock time, not monotonic** — a JWT ``exp`` is an absolute Unix
  timestamp, so it cannot be compared against a monotonic counter. Clock skew and
  small NTP corrections are absorbed by the refresh buffer.
* **The refresh is synchronous on purpose.** Both call sites of the injection hook
  in Hermes Agent are plain synchronous functions (the chat transport achieves
  concurrency with a background thread, not asyncio), so there is no event loop
  here to block.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx
import jwt

from .config import ENV_CLIENT_ID, ENV_CLIENT_SECRET, OAuthProviderConfig
from .errors import TokenExchangeError
from .redaction import redact

logger = logging.getLogger(__name__)

GRANT_TYPE = "client_credentials"

BACKOFF_BASE_SECONDS = 0.5
"""First backoff delay. Doubles per retry."""

_RETRYABLE_STATUS_FLOOR = 500
"""At or above this, the identity provider has a problem worth retrying.

A 4xx means the request or the credentials are wrong; retrying cannot help and
may trip an account lockout at the identity provider.
"""


@dataclass(frozen=True)
class _CachedToken:
    """An access token and the wall-clock time it expires."""

    value: str
    expires_at: float


def _coerce_seconds(raw: object) -> float | None:
    """Return *raw* as a positive number of seconds, or ``None`` if unusable.

    Tolerates the string form some identity providers return. Rejects zero and
    negative lifetimes: a token expired on arrival would be re-fetched forever.
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return None
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    return seconds


def _jwt_expiry(token: str) -> float | None:
    """Return the ``exp`` claim of *token*, or ``None`` if there isn't a usable one.

    The signature is deliberately not verified: this plugin is the token's
    *bearer*, not its audience. Only the gateway is entitled to validate it, and
    the claim is used solely to schedule a refresh.
    """
    try:
        claims = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError:
        # Not a JWT at all — an opaque token. Entirely legitimate.
        return None
    return _coerce_seconds(claims.get("exp"))


class ClientCredentialsTokenSource:
    """Supplies a valid bearer token, refreshing it before it expires.

    Thread-safe. Concurrent callers that observe a stale token converge on a
    single exchange; the others wait for it rather than issuing their own.
    """

    def __init__(
        self,
        config: OAuthProviderConfig,
        *,
        env: Mapping[str, str] | None = None,
        time_fn: Callable[[], float] = time.time,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        """Build a token source.

        Args:
            config: Validated configuration.
            env: Environment consulted when re-reading credentials on refresh, so
                a rotated secret takes effect without a restart (FR-8). Defaults
                to the real process environment.
            time_fn: Wall-clock source, injectable for tests.
            sleep_fn: Backoff sleep, injectable for tests.
        """
        self._config = config
        self._env = env
        self._time = time_fn
        self._sleep = sleep_fn
        self._lock = threading.Lock()
        self._cached: _CachedToken | None = None

    def extra_headers(self) -> Mapping[str, str]:
        """Return the operator-configured additional request headers.

        Lives here so the profile has a single collaborator to ask, and so the
        lazy and eager sources present the same surface.
        """
        return self._config.extra_headers

    def models(self) -> tuple[str, ...]:
        """Return the operator-configured concrete model ids, if any."""
        return self._config.models

    @property
    def expires_at(self) -> float | None:
        """Wall-clock expiry of the cached token, or ``None`` if none is held."""
        cached = self._cached
        return None if cached is None else cached.expires_at

    def __repr__(self) -> str:
        """Render without disclosing the credential or the token."""
        return (
            f"{type(self).__name__}(token_url={self._config.token_url!r}, "
            f"token={redact(self._cached.value if self._cached else None)})"
        )

    def bearer_token(self) -> str:
        """Return a currently-valid access token, refreshing it if needed.

        Raises:
            TokenExchangeError: If a fresh token could not be obtained.
        """
        cached = self._cached
        if cached is not None and not self._is_stale(cached):
            return cached.value

        # Double-checked locking: re-test under the lock so a burst of callers
        # produces exactly one exchange rather than one each.
        with self._lock:
            cached = self._cached
            if cached is not None and not self._is_stale(cached):
                return cached.value
            fresh = self._exchange_with_retry()
            self._cached = fresh
            return fresh.value

    def _is_stale(self, cached: _CachedToken) -> bool:
        """Return whether *cached* is at or past its refresh point."""
        return self._time() >= cached.expires_at - self._config.refresh_buffer

    def _credentials(self) -> tuple[str, str]:
        """Return the client id and secret to use for this exchange.

        Re-read from the environment each time so a credential rotated at the
        identity provider takes effect at the next refresh without restarting the
        host process (FR-8). A value that is absent or blank falls back to the
        configuration validated at load, so unsetting a variable at runtime cannot
        break a running process.
        """
        client_id = self._config.client_id
        client_secret = self._config.client_secret.reveal()
        if self._env is None:
            return client_id, client_secret

        return (
            (self._env.get(ENV_CLIENT_ID) or "").strip() or client_id,
            (self._env.get(ENV_CLIENT_SECRET) or "").strip() or client_secret,
        )

    def _exchange_with_retry(self) -> _CachedToken:
        """Exchange credentials for a token, retrying transient failures.

        Retries network errors and 5xx responses up to ``max_retries`` additional
        attempts with doubling backoff. A 4xx fails immediately.
        """
        client_id, client_secret = self._credentials()
        attempts = self._config.max_retries + 1
        attempt = 0

        while True:
            attempt += 1
            try:
                return self._exchange_once(client_id, client_secret, attempt)
            except TokenExchangeError as exc:
                retryable = (
                    exc.status_code is None
                    or exc.status_code >= _RETRYABLE_STATUS_FLOOR
                )
                if not retryable or attempt >= attempts:
                    raise
                delay = BACKOFF_BASE_SECONDS * (2 ** (attempt - 1))
                logger.debug(
                    "token exchange attempt %d/%d failed; retrying in %.1fs",
                    attempt,
                    attempts,
                    delay,
                )
                self._sleep(delay)

    def _exchange_once(
        self, client_id: str, client_secret: str, attempt: int
    ) -> _CachedToken:
        """Perform one token request and turn the response into a cached token."""
        form = {
            "grant_type": GRANT_TYPE,
            "client_id": client_id,
            "client_secret": client_secret,
        }

        try:
            with httpx.Client(timeout=self._config.timeout) as client:
                response = client.post(self._config.token_url, data=form)
        except httpx.HTTPError as exc:
            # status_code stays None, which marks this retryable.
            msg = "could not reach the identity provider"
            raise TokenExchangeError(
                msg,
                token_url=self._config.token_url,
                attempts=attempt,
                next_action=(
                    "check network access to the token endpoint and that "
                    "AGENTGATEWAY_TOKEN_URL is correct"
                ),
                upstream_detail=str(exc),
                secrets=(client_secret,),
            ) from exc

        if response.status_code >= httpx.codes.BAD_REQUEST:
            raise self._response_error(response, client_secret, attempt)

        return self._parse(response, client_secret, attempt)

    def _response_error(
        self, response: httpx.Response, client_secret: str, attempt: int
    ) -> TokenExchangeError:
        """Build the error for a non-2xx token response."""
        if response.status_code >= _RETRYABLE_STATUS_FLOOR:
            reason = "the identity provider failed to issue a token"
            next_action = "retry shortly; check identity provider health"
        else:
            reason = "the identity provider rejected the client credentials"
            next_action = (
                f"verify {ENV_CLIENT_ID} and {ENV_CLIENT_SECRET} are correct and "
                "that the client is enabled for the client-credentials grant"
            )
        return TokenExchangeError(
            reason,
            token_url=self._config.token_url,
            status_code=response.status_code,
            attempts=attempt,
            next_action=next_action,
            upstream_detail=response.text,
            secrets=(client_secret,),
        )

    def _parse(
        self, response: httpx.Response, client_secret: str, attempt: int
    ) -> _CachedToken:
        """Extract the access token and resolve its expiry."""
        try:
            payload = response.json()
        except ValueError as exc:
            msg = "the identity provider response was not valid JSON"
            raise TokenExchangeError(
                msg,
                token_url=self._config.token_url,
                status_code=response.status_code,
                attempts=attempt,
                next_action=(
                    "confirm AGENTGATEWAY_TOKEN_URL points at an OAuth 2.0 token "
                    "endpoint rather than a login page"
                ),
                secrets=(client_secret,),
            ) from exc

        token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token.strip():
            msg = "the identity provider response contained no usable access_token"
            raise TokenExchangeError(
                msg,
                token_url=self._config.token_url,
                status_code=response.status_code,
                attempts=attempt,
                next_action=(
                    "confirm the endpoint implements the client-credentials grant "
                    "and returns an access_token field"
                ),
                secrets=(client_secret,),
            )

        token = token.strip()
        expires_at = self._resolve_expiry(payload, token)
        logger.debug(
            "obtained access token (%s), expires in %.0fs",
            redact(token),
            expires_at - self._time(),
        )
        return _CachedToken(value=token, expires_at=expires_at)

    def _resolve_expiry(self, payload: Mapping[str, Any], token: str) -> float:
        """Resolve absolute expiry: ``expires_in``, then JWT ``exp``, then default.

        This ordering is the fix for the reference implementation's worst defect;
        see the module docstring.
        """
        lifetime = _coerce_seconds(payload.get("expires_in"))
        if lifetime is not None:
            return self._time() + lifetime

        claim = _jwt_expiry(token)
        if claim is not None:
            return claim

        return self._time() + self._config.default_expiry
