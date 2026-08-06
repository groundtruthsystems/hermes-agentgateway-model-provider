"""Tests for environment-based configuration loading and validation (FR-2).

Configuration must fail at load, not on the first inference request, and a
non-HTTPS URL must be rejected outright rather than warned about — sending a
client secret or bearer token over plaintext is not a degraded mode.

Every URL here uses a reserved example domain (NFR-8).
"""

from __future__ import annotations

import json

import pytest

from hermes_agentgateway_provider.config import OAuthProviderConfig
from hermes_agentgateway_provider.errors import ConfigurationError
from hermes_agentgateway_provider.redaction import SecretValue

CLIENT_ID = "example-client-id"
CLIENT_SECRET = "example-client-secret"  # noqa: S105
TOKEN_URL = "https://idp.example.com/oauth2/token"  # noqa: S105  (a URL, not a secret)
BASE_URL = "https://gateway.example.com/v1"

REQUIRED = {
    "AGENTGATEWAY_CLIENT_ID": CLIENT_ID,
    "AGENTGATEWAY_CLIENT_SECRET": CLIENT_SECRET,
    "AGENTGATEWAY_TOKEN_URL": TOKEN_URL,
    "AGENTGATEWAY_BASE_URL": BASE_URL,
}


def env(**overrides: str) -> dict[str, str]:
    """Return a valid environment with the given overrides applied."""
    return {**REQUIRED, **overrides}


class TestRequiredValues:
    def test_loads_a_complete_environment(self) -> None:
        cfg = OAuthProviderConfig.from_env(env())
        assert cfg.client_id == CLIENT_ID
        assert cfg.client_secret.reveal() == CLIENT_SECRET
        assert cfg.token_url == TOKEN_URL
        assert cfg.base_url == BASE_URL

    def test_secret_is_wrapped_not_stored_bare(self) -> None:
        cfg = OAuthProviderConfig.from_env(env())
        assert isinstance(cfg.client_secret, SecretValue)

    @pytest.mark.parametrize("missing", sorted(REQUIRED))
    def test_each_missing_required_variable_is_rejected(self, missing: str) -> None:
        broken = env()
        del broken[missing]
        with pytest.raises(ConfigurationError) as exc:
            OAuthProviderConfig.from_env(broken)
        # The operator must be told which variable to set.
        assert missing in str(exc.value)

    @pytest.mark.parametrize("blank", ["", "   "])
    @pytest.mark.parametrize("name", sorted(REQUIRED))
    def test_blank_required_values_are_rejected(self, name: str, blank: str) -> None:
        """A variable set to empty is a misconfiguration, not an absent value."""
        with pytest.raises(ConfigurationError) as exc:
            OAuthProviderConfig.from_env(env(**{name: blank}))
        assert name in str(exc.value)

    def test_values_are_stripped_of_surrounding_whitespace(self) -> None:
        cfg = OAuthProviderConfig.from_env(
            env(AGENTGATEWAY_CLIENT_ID=f"  {CLIENT_ID} ")
        )
        assert cfg.client_id == CLIENT_ID

    def test_error_never_contains_the_secret(self) -> None:
        """A validation error must not disclose a credential it did receive."""
        with pytest.raises(ConfigurationError) as exc:
            OAuthProviderConfig.from_env(
                env(AGENTGATEWAY_TOKEN_URL="http://x.example")  # noqa: S106
            )
        assert CLIENT_SECRET not in str(exc.value)


