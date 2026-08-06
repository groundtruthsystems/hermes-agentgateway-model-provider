"""Tests for the provider profile, token injection and catalog (FR-1, FR-9-FR-11).

The injection assertion here is the behavioural counterpart to
``test_seam_extra_headers.py``: that file proves the *SDK* honours a per-request
``extra_headers`` override, and this one proves the *plugin* produces it.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest
import respx

from hermes_agentgateway_provider.errors import ConfigurationError
from hermes_agentgateway_provider.tokens import ClientCredentialsTokenSource

from . import hermes_stub
from .conftest import (
    BASE_URL,
    CLIENT_SECRET,
    OPAQUE_TOKEN,
    TOKEN_URL,
    FakeClock,
    RecordingSleep,
    make_config,
)


@pytest.fixture
def registry() -> Iterator[hermes_stub.Registry]:
    """Install the Hermes stub for the duration of a test."""
    reg = hermes_stub.install()
    yield reg
    hermes_stub.uninstall()


def build_profile(
    _registry: hermes_stub.Registry,
    clock: FakeClock,
    sleeper: RecordingSleep,
    **config_overrides: object,
) -> Any:
    """Import the profile module against the stub and build a profile."""
    from hermes_agentgateway_provider import profile as profile_module

    config = make_config(**config_overrides)
    source = ClientCredentialsTokenSource(config, time_fn=clock, sleep_fn=sleeper)
    return profile_module.build_profile(source, base_url=config.base_url)


REQUIRED_ENV = (
    "AGENTGATEWAY_CLIENT_ID",
    "AGENTGATEWAY_CLIENT_SECRET",
    "AGENTGATEWAY_TOKEN_URL",
    "AGENTGATEWAY_BASE_URL",
)


def ok_token_route(token: str = OPAQUE_TOKEN, expires_in: int = 3600) -> respx.Route:
    """Stub a successful token response."""
    return respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(
            200, json={"access_token": token, "expires_in": expires_in}
        )
    )


class TestProfileIdentity:
    def test_declares_the_documented_name_and_aliases(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        profile = build_profile(registry, clock, sleeper)
        assert profile.name == "agentgateway"
        assert "agentgateway-oauth" in profile.aliases
        assert "agw" in profile.aliases

    def test_uses_the_chat_completions_api_mode(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        assert build_profile(registry, clock, sleeper).api_mode == "chat_completions"

    def test_advertises_the_secret_and_base_url_env_vars(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """Hermes credential resolution, doctor, and the wizard read env_vars.

        The trailing ``*_BASE_URL`` entry is the documented user override slot.
        """
        env_vars = build_profile(registry, clock, sleeper).env_vars
        assert env_vars[0] == "AGENTGATEWAY_CLIENT_SECRET"
        assert env_vars[-1] == "AGENTGATEWAY_BASE_URL"

    def test_carries_the_configured_base_url(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        assert build_profile(registry, clock, sleeper).base_url == BASE_URL

    def test_repr_does_not_leak_the_secret(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        assert CLIENT_SECRET not in repr(build_profile(registry, clock, sleeper))


class TestTokenInjection:
    @respx.mock
    def test_returns_the_bearer_token_as_a_per_request_extra_header(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """FR-9. The transport merges top-level kwargs into create() kwargs."""
        ok_token_route()
        profile = build_profile(registry, clock, sleeper)

        extra_body, top_level = profile.build_api_kwargs_extras()

        assert extra_body == {}
        assert top_level == {
            "extra_headers": {"Authorization": f"Bearer {OPAQUE_TOKEN}"}
        }

    @respx.mock
    def test_reads_the_current_token_on_every_call(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """A refreshed token must appear on the next request, not the next restart."""
        respx.post(TOKEN_URL).mock(
            side_effect=[
                httpx.Response(200, json={"access_token": "first", "expires_in": 100}),
                httpx.Response(200, json={"access_token": "second", "expires_in": 100}),
            ]
        )
        profile = build_profile(registry, clock, sleeper, refresh_buffer=0.0)

        first = profile.build_api_kwargs_extras()[1]["extra_headers"]["Authorization"]
        clock.advance(101)
        second = profile.build_api_kwargs_extras()[1]["extra_headers"]["Authorization"]

        assert first == "Bearer first"
        assert second == "Bearer second"

    @respx.mock
    def test_tolerates_the_context_kwargs_the_transport_passes(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """The transport passes several kwargs; unknown ones must not break us."""
        ok_token_route()
        profile = build_profile(registry, clock, sleeper)

        _, top_level = profile.build_api_kwargs_extras(
            reasoning_config=None,
            supports_reasoning=False,
            qwen_session_metadata=None,
            model="some-model",
            base_url=BASE_URL,
            ollama_num_ctx=None,
            session_id="abc",
        )
        assert "extra_headers" in top_level

    @respx.mock
    def test_default_headers_also_carry_the_credential(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """Secondary path: Hermes' auxiliary client reads this and skips the hook.

        Without it, auxiliary tasks (title generation, compression, vision, ...) went
        out with no Authorization header and the gateway answered 403.
        """
        ok_token_route()
        profile = build_profile(registry, clock, sleeper)
        assert profile.default_headers["Authorization"] == f"Bearer {OPAQUE_TOKEN}"

    @respx.mock
    def test_default_headers_resolve_the_current_token_on_each_access(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """Read at client-construction time, so a refreshed token is picked up."""
        respx.post(TOKEN_URL).mock(
            side_effect=[
                httpx.Response(200, json={"access_token": "first", "expires_in": 100}),
                httpx.Response(200, json={"access_token": "second", "expires_in": 100}),
            ]
        )
        profile = build_profile(registry, clock, sleeper, refresh_buffer=0.0)
        assert profile.default_headers["Authorization"] == "Bearer first"
        clock.advance(101)
        assert profile.default_headers["Authorization"] == "Bearer second"

    @respx.mock
    def test_default_headers_include_configured_extra_headers(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        ok_token_route()
        profile = build_profile(registry, clock, sleeper, extra_headers={"x-org": "2"})
        headers = profile.default_headers
        assert headers["x-org"] == "2"
        assert headers["Authorization"] == f"Bearer {OPAQUE_TOKEN}"

    @respx.mock
    def test_default_headers_never_raise_when_the_credential_is_unavailable(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """This is read from many places in the host, including during startup.

        An exception escaping an attribute read would break the host in
        unpredictable ways, so it degrades to whatever headers it can supply.
        """
        respx.post(TOKEN_URL).mock(return_value=httpx.Response(401, text="nope"))
        profile = build_profile(
            registry, clock, sleeper, extra_headers={"x-org": "2"}, max_retries=0
        )
        headers = profile.default_headers
        assert headers == {"x-org": "2"}
        assert "Authorization" not in headers

    @pytest.mark.usefixtures("registry")
    def test_default_headers_are_safe_before_the_token_source_is_attached(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The dataclass __init__ assigns this attribute before we set the source."""
        for name in REQUIRED_ENV:
            monkeypatch.delenv(name, raising=False)

        from hermes_agentgateway_provider import register

        # register() must not explode, and the property must be readable.
        assert register().default_headers == {}

    @pytest.mark.usefixtures("registry")
    def test_default_headers_readable_before_init_completes(self) -> None:
        """Covers the guard for the window inside the dataclass __init__.

        `super().__init__()` assigns `default_headers` before `_token_source` is
        attached, so the getter must tolerate the source being absent. Constructed
        via `object.__new__` to reproduce that state deterministically.
        """
        from hermes_agentgateway_provider.profile import AgentGatewayOAuthProfile

        bare = object.__new__(AgentGatewayOAuthProfile)
        bare._static_headers = {"X-Static": "kept"}
        assert bare.default_headers == {"X-Static": "kept"}

    @respx.mock
    @pytest.mark.usefixtures("registry")
    def test_static_headers_passed_at_build_time_are_preserved(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """The setter absorbs the dataclass assignment without losing the value."""
        ok_token_route()
        from hermes_agentgateway_provider import profile as profile_module

        config = make_config()
        source = ClientCredentialsTokenSource(config, time_fn=clock, sleep_fn=sleeper)
        p = profile_module.AgentGatewayOAuthProfile(
            source, name="agentgateway", default_headers={"X-Static": "kept"}
        )
        assert p.default_headers["X-Static"] == "kept"
        assert p.default_headers["Authorization"] == f"Bearer {OPAQUE_TOKEN}"

    @respx.mock
    def test_per_request_headers_remain_the_primary_mechanism(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """default_headers is a fallback for the auxiliary path, not a replacement."""
        ok_token_route()
        profile = build_profile(registry, clock, sleeper)
        _, top_level = profile.build_api_kwargs_extras()
        assert top_level["extra_headers"]["Authorization"] == f"Bearer {OPAQUE_TOKEN}"


class TestConfiguredExtraHeaders:
    """Operator headers must reach BOTH the inference and catalog requests.

    A tenant-scoped gateway returns 403 without its routing header even when the
    token is valid, so missing them on either path makes the provider unusable.
    """

    @respx.mock
    def test_extra_headers_accompany_the_bearer_token(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        ok_token_route()
        profile = build_profile(registry, clock, sleeper, extra_headers={"x-org": "2"})
        _, top_level = profile.build_api_kwargs_extras()
        assert top_level["extra_headers"] == {
            "x-org": "2",
            "Authorization": f"Bearer {OPAQUE_TOKEN}",
        }

    @respx.mock
    def test_configured_headers_cannot_displace_authorization(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """Belt and braces: config rejects it, and the merge order wins anyway."""
        ok_token_route()
        profile = build_profile(
            registry, clock, sleeper, extra_headers={"Authorization": "Bearer wrong"}
        )
        _, top_level = profile.build_api_kwargs_extras()
        assert top_level["extra_headers"]["Authorization"] == f"Bearer {OPAQUE_TOKEN}"

    @respx.mock
    def test_extra_headers_are_sent_on_the_catalog_request(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        ok_token_route()
        catalog = respx.get(f"{BASE_URL}/models").mock(
            return_value=httpx.Response(200, json={"data": [{"id": "m"}]})
        )
        profile = build_profile(registry, clock, sleeper, extra_headers={"x-org": "2"})
        assert profile.fetch_models() == ["m"]
        assert catalog.calls.last.request.headers["x-org"] == "2"


class TestOverrideCollisionGuard:
    @respx.mock
    @pytest.mark.parametrize("key", ["extra_headers", "Authorization", "authorization"])
    def test_raises_when_an_override_would_replace_authorization(
        self,
        registry: hermes_stub.Registry,
        clock: FakeClock,
        sleeper: RecordingSleep,
        key: str,
    ) -> None:
        """FR-10. Sending an unauthenticated request is worse than failing."""
        ok_token_route()
        profile = build_profile(registry, clock, sleeper)

        with pytest.raises(ConfigurationError) as exc:
            profile.build_api_kwargs_extras(request_overrides={key: {"x": "y"}})
        assert key in str(exc.value)

    @respx.mock
    def test_unrelated_overrides_are_allowed(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        ok_token_route()
        profile = build_profile(registry, clock, sleeper)
        _, top_level = profile.build_api_kwargs_extras(
            request_overrides={"temperature": 0.5}
        )
        assert "extra_headers" in top_level

    @respx.mock
    def test_a_non_mapping_override_is_ignored(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """Defensive: the host controls this value, so do not assume a dict."""
        ok_token_route()
        profile = build_profile(registry, clock, sleeper)
        _, top_level = profile.build_api_kwargs_extras(request_overrides="nonsense")
        assert "extra_headers" in top_level


class TestFetchModels:
    @respx.mock
    def test_authenticates_the_catalog_request_with_the_bearer_token(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """FR-11. The base implementation would send the api_key placeholder."""
        ok_token_route()
        catalog = respx.get(f"{BASE_URL}/models").mock(
            return_value=httpx.Response(
                200, json={"data": [{"id": "model-a"}, {"id": "model-b"}]}
            )
        )
        profile = build_profile(registry, clock, sleeper)

        assert profile.fetch_models() == ["model-a", "model-b"]
        assert (
            catalog.calls.last.request.headers["authorization"]
            == f"Bearer {OPAQUE_TOKEN}"
        )

    @respx.mock
    def test_accepts_a_bare_list_payload(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        ok_token_route()
        respx.get(f"{BASE_URL}/models").mock(
            return_value=httpx.Response(200, json=[{"id": "model-a"}])
        )
        assert build_profile(registry, clock, sleeper).fetch_models() == ["model-a"]

    @respx.mock
    def test_returns_none_on_an_error_so_the_caller_falls_back(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        ok_token_route()
        respx.get(f"{BASE_URL}/models").mock(return_value=httpx.Response(500))
        assert build_profile(registry, clock, sleeper).fetch_models() is None

    @respx.mock
    def test_returns_none_when_the_catalog_is_unreachable(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        ok_token_route()
        respx.get(f"{BASE_URL}/models").mock(side_effect=httpx.ConnectError("down"))
        assert build_profile(registry, clock, sleeper).fetch_models() is None

    @respx.mock
    def test_returns_none_when_a_token_cannot_be_obtained(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """A catalog fetch must never break startup; the picker just falls back."""
        respx.post(TOKEN_URL).mock(return_value=httpx.Response(401, text="nope"))
        profile = build_profile(registry, clock, sleeper, max_retries=0)
        assert profile.fetch_models() is None

    @respx.mock
    def test_returns_none_on_a_malformed_catalog_body(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        ok_token_route()
        respx.get(f"{BASE_URL}/models").mock(
            return_value=httpx.Response(200, content=b"not json")
        )
        assert build_profile(registry, clock, sleeper).fetch_models() is None

    @respx.mock
    def test_skips_entries_without_an_id(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        ok_token_route()
        respx.get(f"{BASE_URL}/models").mock(
            return_value=httpx.Response(
                200, json={"data": [{"id": "ok"}, {"no_id": 1}, "junk"]}
            )
        )
        assert build_profile(registry, clock, sleeper).fetch_models() == ["ok"]

    @respx.mock
    def test_returns_none_when_no_base_url_can_be_resolved(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """With nowhere to ask, report no catalog rather than building a bad URL."""
        profile = build_profile(registry, clock, sleeper)
        profile.base_url = ""
        assert profile.fetch_models() is None

    @respx.mock
    def test_returns_none_when_the_data_field_is_not_a_list(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """A gateway returning an unexpected shape must not raise into startup."""
        ok_token_route()
        respx.get(f"{BASE_URL}/models").mock(
            return_value=httpx.Response(200, json={"data": "not-a-list"})
        )
        assert build_profile(registry, clock, sleeper).fetch_models() is None

    @respx.mock
    def test_honours_an_explicit_base_url_override(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        ok_token_route()
        other = respx.get("https://other.example.com/v1/models").mock(
            return_value=httpx.Response(200, json={"data": [{"id": "z"}]})
        )
        profile = build_profile(registry, clock, sleeper)
        assert profile.fetch_models(base_url="https://other.example.com/v1") == ["z"]
        assert other.called


class TestModelDiscovery:
    """fetch_models merges configured ids with the live catalog, minus wildcards.

    Motivated by a live finding: the gateway advertises only `bedrock/*`,
    `gemini/*`, `custom/*`, none of which is a callable model id.
    """

    @respx.mock
    def test_wildcards_are_filtered_out_of_the_live_catalog(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """Showing an uncallable id in a picker is worse than showing nothing."""
        ok_token_route()
        respx.get(f"{BASE_URL}/models").mock(
            return_value=httpx.Response(
                200,
                json={"data": [{"id": "bedrock/*"}, {"id": "real-model"}, {"id": "*"}]},
            )
        )
        profile = build_profile(registry, clock, sleeper)
        assert profile.fetch_models() == ["real-model"]

    @respx.mock
    def test_configured_models_come_first_then_live_entries(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        ok_token_route()
        respx.get(f"{BASE_URL}/models").mock(
            return_value=httpx.Response(200, json={"data": [{"id": "live-one"}]})
        )
        profile = build_profile(
            registry, clock, sleeper, models=("custom/mine", "custom/other")
        )
        assert profile.fetch_models() == ["custom/mine", "custom/other", "live-one"]

    @respx.mock
    def test_a_model_in_both_places_is_not_duplicated(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        ok_token_route()
        respx.get(f"{BASE_URL}/models").mock(
            return_value=httpx.Response(200, json={"data": [{"id": "shared"}]})
        )
        profile = build_profile(registry, clock, sleeper, models=("shared",))
        assert profile.fetch_models() == ["shared"]

    @respx.mock
    def test_configured_models_survive_a_catalog_failure(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """The whole point of a fallback: the gateway being down must not hide them."""
        ok_token_route()
        respx.get(f"{BASE_URL}/models").mock(return_value=httpx.Response(503))
        profile = build_profile(registry, clock, sleeper, models=("custom/mine",))
        assert profile.fetch_models() == ["custom/mine"]

    @respx.mock
    def test_configured_models_survive_a_token_failure(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """No token means no catalog, but the configured list is still valid."""
        respx.post(TOKEN_URL).mock(return_value=httpx.Response(401, text="nope"))
        profile = build_profile(
            registry, clock, sleeper, models=("custom/mine",), max_retries=0
        )
        assert profile.fetch_models() == ["custom/mine"]

    @respx.mock
    def test_returns_none_when_a_wildcard_only_catalog_and_no_configuration(
        self, registry: hermes_stub.Registry, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """Exactly the state before this feature: nothing usable to offer."""
        ok_token_route()
        respx.get(f"{BASE_URL}/models").mock(
            return_value=httpx.Response(
                200, json={"data": [{"id": "bedrock/*"}, {"id": "custom/*"}]}
            )
        )
        assert build_profile(registry, clock, sleeper).fetch_models() is None

    @respx.mock
    @pytest.mark.usefixtures("registry")
    def test_registration_publishes_configured_models_as_fallback(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Best-effort: helps when the environment is already present at load."""
        for name, value in (
            ("AGENTGATEWAY_CLIENT_ID", "example-client-id"),
            ("AGENTGATEWAY_CLIENT_SECRET", CLIENT_SECRET),
            ("AGENTGATEWAY_TOKEN_URL", TOKEN_URL),
            ("AGENTGATEWAY_BASE_URL", BASE_URL),
            ("AGENTGATEWAY_MODELS", "custom/a,custom/b"),
        ):
            monkeypatch.setenv(name, value)

        from hermes_agentgateway_provider import register

        assert register().fallback_models == ("custom/a", "custom/b")


class TestLazyModelResolution:
    """Model resolution on the deferred-configuration path."""

    @pytest.mark.usefixtures("registry")
    def test_fetch_models_returns_none_when_unconfigured_rather_than_raising(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A picker refresh must never explode on a misconfigured provider."""
        for name in REQUIRED_ENV:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv("AGENTGATEWAY_MODELS", raising=False)

        from hermes_agentgateway_provider import register

        profile = register()
        assert profile.fetch_models() is None

    @pytest.mark.usefixtures("registry")
    def test_lazy_source_exposes_configured_models_after_env_arrives(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Mirrors Hermes' real ordering: register first, .env second."""
        for name in REQUIRED_ENV:
            monkeypatch.delenv(name, raising=False)

        from hermes_agentgateway_provider.profile import LazyTokenSource

        source = LazyTokenSource()

        monkeypatch.setenv("AGENTGATEWAY_CLIENT_ID", "example-client-id")
        monkeypatch.setenv("AGENTGATEWAY_CLIENT_SECRET", CLIENT_SECRET)
        monkeypatch.setenv("AGENTGATEWAY_TOKEN_URL", TOKEN_URL)
        monkeypatch.setenv("AGENTGATEWAY_BASE_URL", BASE_URL)
        monkeypatch.setenv("AGENTGATEWAY_MODELS", "custom/x,custom/y")

        assert source.models() == ("custom/x", "custom/y")


class TestRegistration:
    def test_importing_the_package_registers_exactly_one_profile(
        self, registry: hermes_stub.Registry, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """FR-1. Registration is the only import-time side effect."""
        monkeypatch.setenv("AGENTGATEWAY_CLIENT_ID", "example-client-id")
        monkeypatch.setenv("AGENTGATEWAY_CLIENT_SECRET", CLIENT_SECRET)
        monkeypatch.setenv("AGENTGATEWAY_TOKEN_URL", TOKEN_URL)
        monkeypatch.setenv("AGENTGATEWAY_BASE_URL", BASE_URL)

        from hermes_agentgateway_provider import register

        register()

        assert len(registry.registered) == 1
        assert registry.registered[0].name == "agentgateway"

    def test_registering_outside_hermes_explains_itself(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Outside the host, a bare ModuleNotFoundError reads as a packaging bug.

        Deliberately does NOT use the `registry` fixture, so the Hermes stub is
        absent — the situation an operator hits when they pip-install the package
        and call the entry point outside Hermes Agent.
        """
        import sys

        hermes_stub.uninstall()
        monkeypatch.setitem(sys.modules, "providers", None)

        import hermes_agentgateway_provider

        with pytest.raises(ConfigurationError) as exc:
            hermes_agentgateway_provider.register()
        message = str(exc.value)
        assert "Hermes Agent" in message
        assert "host process" in message

    def test_registration_succeeds_even_with_no_configuration(
        self, registry: hermes_stub.Registry, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Registration must NOT validate configuration.

        Hermes runs provider discovery before `$HERMES_HOME/.env` is loaded, so
        validating here made a correctly-configured provider disappear entirely —
        `_import_plugin_dir` catches the error and drops the plugin. Verified against
        Hermes Agent v0.20.0. Registering unconditionally is what lets `.env` work.
        """
        for name in REQUIRED_ENV:
            monkeypatch.delenv(name, raising=False)

        from hermes_agentgateway_provider import register

        profile = register()
        assert profile.name == "agentgateway"
        assert len(registry.registered) == 1

    @pytest.mark.usefixtures("registry")
    def test_misconfiguration_surfaces_on_first_use(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Deferred, not discarded: the same error, raised at the first request."""
        for name in REQUIRED_ENV:
            monkeypatch.delenv(name, raising=False)

        from hermes_agentgateway_provider import register

        profile = register()
        with pytest.raises(ConfigurationError) as exc:
            profile.build_api_kwargs_extras()
        assert "AGENTGATEWAY_CLIENT_ID" in str(exc.value)

    @pytest.mark.usefixtures("registry")
    def test_configuration_is_read_at_first_use_not_at_registration(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Config set *after* registration must still be picked up.

        This is the exact ordering Hermes produces: discovery first, `.env` second.
        """
        for name in REQUIRED_ENV:
            monkeypatch.delenv(name, raising=False)

        from hermes_agentgateway_provider import register

        profile = register()  # nothing configured yet

        # Now the environment arrives, as loading .env would provide it.
        monkeypatch.setenv("AGENTGATEWAY_CLIENT_ID", "example-client-id")
        monkeypatch.setenv("AGENTGATEWAY_CLIENT_SECRET", CLIENT_SECRET)
        monkeypatch.setenv("AGENTGATEWAY_TOKEN_URL", TOKEN_URL)
        monkeypatch.setenv("AGENTGATEWAY_BASE_URL", BASE_URL)

        with respx.mock:
            ok_token_route()
            _, top_level = profile.build_api_kwargs_extras()

        assert top_level["extra_headers"]["Authorization"] == f"Bearer {OPAQUE_TOKEN}"

    @pytest.mark.usefixtures("registry")
    def test_double_checked_lock_does_not_configure_twice(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Cover the second check of the double-checked lock deterministically.

        A real thread race cannot be scheduled reliably, so this simulates the
        losing thread: the delegate appears while the lock is being acquired, and the
        second check must return it rather than building another one.
        """
        for name, value in (
            ("AGENTGATEWAY_CLIENT_ID", "example-client-id"),
            ("AGENTGATEWAY_CLIENT_SECRET", CLIENT_SECRET),
            ("AGENTGATEWAY_TOKEN_URL", TOKEN_URL),
            ("AGENTGATEWAY_BASE_URL", BASE_URL),
        ):
            monkeypatch.setenv(name, value)

        from hermes_agentgateway_provider.profile import LazyTokenSource

        source = LazyTokenSource()
        already_built = ClientCredentialsTokenSource(make_config())

        class WinnerFinishesFirst:
            """A lock that populates the delegate as it is acquired."""

            def __enter__(self) -> None:
                source._delegate = already_built

            def __exit__(self, *_exc: object) -> None:
                return None

        monkeypatch.setattr(source, "_lock", WinnerFinishesFirst())
        assert source._ensure() is already_built

    @pytest.mark.usefixtures("registry")
    def test_configuration_is_loaded_only_once(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The deferred load is cached, so it is not re-parsed per request."""
        monkeypatch.setenv("AGENTGATEWAY_CLIENT_ID", "example-client-id")
        monkeypatch.setenv("AGENTGATEWAY_CLIENT_SECRET", CLIENT_SECRET)
        monkeypatch.setenv("AGENTGATEWAY_TOKEN_URL", TOKEN_URL)
        monkeypatch.setenv("AGENTGATEWAY_BASE_URL", BASE_URL)

        from hermes_agentgateway_provider import register

        profile = register()
        with respx.mock:
            route = ok_token_route()
            profile.build_api_kwargs_extras()
            profile.build_api_kwargs_extras()
            assert route.call_count == 1, "token should be cached across requests"
