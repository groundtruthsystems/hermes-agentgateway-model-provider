# Hermes AgentGateway Model Provider

## Change Log

One paragraph per completed track, newest first. Each entry is at most four sentences and records
what changed and why — the task breakdown lives in git history.

### 2026-08-05 — OAuth client-credentials model provider MVP (oauth_provider_mvp_20260804)

Added the initial Hermes Agent model provider that reaches an OAuth-protected,
OpenAI-compliant agentgateway endpoint using the OAuth 2.0 client-credentials grant, with
in-memory token caching, proactive refresh before expiry, single-flight concurrent
refresh, and credential rotation that takes effect without restarting the host. This was
needed because Hermes Agent supports several OAuth flows but not client credentials, so a
gateway requiring machine-to-machine tokens was unreachable except by minting the
long-lived static key such gateways exist to prevent. Verifying against a live install
established three things no documentation states and which the code alone does not
explain: configuration must be loaded lazily because provider discovery runs before
`$HERMES_HOME/.env` is read, and validating at import makes a correctly configured
provider silently disappear rather than fail; the documented `hermes_agent.plugins` entry
point does not register a model provider, so the drop-in directory is required alongside
the pip install; and `hermes doctor` is a guaranteed false negative here because it probes
the gateway with the resolved `api_key`, which for this provider is the client secret
rather than an exchanged token. Two deliberate scope decisions carry forward — `401`
invalidate-and-retry is out of scope because the injection hook never observes responses,
and tenant routing headers are operator-configured via `AGENTGATEWAY_EXTRA_HEADERS` rather
than hardcoded; the full host integration contract is recorded in
`.ai/sebenza/tech-stack.md`.