class TestHttpsEnforcement:
    @pytest.mark.parametrize(
        "bad_url",
        [
            "http://idp.example.com/oauth2/token",
            "ftp://idp.example.com/token",
            "idp.example.com/token",
        ],
    )
    def test_non_https_token_url_is_rejected(self, bad_url: str) -> None:
        """The token request carries the client secret, so plaintext is fatal."""
        with pytest.raises(ConfigurationError) as exc:
            OAuthProviderConfig.from_env(env(AGENTGATEWAY_TOKEN_URL=bad_url))
        message = str(exc.value)
        assert "AGENTGATEWAY_TOKEN_URL" in message
        assert "HTTPS" in message.upper()

    def test_non_https_base_url_is_rejected(self) -> None:
        """The bearer token rides on every gateway request."""
        with pytest.raises(ConfigurationError) as exc:
            OAuthProviderConfig.from_env(
                env(AGENTGATEWAY_BASE_URL="http://gateway.example.com/v1")
            )
        assert "AGENTGATEWAY_BASE_URL" in str(exc.value)

    @pytest.mark.parametrize(
        "loopback",
        [
            "http://localhost:8080/realms/agency/protocol/openid-connect/token",
            "http://127.0.0.1:8080/token",
            "http://127.0.0.2:8080/token",
            "http://[::1]:8080/token",
            "http://LOCALHOST:8080/token",
        ],
    )
    def test_plain_http_is_allowed_for_loopback(self, loopback: str) -> None:
        """Local dev stacks are plain HTTP over loopback.

        That traffic never reaches a network, so it cannot be intercepted on one.
        Refusing it blocked the provider from being usable in development while
        buying no real security.
        """
        cfg = OAuthProviderConfig.from_env(
            env(
                AGENTGATEWAY_TOKEN_URL=loopback,
                AGENTGATEWAY_BASE_URL="http://localhost:4000",
            )
        )
        assert cfg.token_url == loopback

    @pytest.mark.parametrize(
        "not_loopback",
        [
            "http://192.168.1.10:8080/token",
            "http://10.0.0.5/token",
            "http://idp.example.com/token",
            "http://localhost.example.com/token",
            "http://notlocalhost/token",
        ],
    )
    def test_plain_http_is_still_rejected_for_every_other_host(
        self, not_loopback: str
    ) -> None:
        """The carve-out is loopback only — a LAN address is still a network."""
        with pytest.raises(ConfigurationError) as exc:
            OAuthProviderConfig.from_env(env(AGENTGATEWAY_TOKEN_URL=not_loopback))
        assert "HTTPS" in str(exc.value).upper()

    def test_https_urls_are_accepted(self) -> None:
        cfg = OAuthProviderConfig.from_env(env())
        assert cfg.token_url.startswith("https://")
        assert cfg.base_url.startswith("https://")

    def test_uppercase_scheme_is_accepted(self) -> None:
        """URL schemes are case-insensitive per RFC 3986."""
        cfg = OAuthProviderConfig.from_env(
            env(AGENTGATEWAY_TOKEN_URL="HTTPS://idp.example.com/oauth2/token")  # noqa: S106
        )
        assert cfg.token_url.lower().startswith("https://")


