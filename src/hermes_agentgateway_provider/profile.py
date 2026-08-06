"""The Hermes Agent provider profile — the only Hermes-facing surface (FR-1, 9-11).

This module is the one place that imports from the host process. Everything it
depends on (``providers.base.ProviderProfile``, ``providers.register_provider``) is
part of Hermes Agent's documented model-provider plugin contract.

**How the token reaches the wire.** Hermes Agent constructs the ``openai`` client
itself, so the plugin cannot supply its own ``http_client``. Instead
:meth:`AgentGatewayOAuthProfile.build_api_kwargs_extras` returns ``extra_headers``
as a top-level kwarg. The transport merges those directly into the per-request
``chat.completions.create()`` kwargs (``agent/transports/chat_completions.py:672``,
documented at ``:356``), and a per-request ``extra_headers`` entry overrides the
client-level ``Authorization`` the SDK derives from ``api_key`` — verified against
``openai==2.24.0`` in ``tests/test_seam_extra_headers.py``.

``default_headers`` **also** carries the credential, as a dynamic property. That is
secondary: it exists because Hermes routes auxiliary tasks (title generation, context
compression, vision, ...) through a client that reads that attribute and never calls
the hook above, so without it those tasks got no ``Authorization`` header at all. It is
read at client-construction time rather than captured at import, so it resolves the
current token — but the per-request ``extra_headers`` remains the primary mechanism and
the only per-request guarantee.

**One residual risk, recorded deliberately.** ``env_vars`` advertises
``AGENTGATEWAY_CLIENT_SECRET`` so that Hermes' credential resolution, ``doctor``, and
setup wizard all see a credential present — without it the provider looks
unconfigured. The consequence is that Hermes derives its *client-level*
``Authorization`` header from the client secret. The per-request ``extra_headers``
entry always overrides it (proven for ``openai==2.24.0`` and 2.53.0), so the secret
does not reach the wire in practice; but if that override were ever bypassed, the
client secret rather than an access token would be sent to the configured gateway.
That is why the override is covered by a dedicated regression test rather than being
assumed.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Mapping
from typing import Any, Protocol

import httpx
from providers import register_provider
from providers.base import ProviderProfile

from .config import (
    ENV_BASE_URL,
    ENV_CLIENT_SECRET,
    ENV_MODELS,
    OAuthProviderConfig,
    parse_model_list,
)
from .errors import AgentGatewayProviderError, ConfigurationError
from .tokens import ClientCredentialsTokenSource

logger = logging.getLogger(__name__)

PROVIDER_NAME = "agentgateway"
PROVIDER_ALIASES = ("agentgateway-oauth", "agw")

# Keys a user-supplied `request_overrides` entry could use to clobber our header.
_COLLIDING_OVERRIDE_KEYS = ("extra_headers", "authorization")

CATALOG_TIMEOUT_SECONDS = 8.0


class TokenSource(Protocol):
    """What the profile needs from a token source.

    A protocol rather than a concrete class so the profile is indifferent to
    whether configuration was eager (tests) or deferred (production).
    """

    def bearer_token(self) -> str:
        """Return a currently-valid access token."""
        ...

    def extra_headers(self) -> Mapping[str, str]:
        """Return operator-configured headers to send alongside the token."""
        ...

    def models(self) -> tuple[str, ...]:
        """Return operator-configured concrete model ids, possibly empty."""
        ...


class AgentGatewayOAuthProfile(ProviderProfile):
    """Provider profile that authenticates with an OAuth 2.0 access token."""

    def __init__(
        self,
        token_source: TokenSource,
        **profile_fields: Any,
    ) -> None:
        """Build the profile around *token_source*."""
        self._static_headers: dict[str, str] = {}
        super().__init__(**profile_fields)
        self._token_source = token_source

    @property
    def default_headers(self) -> dict[str, str]:
        """Return the credential headers, resolved at each access.

        **Why this is a property.** Hermes routes *auxiliary* tasks — title
        generation, context compression, vision, web extraction and others — through
        a different client that reads this attribute and never calls
        :meth:`build_api_kwargs_extras`. With a static empty dict those requests went
        out with no ``Authorization`` header at all and the gateway answered
        ``403 authorization failed``. Nine auxiliary tasks default to the main
        provider, so every one of them failed.

        The attribute is read **when a client is constructed**, not captured once at
        import, so returning a fresh value here authenticates those paths.

        Two honest caveats:

        * This is weaker than the per-request guarantee. A long-lived client holds
          whatever token it was built with, so it could go stale; the per-request
          ``extra_headers`` in :meth:`build_api_kwargs_extras` remains the primary
          mechanism and still wins on the main chat path.
        * Reading an attribute performs I/O on the first call, because it may trigger
          the token exchange. Subsequent reads are served from cache.

        Never raises. This is consulted from many places in the host — including
        health checks and client construction during startup — and an exception
        escaping an attribute read would break the host in unpredictable ways. If a
        credential cannot be obtained the operator-supplied headers are returned
        alone, and the request fails with the gateway's own error instead.
        """
        headers = dict(getattr(self, "_static_headers", {}))
        source = getattr(self, "_token_source", None)
        if source is None:
            # Still inside dataclass __init__; nothing to add yet.
            return headers
        try:
            headers.update(source.extra_headers())
            headers["Authorization"] = f"Bearer {source.bearer_token()}"
        except AgentGatewayProviderError as exc:
            logger.debug("default_headers: credential unavailable (%s)", exc)
        return headers

    @default_headers.setter
    def default_headers(self, value: Mapping[str, str] | None) -> None:
        """Absorb the dataclass field assignment, keeping any static headers."""
        self._static_headers = dict(value or {})

    def __repr__(self) -> str:
        """Render without disclosing the credential."""
        return f"{type(self).__name__}(name={self.name!r}, base_url={self.base_url!r})"

    def build_api_kwargs_extras(
        self,
        *,
        reasoning_config: dict[str, Any] | None = None,
        **context: Any,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return the bearer token as a per-request ``extra_headers`` entry.

        Called by the transport while building each request, so the token read
        here is always the current cached one.

        Raises:
            ConfigurationError: If a user-supplied request override would replace
                the ``Authorization`` header.
            TokenExchangeError: If no valid token could be obtained.
        """
        self._reject_colliding_overrides(context.get("request_overrides"))
        token = self._token_source.bearer_token()
        # Operator headers first, so Authorization cannot be displaced by them
        # (config already rejects that key, this is belt and braces).
        headers = {
            **self._token_source.extra_headers(),
            "Authorization": f"Bearer {token}",
        }
        return {}, {"extra_headers": headers}

    def _reject_colliding_overrides(self, overrides: object) -> None:
        """Fail loudly if an override would displace the credential.

        Sending a request with the wrong ``Authorization`` — or none — produces a
        confusing ``401`` from the gateway, so this is better as a startup-style
        error naming the offending key.

        Note: the transport does not currently pass ``request_overrides`` into this
        hook, and it applies overrides to ``api_kwargs`` *after* this returns
        (``chat_completions.py:699``). This check therefore fires only if the host
        starts forwarding them; the residual risk is documented in the README.
        """
        if not isinstance(overrides, dict):
            return
        for key in overrides:
            if isinstance(key, str) and key.lower() in _COLLIDING_OVERRIDE_KEYS:
                msg = (
                    f"a request override for {key!r} would replace the "
                    f"Authorization header this provider sets, leaving requests "
                    f"unauthenticated. Remove {key!r} from the request overrides "
                    f"in your Hermes configuration."
                )
                raise ConfigurationError(msg)

    def fetch_models(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = CATALOG_TIMEOUT_SECONDS,
    ) -> list[str] | None:
        """List usable models, combining configuration with the live catalog.

        The inherited implementation authenticates with ``api_key``, which for this
        provider is only a placeholder, so the catalog request would fail. Overriding
        it is what makes the model picker usable.

        Three things happen here, in order of precedence:

        1. Models from ``AGENTGATEWAY_MODELS`` come first — they are the operator's
           explicit statement of what their gateway serves.
        2. Live catalog entries are appended, minus **wildcard patterns**. A gateway
           that routes by prefix advertises ids like ``bedrock/*``, which cannot be
           called; showing them in a picker is worse than showing nothing.
        3. If neither yields anything, return ``None`` so the caller falls back to
           ``fallback_models``. A catalog fetch must never break startup.
        """
        configured = self._configured_models()
        live = self._live_models(base_url=base_url, timeout=timeout)

        merged = list(configured)
        for model in live:
            if model not in merged:
                merged.append(model)
        return merged or None

    def _configured_models(self) -> tuple[str, ...]:
        """Return operator-configured model ids, or empty if unavailable.

        Reads through the token source, so configuration is resolved lazily — this
        may be the first thing to touch it.
        """
        try:
            return self._token_source.models()
        except AgentGatewayProviderError as exc:
            logger.debug("configured models unavailable: %s", exc)
            return ()

    def _live_models(self, *, base_url: str | None, timeout: float) -> list[str]:
        """Return callable model ids from the gateway catalog, or empty on failure."""
        effective_base = (base_url or self.base_url or "").rstrip("/")
        if not effective_base:
            return []
        url = self.models_url or f"{effective_base}/models"

        try:
            token = self._token_source.bearer_token()
            headers = {
                **self._token_source.extra_headers(),
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            }
            with httpx.Client(timeout=timeout) as client:
                response = client.get(url, headers=headers)
            response.raise_for_status()
            payload = response.json()
        except (AgentGatewayProviderError, httpx.HTTPError, ValueError) as exc:
            logger.debug("fetch_models(%s) failed: %s", self.name, exc)
            return []

        items = payload if isinstance(payload, list) else payload.get("data", [])
        if not isinstance(items, list):
            return []
        return [
            item["id"]
            for item in items
            if isinstance(item, dict)
            and isinstance(item.get("id"), str)
            # Wildcard routes are not callable model ids.
            and "*" not in item["id"]
        ]


