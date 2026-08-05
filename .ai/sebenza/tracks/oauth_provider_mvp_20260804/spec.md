# Spec — OAuth Client-Credentials Model Provider MVP

**Track:** `oauth_provider_mvp_20260804` · **Type:** feature · Refines
[design.md](./design.md)

## Overview

Deliver the first working version of the plugin: an out-of-tree Hermes Agent model provider named
`agentgateway` that authenticates to an OAuth-protected, OpenAI-compliant agentgateway endpoint using
the OAuth 2.0 client-credentials grant, with transparent token caching and refresh.

The injection seam is settled (see `design.md` → Overview): `ProviderProfile.build_api_kwargs_extras`
returns `extra_headers`, which the transport merges into the per-request
`chat.completions.create()` kwargs. This uses only the documented plugin contract.

This spec refines the design's `## Open Questions for Refinement`. Four are now decided (provider and
variable naming, default expiry, model catalog, credential rotation); two become the Phase 2
verification gate; the remainder are recorded under [Deferred](#deferred-to-follow-up-tracks).

## Configuration contract

All configuration is environment-based. Secrets live in `$HERMES_HOME/.env` or the process environment
— never in a tracked file, never with a default.

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `AGENTGATEWAY_CLIENT_ID` | yes | — | OAuth client identifier |
| `AGENTGATEWAY_CLIENT_SECRET` | yes | — | OAuth client secret. No default. Never logged. |
| `AGENTGATEWAY_TOKEN_URL` | yes | — | IdP token endpoint. **HTTPS enforced at load.** |
| `AGENTGATEWAY_BASE_URL` | yes | — | Gateway base URL; also serves the `*_BASE_URL` user-override convention |
| `AGENTGATEWAY_REFRESH_BUFFER` | no | `60` | Seconds before expiry at which the token is refreshed |
| `AGENTGATEWAY_TOKEN_TIMEOUT` | no | `30` | Timeout in seconds for the token request |
| `AGENTGATEWAY_MAX_RETRIES` | no | `3` | Bounded retries against the token endpoint |
| `AGENTGATEWAY_DEFAULT_EXPIRY` | no | `300` | Fallback lifetime when the IdP supplies neither `expires_in` nor a JWT `exp` |

**Provider identity:** `name = "agentgateway"`, `aliases = ("agentgateway-oauth", "agw")`,
`api_mode = "chat_completions"`. Operators select it with `model.provider: agentgateway` in
`config.yaml`.

**`env_vars` declaration:** `("AGENTGATEWAY_CLIENT_SECRET", "AGENTGATEWAY_BASE_URL")` — the secret so
Hermes credential resolution, `doctor`, and the setup wizard see a credential present, and the trailing
`*_BASE_URL` entry per the plugin contract's user base-URL override convention. The `api_key` Hermes
derives from this is a placeholder; the per-request `extra_headers` value takes precedence (verified in
Phase 2).

## Functional requirements

| ID | Requirement |
|---|---|
| **FR-1** | Register the profile via `register_provider()` at module import — the only import-time side effect. Declare `api_mode: chat_completions`. Ship `plugin.yaml` with `name`, `kind: model-provider`, `version`, `description`, `author`. |
| **FR-2** | Validate all configuration: required values present, numeric values parseable and positive, and both URL schemes **must be HTTPS**. A non-HTTPS URL is rejected outright, not warned about — it would transmit a client secret or access token in plaintext. **Amended 2026-08-04:** validation happens on **first use**, not at import. See below. |

### FR-2 amendment — validation must be deferred, not eager

Found by testing against a live Hermes Agent v0.20.0, and it is the difference between
the plugin working and silently not existing.

Hermes runs provider discovery **before** `$HERMES_HOME/.env` is loaded into the
environment. A plugin that reads configuration at import time therefore sees an empty
environment and raises; `_import_plugin_dir` catches that, logs a warning, and **drops the
plugin**. The result is that a perfectly configured provider never appears at all.

Measured: with `.env` loaded before discovery, `list_providers()` returns 38 and
`agentgateway` is present. With discovery first — which is what the `hermes` CLI does —
it returns 37 and the provider is absent, with only a warning in the log.

The original FR-2 wording ("failure must occur before the first inference request") is
therefore unachievable: the plugin's import happens before the configuration exists.
Hermes' own bundled providers avoid this by declaring static fields and resolving
credentials later.

**Resolution.** `register()` no longer validates. It registers a profile wired to a
`LazyTokenSource` that loads and validates configuration on the first `bearer_token()`
call, under a lock, and caches it. The same `ConfigurationError` messages are raised —
just at first request rather than at import. The provider is therefore always visible to
`hermes doctor` and the model picker, which is what lets an operator *diagnose* a
misconfiguration instead of wondering where the provider went.

Confirmed end to end: `hermes doctor` reports
`✗ agentgateway (OAuth) (invalid API key)` followed by
`Check AGENTGATEWAY_CLIENT_SECRET in .env` — Hermes derives that hint from the `env_vars`
declaration, so the placeholder-credential decision pays off here too.
| **FR-3** | Exchange credentials for a token: `POST <token_url>` with form-encoded body `grant_type=client_credentials`, `client_id`, `client_secret`. Parse `access_token` from the JSON response. |
| **FR-4** | Resolve expiry in strict priority order: (1) `expires_in` from the token response; (2) the `exp` claim of an unverified JWT decode; (3) `AGENTGATEWAY_DEFAULT_EXPIRY`. An opaque (non-JWT) token must **not** be treated as expired — that defect causes a token fetch on every request. |
| **FR-5** | Cache the token and its resolved expiry in memory. Treat it as stale once `now >= expiry - refresh_buffer` and refresh before use. |
| **FR-6** | Guard cache access with double-checked locking. At most one token exchange may be in flight; concurrent callers wait for it and reuse its result. No check-then-act on the cache. |
| **FR-7** | Retry the token endpoint on 5xx and network errors, bounded by `AGENTGATEWAY_MAX_RETRIES` with backoff between attempts. A 4xx fails immediately — retrying invalid credentials is pointless and may trigger IdP lockout. |
| **FR-8** | Re-read credentials from the environment on each refresh, so a secret rotated at the IdP takes effect at the next refresh without restarting Hermes Agent. |
| **FR-9** | Override `build_api_kwargs_extras` to return `({}, {"extra_headers": {"Authorization": f"Bearer {token}"}})`, reading the current cached token on every call. |
| **FR-10** | If the incoming context indicates a `request_overrides` entry that would replace `extra_headers` or `Authorization`, raise a clear error naming the conflicting configuration key. Never allow a request to proceed unauthenticated. |
| **FR-11** | Override `fetch_models` so the catalog request authenticates with the bearer token rather than the `api_key` placeholder. Return `None` on failure so the caller falls back to `fallback_models`. |
| **FR-12** | Route every credential through a single redaction helper. Hold the secret in a wrapper type whose `__repr__` and `__str__` are redacted, so accidental interpolation cannot disclose it. Use a fixed mask — never a prefix, suffix, or "last 4". |
| **FR-13** | Provide distinct error types: `ConfigurationError` (load-time, operator-fixable) and `TokenExchangeError` (IdP interaction). An IdP failure and a gateway failure must never produce the same message. Every message states what failed, why, and the one next action. |
| **FR-14** | Distribute two ways: a pip package exposing `[project.entry-points."hermes_agent.plugins"]`, and a drop-in directory installable to `$HERMES_HOME/plugins/model-providers/agentgateway/`. **Amended 2026-08-04 after verification against a real Hermes Agent v0.20.0:** these are not alternatives — **both are required**. See below. |

### FR-14 amendment — the pip entry point alone does not register a model provider

Verified against a live Hermes Agent v0.20.0 installation, not inferred from docs.

`providers/__init__.py::_discover_providers` populates the model-provider registry from
exactly three sources: bundled `plugins/model-providers/<name>/`, user
`$HERMES_HOME/plugins/model-providers/<name>/`, and legacy `providers/<name>.py`. Each is
imported and expected to call `register_provider()` **at module level**. It never reads
entry points.

The `hermes_agent.plugins` group *is* consumed, but by `hermes_cli/plugins.py` — the
general plugin system for hooks and commands — and its `_load_entrypoint_module` returns
`ep.load()`, which yields the callable **without calling it**. So a pip-only install is
listed by `hermes plugins list` yet absent from `list_providers()` and unusable.

Consequence: the pip install provides *importability*, and the drop-in directory provides
*discovery*. The README documents both steps as mandatory. The `plugins enable` flag is
irrelevant to model providers, so `not enabled` in `hermes plugins list` is expected.

Measured: 37 providers before installing the drop-in, 38 after, with `agentgateway`
resolvable by name and by both aliases.

## Non-functional requirements

| ID | Requirement |
|---|---|
| **NFR-1** | Zero added network round trips on a cache hit — the common case. One token exchange per token lifetime. |
| **NFR-2** | No persistence of any kind. The plugin writes no token file, no config file, and no log file of its own. |
| **NFR-3** | Thread-safe under concurrent request building, with a single in-flight refresh. |
| **NFR-4** | Add no new runtime dependency the host lacks. Declare permissive ranges only — **never** an exact `==` pin on a host-provided package, which would break pip resolution inside the host environment. |
| **NFR-5** | Support Python 3.11, 3.12, and 3.13, verified in CI against a pinned Hermes Agent version. |
| **NFR-6** | Coverage >80% overall and **100% branch coverage** on the credential and token-lifecycle modules. |
| **NFR-7** | **Never log request or response bodies**, at any level. Prompt and completion traffic may contain PHI; this prohibition is what keeps the plugin a conduit rather than a processor. It is a compliance control, not a style preference. |
| **NFR-8** | No Ground Truth Systems identifier, hostname, tenant routing header, or real credential in code, tests, fixtures, docs, or built artifacts. Example values use reserved example domains. |
| **NFR-9** | `ruff check`, `ruff format --check`, and `mypy --strict` clean. |
| **NFR-10** | No unit test may touch the network; all HTTP is stubbed with `respx`. |

## Acceptance criteria

1. A Hermes Agent session configured with only the four required variables completes a chat exchange
   against an OAuth-protected agentgateway endpoint. *(UC-3)*
2. A session outliving its token's lifetime continues working across at least one refresh with no
   user-visible interruption. *(UC-4)*
3. An IdP returning an **opaque** (non-JWT) access token with `expires_in` produces exactly one token
   exchange per lifetime — not one per request.
4. An IdP returning neither `expires_in` nor a JWT `exp` falls back to the 300s default without error.
5. Concurrent request building results in **exactly one** token exchange.
6. A client secret rotated at the IdP takes effect at the next refresh with no restart. *(FR-8)*
7. Missing, malformed, or non-HTTPS configuration fails at load with a message naming the variable and
   the fix. *(UC-2, UC-5)*
8. An IdP outage and a gateway rejection produce clearly different, actionable errors. *(UC-5)*
9. No credential appears in any log line, exception message, `repr`, traceback, or test output — asserted
   by a regression test.
10. A `request_overrides` collision on `Authorization` raises rather than sending an unauthenticated
    request.
11. The model picker lists models fetched live from the gateway. *(FR-11)*
12. The package installs into a real Hermes Agent environment with **no pip resolution conflict**, and
    the provider appears healthy in `hermes doctor`.
13. Coverage gates met; `ruff` and `mypy --strict` clean on Python 3.11, 3.12, and 3.13.

## Out of scope

- **`401` invalidate-and-retry.** The chosen seam never observes responses and no `ProviderProfile` hook
  is response-aware. v1 prevents expiry-driven `401`s via the refresh buffer instead. Pursued upstream as
  a request for a response-aware auth hook.
- **OAuth `scope` and `audience`** — likely the first follow-up, as most production IdPs require at least
  one.
- **mTLS / private-key-JWT client authentication** — client secret only.
- **Other grant types** — no device code, authorization code, or refresh-token flows.
- **Non-`chat_completions` API modes** — no `anthropic_messages`, `codex_responses`, `bedrock_converse`.
- **Forking or patching Hermes Agent** — out-of-tree only, against upstream unmodified.
- **Persistent or cross-process token cache** — per-process by design. Operators running N processes
  should expect N token exchanges per lifetime.
- **Authenticating the async auxiliary client path** — decided 2026-08-04 after the Phase 2 gate. That
  path reads the static `profile.default_headers` and never calls `build_api_kwargs_extras`, so a
  rotating token cannot reach it. A `default_headers` property would only refresh per client
  construction, leaving a long-lived async client with a stale token — a weaker guarantee presented as a
  fix, so it was rejected for v1. **The README must state that auxiliary models routed through the async
  client are not authenticated by this plugin, and recommend configuring a separate provider for
  auxiliary models.** `trajectory_compressor.py` builds its client directly and consults no profile, so
  it cannot be covered by any plugin-side mechanism at all.

## Deferred to follow-up tracks

Carried forward from the design's open questions, not resolved here:

- Which Hermes Agent version to pin and how CI obtains it — settled during Phase 1/6 implementation.
- Opening the upstream issue proposing a response-aware auth hook.
- OAuth `scope`/`audience` support.

## Verification gate (Phase 2) — PASSED 2026-08-04

Both load-bearing assumptions were settled before any token machinery was built.

1. **Does per-request `extra_headers` override the client-level `Authorization` derived from `api_key`?**
   **Yes.** `tests/test_seam_extra_headers.py` proves it against the real SDK on **`openai==2.24.0`**
   (the version Hermes Agent pins) and on 2.53.0, with a control case confirming the `api_key` is used
   when no override is supplied, and a third case confirming the override is per-request rather than
   cached on the client. FR-9 and the `env_vars` placeholder decision stand.
2. **Is `build_api_kwargs_extras` invoked on the async path, and would a synchronous refresh block the
   event loop?** **No.** Both non-plugin callers are plain synchronous functions:
   `agent/transports/chat_completions.py` (main chat, made concurrent by a background thread rather than
   asyncio) and `_build_call_kwargs` in `agent/auxiliary_client.py`. **Decision: a plain synchronous
   refresh with double-checked locking.** No async token source, no thread executor.

### Gap discovered during the gate

The **async auxiliary client** path (`auxiliary_client.py:5659`, headers at `:5621-5632`) sources
provider headers from the static `profile.default_headers` field and never calls
`build_api_kwargs_extras`. A rotating token cannot ride on that field as declared, so auxiliary calls
made through the async client are **not** covered by FR-9.

`default_headers` is read as an attribute at client-construction time, so exposing it as a property that
mints the current token would cover this path — weaker than the per-request guarantee, but a real
mitigation. Recorded as design open question 2a; the decision affects Phase 5 scope.

Additionally, `trajectory_compressor.py` builds `AsyncOpenAI` directly and consults no profile, so no
plugin-side mechanism can cover it.