class TestOptionalValues:
    def test_defaults_match_the_specified_contract(self) -> None:
        cfg = OAuthProviderConfig.from_env(env())
        assert cfg.refresh_buffer == 60.0
        assert cfg.timeout == 30.0
        assert cfg.max_retries == 3
        assert cfg.default_expiry == 300.0

    def test_optional_values_are_read_from_the_environment(self) -> None:
        cfg = OAuthProviderConfig.from_env(
            env(
                AGENTGATEWAY_REFRESH_BUFFER="90",
                AGENTGATEWAY_TOKEN_TIMEOUT="15.5",  # noqa: S106  (a timeout, not a secret)
                AGENTGATEWAY_MAX_RETRIES="5",
                AGENTGATEWAY_DEFAULT_EXPIRY="120",
            )
        )
        assert cfg.refresh_buffer == 90.0
        assert cfg.timeout == 15.5
        assert cfg.max_retries == 5
        assert cfg.default_expiry == 120.0

    @pytest.mark.parametrize(
        "name",
        [
            "AGENTGATEWAY_REFRESH_BUFFER",
            "AGENTGATEWAY_TOKEN_TIMEOUT",
            "AGENTGATEWAY_MAX_RETRIES",
            "AGENTGATEWAY_DEFAULT_EXPIRY",
        ],
    )
    def test_non_numeric_optional_values_are_rejected(self, name: str) -> None:
        with pytest.raises(ConfigurationError) as exc:
            OAuthProviderConfig.from_env(env(**{name: "not-a-number"}))
        assert name in str(exc.value)

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("AGENTGATEWAY_REFRESH_BUFFER", "-1"),
            ("AGENTGATEWAY_TOKEN_TIMEOUT", "0"),
            ("AGENTGATEWAY_TOKEN_TIMEOUT", "-5"),
            ("AGENTGATEWAY_DEFAULT_EXPIRY", "0"),
        ],
    )
    def test_non_positive_values_are_rejected(self, name: str, value: str) -> None:
        with pytest.raises(ConfigurationError) as exc:
            OAuthProviderConfig.from_env(env(**{name: value}))
        assert name in str(exc.value)

    def test_zero_refresh_buffer_is_allowed(self) -> None:
        """Zero disables proactive refresh; it is unwise but not invalid."""
        cfg = OAuthProviderConfig.from_env(env(AGENTGATEWAY_REFRESH_BUFFER="0"))
        assert cfg.refresh_buffer == 0.0

    def test_negative_retries_are_rejected(self) -> None:
        with pytest.raises(ConfigurationError):
            OAuthProviderConfig.from_env(env(AGENTGATEWAY_MAX_RETRIES="-1"))

    def test_zero_retries_is_allowed(self) -> None:
        """Zero means "try once, do not retry" — a legitimate choice."""
        cfg = OAuthProviderConfig.from_env(env(AGENTGATEWAY_MAX_RETRIES="0"))
        assert cfg.max_retries == 0


class TestReprSafety:
    def test_config_repr_does_not_leak_the_secret(self) -> None:
        """The config object is the most likely thing to be logged wholesale."""
        cfg = OAuthProviderConfig.from_env(env())
        assert CLIENT_SECRET not in repr(cfg)

    def test_config_repr_still_shows_non_secret_fields(self) -> None:
        """Redaction must not make the object useless for debugging."""
        assert TOKEN_URL in repr(OAuthProviderConfig.from_env(env()))


