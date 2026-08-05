"""Hermes Agent model provider for an OAuth-protected agentgateway endpoint.

Authenticates with the OAuth 2.0 client-credentials grant and presents the
resulting short-lived access token as the bearer credential on every
chat-completions call.

The provider profile and its registration are added in a later phase; this
module is intentionally free of Hermes Agent imports so the token and
configuration layers stay unit-testable without the host process.
"""

__all__: list[str] = []
