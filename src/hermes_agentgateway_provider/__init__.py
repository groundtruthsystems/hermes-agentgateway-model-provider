"""Hermes Agent model provider for an OAuth-protected agentgateway endpoint.

Authenticates with the OAuth 2.0 client-credentials grant and presents the
resulting short-lived access token as the bearer credential on every
chat-completions call.

Importing this package has **no** side effects. Registration happens when the host
calls :func:`register`, which is the target of the ``hermes_agent.plugins`` entry
point. Keeping it explicit means importing the package for testing or inspection
cannot fail on a missing environment, and the Hermes-facing import of
``providers.base`` stays deferred until the host is actually present.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .errors import (
    AgentGatewayProviderError,
    ConfigurationError,
    TokenExchangeError,
)

if TYPE_CHECKING:
    from .profile import AgentGatewayOAuthProfile

__all__ = [
    "AgentGatewayProviderError",
    "ConfigurationError",
    "TokenExchangeError",
    "register",
]


def register() -> AgentGatewayOAuthProfile:
    """Register the provider with the host Hermes Agent process.

    The profile module is imported lazily so that ``providers.base`` — which only
    exists inside the host — is not required merely to import this package.

    Raises:
        ConfigurationError: If the environment is incomplete or invalid.
    """
    from .profile import register as _register

    return _register()