class TestEnvironmentSource:
    def test_reads_os_environ_when_no_mapping_is_given(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for key, value in REQUIRED.items():
            monkeypatch.setenv(key, value)
        assert OAuthProviderConfig.from_env().client_id == CLIENT_ID


class TestExtraHeaders:
    """Operator-configurable headers sent alongside the bearer token.

    Motivated by a live finding: a tenant-scoped agentgateway answers
    `403 authorization failed` when a routing header is absent, even though the
    access token itself is valid. Kept generic rather than hardcoding any vendor's
    header name.
    """

    def test_defaults_to_no_extra_headers(self) -> None:
        assert dict(OAuthProviderConfig.from_env(env()).extra_headers) == {}

    def test_parses_a_json_object(self) -> None:
        cfg = OAuthProviderConfig.from_env(
            env(AGENTGATEWAY_EXTRA_HEADERS='{"x-org": "2"}')
        )
        assert dict(cfg.extra_headers) == {"x-org": "2"}

    def test_parses_multiple_headers(self) -> None:
        cfg = OAuthProviderConfig.from_env(
            env(AGENTGATEWAY_EXTRA_HEADERS='{"x-org": "2", "x-tenant": "acme"}')
        )
        assert dict(cfg.extra_headers) == {"x-org": "2", "x-tenant": "acme"}

    @pytest.mark.parametrize("blank", ["", "   "])
    def test_blank_is_treated_as_absent(self, blank: str) -> None:
        cfg = OAuthProviderConfig.from_env(env(AGENTGATEWAY_EXTRA_HEADERS=blank))
        assert dict(cfg.extra_headers) == {}

    def test_invalid_json_is_rejected(self) -> None:
        with pytest.raises(ConfigurationError) as exc:
            OAuthProviderConfig.from_env(env(AGENTGATEWAY_EXTRA_HEADERS="x-org: 2"))
        assert "AGENTGATEWAY_EXTRA_HEADERS" in str(exc.value)

    @pytest.mark.parametrize("not_object", ['["x-org"]', '"x-org"', "42"])
    def test_non_object_json_is_rejected(self, not_object: str) -> None:
        with pytest.raises(ConfigurationError) as exc:
            OAuthProviderConfig.from_env(env(AGENTGATEWAY_EXTRA_HEADERS=not_object))
        assert "object" in str(exc.value)

    @pytest.mark.parametrize("bad", ['{"x-org": 2}', '{"1": {"a": "b"}}'])
    def test_non_string_values_are_rejected(self, bad: str) -> None:
        with pytest.raises(ConfigurationError):
            OAuthProviderConfig.from_env(env(AGENTGATEWAY_EXTRA_HEADERS=bad))

    @pytest.mark.parametrize("key", ["Authorization", "authorization", "AUTHORIZATION"])
    def test_authorization_cannot_be_overridden(self, key: str) -> None:
        """The provider owns that header; letting config set it would break auth."""
        with pytest.raises(ConfigurationError) as exc:
            OAuthProviderConfig.from_env(
                env(AGENTGATEWAY_EXTRA_HEADERS=json.dumps({key: "Bearer nope"}))
            )
        assert key in str(exc.value)

    def test_headers_mapping_is_read_only(self) -> None:
        """Frozen config should not hand out a mutable mapping."""
        cfg = OAuthProviderConfig.from_env(
            env(AGENTGATEWAY_EXTRA_HEADERS='{"x-org": "2"}')
        )
        with pytest.raises(TypeError):
            cfg.extra_headers["x-org"] = "3"  # type: ignore[index]


class TestModelList:
    """AGENTGATEWAY_MODELS — concrete model ids for wildcard-routing gateways.

    A gateway that routes by prefix advertises ids like `bedrock/*`, which are not
    callable. This lets an operator publish what their gateway actually serves.
    """

    def test_defaults_to_empty(self) -> None:
        assert OAuthProviderConfig.from_env(env()).models == ()

    def test_parses_a_comma_separated_list(self) -> None:
        cfg = OAuthProviderConfig.from_env(
            env(AGENTGATEWAY_MODELS="custom/biglambda,gemini/gemini-flash-lite-latest")
        )
        assert cfg.models == ("custom/biglambda", "gemini/gemini-flash-lite-latest")

    def test_strips_whitespace_around_entries(self) -> None:
        cfg = OAuthProviderConfig.from_env(
            env(AGENTGATEWAY_MODELS="  custom/a ,  custom/b  ")
        )
        assert cfg.models == ("custom/a", "custom/b")

    def test_ignores_empty_entries_from_trailing_commas(self) -> None:
        cfg = OAuthProviderConfig.from_env(
            env(AGENTGATEWAY_MODELS="custom/a,,custom/b,")
        )
        assert cfg.models == ("custom/a", "custom/b")

    def test_preserves_order_and_drops_duplicates(self) -> None:
        """First entry wins — it tends to be the one an operator reaches for."""
        cfg = OAuthProviderConfig.from_env(
            env(AGENTGATEWAY_MODELS="custom/b,custom/a,custom/b")
        )
        assert cfg.models == ("custom/b", "custom/a")

    @pytest.mark.parametrize("blank", ["", "   ", ",", " , "])
    def test_blank_values_yield_no_models(self, blank: str) -> None:
        assert OAuthProviderConfig.from_env(env(AGENTGATEWAY_MODELS=blank)).models == ()

    def test_a_single_model_works(self) -> None:
        cfg = OAuthProviderConfig.from_env(env(AGENTGATEWAY_MODELS="custom/only"))
        assert cfg.models == ("custom/only",)