class LazyTokenSource:
    """Defers configuration until the first token is actually needed.

    **Why this exists.** Hermes Agent runs provider discovery *before*
    ``$HERMES_HOME/.env`` has been loaded into the environment. Reading
    configuration at import time therefore sees an empty environment, the plugin
    raises, and ``_import_plugin_dir`` logs a warning and drops it — so the
    provider never appears at all, even when ``.env`` is perfectly correct.
    Verified against Hermes Agent v0.20.0: loading ``.env`` before discovery yields
    38 providers, letting discovery run first yields 37.

    Hermes' bundled providers sidestep this by declaring static fields and letting
    credentials resolve later. This class does the same for configuration: the
    profile registers unconditionally, and configuration is loaded and validated on
    first use. Misconfiguration then surfaces as a clear error on the first request
    rather than making the provider vanish.
    """

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        """Build a source that will configure itself on first use."""
        self._env = env
        self._lock = threading.Lock()
        self._delegate: ClientCredentialsTokenSource | None = None

    def _ensure(self) -> ClientCredentialsTokenSource:
        """Return the configured token source, building it once on demand."""
        delegate = self._delegate
        if delegate is not None:
            return delegate
        with self._lock:
            if self._delegate is None:
                config = OAuthProviderConfig.from_env(self._env)
                self._delegate = ClientCredentialsTokenSource(config, env=os.environ)
            return self._delegate

    def bearer_token(self) -> str:
        """Return a valid access token, configuring on the first call.

        Raises:
            ConfigurationError: If the environment is incomplete or invalid.
            TokenExchangeError: If a token could not be obtained.
        """
        return self._ensure().bearer_token()

    def extra_headers(self) -> Mapping[str, str]:
        """Return the operator-configured headers, configuring on first use."""
        return self._ensure().extra_headers()

    def models(self) -> tuple[str, ...]:
        """Return the operator-configured model ids, configuring on first use."""
        return self._ensure().models()


