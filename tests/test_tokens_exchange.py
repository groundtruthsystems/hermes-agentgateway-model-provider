"""Tests for the client-credentials exchange and expiry resolution (FR-3, FR-4).

The expiry chain is the most consequential logic in the plugin. The reference
implementation this replaces derived expiry *only* from an unverified JWT ``exp``
and treated any decode failure as "expired", so an identity provider issuing
**opaque** tokens caused a token fetch on every single request. The strict order
here — ``expires_in``, then JWT ``exp``, then a configured default — exists to fix
exactly that.
"""

from __future__ import annotations

from urllib.parse import parse_qs

import httpx
import pytest
import respx

from hermes_agentgateway_provider.errors import TokenExchangeError
from hermes_agentgateway_provider.tokens import ClientCredentialsTokenSource

from .conftest import (
    CLIENT_ID,
    CLIENT_SECRET,
    OPAQUE_TOKEN,
    TOKEN_URL,
    FakeClock,
    RecordingSleep,
    jwt_token,
    make_config,
)


def source(
    clock: FakeClock,
    sleeper: RecordingSleep,
    **config_overrides: object,
) -> ClientCredentialsTokenSource:
    """Build a token source wired to the controllable clock and sleep stub."""
    return ClientCredentialsTokenSource(
        make_config(**config_overrides),
        time_fn=clock,
        sleep_fn=sleeper,
    )


def token_route(**payload: object) -> respx.Route:
    """Stub the token endpoint with a 200 and the given JSON body."""
    body: dict[str, object] = {"access_token": OPAQUE_TOKEN, "token_type": "Bearer"}
    body.update(payload)
    return respx.post(TOKEN_URL).mock(return_value=httpx.Response(200, json=body))


