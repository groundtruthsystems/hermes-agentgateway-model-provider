"""Error taxonomy for the provider (FR-13).

Two failure domains must never be confusable, because they have different fixes:

* :class:`ConfigurationError` — the operator set something wrong. Raised at load,
  before any request, so a missing secret never surfaces as a puzzling ``401``.
* :class:`TokenExchangeError` — the identity provider rejected or failed to answer
  the token request. Not the gateway; not the model.

Every message names what failed, why, and the one next action. No error carries
the token request body, which contains the client secret.
"""

from __future__ import annotations

from .redaction import scrub


class AgentGatewayProviderError(Exception):
    """Base class for every error raised by this plugin.

    Exists so a host or operator can catch everything from this provider without
    catching unrelated failures.
    """


class ConfigurationError(AgentGatewayProviderError):
    """The provider is misconfigured and cannot start.

    Raised during configuration loading, never mid-request. Refusing to start
    beats starting insecurely or failing later with a misleading message.
    """


class TokenExchangeError(AgentGatewayProviderError):
    """The client-credentials exchange with the identity provider failed.

    Deliberately distinct from any gateway or model failure: a ``401`` from the
    gateway and an unreachable identity provider need different responses, so they
    must never produce the same message.

    The token request body carries the client secret, so it is never attached.
    Detail passed as *upstream_detail* is scrubbed of any supplied secret before
    it becomes part of the message.
    """

    def __init__(
        self,
        reason: str,
        *,
        token_url: str | None = None,
        status_code: int | None = None,
        attempts: int | None = None,
        next_action: str | None = None,
        upstream_detail: str | None = None,
        secrets: tuple[str | None, ...] = (),
    ) -> None:
        """Build a message from safe context only.

        Args:
            reason: What failed, in plain terms.
            token_url: The configured token endpoint. Configuration, not a secret.
            status_code: HTTP status returned by the identity provider, if any.
            attempts: How many attempts were made before giving up.
            next_action: The single thing the operator should do next.
            upstream_detail: Text from the identity provider. Scrubbed before use.
            secrets: Values to scrub out of *upstream_detail*.
        """
        self.reason = reason
        self.token_url = token_url
        self.status_code = status_code
        self.attempts = attempts

        parts = [reason]
        if status_code is not None:
            parts.append(f"identity provider returned HTTP {status_code}")
        if token_url:
            parts.append(f"token endpoint: {token_url}")
        if attempts is not None:
            parts.append(f"attempts: {attempts}")
        if upstream_detail:
            parts.append(f"detail: {scrub(upstream_detail, *secrets)}")
        if next_action:
            parts.append(f"next: {next_action}")

        super().__init__(" — ".join(parts))
