"""Environment-based configuration, validated at load time (FR-2).

Everything the provider needs comes from environment variables, so dev, staging,
and production differ only in values. Validation happens once, at load: a missing
secret must never reach the wire and surface as a confusing ``401`` on an
operator's first message.

This module imports nothing from Hermes Agent, so it is unit-testable without the
host process.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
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
ENV_EXTRA_HEADERS = "AGENTGATEWAY_EXTRA_HEADERS"
ENV_MODELS = "AGENTGATEWAY_MODELS"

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


# Hosts whose traffic never leaves the machine. Plain HTTP to these cannot be
# intercepted on a network, because there is no network path involved.
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})


def _is_loopback(host: str) -> bool:
    """Return whether *host* addresses only the local machine."""
    bare = host.strip("[]").lower()
    return bare in _LOOPBACK_HOSTS or bare.startswith("127.")


def _require_https(name: str, url: str) -> str:
    """Return *url* if it is safe to send credentials to, else raise.

    HTTPS is required for any real host: the token request carries the client
    secret and every gateway request carries the bearer token, so plaintext is a
    disclosure, not a degraded mode.

    **Loopback is the one exception.** Plain HTTP to ``localhost``, ``127.0.0.0/8``,
    or ``::1`` is permitted, because that traffic never reaches a network and so
    cannot be intercepted on one. Local development stacks — a Keycloak and an
    agentgateway in Docker — are plain HTTP over loopback, and refusing them
    blocked the provider from being usable in development at all while buying no
    real security. The carve-out is deliberately narrow: any other host, including
    a LAN address or a hostname that merely resolves to a loopback address, still
    requires HTTPS.
    """
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme == "https":
        return url
    if scheme == "http" and _is_loopback(parsed.hostname or ""):
        return url
    msg = (
        f"{name} must use HTTPS — credentials would otherwise be sent in "
        f"plaintext. Set {name} to an https:// URL. "
        f"Plain http:// is permitted only for loopback hosts "
        f"(localhost, 127.0.0.0/8, ::1) during local development."
    )
    raise ConfigurationError(msg)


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


# Headers an operator must never be able to set, because the provider owns them.
_RESERVED_HEADERS = frozenset({"authorization"})


def _extra_headers(env: Mapping[str, str], name: str) -> Mapping[str, str]:
    """Parse an optional JSON object of additional request headers.

    Some gateways require a tenant or routing header alongside the bearer token —
    an agentgateway deployment may answer ``403 authorization failed`` without one,
    even when the token itself is valid. Rather than hardcode any particular
    vendor's header, this keeps it operator-configurable.

    Raises:
        ConfigurationError: If the value is not a JSON object of strings, or tries
            to set a header the provider owns.
    """
    raw = (env.get(name) or "").strip()
    if not raw:
        return MappingProxyType({})

    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        msg = (
            f"{name} must be a JSON object of header name/value pairs, "
            f'for example {{"x-org": "2"}}. Set {name} to valid JSON or unset it.'
        )
        raise ConfigurationError(msg) from exc

    if not isinstance(parsed, dict):
        msg = (
            f"{name} must be a JSON *object* of header name/value pairs, "
            f'for example {{"x-org": "2"}}.'
        )
        raise ConfigurationError(msg)

    headers: dict[str, str] = {}
    for key, value in parsed.items():
        if not isinstance(key, str) or not isinstance(value, str):
            msg = (
                f"{name} must map string header names to string values; "
                f"got {type(key).__name__} -> {type(value).__name__}."
            )
            raise ConfigurationError(msg)
        if key.strip().lower() in _RESERVED_HEADERS:
            msg = (
                f"{name} must not set {key!r} — this provider supplies that header "
                f"from the OAuth access token. Remove {key!r} from {name}."
            )
            raise ConfigurationError(msg)
        headers[key] = value
    return MappingProxyType(headers)


def parse_model_list(env: Mapping[str, str], name: str) -> tuple[str, ...]:
    """Parse an optional comma-separated list of model identifiers.

    A gateway that routes by wildcard advertises names like ``bedrock/*``, which
    are not callable model ids. This lets an operator publish the concrete names
    their gateway actually serves, so the model picker is usable.

    Order is preserved and duplicates are dropped, because the first entry tends
    to be the one an operator reaches for.
    """
    raw = (env.get(name) or "").strip()
    if not raw:
        return ()
    seen: dict[str, None] = {}
    for part in raw.split(","):
        model = part.strip()
        if model:
            seen.setdefault(model, None)
    return tuple(seen)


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
    extra_headers: Mapping[str, str] = field(
        default_factory=lambda: MappingProxyType({})
    )
    models: tuple[str, ...] = ()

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
            # Some gateways require a tenant/routing header next to the bearer
            # token; kept generic rather than hardcoding any vendor's header.
            extra_headers=_extra_headers(source, ENV_EXTRA_HEADERS),
            # Concrete model ids for gateways that only advertise wildcards.
            models=parse_model_list(source, ENV_MODELS),
        )
