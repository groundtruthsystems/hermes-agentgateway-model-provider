# Out-of-tree model providers are second-class in four code paths that resolve providers against static tables instead of the registry

**Version:** Hermes Agent v0.20.0 (git install, Python 3.11.15)
**Context:** building an out-of-tree model provider plugin that authenticates with the
OAuth 2.0 client-credentials grant, following
`website/docs/developer-guide/model-provider-plugin.md`.

The plugin itself works — main chat, streaming, model catalog and token refresh all
behave correctly. But four separate code paths resolve providers against static tables
or the external models.dev catalog rather than the live registry that
`register_provider()` populates. Each produces a distinct symptom, and none is
discoverable from the documentation.

Findings are ordered by impact. All were measured on a live install, not inferred.

---

## 1. `build_api_kwargs_extras` is never called for auxiliary tasks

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

### Suggested fix

Resolve the effective provider for auxiliary tasks the same way the main transport does,
before this lookup — so `provider: auto` resolves to the concrete main provider name
rather than a value that misses the registry.

### Workaround

Expose `default_headers` as a property returning the current credential. It works
because the attribute is read at client-construction time, but it is materially weaker
than the per-request hook: a long-lived client holds whatever token it was built with.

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

## 4. `hermes doctor` connectivity probe bypasses `fetch_models`

**Impact: low — false negative only.**

Doctor probes `<base_url>/models` itself with the resolved `api_key`
(`hermes_cli/doctor.py:~2300-2325`) and never calls `ProviderProfile.fetch_models`. For a
provider whose declared credential is not a bearer token — e.g. an OAuth *client secret*
exchanged for a short-lived access token — the probe sends the wrong credential and the
endpoint rejects it:

```
✗ agentgateway (OAuth) (invalid API key)
  → Check AGENTGATEWAY_CLIENT_SECRET in .env
```

The credential is correct; the probe is asking the wrong question. Reproduced by sending
the raw client secret as a bearer by hand and observing the identical rejection.

### Suggested fix

Prefer `profile.fetch_models(...)` when the profile overrides it, falling back to the
direct probe otherwise. The override exists precisely so a provider can describe how to
authenticate a catalog request.

---

## Common theme

All four stem from provider identity being resolved against static tables
(`PROVIDER_TO_MODELS_DEV`, `PROVIDER_REGISTRY` snapshots) or the models.dev catalog,
rather than the runtime registry that `register_provider()` fills. The plugin system is
well-designed and the documented `ProviderProfile` contract is genuinely sufficient for
main chat — these are the seams where an out-of-tree provider becomes second-class.

Happy to supply a patch for any of these if that is useful. Item 1 has the most real
impact; item 3 is the cheapest to fix, even if only in the docs.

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
