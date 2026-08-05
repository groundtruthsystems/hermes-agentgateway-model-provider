"""Environment-based configuration, validated at load time (FR-2).

Everything the provider needs comes from environment variables, so dev, staging,
and production differ only in values. Validation happens once, at load: a missing
secret must never reach the wire and surface as a confusing ``401`` on an
operator's first message.

This module imports nothing from Hermes Agent, so it is unit-testable without the
host process.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlparse

from .errors import ConfigurationError
from .redaction import SecretValue

ENV_CLIENT_ID = "AGENTGATEWAY_CLIENT_ID"
ENV_CLIENT_SECRET = "AGENTGATEWAY_CLIENT_SECRET"  # noqa: S105
ENV_TOKEN_URL = "AGENTGATEWAY_TOKEN_URL"  # noqa: S105
ENV_BASE_URL = "AGENTGATEWAY_BASE_URL"
ENV_REFRESH_BUFFER = "AGENTGATEWAY_REFRESH_BUFFER"
ENV_TOKEN_TIMEOUT = "AGENTGATEWAY_TOKEN_TIMEOUT"  # noqa: S105
ENV_MAX_RETRIES = "AGENTGATEWAY_MAX_RETRIES"
ENV_DEFAULT_EXPIRY = "AGENTGATEWAY_DEFAULT_EXPIRY"

DEFAULT_REFRESH_BUFFER = 60.0
DEFAULT_TIMEOUT = 30.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_EXPIRY = 300.0


def _required(env: Mapping[str, str], name: str, purpose: str) -> str:
    """Return a non-empty, stripped value for *name* or raise."""
    value = (env.get(name) or "").strip()
    if not value:
        msg = (
            f"{name} is not set or is empty — {purpose} cannot be resolved. "
            f"Set {name} in the process environment or $HERMES_HOME/.env."
        )
        raise ConfigurationError(msg)
    return value


def _require_https(name: str, url: str) -> str:
    """Return *url* if it uses HTTPS, else raise.

    Not a warning. The token request carries the client secret and every gateway
    request carries the bearer token, so plaintext is a disclosure, not a
    degraded mode.
    """
    if urlparse(url).scheme.lower() != "https":
        msg = (
            f"{name} must use HTTPS — credentials would otherwise be sent in "
            f"plaintext. Set {name} to an https:// URL."
        )
        raise ConfigurationError(msg)
    return url


def _number(
    env: Mapping[str, str],
    name: str,
    default: float,
    *,
    minimum: float,
) -> float:
    """Parse an optional numeric variable, enforcing a lower bound."""
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        msg = (
            f"{name} must be a number, got {raw!r}. "
            f"Set {name} to a numeric value or unset it to use the default "
            f"({default})."
        )
        raise ConfigurationError(msg) from exc
    if value < minimum:
        msg = (
            f"{name} must be at least {minimum}, got {value}. "
            f"Set {name} to {minimum} or greater."
        )
        raise ConfigurationError(msg)
    return value


@dataclass(frozen=True)
class OAuthProviderConfig:
    """Validated configuration for the client-credentials exchange.

    Frozen so configuration cannot drift at runtime. The secret is held in a
    :class:`~hermes_agentgateway_provider.redaction.SecretValue`, so the dataclass
    ``repr`` — the most likely thing to be logged wholesale — stays safe.
    """

    client_id: str
    client_secret: SecretValue
    token_url: str
    base_url: str
    refresh_buffer: float = DEFAULT_REFRESH_BUFFER
    timeout: float = DEFAULT_TIMEOUT
    max_retries: int = DEFAULT_MAX_RETRIES
    default_expiry: float = DEFAULT_EXPIRY

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> OAuthProviderConfig:
        """Build configuration from *env*, defaulting to :data:`os.environ`.

        Accepting a mapping keeps this testable without mutating real process
        state.

        Raises:
            ConfigurationError: If anything required is missing, a URL is not
                HTTPS, or a numeric value is unparseable or out of range.
        """
        source: Mapping[str, str] = os.environ if env is None else env

        return cls(
            client_id=_required(source, ENV_CLIENT_ID, "the OAuth client identity"),
            client_secret=SecretValue(
                _required(source, ENV_CLIENT_SECRET, "the OAuth client credential")
            ),
            token_url=_require_https(
                ENV_TOKEN_URL,
                _required(source, ENV_TOKEN_URL, "the identity provider endpoint"),
            ),
            base_url=_require_https(
                ENV_BASE_URL,
                _required(source, ENV_BASE_URL, "the gateway endpoint"),
            ),
            # Zero is permitted: it disables proactive refresh. Unwise, not invalid.
            refresh_buffer=_number(
                source, ENV_REFRESH_BUFFER, DEFAULT_REFRESH_BUFFER, minimum=0.0
            ),
            # A zero or negative timeout would mean "never wait", which cannot work.
            timeout=_number(source, ENV_TOKEN_TIMEOUT, DEFAULT_TIMEOUT, minimum=0.001),
            # Zero is permitted: try once, do not retry.
            max_retries=int(
                _number(source, ENV_MAX_RETRIES, DEFAULT_MAX_RETRIES, minimum=0.0)
            ),
            # A zero-second fallback lifetime would re-fetch on every request.
            default_expiry=_number(
                source, ENV_DEFAULT_EXPIRY, DEFAULT_EXPIRY, minimum=0.001
            ),
        )
