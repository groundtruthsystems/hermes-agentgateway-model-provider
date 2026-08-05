"""Shared fixtures and helpers for the token-source tests.

Every URL uses a reserved example domain and every credential is synthetic
(NFR-8). No test in this suite touches the network — httpx is stubbed with respx
(NFR-10).
"""

from __future__ import annotations

from typing import Any

import jwt
import pytest

from hermes_agentgateway_provider.config import OAuthProviderConfig
from hermes_agentgateway_provider.redaction import SecretValue

CLIENT_ID = "example-client-id"
CLIENT_SECRET = "example-client-secret"  # noqa: S105
TOKEN_URL = "https://idp.example.com/oauth2/token"  # noqa: S105  (a URL, not a secret)
BASE_URL = "https://gateway.example.com/v1"

# Deliberately not a JWT: the reference implementation this replaces derived
# expiry only from a JWT `exp`, which made an opaque token look permanently
# expired and triggered a fetch on every single request.
OPAQUE_TOKEN = "opaque-access-token-not-a-jwt"  # noqa: S105


def make_config(**overrides: Any) -> OAuthProviderConfig:
    """Build a valid config, overriding individual fields as needed."""
    defaults: dict[str, Any] = {
        "client_id": CLIENT_ID,
        "client_secret": SecretValue(CLIENT_SECRET),
        "token_url": TOKEN_URL,
        "base_url": BASE_URL,
        "refresh_buffer": 60.0,
        "timeout": 30.0,
        "max_retries": 3,
        "default_expiry": 300.0,
    }
    return OAuthProviderConfig(**{**defaults, **overrides})


def jwt_token(exp: object = None, **claims: Any) -> str:
    """Return a signed JWT carrying *exp*.

    The signature is never verified by the plugin — only the ``exp`` claim is
    read — but a real JWT keeps the test honest about the decode path.
    """
    payload: dict[str, Any] = dict(claims)
    if exp is not None:
        payload["exp"] = exp
    return jwt.encode(
        payload, "irrelevant-signing-key-padded-to-32-bytes-min", algorithm="HS256"
    )


class FakeClock:
    """A controllable wall clock.

    Expiry is compared against wall-clock time because a JWT ``exp`` is an
    absolute Unix timestamp; a monotonic clock could not be compared against it.
    """

    def __init__(self, now: float = 1_000_000.0) -> None:
        """Start the clock at *now*."""
        self._now = now

    def __call__(self) -> float:
        """Return the current fake time."""
        return self._now

    def advance(self, seconds: float) -> None:
        """Move time forward."""
        self._now += seconds


class RecordingSleep:
    """Captures backoff delays instead of actually waiting."""

    def __init__(self) -> None:
        """Start with no recorded delays."""
        self.delays: list[float] = []

    def __call__(self, seconds: float) -> None:
        """Record the requested delay."""
        self.delays.append(seconds)


@pytest.fixture
def clock() -> FakeClock:
    """Return a fresh controllable clock."""
    return FakeClock()


@pytest.fixture
def sleeper() -> RecordingSleep:
    """Return a sleep stub that records delays."""
    return RecordingSleep()