def build_profile(
    token_source: TokenSource,
    *,
    base_url: str = "",
    fallback_models: tuple[str, ...] = (),
) -> AgentGatewayOAuthProfile:
    """Build the profile wired to *token_source*.

    *base_url* is only a display/default value. It is deliberately **not**
    validated here, because this runs before ``.env`` is available; the real
    validation happens when configuration is loaded on first use. Hermes also
    resolves the user's base URL itself through the trailing ``*_BASE_URL`` entry in
    ``env_vars`` and passes it per request.
    """
    return AgentGatewayOAuthProfile(
        token_source,
        name=PROVIDER_NAME,
        aliases=PROVIDER_ALIASES,
        api_mode="chat_completions",
        display_name="agentgateway (OAuth)",
        description="OAuth 2.0 client-credentials access to an agentgateway endpoint",
        # The secret satisfies Hermes' credential resolution, doctor, and setup
        # wizard. The trailing *_BASE_URL entry is the documented user override.
        env_vars=(ENV_CLIENT_SECRET, ENV_BASE_URL),
        base_url=base_url,
        # Opt out of doctor's /models probe. That probe authenticates with the
        # resolved api_key — which for this provider is the OAuth *client secret*,
        # not a token — so it reports "invalid API key" on a perfectly good install
        # whenever the gateway requires a valid JWT on /models. It also proves
        # nothing when it passes, since that only means the gateway allows
        # unauthenticated access to that path. Doctor then shows
        # "✓ (key configured)", which is the honest claim. Same rationale as the
        # bundled xiaomi provider. Real verification: scripts/verify_provider.py.
        supports_health_check=False,
        # Best effort only: at registration time $HERMES_HOME/.env may not be
        # loaded yet, so this can be empty. fetch_models() reads the configured
        # list lazily and is the reliable path.
        fallback_models=fallback_models,
        auth_type="api_key",
        # Static extras only. The credential is layered on by the dynamic
        # default_headers property, which resolves the current token per access.
        default_headers={},
    )


def register() -> AgentGatewayOAuthProfile:
    """Build the profile and register it with the host.

    Registration deliberately does **not** validate configuration — see
    :class:`LazyTokenSource`. Hermes discovers plugins before ``.env`` is loaded, so
    validating here would make a correctly-configured provider disappear.
    Configuration errors surface on the first request instead, with the same
    messages.
    """
    profile = build_profile(
        LazyTokenSource(),
        base_url=(os.environ.get(ENV_BASE_URL) or "").strip(),
        fallback_models=parse_model_list(os.environ, ENV_MODELS),
    )
    register_provider(profile)
    logger.debug("registered provider %r (configuration deferred)", profile.name)
    return profile
