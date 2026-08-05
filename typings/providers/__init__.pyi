"""Type stubs for the Hermes Agent plugin registry.

Hermes Agent is the host process, not a dependency, so its modules cannot be
installed for type checking. These stubs declare the documented model-provider
plugin contract we build against, which is stronger than silencing the import:
a drift in how we call it is caught at type-check time.

Source: NousResearch/hermes-agent — providers/__init__.py, providers/base.py, and
website/docs/developer-guide/model-provider-plugin.md
"""

from .base import ProviderProfile

def register_provider(profile: ProviderProfile) -> None: ...
def get_provider_profile(name: str) -> ProviderProfile | None: ...
def list_providers() -> list[str]: ...
