#!/usr/bin/env python3
"""Check that the agentgateway OAuth provider is correctly configured.

``hermes doctor`` cannot verify this provider. Its health check probes
``<base_url>/models`` itself using the resolved ``api_key`` — which for this
provider is the OAuth *client secret*, not an access token — so the gateway
answers ``401`` and doctor reports "invalid API key" even when everything works.
It never calls the profile's ``fetch_models``. This script performs the check
doctor cannot.

What it does, in order, stopping at the first failure:

1. Loads and validates configuration.
2. Exchanges the client credentials for an access token.
3. Fetches the model catalog through the provider.
4. Optionally sends a real chat completion (``--model NAME``).

No credential or token is ever printed — only metadata such as length and expiry.

Usage::

    # run with the interpreter Hermes uses, so .env and deps resolve the same way
    ~/.hermes/hermes-agent/venv/bin/python scripts/verify_provider.py
    ~/.hermes/hermes-agent/venv/bin/python scripts/verify_provider.py \
        --model custom/gpt-4o-mini

Exit codes: ``0`` all checks passed, ``1`` a check failed.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

from hermes_agentgateway_provider.config import OAuthProviderConfig
from hermes_agentgateway_provider.errors import (
    ConfigurationError,
    TokenExchangeError,
)
from hermes_agentgateway_provider.profile import build_profile
from hermes_agentgateway_provider.tokens import ClientCredentialsTokenSource

OK_MARK = "  PASS"
BAD_MARK = "  FAIL"


def _load_dotenv_if_available() -> None:
    """Load ``$HERMES_HOME/.env`` the way Hermes does, when python-dotenv exists."""
    try:
        from dotenv import load_dotenv
    except ImportError:  # pragma: no cover - only when run outside Hermes' env
        print("  note: python-dotenv unavailable; relying on the process environment")
        return
    home = Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes"))
    env_file = home / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=True)
        print(f"  loaded {env_file}")
    else:
        print(f"  note: {env_file} not found; relying on the process environment")


def _host_of(url: str) -> str:
    """Return just the host of *url*, so full URLs stay out of the output."""
    parts = url.split("/")
    return parts[2] if len(parts) > 2 else url


def main(argv: list[str] | None = None) -> int:
    """Run the verification steps and report the outcome."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model",
        help="also send a real chat completion using this model id",
    )
    args = parser.parse_args(argv)

    print("agentgateway OAuth provider verification")
    print("-" * 48)

    print("\n1. configuration")
    _load_dotenv_if_available()
    try:
        config = OAuthProviderConfig.from_env()
    except ConfigurationError as exc:
        print(f"{BAD_MARK} {exc}")
        return 1
    print(f"{OK_MARK} token endpoint host: {_host_of(config.token_url)}")
    print(f"{OK_MARK} gateway host       : {_host_of(config.base_url)}")
    print(f"{OK_MARK} refresh buffer     : {config.refresh_buffer:.0f}s")
    if config.extra_headers:
        print(f"{OK_MARK} extra headers      : {sorted(config.extra_headers)}")
    else:
        print("  note: no AGENTGATEWAY_EXTRA_HEADERS set — a tenant-scoped gateway")
        print("        will answer 403 without its routing header")

    print("\n2. token exchange")
    source = ClientCredentialsTokenSource(config)
    try:
        token = source.bearer_token()
    except TokenExchangeError as exc:
        print(f"{BAD_MARK} {exc}")
        return 1
    remaining = (source.expires_at or 0) - time.time()
    print(f"{OK_MARK} access token obtained ({len(token)} chars)")
    print(f"{OK_MARK} looks like a JWT: {token.count('.') == 2}")
    print(f"{OK_MARK} expires in {remaining:.0f}s")

    print("\n3. model catalog")
    profile = build_profile(source, base_url=config.base_url)
    models = profile.fetch_models()
    if models is None:
        print(f"{BAD_MARK} catalog unavailable — the gateway rejected the request.")
        print("       A 403 here usually means a routing header is missing;")
        print("       see AGENTGATEWAY_EXTRA_HEADERS in the README.")
        return 1
    print(f"{OK_MARK} {len(models)} model(s): {', '.join(models[:8])}")

    if args.model:
        print(f"\n4. chat completion ({args.model})")
        try:
            import openai
        except ImportError:
            print("  note: the openai package is unavailable here; skipping")
            return 0
        client = openai.OpenAI(api_key="placeholder", base_url=config.base_url)
        _, top_level = profile.build_api_kwargs_extras()
        try:
            response = client.chat.completions.create(
                model=args.model,
                messages=[{"role": "user", "content": "Reply with exactly: OK"}],
                max_tokens=16,
                **top_level,
            )
        except Exception as exc:  # report whatever the gateway said
            print(f"{BAD_MARK} {type(exc).__name__}: {str(exc)[:200]}")
            return 1
        print(f"{OK_MARK} the gateway accepted the authenticated request")
        choices = getattr(response, "choices", None)
        if choices:
            content = choices[0].message.content
            print(f"{OK_MARK} reply: {content!r}")
        else:
            print("  note: the response carried no OpenAI-shaped choices, which is a")
            print("        gateway model-routing matter, not an authentication one")

    print("\nAll checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
