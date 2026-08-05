"""Tests for the error taxonomy (FR-13).

The two failure domains must stay distinguishable, every message must name a next
action, and no error may carry the client secret — the token request body contains
it, so this is the most likely accidental disclosure path.
"""

from __future__ import annotations

import pytest

from hermes_agentgateway_provider.errors import (
    AgentGatewayProviderError,
    ConfigurationError,
    TokenExchangeError,
)
from hermes_agentgateway_provider.redaction import REDACTED

SECRET = "super-secret-client-credential"  # noqa: S105
TOKEN_URL = "https://idp.example.com/oauth2/token"  # noqa: S105


class TestTaxonomy:
    def test_both_errors_share_one_catchable_base(self) -> None:
        """A host should be able to catch this plugin's failures and no others."""
        assert issubclass(ConfigurationError, AgentGatewayProviderError)
        assert issubclass(TokenExchangeError, AgentGatewayProviderError)

    def test_the_two_domains_are_not_interchangeable(self) -> None:
        """A misconfiguration and an IdP failure need different responses."""
        assert not issubclass(ConfigurationError, TokenExchangeError)
        assert not issubclass(TokenExchangeError, ConfigurationError)

    def test_base_is_an_exception(self) -> None:
        assert issubclass(AgentGatewayProviderError, Exception)


class TestTokenExchangeErrorMessage:
    def test_includes_every_supplied_context_field(self) -> None:
        exc = TokenExchangeError(
            "token exchange failed",
            token_url=TOKEN_URL,
            status_code=503,
            attempts=3,
            next_action="check the identity provider is reachable",
            upstream_detail="service unavailable",
        )
        message = str(exc)
        assert "token exchange failed" in message
        assert "503" in message
        assert TOKEN_URL in message
        assert "attempts: 3" in message
        assert "service unavailable" in message
        assert "check the identity provider is reachable" in message

    def test_omits_absent_context_entirely(self) -> None:
        """With nothing but a reason, the message must not show empty fields."""
        message = str(TokenExchangeError("token exchange failed"))
        assert message == "token exchange failed"
        for noise in ("HTTP", "token endpoint", "attempts", "detail", "next"):
            assert noise not in message

    def test_exposes_context_as_attributes_for_programmatic_handling(self) -> None:
        exc = TokenExchangeError(
            "nope", token_url=TOKEN_URL, status_code=401, attempts=1
        )
        assert exc.reason == "nope"
        assert exc.token_url == TOKEN_URL
        assert exc.status_code == 401
        assert exc.attempts == 1

    def test_attributes_default_to_none(self) -> None:
        exc = TokenExchangeError("nope")
        assert exc.token_url is None
        assert exc.status_code is None
        assert exc.attempts is None

    @pytest.mark.parametrize("status", [400, 401, 500])
    def test_status_zero_and_common_codes_are_all_rendered(self, status: int) -> None:
        assert f"HTTP {status}" in str(TokenExchangeError("x", status_code=status))

    def test_status_code_zero_is_still_rendered(self) -> None:
        """Guard against an `if status_code:` truthiness bug."""
        assert "HTTP 0" in str(TokenExchangeError("x", status_code=0))

    def test_zero_attempts_is_still_rendered(self) -> None:
        """Same truthiness trap for a zero attempt count."""
        assert "attempts: 0" in str(TokenExchangeError("x", attempts=0))


class TestSecretsNeverLeak:
    def test_upstream_detail_is_scrubbed_of_the_secret(self) -> None:
        """An IdP echoing the request back must not leak it through our error."""
        exc = TokenExchangeError(
            "token exchange failed",
            upstream_detail=f"invalid_client: client_secret={SECRET}",
            secrets=(SECRET,),
        )
        message = str(exc)
        assert SECRET not in message
        assert REDACTED in message

    def test_scrubbing_handles_multiple_secrets(self) -> None:
        exc = TokenExchangeError(
            "failed",
            upstream_detail=f"{SECRET} and token abc-123",
            secrets=(SECRET, "abc-123"),
        )
        assert SECRET not in str(exc)
        assert "abc-123" not in str(exc)

    def test_none_entries_in_secrets_are_tolerated(self) -> None:
        """An unset optional credential must not break error construction."""
        exc = TokenExchangeError(
            "failed", upstream_detail="plain detail", secrets=(None,)
        )
        assert "plain detail" in str(exc)

    def test_repr_of_the_error_does_not_leak(self) -> None:
        exc = TokenExchangeError(
            "failed", upstream_detail=f"secret={SECRET}", secrets=(SECRET,)
        )
        assert SECRET not in repr(exc)

    def test_configuration_error_message_is_preserved(self) -> None:
        exc = ConfigurationError("AGENTGATEWAY_CLIENT_ID is not set")
        assert "AGENTGATEWAY_CLIENT_ID" in str(exc)
