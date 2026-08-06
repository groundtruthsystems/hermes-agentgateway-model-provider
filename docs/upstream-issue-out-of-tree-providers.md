# Auto-routed auxiliary calls skip the provider-profile kwargs hook

**Version:** Hermes Agent v0.20.0 (git install, Python 3.11.15)
**Context:** an out-of-tree model provider using the OAuth 2.0 client-credentials grant,
built against `website/docs/developer-guide/model-provider-plugin.md`.

## Summary

For an auxiliary task with `provider: auto`, `_build_call_kwargs` receives the **literal
string `"auto"`** instead of the concrete backend that was selected. It calls
`get_provider_profile("auto")`, which misses, so `profile is None` and
`build_api_kwargs_extras` is **silently skipped**. Any provider supplying required request
state through that hook — for us, the credential — gets unauthenticated auxiliary requests.

This is the same `"auto"` leakage already fixed once for credential refresh in **#20832**.
`_auth_refresh_provider_for_route` (`agent/auxiliary_client.py:4485`) exists precisely
because, in its own words, *"Auto-routed auxiliary calls keep `resolved_provider == "auto"`
even after `_get_cached_client()` selects a concrete backend."* The kwargs builder never
received the same treatment.

### Measured

Spying on `providers.get_provider_profile` while running the real
`agent.title_generator.generate_title(...)`:

```
'agentgateway'   hit    AgentGatewayOAuthProfile     ← client construction
'agentgateway'   hit    AgentGatewayOAuthProfile     ← client construction
'auto'           MISS   -                            ← _build_call_kwargs
```

Client construction resolves the concrete provider correctly. Only the kwargs builder gets
`"auto"`. And on the hook itself: **0 invocations**, while `default_headers` was read twice.

### Why it has gone unnoticed

Bundled providers are immune. Their credential travels as an ordinary `api_key` resolved
centrally in `hermes_cli/auth.py`, so a missed profile lookup costs them only a reasoning
projection that auxiliary calls typically do not use. Only a provider that puts *required*
state in the hook notices.

### Scope, and a config-level workaround

The bug affects **`provider: auto` only**. Setting `auxiliary.<task>.provider` to a
concrete name passes that name through, the lookup hits, and the hook fires — verified by
the same spy:

| `auxiliary.title_generation.provider` | lookups | `build_api_kwargs_extras` invocations |
|---|---|---|
| `auto` (default) | `agentgateway` hit ×2, **`auto` MISS** | **0** |
| `agentgateway` (explicit) | `agentgateway` hit ×3 | **1** |

So affected users can work around it per task. That is worth knowing, but it is a poor
default: `auto` is the shipped value for all ten auxiliary tasks, and its documented
behaviour — route side tasks to the user's main model — is the behaviour most people want.
They should not have to pin ten providers by hand to make a provider's request hook run.

### Fix

Resolve the effective provider before building kwargs, at the three
`_build_call_kwargs(resolved_provider, …)` call sites (`:4292`, `:4364`, `:8756`), reusing
`_auth_refresh_provider_for_route` — which returns the provider unchanged when already
concrete, leaving bundled providers untouched. Its base-URL inference is currently a
hardcoded chain, so extending it to consult the provider registry makes it general; that
mirrors what client construction already does at `auxiliary_client.py:5621-5632`.

Happy to submit this — a full implementation spec with tests is written up and I can open a
PR.

---

# Two further findings, lower priority

Independent of the above, and each affecting any out-of-tree provider. Symptom 1 below is
the bug described above, kept for its detailed trace.

## 1. Detailed trace for the issue above

**Impact: high.** Any provider whose credential is not a static bearer key cannot
authenticate auxiliary requests at all.

Nine auxiliary tasks default to `provider: auto`, which routes them to the main model.
For a provider that supplies its credential through `build_api_kwargs_extras` — the
documented per-request hook — those requests go out with **no `Authorization` header**
and fail. In our case the gateway answered `403 authorization failed`, and its logs
confirmed no JWT subject was resolved, i.e. no token was presented.

### Measurement

Instrumenting both seams and calling the real title generator:

```python
from agent.title_generator import generate_title

# spy installed on AgentGatewayOAuthProfile.build_api_kwargs_extras and .default_headers
generate_title(user_message="…", assistant_response="…", timeout=90)
```

```
per-request hook invocations : 0
default_headers reads        : 2
```

### Why this is surprising

Every link in the chain appears present:

- `agent/title_generator.py:146` calls `call_llm(task="title_generation", …)`
- `agent/auxiliary_client.py:8756` — `_call_llm_impl` builds `kwargs = _build_call_kwargs(...)`
- `agent/auxiliary_client.py:7980` — `_build_call_kwargs` does merge the hook's
  top-level output: `kwargs.update(profile_top_level)`
- `agent/auxiliary_client.py:8791` — `client.chat.completions.create(**kwargs)`

The break is the profile lookup just above the merge (`auxiliary_client.py:~7949`):

```python
profile = get_provider_profile(str(provider or "").strip().lower())
if profile is not None:
    profile_reasoning_extra, profile_top_level = profile.build_api_kwargs_extras(...)
```

