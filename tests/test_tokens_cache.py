"""Tests for caching, refresh, locking, retry and rotation (FR-5 through FR-8).

The concurrency test here is the one that matters most: the reference
implementation this replaces used unguarded check-then-act, so a burst of parallel
requests each launched its own token exchange and stampeded the identity provider.
"""

from __future__ import annotations

import threading

import httpx
import pytest
import respx

from hermes_agentgateway_provider.errors import TokenExchangeError
from hermes_agentgateway_provider.tokens import (
    BACKOFF_BASE_SECONDS,
    ClientCredentialsTokenSource,
)

from .conftest import (
    CLIENT_ID,
    CLIENT_SECRET,
    OPAQUE_TOKEN,
    TOKEN_URL,
    FakeClock,
    RecordingSleep,
    make_config,
)


def source(
    clock: FakeClock,
    sleeper: RecordingSleep,
    *,
    env: dict[str, str] | None = None,
    **config_overrides: object,
) -> ClientCredentialsTokenSource:
    """Build a token source wired to the controllable clock and sleep stub."""
    return ClientCredentialsTokenSource(
        make_config(**config_overrides),
        env=env,
        time_fn=clock,
        sleep_fn=sleeper,
    )


def ok_route(token: str = OPAQUE_TOKEN, expires_in: int = 3600) -> respx.Route:
    """Stub a successful token response."""
    return respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(
            200, json={"access_token": token, "expires_in": expires_in}
        )
    )


