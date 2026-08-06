"""A stand-in for the Hermes Agent modules this plugin imports from its host.

Hermes Agent is the *host process*, not a dependency — the plugin is loaded by it
and imports ``providers.base`` from it at runtime. It therefore cannot be
pip-installed for tests, so the surface the plugin actually touches is stubbed
here.

The stub mirrors the real ``ProviderProfile`` closely enough to be meaningful:
same dataclass fields and the same hook signatures, taken from upstream
``providers/base.py``. Anything the plugin does not use is omitted rather than
guessed at.

Call :func:`install` **before** importing the plugin's profile module, because that
module resolves ``providers.base`` at import time exactly as it will inside the
host.
"""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass, field
from typing import Any

OMIT_TEMPERATURE = object()
"""Sentinel mirroring the upstream marker for omitting temperature entirely."""


@dataclass
class ProviderProfile:
    """Minimal stand-in for ``providers.base.ProviderProfile``."""

    name: str = ""
    aliases: tuple[str, ...] = ()
    api_mode: str = "chat_completions"
    display_name: str = ""
    description: str = ""
    signup_url: str = ""
    env_vars: tuple[str, ...] = ()
    base_url: str = ""
    models_url: str = ""
    auth_type: str = "api_key"
    supports_health_check: bool = True
    fallback_models: tuple[str, ...] = ()
    default_headers: dict[str, str] = field(default_factory=dict)
    fixed_temperature: Any = None
    default_max_tokens: int | None = None
    default_aux_model: str = ""

    def prepare_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Pass messages through unchanged, as upstream's default does."""
        return messages

    def build_extra_body(
        self, *, session_id: str | None = None, **context: Any
    ) -> dict[str, Any]:
        """Return no extra body fields, as upstream's default does."""
        return {}

    def build_api_kwargs_extras(
        self, *, reasoning_config: dict[str, Any] | None = None, **context: Any
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return no extras, as upstream's default does."""
        return {}, {}

    def get_max_tokens(self, model: str | None) -> int | None:
        """Return the profile-level cap, as upstream's default does."""
        return self.default_max_tokens

    def fetch_models(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = 8.0,
    ) -> list[str] | None:
        """Report no live catalog, as a provider without one would."""
        return None


class Registry:
    """Records what the plugin registers, standing in for the real registry."""

    def __init__(self) -> None:
        """Start with nothing registered."""
        self.registered: list[ProviderProfile] = []

    def register_provider(self, profile: ProviderProfile) -> None:
        """Record *profile*, mirroring upstream's last-writer-wins behaviour."""
        self.registered.append(profile)

    def get_provider_profile(self, name: str) -> ProviderProfile | None:
        """Return the most recently registered profile matching *name*."""
        for profile in reversed(self.registered):
            if name == profile.name or name in profile.aliases:
                return profile
        return None


def install() -> Registry:
    """Install the stub into :data:`sys.modules` and return its registry.

    Replaces any previously installed stub so each test starts clean.
    """
    registry = Registry()

    providers = types.ModuleType("providers")
    providers.register_provider = registry.register_provider  # type: ignore[attr-defined]
    providers.get_provider_profile = registry.get_provider_profile  # type: ignore[attr-defined]

    base = types.ModuleType("providers.base")
    base.ProviderProfile = ProviderProfile  # type: ignore[attr-defined]
    base.OMIT_TEMPERATURE = OMIT_TEMPERATURE  # type: ignore[attr-defined]

    providers.base = base  # type: ignore[attr-defined]
    sys.modules["providers"] = providers
    sys.modules["providers.base"] = base
    return registry


def uninstall() -> None:
    """Remove the stub and any plugin modules that imported it."""
    for name in ("providers.base", "providers"):
        sys.modules.pop(name, None)
    for name in list(sys.modules):
        if name.startswith("hermes_agentgateway_provider.profile"):
            del sys.modules[name]