class TestRequestShape:
    @respx.mock
    def test_posts_the_client_credentials_grant(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        route = token_route(expires_in=3600)

        assert source(clock, sleeper).bearer_token() == OPAQUE_TOKEN

        form = parse_qs(route.calls.last.request.content.decode())
        assert form["grant_type"] == ["client_credentials"]
        assert form["client_id"] == [CLIENT_ID]
        assert form["client_secret"] == [CLIENT_SECRET]

    @respx.mock
    def test_body_is_form_encoded(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """RFC 6749 requires application/x-www-form-urlencoded, not JSON."""
        route = token_route(expires_in=3600)
        source(clock, sleeper).bearer_token()
        content_type = route.calls.last.request.headers["content-type"]
        assert content_type.startswith("application/x-www-form-urlencoded")

    @respx.mock
    def test_sends_no_authorization_header_of_its_own(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """Credentials go in the body for this grant, not a bearer header."""
        route = token_route(expires_in=3600)
        source(clock, sleeper).bearer_token()
        assert "authorization" not in route.calls.last.request.headers

    @respx.mock
    def test_applies_the_configured_timeout(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """An outbound request with no timeout can hang the host process."""
        route = token_route(expires_in=3600)
        source(clock, sleeper, timeout=7.5).bearer_token()
        assert route.calls.last.request.extensions["timeout"]["connect"] == 7.5


class TestExpiryResolution:
    @respx.mock
    def test_prefers_expires_in(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        token_route(expires_in=3600)
        src = source(clock, sleeper, refresh_buffer=60.0)
        src.bearer_token()
        assert src.expires_at == clock() + 3600

    @respx.mock
    def test_expires_in_wins_over_a_conflicting_jwt_exp(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """The token response is authoritative; the claim is only a fallback."""
        token_route(access_token=jwt_token(exp=clock() + 99), expires_in=3600)
        src = source(clock, sleeper)
        src.bearer_token()
        assert src.expires_at == clock() + 3600

    @respx.mock
    def test_falls_back_to_jwt_exp_when_expires_in_is_absent(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        deadline = clock() + 1234
        token_route(access_token=jwt_token(exp=deadline))
        src = source(clock, sleeper)
        src.bearer_token()
        assert src.expires_at == pytest.approx(deadline)

    @respx.mock
    def test_falls_back_to_the_default_for_an_opaque_token(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """The defect being fixed: an opaque token must not look expired."""
        token_route()
        src = source(clock, sleeper, default_expiry=300.0)
        src.bearer_token()
        assert src.expires_at == clock() + 300.0

    @respx.mock
    def test_falls_back_to_the_default_for_a_jwt_without_exp(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        token_route(access_token=jwt_token(sub="workload"))
        src = source(clock, sleeper, default_expiry=200.0)
        src.bearer_token()
        assert src.expires_at == clock() + 200.0

    @respx.mock
    @pytest.mark.parametrize("bad", ["not-a-number", "", None, [], {}])
    def test_unusable_expires_in_falls_through_to_the_next_source(
        self, clock: FakeClock, sleeper: RecordingSleep, bad: object
    ) -> None:
        """A malformed expires_in must degrade, not crash the request."""
        token_route(expires_in=bad, access_token=OPAQUE_TOKEN)
        src = source(clock, sleeper, default_expiry=250.0)
        src.bearer_token()
        assert src.expires_at == clock() + 250.0

    @respx.mock
    def test_numeric_string_expires_in_is_accepted(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """Some identity providers return expires_in as a string."""
        token_route(expires_in="3600")
        src = source(clock, sleeper)
        src.bearer_token()
        assert src.expires_at == clock() + 3600

    @respx.mock
    @pytest.mark.parametrize("nonpositive", [0, -1])
    def test_nonpositive_expires_in_is_ignored(
        self, clock: FakeClock, sleeper: RecordingSleep, nonpositive: int
    ) -> None:
        """A token already expired on arrival would loop forever."""
        token_route(expires_in=nonpositive)
        src = source(clock, sleeper, default_expiry=300.0)
        src.bearer_token()
        assert src.expires_at == clock() + 300.0

    @respx.mock
    def test_non_string_jwt_exp_is_ignored(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        token_route(access_token=jwt_token(exp="not-a-timestamp"))
        src = source(clock, sleeper, default_expiry=300.0)
        src.bearer_token()
        assert src.expires_at == clock() + 300.0


class TestMalformedResponses:
    @respx.mock
    def test_missing_access_token_is_an_error(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        respx.post(TOKEN_URL).mock(
            return_value=httpx.Response(200, json={"token_type": "Bearer"})
        )
        with pytest.raises(TokenExchangeError) as exc:
            source(clock, sleeper).bearer_token()
        assert "access_token" in str(exc.value)

    @respx.mock
    @pytest.mark.parametrize("empty", ["", "   "])
    def test_blank_access_token_is_an_error(
        self, clock: FakeClock, sleeper: RecordingSleep, empty: str
    ) -> None:
        respx.post(TOKEN_URL).mock(
            return_value=httpx.Response(200, json={"access_token": empty})
        )
        with pytest.raises(TokenExchangeError):
            source(clock, sleeper).bearer_token()

    @respx.mock
    def test_non_string_access_token_is_an_error(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        respx.post(TOKEN_URL).mock(
            return_value=httpx.Response(200, json={"access_token": 12345})
        )
        with pytest.raises(TokenExchangeError):
            source(clock, sleeper).bearer_token()

    @respx.mock
    def test_unparseable_body_is_an_error(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        respx.post(TOKEN_URL).mock(
            return_value=httpx.Response(200, content=b"<html>not json</html>")
        )
        with pytest.raises(TokenExchangeError) as exc:
            source(clock, sleeper).bearer_token()
        assert "JSON" in str(exc.value).upper()

    @respx.mock
    def test_json_array_body_is_an_error(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """A list parses as JSON but has no access_token to read."""
        respx.post(TOKEN_URL).mock(return_value=httpx.Response(200, json=[1, 2]))
        with pytest.raises(TokenExchangeError):
            source(clock, sleeper).bearer_token()


class TestSecretsNeverLeak:
    @respx.mock
    def test_error_from_an_echoing_idp_does_not_leak_the_secret(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        """Some identity providers echo the request back in the error body."""
        respx.post(TOKEN_URL).mock(
            return_value=httpx.Response(
                400, text=f"invalid_client: client_secret={CLIENT_SECRET}"
            )
        )
        with pytest.raises(TokenExchangeError) as exc:
            source(clock, sleeper).bearer_token()
        assert CLIENT_SECRET not in str(exc.value)

    @respx.mock
    def test_repr_of_the_source_does_not_leak_the_secret(
        self, clock: FakeClock, sleeper: RecordingSleep
    ) -> None:
        token_route(expires_in=3600)
        src = source(clock, sleeper)
        src.bearer_token()
        rendered = repr(src)
        assert CLIENT_SECRET not in rendered
        assert OPAQUE_TOKEN not in rendered
