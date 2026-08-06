"""Type stubs for ``providers.base.ProviderProfile`` (Hermes Agent host)."""

from typing import Any

OMIT_TEMPERATURE: object

class ProviderProfile:
    name: str
    aliases: tuple[str, ...]
    api_mode: str
    display_name: str
    description: str
    signup_url: str
    env_vars: tuple[str, ...]
    base_url: str
    models_url: str
    auth_type: str
    supports_health_check: bool
    fallback_models: tuple[str, ...]
    default_headers: dict[str, str]
    fixed_temperature: Any
    default_max_tokens: int | None
    default_aux_model: str

    def __init__(self, **fields: Any) -> None: ...
    def prepare_messages(
        self, messages: list[dict[str, Any]]
    ) -> list[dict[str, Any]]: ...
    def build_extra_body(
        self, *, session_id: str | None = ..., **context: Any
    ) -> dict[str, Any]: ...
    def build_api_kwargs_extras(
        self, *, reasoning_config: dict[str, Any] | None = ..., **context: Any
    ) -> tuple[dict[str, Any], dict[str, Any]]: ...
    def default_vision_model(self) -> str | None: ...
    def get_max_tokens(self, model: str | None) -> int | None: ...
    def fetch_models(
        self,
        *,
        api_key: str | None = ...,
        base_url: str | None = ...,
        timeout: float = ...,
    ) -> list[str] | None: ...
