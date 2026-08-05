# Implementation guide — auxiliary provider-profile resolution

A spec for patching Hermes Agent so `ProviderProfile.build_api_kwargs_extras` is invoked
for auxiliary tasks. Written to be turned directly into a pull request against
`NousResearch/hermes-agent`.

Companion to [`upstream-issue-out-of-tree-providers.md`](./upstream-issue-out-of-tree-providers.md).
All line numbers are **v0.20.0** and were verified against an installed copy.

> **This supersedes the "add a credential-resolver hook" proposal.** Instrumenting the
> live code showed the cause is narrower than that, and the fix is correspondingly
> smaller — a one-line bug rather than a missing extension point. The hook is still worth
> having, but it is now optional hardening rather than the fix. See
> [What changed and why](#what-changed-and-why).

---

## The bug in one paragraph

For an auxiliary task with `provider: auto`, `_build_call_kwargs` receives the **literal
string `"auto"`** rather than the concrete backend that was selected. It therefore calls
`get_provider_profile("auto")`, which misses, leaves `profile is None`, and silently skips
`build_api_kwargs_extras`. Any provider that supplies request state through that hook — most
visibly a credential — is ignored on every auxiliary call.

## Measured evidence

Spying on `providers.get_provider_profile` while running the real
`agent.title_generator.generate_title(...)`:

```
provider names looked up during title generation:
  'agentgateway'   hit    AgentGatewayOAuthProfile     ← client construction
  'agentgateway'   hit    AgentGatewayOAuthProfile     ← client construction
  'auto'           MISS   -                            ← _build_call_kwargs
```

Client *construction* resolves the concrete provider correctly. Only the kwargs builder
gets `"auto"`.

Separately, spying on the hook itself:

```
build_api_kwargs_extras invocations : 0
default_headers reads               : 2
```

## Why it has gone unnoticed

Every bundled provider is immune. Their credential travels as an ordinary `api_key`
resolved centrally in `hermes_cli/auth.py`, so a missed profile lookup costs them nothing
more than a skipped `extra_body`/reasoning projection — and for auxiliary tasks the
reasoning config is usually absent anyway. Only a provider that puts *required* state in
the hook notices.

Upstream is already aware of the `"auto"` leakage in a neighbouring context.
`agent/auxiliary_client.py:4485`:

```python
def _auth_refresh_provider_for_route(
    resolved_provider: Optional[str],
    client_base_url: str,
) -> str:
    """Return the provider whose short-lived credentials should be refreshed.

    Auto-routed auxiliary calls keep ``resolved_provider == "auto"`` even
    after _get_cached_client() selects a concrete backend. Infer the backend
    from the selected client's base URL so auth refresh works for auto →
    Copilot/Codex/Anthropic/Nous routes too. (#20832)
    """
```

That is the same defect, already fixed once for credential *refresh* (#20832) by inferring
the backend from the client's base URL. The kwargs builder never received the same
treatment.

---

## The change

### 1. Resolve the effective provider before building kwargs

`agent/auxiliary_client.py`, at the three `_build_call_kwargs(resolved_provider, ...)` call
sites — `:4292`, `:4364`, `:8756` (the first two are retry/fallback paths, the third the
primary one).

The cleanest approach reuses the helper that already exists for exactly this problem:

```python
effective_provider = _auth_refresh_provider_for_route(
    resolved_provider, str(getattr(client, "base_url", "") or "")
)
kwargs = _build_call_kwargs(effective_provider, final_model, messages, ...)
```

`_auth_refresh_provider_for_route` returns `resolved_provider` unchanged when it is already
concrete, so bundled providers are unaffected.

**Its current base-URL inference is a hardcoded chain** (`copilot`, `openai-codex`,
`anthropic`, `nous`, …), which will not resolve a plugin's host. Extending it to consult
the registry makes it general:

```python
# Fall back to the provider registry so out-of-tree providers resolve too.
try:
    from agent.model_metadata import _infer_provider_from_url

    inferred = _infer_provider_from_url(client_base_url)
    if inferred and get_provider_profile(inferred) is not None:
        return inferred
except Exception:
    pass
return normalized or ""
```

This mirrors what client construction already does at `auxiliary_client.py:5621-5632`,
where `_infer_provider_from_url` plus `get_provider_profile` is used to pick up
`default_headers`. So the pattern is established in the same file.

### 2. Alternative, if you prefer not to touch the shared helper

Resolve inside `_build_call_kwargs` (`:7810`) instead, immediately before the existing
profile lookup at `:7949`:

```python
lookup = str(provider or "").strip().lower()
if lookup in ("", "auto"):
    # An auto-routed auxiliary call keeps provider == "auto" after a concrete
    # backend has been chosen; recover it from the effective base URL.
    from agent.model_metadata import _infer_provider_from_url

    lookup = (_infer_provider_from_url(str(effective_base or "")) or "").lower()
profile = get_provider_profile(lookup)
```

`effective_base` is already in scope at that point (it is passed to `build_extra_body` and
`build_api_kwargs_extras` as `base_url`). This is the smaller diff and cannot affect
credential refresh, but it leaves the same `"auto"` leak in place for any future caller.

I would submit option 1 and mention option 2 in the PR description as the lower-risk
variant.

### 3. Optional hardening — the credential hook

Independently useful, and what the companion issue originally asked for:

```python
# providers/base.py
def resolve_credential(self) -> str | None:
    """Return a currently-valid credential, or None to fall back to env_vars."""
    return None
```

Consulted wherever a provider's `api_key` is resolved. This is a *defence in depth*
measure rather than the fix: with §1 applied, a plugin can already supply its credential
per request through the documented hook. But it would let a plugin place its credential in
the same channel every path reads — including `doctor`'s probe
(`hermes_cli/doctor.py:~2321`), which would clear a separate false negative.

Worth raising as a follow-up rather than bundling into the same PR.

---

## Tests

Existing conventions to follow:

- `tests/agent/test_auxiliary_client_azure_foundry.py` — patches
  `hermes_cli.auth.resolve_api_key_provider_credentials` and asserts routing
- `tests/agent/test_auxiliary_named_custom_providers.py` — same pattern for named custom
  providers
- `tests/providers/test_provider_profiles.py` — profile-level assertions

Suggested new test, `tests/agent/test_auxiliary_profile_hook.py`:

```python
def test_auto_routed_auxiliary_call_invokes_the_provider_profile_hook():
    """Regression: provider == "auto" must not skip build_api_kwargs_extras.

    An auto-routed auxiliary task previously passed the literal string "auto"
    to _build_call_kwargs, so get_provider_profile("auto") missed and the hook
    was silently skipped — dropping any request state a provider supplies there.
    """
    calls = []

    class Spy(ProviderProfile):
        def build_api_kwargs_extras(self, *, reasoning_config=None, **ctx):
            calls.append(ctx)
            return {}, {"extra_headers": {"X-Test": "1"}}

    register_provider(Spy(name="spy-provider", base_url="https://spy.example.com/v1"))
    # drive an auxiliary call resolved to "auto" that lands on spy-provider
    ...
    assert calls, "build_api_kwargs_extras was not invoked for an auto-routed aux call"
    assert sent_headers["X-Test"] == "1"
```

Also assert the no-regression direction: a call with a **concrete** provider still resolves
identically, so bundled providers are untouched.

## Manual verification

With a provider whose credential arrives via the hook:

```python
# before: 0 invocations, request unauthenticated
# after:  >=1 invocation, header present on the wire
from agent.title_generator import generate_title

generate_title(user_message="ping", assistant_response="pong", timeout=90)
```

Confirm at the gateway or with a request-capturing stub that the header contributed by
`build_api_kwargs_extras` is present on the auxiliary request.

Regression sweep worth running, since these are the auto-routed backends the existing
inference chain names: `copilot`, `openai-codex`, `anthropic`, `nous`.

## Suggested PR description

> **Fix: auto-routed auxiliary calls skip the provider-profile kwargs hook**
>
> For an auxiliary task with `provider: auto`, `_build_call_kwargs` receives the literal
> string `"auto"` rather than the concrete backend chosen by `_get_cached_client()`. It
> calls `get_provider_profile("auto")`, which misses, so `build_api_kwargs_extras` is
> silently skipped and any request state the provider supplies there is dropped.
>
> This is the same `"auto"` leakage already fixed for credential refresh in #20832 —
> `_auth_refresh_provider_for_route` exists precisely because "auto-routed auxiliary calls
> keep `resolved_provider == "auto"` even after a concrete backend is selected". The kwargs
> builder never got the same treatment.
>
> Bundled providers are unaffected: their credentials resolve centrally as `api_key`, so a
> missed profile lookup costs them only a reasoning projection that auxiliary calls
> typically do not use. Providers supplying required state through the hook — for example
> an OAuth provider injecting a bearer token — get unauthenticated auxiliary requests.
>
> Measured with a spy on `get_provider_profile` during `generate_title()`: client
> construction resolves the concrete provider twice, `_build_call_kwargs` asks for
> `"auto"` and misses.
>
> This patch resolves the effective provider via `_auth_refresh_provider_for_route` before
> building kwargs, and extends that helper's inference to consult the provider registry so
> out-of-tree providers resolve as well — mirroring what client construction already does
> at `auxiliary_client.py:5621-5632`.

---

## What changed and why

Recording this so the reasoning is auditable, and because two earlier conclusions were
wrong.

1. **First theory — "out-of-tree providers are second-class; add a credential-resolver
   hook."** Motivated by finding that bundled OAuth providers never inject credentials and
   instead use per-provider resolvers in `auth.py`. True, but not the cause here.
2. **Second theory — "insert at the `auth_type == "api_key"` branch
   (`auxiliary_client.py:6194`)."** Wrong: `:6185` returns `(None, None)` when
   `PROVIDER_REGISTRY` has no entry, so I assumed an out-of-tree provider never reaches the
   dispatch. Instrumenting showed `resolve_provider_client` *does* build a client for our
   provider, so that reasoning was unsound.
3. **Measured cause.** Spying on `get_provider_profile` showed two successful lookups of
   the concrete name during client construction and one miss on `"auto"` from
   `_build_call_kwargs`. That is the whole defect.

The lesson worth keeping: each of the first two theories was consistent with the evidence
available at the time, and both were wrong. The reading of `PROVIDER_REGISTRY` in
particular looked conclusive. Only instrumenting the running code settled it — so the PR
should lead with the trace, not with the code reading.