On the auxiliary path with `provider: auto`, the provider string that reaches this point
does not resolve to an out-of-tree provider, so `profile is None` and the hook is
skipped silently. Compare the main transport, which resolves the profile reliably and
merges at `agent/transports/chat_completions.py:672`.

### Workaround we are using

Expose `default_headers` as a property returning the current credential. Client
construction *does* resolve the concrete provider, so this reaches the auxiliary path —
but it is materially weaker than the per-request hook: a long-lived client holds whatever
token it was built with. We would delete it once this is fixed.

---

## 2. `hermes doctor` rejects registered providers, with a self-contradictory message

**Impact: medium — cosmetic, but actively misleading.**

```
✗ model.provider 'agentgateway' is not a recognised provider
  (known: agentgateway, agentgateway-oauth, agw, ai-gateway, alibaba, …)
```

It lists the provider as known while rejecting it, and emits a "Fix:" instruction that
cannot help.

### Cause

`hermes_cli/doctor.py:1051`:

```python
if provider and provider != "auto":
    if catalog_provider is None or (
        known_providers and not (provider_ids_to_accept & valid_provider_ids)
    ):
```

`catalog_provider` is resolved against the external **models.dev** catalog
(`doctor.py:~1039-1046`). An out-of-tree provider cannot appear there, so it is `None`
and the check fails on the **first clause**, never reaching `known_providers` — which is
built from `PROVIDER_REGISTRY` and therefore *does* contain the provider, and is then
printed in the error message.

### Suggested fix

Treat presence in the provider registry as sufficient: skip the models.dev requirement
when `get_provider_profile(provider)` returns a profile. The catalog is needed for
pricing and model metadata, not for validating that a provider exists.

### Related

Adjacent warning, same family:

```
⚠ model.default 'custom/my-model' uses a vendor/model slug but provider is
  'agentgateway' (vendor-prefixed slugs belong to aggregators like openrouter)
```

The heuristic assumes a `/` in the model id implies an aggregator. Gateways that route
by prefix (`custom/*`, `bedrock/*`, `gemini/*`) legitimately use prefixed ids, so this
fires on correct configuration.

---

## 3. Documented pip entry-point distribution does not register a model provider

**Impact: medium — documentation and code disagree.**

`website/docs/developer-guide/model-provider-plugin.md:254` documents pip distribution:

```toml
[project.entry-points."hermes_agent.plugins"]
acme-inference = "acme_hermes_plugin:register"
```

A package doing exactly this is listed by `hermes plugins list` (as `entrypoint`) but is
**absent from `list_providers()`** and unusable as a model provider.

### Cause

`providers/__init__.py:147` — `_discover_providers()` populates the registry from three
sources only, and never reads entry points:

1. bundled `plugins/model-providers/<name>/`
2. user `$HERMES_HOME/plugins/model-providers/<name>/`
3. legacy `providers/<name>.py`

The `hermes_agent.plugins` group *is* consumed, but by the separate hooks/commands
plugin system, whose loader returns the callable without invoking it
(`hermes_cli/plugins.py:1889`, `_load_entrypoint_module` → `return ep.load()`).

### Measurement

| Install | `len(list_providers())` | provider present |
|---|---|---|
| pip only (entry point) | 37 | no |
| + drop-in directory | 38 | yes |

### Suggested fix

Either load `hermes_agent.plugins` entry points whose manifest declares
`kind: model-provider` from `_discover_providers()`, or correct the developer guide to
state that a drop-in directory is required and the entry point alone is insufficient.
The second is cheap and would have saved us a day.

---

## Closing

The main issue is a one-line resolution bug with a precedent already fixed in #20832; I am
happy to open that PR. Of the two secondary findings, the entry-point one is the cheapest
to close — even a documentation correction would help, since the developer guide currently
promises something the code does not do.

One note on what is *not* here: doctor's `/models` connectivity probe also misreports a
provider whose credential is not a bearer key, but `supports_health_check=False` is a
perfectly good sanctioned opt-out (thank you — the bundled `xiaomi` provider showed the
way), so there is nothing to fix. Mentioning it only in case preferring
`profile.fetch_models()` when overridden would be worth it, so such providers could get a
real health check rather than an opt-out.

## Verified working, for balance

Not everything is broken — the following all worked first time on the documented
contract, against a live OAuth-protected gateway:

- `build_api_kwargs_extras` returning `extra_headers` overrides the client-level
  `Authorization` derived from `api_key`, on `openai==2.24.0` and `2.53.0`
- per-request invocation, so a rotating token is always current on main chat
- `fetch_models` override driving the model picker
- drop-in directory discovery, with `_import_plugin_dir` correctly failure-isolated so a
  misconfigured plugin logs a warning instead of breaking the host
- `list_authenticated_providers` enumerating a registered profile correctly, regardless
  of which provider is currently selected
- `supports_health_check=False` cleanly opting a provider out of doctor's `/models` probe,
  which the bundled `xiaomi` provider documents by example
