"""Verify the upstream assumption this plugin's whole design rests on.

Hermes Agent constructs the ``openai`` client itself, so this plugin cannot pass
its own ``http_client``. Instead it injects a rotating bearer token through
``ProviderProfile.build_api_kwargs_extras``, which returns ``top_level_kwargs``
that the transport merges into the per-request ``chat.completions.create()``
kwargs (``agent/transports/chat_completions.py:672``, documented at ``:356``).

That only works if a per-request ``extra_headers`` entry **overrides** the
client-level ``Authorization`` header the SDK derives from ``api_key`` — because
the ``api_key`` Hermes resolves for this provider is only a placeholder.

These tests pin that behaviour down. If the override test ever fails, the design
decision to advertise a placeholder credential via ``env_vars`` collapses and the
injection seam must be reworked; it is not a test to relax.
"""

from __future__ import annotations

from typing import Any

import httpx
import openai
import respx

BASE_URL = "https://gateway.example.com/v1"
COMPLETIONS_URL = f"{BASE_URL}/chat/completions"

# A placeholder standing in for whatever Hermes resolves from `env_vars`. It must
# never reach the wire when a per-request override is supplied.
PLACEHOLDER_API_KEY = "placeholder-not-a-real-credential"
# The S105 suppression below is deliberately narrow rather than suite-wide: that
# rule firing on a name containing "token" is exactly the protection this project
# wants, so it stays active for tests. This value is a synthetic literal that the
# test asserts reaches the wire, so it cannot come from the environment.
INJECTED_TOKEN = "injected-access-token"  # noqa: S105

CHAT_COMPLETION_PAYLOAD: dict[str, Any] = {
    "id": "chatcmpl-test",
    "object": "chat.completion",
    "created": 0,
    "model": "test-model",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "ok"},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
}


def _client() -> openai.OpenAI:
    """Build a client the way Hermes would: a placeholder key and a base URL."""
    return openai.OpenAI(api_key=PLACEHOLDER_API_KEY, base_url=BASE_URL)


def _send(client: openai.OpenAI, **kwargs: Any) -> None:
    """Issue one minimal chat completion, passing through extra kwargs."""
    client.chat.completions.create(
        model="test-model",
        messages=[{"role": "user", "content": "hello"}],
        **kwargs,
    )


@respx.mock
def test_extra_headers_overrides_api_key_authorization() -> None:
    """A per-request extra_headers Authorization must win over the api_key one.

    This is the assumption FR-9 and the ``env_vars`` placeholder decision depend
    on. A failure here is a stop-and-redesign signal.
    """
    route = respx.post(COMPLETIONS_URL).mock(
        return_value=httpx.Response(200, json=CHAT_COMPLETION_PAYLOAD)
    )

    _send(_client(), extra_headers={"Authorization": f"Bearer {INJECTED_TOKEN}"})

    assert route.called
    sent = route.calls.last.request.headers["authorization"]
    assert sent == f"Bearer {INJECTED_TOKEN}"
    # The placeholder must not survive anywhere in the header.
    assert PLACEHOLDER_API_KEY not in sent


@respx.mock
def test_api_key_is_used_when_no_override_is_supplied() -> None:
    """Control case: without an override the SDK sends the api_key.

    Without this, the override test above could pass for the wrong reason — e.g.
    if the SDK were not sending an Authorization header at all.
    """
    route = respx.post(COMPLETIONS_URL).mock(
        return_value=httpx.Response(200, json=CHAT_COMPLETION_PAYLOAD)
    )

    _send(_client())

    assert route.called
    assert (
        route.calls.last.request.headers["authorization"]
        == f"Bearer {PLACEHOLDER_API_KEY}"
    )


@respx.mock
def test_override_is_applied_per_request_not_sticky() -> None:
    """Each request carries its own token, so a refreshed token takes effect.

    The plugin re-reads the cached token on every ``build_api_kwargs_extras``
    call. This confirms a second request with a different token is not served
    the first one from a client-level cache.
    """
    route = respx.post(COMPLETIONS_URL).mock(
        return_value=httpx.Response(200, json=CHAT_COMPLETION_PAYLOAD)
    )

    client = _client()
    _send(client, extra_headers={"Authorization": "Bearer token-one"})
    _send(client, extra_headers={"Authorization": "Bearer token-two"})

    sent = [c.request.headers["authorization"] for c in route.calls]
    assert sent == ["Bearer token-one", "Bearer token-two"]