class TestCaching:
    @respx.mock
    def test_second_call_is_served_from_cache(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        route = ok_route()
        src = source(clock, sleeper)
        assert src.bearer_token() == OPAQUE_TOKEN
        assert src.bearer_token() == OPAQUE_TOKEN
        assert route.call_count == 1, "a cache hit must not hit the network"

    @respx.mock
    def test_many_sequential_calls_cause_one_exchange(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """Guards the opaque-token defect: no per-request token fetching."""
        route = ok_route()
        src = source(clock, sleeper)
        for _ in range(50):
            src.bearer_token()
        assert route.call_count == 1

    @respx.mock
    def test_no_expiry_is_reported_before_the_first_exchange(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        assert source(clock, sleeper).expires_at is None


class TestProactiveRefresh:
    @respx.mock
    def test_refreshes_once_inside_the_buffer_window(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        route = ok_route(expires_in=100)
        src = source(clock, sleeper, refresh_buffer=30.0)
        src.bearer_token()

        # 69s in: 31s of life left, still outside the 30s buffer.
        clock.advance(69)
        src.bearer_token()
        assert route.call_count == 1

        # 71s in: 29s left, now inside the buffer, so refresh.
        clock.advance(2)
        src.bearer_token()
        assert route.call_count == 2

    @respx.mock
    def test_refreshes_exactly_at_the_buffer_boundary(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """The comparison is >=, so the boundary itself must refresh."""
        route = ok_route(expires_in=100)
        src = source(clock, sleeper, refresh_buffer=30.0)
        src.bearer_token()
        clock.advance(70)
        src.bearer_token()
        assert route.call_count == 2

    @respx.mock
    def test_expired_token_is_replaced(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        route = ok_route(expires_in=100)
        src = source(clock, sleeper, refresh_buffer=0.0)
        src.bearer_token()
        clock.advance(101)
        src.bearer_token()
        assert route.call_count == 2

    @respx.mock
    def test_zero_buffer_keeps_the_token_until_actual_expiry(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        route = ok_route(expires_in=100)
        src = source(clock, sleeper, refresh_buffer=0.0)
        src.bearer_token()
        clock.advance(99)
        src.bearer_token()
        assert route.call_count == 1

    @respx.mock
    def test_refreshed_token_value_is_returned(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """A refresh must actually swap the value, not just the deadline."""
        respx.post(TOKEN_URL).mock(
            side_effect=[
                httpx.Response(200, json={"access_token": "first", "expires_in": 100}),
                httpx.Response(200, json={"access_token": "second", "expires_in": 100}),
            ]
        )
        src = source(clock, sleeper, refresh_buffer=0.0)
        assert src.bearer_token() == "first"
        clock.advance(101)
        assert src.bearer_token() == "second"


class TestConcurrency:
    @respx.mock
    def test_parallel_callers_cause_exactly_one_exchange(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """The stampede guard. Unguarded check-then-act fails this test."""
        gate = threading.Event()

        def slow_response(_request: httpx.Request) -> httpx.Response:
            # Hold every caller inside the exchange so they overlap for real.
            gate.wait(timeout=5)
            return httpx.Response(
                200, json={"access_token": OPAQUE_TOKEN, "expires_in": 3600}
            )

        route = respx.post(TOKEN_URL).mock(side_effect=slow_response)
        src = source(clock, sleeper)

        results: list[str] = []
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                results.append(src.bearer_token())
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(12)]
        for thread in threads:
            thread.start()
        gate.set()
        for thread in threads:
            thread.join(timeout=10)

        assert not errors
        assert results == [OPAQUE_TOKEN] * 12
        assert route.call_count == 1, (
            f"expected a single exchange, got {route.call_count} — "
            "concurrent callers stampeded the identity provider"
        )


class TestRetry:
    @respx.mock
    def test_retries_a_server_error_then_succeeds(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        route = respx.post(TOKEN_URL).mock(
            side_effect=[
                httpx.Response(503, text="unavailable"),
                httpx.Response(200, json={"access_token": OPAQUE_TOKEN}),
            ]
        )
        assert source(clock, sleeper).bearer_token() == OPAQUE_TOKEN
        assert route.call_count == 2
        assert sleeper.delays == [BACKOFF_BASE_SECONDS]

    @respx.mock
    def test_backoff_doubles_between_attempts(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        respx.post(TOKEN_URL).mock(return_value=httpx.Response(500, text="boom"))
        with pytest.raises(TokenExchangeError):
            source(clock, sleeper, max_retries=3).bearer_token()
        assert sleeper.delays == [
            BACKOFF_BASE_SECONDS,
            BACKOFF_BASE_SECONDS * 2,
            BACKOFF_BASE_SECONDS * 4,
        ]

    @respx.mock
    def test_gives_up_after_the_configured_number_of_retries(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        route = respx.post(TOKEN_URL).mock(return_value=httpx.Response(500))
        with pytest.raises(TokenExchangeError) as exc:
            source(clock, sleeper, max_retries=2).bearer_token()
        assert route.call_count == 3, "max_retries=2 means three attempts total"
        assert "attempts: 3" in str(exc.value)

    @respx.mock
    def test_zero_retries_means_a_single_attempt(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        route = respx.post(TOKEN_URL).mock(return_value=httpx.Response(500))
        with pytest.raises(TokenExchangeError):
            source(clock, sleeper, max_retries=0).bearer_token()
        assert route.call_count == 1
        assert sleeper.delays == []

    @respx.mock
    def test_client_error_is_not_retried(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """Retrying bad credentials cannot help and may trip a lockout."""
        route = respx.post(TOKEN_URL).mock(
            return_value=httpx.Response(401, text="invalid_client")
        )
        with pytest.raises(TokenExchangeError) as exc:
            source(clock, sleeper, max_retries=5).bearer_token()
        assert route.call_count == 1
        assert sleeper.delays == []
        assert exc.value.status_code == 401
        # The operator needs to be pointed at the credentials, not the network.
        assert "AGENTGATEWAY_CLIENT_SECRET" in str(exc.value)

    @respx.mock
    def test_network_error_is_retried(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        route = respx.post(TOKEN_URL).mock(
            side_effect=[
                httpx.ConnectError("no route to host"),
                httpx.Response(200, json={"access_token": OPAQUE_TOKEN}),
            ]
        )
        assert source(clock, sleeper).bearer_token() == OPAQUE_TOKEN
        assert route.call_count == 2

    @respx.mock
    def test_persistent_network_error_reports_a_reachability_next_action(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        respx.post(TOKEN_URL).mock(side_effect=httpx.ConnectTimeout("timed out"))
        with pytest.raises(TokenExchangeError) as exc:
            source(clock, sleeper, max_retries=1).bearer_token()
        message = str(exc.value)
        assert "identity provider" in message
        assert "AGENTGATEWAY_TOKEN_URL" in message

    @respx.mock
    def test_a_malformed_body_is_not_retried(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """A 200 with a broken body will not fix itself on a retry."""
        route = respx.post(TOKEN_URL).mock(
            return_value=httpx.Response(200, json={"no_token": "here"})
        )
        with pytest.raises(TokenExchangeError):
            source(clock, sleeper, max_retries=3).bearer_token()
        assert route.call_count == 1

    @respx.mock
    def test_a_failed_exchange_does_not_poison_the_cache(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        respx.post(TOKEN_URL).mock(
            side_effect=[
                httpx.Response(401, text="nope"),
                httpx.Response(200, json={"access_token": OPAQUE_TOKEN}),
            ]
        )
        src = source(clock, sleeper, max_retries=0)
        with pytest.raises(TokenExchangeError):
            src.bearer_token()
        assert src.expires_at is None
        # A later attempt must still be able to succeed.
        assert src.bearer_token() == OPAQUE_TOKEN


class TestCredentialRotation:
    @respx.mock
    def test_rotated_secret_takes_effect_on_the_next_refresh(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """FR-8: rotation must not require restarting the host process."""
        route = ok_route(expires_in=100)
        env = {
            "AGENTGATEWAY_CLIENT_ID": CLIENT_ID,
            "AGENTGATEWAY_CLIENT_SECRET": CLIENT_SECRET,
        }
        src = source(clock, sleeper, env=env, refresh_buffer=0.0)
        src.bearer_token()

        env["AGENTGATEWAY_CLIENT_SECRET"] = "rotated-secret"  # noqa: S105
        clock.advance(101)
        src.bearer_token()

        from urllib.parse import parse_qs

        assert route.call_count == 2
        sent = parse_qs(route.calls[-1].request.content.decode())
        assert sent["client_secret"] == ["rotated-secret"]

    @respx.mock
    def test_a_cached_token_is_not_re_exchanged_just_because_env_changed(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """Rotation applies at the next refresh, not immediately."""
        route = ok_route(expires_in=3600)
        env = {"AGENTGATEWAY_CLIENT_SECRET": CLIENT_SECRET}
        src = source(clock, sleeper, env=env)
        src.bearer_token()
        env["AGENTGATEWAY_CLIENT_SECRET"] = "rotated-secret"  # noqa: S105
        src.bearer_token()
        assert route.call_count == 1

    @respx.mock
    def test_blank_env_value_falls_back_to_validated_config(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """Unsetting a variable at runtime must not break a running process."""
        route = ok_route()
        env = {"AGENTGATEWAY_CLIENT_ID": "", "AGENTGATEWAY_CLIENT_SECRET": "  "}
        source(clock, sleeper, env=env).bearer_token()

        from urllib.parse import parse_qs

        sent = parse_qs(route.calls.last.request.content.decode())
        assert sent["client_id"] == [CLIENT_ID]
        assert sent["client_secret"] == [CLIENT_SECRET]

    @respx.mock
    def test_without_an_env_mapping_the_config_values_are_used(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        route = ok_route()
        source(clock, sleeper, env=None).bearer_token()

        from urllib.parse import parse_qs

        sent = parse_qs(route.calls.last.request.content.decode())
        assert sent["client_secret"] == [CLIENT_SECRET]
