# Hermes AgentGateway Model Provider

## Summary

A custom model-provider plugin for [Hermes Agent](https://hermes-agent.nousresearch.com/) that lets
it consume models from an OAuth-protected, OpenAI-compliant endpoint served by agentgateway. Hermes
Agent natively authenticates to model endpoints with static API keys and has no support for the
OAuth 2.0 client-credentials grant, which makes enterprise gateways requiring machine-to-machine
tokens unreachable. This plugin closes that gap: it exchanges a configured client ID and secret for a
short-lived access token, caches and transparently refreshes it before expiry, and presents it as the
bearer credential on every chat-completions call — so operators get short-lived, auditable
credentials instead of long-lived static keys, and application engineers consuming models through
Hermes notice nothing but that it works.

## Problem

Hermes Agent's model-provider contract offers six authentication modes: `api_key`,
`oauth_device_code`, `oauth_external`, `copilot`, `aws_sdk`, and `external_process`. All six assume
either a static secret or a human-in-the-loop sign-in. None implements the OAuth 2.0
**client-credentials** grant (RFC 6749 §4.4) — the standard way a non-interactive service
authenticates itself.

Consequently, any Hermes deployment pointed at an enterprise AI gateway that requires
machine-to-machine tokens cannot authenticate at all. The workaround — minting a long-lived static
key — is precisely what such gateways exist to prevent.

## Users

| Persona | Relationship to the product |
|---|---|
| **Platform / infra engineers** | Install and configure the plugin: register the OAuth client, set the token URL and model base URL, deploy credentials. Primary operators. |
| **AI / application engineers** | Consume models through Hermes. Should never interact with the plugin directly — success means it is invisible to them. |
| **External / customer operators** | Run their own Hermes + gateway stack against their own IdP. The plugin must not encode any Ground Truth Systems-specific assumptions. |

## Goals (v1)

1. **Client-credentials token exchange** — POST `grant_type=client_credentials` with a configured
   client ID and secret to a configurable IdP token endpoint; parse `access_token` and `expires_in`.
2. **Transparent token lifecycle** — cache the token in memory and refresh proactively before expiry
   with a configurable safety margin, so an expiry-driven `401` cannot occur in practice. A `401` that
   does occur produces a precise, actionable error distinguishing clock skew, revocation, and
   misconfiguration.
3. **Bearer injection on every inference call** — present the current token as
   `Authorization: Bearer <token>` on requests to the OpenAI-compliant endpoint.
4. **Conformance to the Hermes plugin contract** — subclass `ProviderProfile`, register via
   `register_provider()`, declare `api_mode: chat_completions`, ship a `plugin.yaml` manifest.
5. **Installable distribution** — publish with a `[project.entry-points."hermes_agent.plugins"]`
   entry point **and** a drop-in directory for `$HERMES_HOME/plugins/model-providers/`.
   *Corrected 2026-08-05 from live verification:* these are not alternatives. Hermes'
   model-provider registry is populated by a directory scan that never reads entry points,
   so pip provides importability and the drop-in provides discovery. Both are required.
   See `tech-stack.md` → Host integration contract.
6. **Credential hygiene** — secrets sourced from environment/`.env`, never from tracked config;
   tokens and secrets never logged.
7. **Live model catalog** — override `fetch_models` so the catalog request authenticates with the bearer
   token, and the model picker lists what the gateway actually serves.

## Non-goals (v1)

- **`401` invalidate-and-retry** — deferred, on a design finding rather than a preference. The documented
  injection seam (`build_api_kwargs_extras`) is called while *building* a request and never observes the
  response, and no `ProviderProfile` hook is response-aware. Gaining response visibility would mean
  depending on Hermes Agent internals. v1 therefore *prevents* expiry-driven `401`s via a refresh buffer
  instead of recovering from them; the fix is being pursued upstream as a request for a response-aware
  auth hook.
- **OAuth `scope` and `audience` parameters** — deferred. Expected to be the first follow-up, as most
  production IdPs require at least one.
- **mTLS / private-key-JWT client authentication** — client secret only.
- ~~**Live model catalog discovery** (`fetch_models`)~~ — **moved into v1 scope (2026-08-04).** Planning
  found it is near-free: the base class already implements the fetch, and overriding it to use our bearer
  token is a few lines. Left out, the base implementation would authenticate with the `api_key`
  placeholder and fail, leaving the model picker empty — so excluding it cost more than including it.
- **Other grant types** — no device code, authorization code, or refresh-token flows.
- **Non-`chat_completions` API modes** — no `anthropic_messages`, `codex_responses`, or
  `bedrock_converse`.
- **Forking or patching Hermes Agent** — this is an out-of-tree plugin; it must work against upstream
  unmodified.

## Success criteria

- A Hermes Agent session, configured only with a client ID, secret, token URL, and base URL,
  completes a chat exchange against an OAuth-protected agentgateway endpoint.
- A session running longer than the token's lifetime continues working across at least one refresh,
  with no user-visible interruption.
- No static, long-lived API key exists anywhere in the configuration.
- An external operator can install and configure the plugin from the README alone, against a
  third-party IdP unrelated to Ground Truth Systems.
- Test coverage exceeds 80%, with the token-lifecycle logic covered for expiry, refresh, and
  `401`-retry paths.

## Key constraints & risks

- **The injection point is narrowed but not settled.** `ProviderProfile.default_headers` is a *static*
  dict evaluated once, and credentials conventionally resolve from the `env_vars` tuple — neither is
  designed for a value that rotates mid-session. The `agency_sdk` reference implementation proves the
  general pattern (a per-request `httpx.Auth` hook that re-reads a cached, auto-refreshing token), but
  Hermes Agent constructs the OpenAI client itself, so the exact seam must still be confirmed against
  upstream source. Two candidates are recorded in `tech-stack.md`; choosing between them is the first
  question for the design stage.
- **Upstream contract drift.** The plugin depends on internal Hermes APIs (`providers.base`,
  `register_provider`). Upstream changes could break it; pin and test against a known Hermes version.
- **Clock skew and thundering herd.** Refresh timing must tolerate clock drift and avoid concurrent
  duplicate token requests from parallel calls.
- **Public repository.** AGPL-3.0 and publicly published — no internal hostnames, client IDs, or
  tenant identifiers in code, tests, docs, or fixtures.

## References

- [Hermes Agent](https://hermes-agent.nousresearch.com/) ·
  [model-provider plugin contract](https://github.com/NousResearch/hermes-agent/blob/main/website/docs/developer-guide/model-provider-plugin.md) ·
  [provider configuration](https://github.com/NousResearch/hermes-agent/blob/main/website/docs/integrations/providers.md)
- [agentgateway](https://agentgateway.dev/) — the OpenAI-compliant endpoint this provider targets
- RFC 6749 §4.4 — OAuth 2.0 Client Credentials Grant
