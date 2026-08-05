# Design — OAuth Client-Credentials Model Provider MVP

**Track:** `oauth_provider_mvp_20260804` · **Type:** feature · **Status:** backlog

## Overview

This feature delivers the first working version of the Hermes AgentGateway Model Provider: an
out-of-tree Hermes Agent model provider plugin that authenticates to an OAuth-protected,
OpenAI-compliant agentgateway endpoint using the OAuth 2.0 client-credentials grant.

The central design question — *where does a rotating bearer token get injected, given that Hermes Agent
constructs the OpenAI client itself?* — is **resolved**. Upstream source confirms a documented,
per-request seam:

- `ProviderProfile.build_api_kwargs_extras()` returns `(extra_body_additions, top_level_kwargs)`.
- The transport merges `top_level_kwargs` directly into `api_kwargs`
  (`agent/transports/chat_completions.py:672`).
- `api_kwargs` is documented as *"Build `chat.completions.create()` kwargs"*
  (`agent/transports/chat_completions.py:356`).
- Therefore returning `{"extra_headers": {"Authorization": f"Bearer <token>"}}` stamps a freshly-read
  cached token onto every request, using only the public plugin contract.

Two earlier assumptions were **corrected** by reading source:

1. `ProviderProfile.default_headers` is consumed by `fetch_models` — the *model catalog* request
   (`providers/base.py:228`) — not by inference. It is not an inference injection point.
2. The transport creates and closes an OpenAI client **per request**
   (`agent/chat_completion_helpers.py:592`, `:623`), so the "long-lived client freezes a stale token"
   problem that shaped the `agency_sdk` reference does not apply here.

The bundled Vercel `ai-gateway` provider (`plugins/model-providers/ai-gateway/__init__.py`, 43 lines)
is the structural template: subclass `ProviderProfile`, override `build_api_kwargs_extras`, instantiate,
`register_provider()`.

### Scope decision: prevention over recovery

`build_api_kwargs_extras` is invoked while *building* a request and never observes the response, so it
**cannot** implement "recover from a `401` by re-authenticating and retrying once". No `ProviderProfile`
hook is response-aware. Rather than depend on Hermes internals to gain response visibility, this design
**prevents** expiry-driven `401`s instead of recovering from them:

- A generous, configurable refresh buffer (default 60s) makes an expiry-driven `401` effectively
  impossible.
- A real `401` becomes a precise, actionable error distinguishing clock skew, revocation, and
  misconfiguration.
- `401` invalidate-and-retry moves to a follow-up, pursued upstream as a request for a response-aware
  auth hook.

This keeps the plugin entirely within the documented contract, which is the primary reliability goal for
an out-of-tree plugin. `product.md` goal #2 is amended accordingly.

## Actors

| Actor | Kind | Role in this feature |
|---|---|---|
| **Platform / Infra Engineer** | Human (primary) | Registers the OAuth client at the IdP, configures the plugin, verifies health. |
| **AI / Application Engineer** | Human (consumer) | Runs Hermes Agent sessions. Success means never encountering this plugin. |
| **External / Customer Operator** | Human | Same as Platform Engineer, but against their own IdP and gateway. Constrains the design to carry no Ground Truth Systems specifics. |
| **Identity Provider (IdP)** | External system | Issues access tokens via the client-credentials grant. Source of truth for tokens. |
| **agentgateway** | External system | Serves the OpenAI-compliant inference endpoint; validates the bearer token. |
| **Hermes Agent** | Host system | Loads the plugin in-process, builds requests, owns the retry loop. |

## Use Cases

- **UC-1 — Configure the provider.** The Platform Engineer sets the client ID, client secret, token URL,
  and gateway base URL, and selects the provider in `config.yaml`.
- **UC-2 — Verify configuration and health.** The Platform Engineer runs a health check and gets
  confirmation that configuration is complete and the token endpoint is reachable — with no credential
  value echoed.
- **UC-3 — Run a model session.** The Application Engineer sends a message; the plugin supplies a valid
  bearer token and the completion returns normally.
- **UC-4 — Refresh the access token before expiry.** During a session longer than the token lifetime, the
  plugin obtains a new token before the old one expires, with no visible interruption.
- **UC-5 — Diagnose an authentication failure.** When configuration is wrong, the secret is invalid, or
  the IdP is unreachable, the operator gets an error naming what failed, why, and the one next action —
  distinguishing an IdP failure from a gateway failure.

```mermaid
flowchart LR
    PE["Platform /<br/>Infra Engineer"]
    AE["AI / Application<br/>Engineer"]
    EO["External /<br/>Customer Operator"]
    IDP["Identity Provider<br/>(external)"]
    AGW["agentgateway<br/>(external)"]

    UC1(["UC-1 Configure the provider"])
    UC2(["UC-2 Verify configuration and health"])
    UC3(["UC-3 Run a model session"])
    UC4(["UC-4 Refresh token before expiry"])
    UC5(["UC-5 Diagnose an auth failure"])

    PE --- UC1
    PE --- UC2
    PE --- UC5
    EO --- UC1
    EO --- UC2
    AE --- UC3
    UC3 -.-> UC4
    UC1 --- IDP
    UC2 --- IDP
    UC4 --- IDP
    UC3 --- AGW
    UC5 --- IDP
    UC5 --- AGW
```

*Mermaid has no native use-case diagram; this approximates UML with actors on the left, use cases as
rounded nodes, and a dotted line for the `<<include>>`-style relationship from UC-3 to UC-4.*

## Activity — Token acquisition and refresh

Warranted here: the token path is the feature's only branching logic, and its branches are where the
reference implementation's defects live.

```mermaid
flowchart TD
    A["Hermes builds a request<br/>calls build_api_kwargs_extras"] --> B{"Token cached?"}
    B -- No --> E["Acquire token"]
    B -- Yes --> C{"Now >= expiry - refresh_buffer?"}
    C -- No --> D["Return cached token"]
    C -- Yes --> E

    E --> F["Acquire lock"]
    F --> G{"Re-check under lock:<br/>still stale?"}
    G -- No --> H["Another thread refreshed;<br/>return its token"]
    G -- Yes --> I["POST grant_type=client_credentials<br/>to token URL"]

    I --> J{"HTTP status"}
    J -- "2xx" --> K["Parse access_token"]
    J -- "5xx / network" --> L{"Retries left?"}
    L -- Yes --> M["Backoff"] --> I
    L -- No --> N["Raise TokenExchangeError<br/>(redacted)"]
    J -- "4xx" --> N

    K --> O{"expires_in present?"}
    O -- Yes --> P["expiry = now + expires_in"]
    O -- No --> Q{"Token is a JWT<br/>with exp?"}
    Q -- Yes --> R["expiry = exp"]
    Q -- No --> S["expiry = now + conservative default"]

    P --> T["Cache token + expiry;<br/>release lock"]
    R --> T
    S --> T
    T --> U["Return token"]
    D --> V["Stamp extra_headers<br/>Authorization: Bearer"]
    H --> V
    U --> V
    V --> W["Hermes sends request<br/>to agentgateway"]
```

The `expires_in` → JWT `exp` → conservative-default chain directly fixes the reference implementation's
worst defect: it derives expiry *only* from a JWT `exp`, treating any decode failure as expired, which
against an opaque-token IdP causes a token fetch on **every request**.

## Class

```mermaid
classDiagram
    class ProviderProfile {
        <<upstream, hermes-agent>>
        +str name
        +tuple aliases
        +str api_mode
        +tuple env_vars
        +str base_url
        +dict default_headers
        +build_api_kwargs_extras(**ctx) tuple
        +fetch_models(...) list
    }

    class AgentGatewayOAuthProfile {
        -TokenSource _token_source
        +build_api_kwargs_extras(**ctx) tuple
    }

    class OAuthProviderConfig {
        +str client_id
        +SecretStr client_secret
        +str token_url
        +str base_url
        +float refresh_buffer
        +float timeout
        +int max_retries
        +from_env() OAuthProviderConfig
        +validate() None
    }

    class ClientCredentialsTokenSource {
        -OAuthProviderConfig _config
        -str _token
        -float _expires_at
        -Lock _lock
        +bearer_token() str
        -_is_stale() bool
        -_exchange() TokenResponse
        -_resolve_expiry(TokenResponse) float
    }

    class TokenResponse {
        +str access_token
        +int expires_in
        +str token_type
    }

    class ConfigurationError {
        <<exception>>
    }
    class TokenExchangeError {
        <<exception>>
    }

    ProviderProfile <|-- AgentGatewayOAuthProfile
    AgentGatewayOAuthProfile --> ClientCredentialsTokenSource : delegates
    ClientCredentialsTokenSource --> OAuthProviderConfig : reads
    ClientCredentialsTokenSource ..> TokenResponse : parses
    ClientCredentialsTokenSource ..> TokenExchangeError : raises
    OAuthProviderConfig ..> ConfigurationError : raises
```

`ClientCredentialsTokenSource` is deliberately decoupled from `ProviderProfile` — it has no Hermes
imports, so it is unit-testable without the host and reusable if the injection seam ever changes.

## Component

```mermaid
flowchart TB
    subgraph HOST["Hermes Agent process (Python)"]
        direction TB
        TRANSPORT["chat_completions transport<br/>builds api_kwargs, owns retry"]
        REGISTRY["providers registry<br/>register_provider()"]
        subgraph PLUGIN["hermes-agentgateway-model-provider (this plugin)"]
            direction TB
            PROFILE["AgentGatewayOAuthProfile<br/>build_api_kwargs_extras"]
            TOKEN["ClientCredentialsTokenSource<br/>cache + lock + refresh"]
            CONFIG["OAuthProviderConfig<br/>env parsing + validation"]
            REDACT["redaction + errors"]
        end
        SDK["openai SDK client<br/>(built per request)"]
    end

    ENV[("Environment / .env<br/>client id, secret, URLs")]
    IDP["Identity Provider<br/>POST /token"]
    AGW["agentgateway<br/>POST /v1/chat/completions"]

    ENV -->|"read at load"| CONFIG
    CONFIG --> TOKEN
    REGISTRY -->|"discovers at import"| PROFILE
    TRANSPORT -->|"per request"| PROFILE
    PROFILE -->|"bearer_token()"| TOKEN
    TOKEN -->|"HTTPS: client_credentials"| IDP
    IDP -->|"access_token, expires_in"| TOKEN
    PROFILE -->|"extra_headers"| TRANSPORT
    TRANSPORT --> SDK
    SDK -->|"HTTPS: Bearer token"| AGW
    TOKEN --> REDACT
    PROFILE --> REDACT
```

## Architecture

### Business Architecture

**Capability affected:** secure, governed access to large language models from an agent runtime. The
plugin is a small enabler on a critical path — without it, a Hermes Agent deployment cannot reach an
OAuth-protected gateway at all.

**Value delivered:**

- **Removes a class of standing credential.** Onboarding changes from "mint a long-lived API key" to
  "register an OAuth client", so the durable secret becomes exchangeable and revocable rather than a
  bearer key with indefinite life.
- **Unblocks enterprise gateway adoption.** Deployments previously excluded by an authentication gap
  become viable with no fork of Hermes Agent.
- **Builds external goodwill.** As a public AGPL-3.0 contribution it serves operators beyond Ground
  Truth Systems and demonstrates competence in the agent ecosystem.

**Business rules:**

1. No long-lived static API key may be used to reach the gateway.
2. A credential must be revocable at the IdP and take effect without a code change.
3. No credential may be committed, logged, or published.
4. The plugin must work against any conformant OAuth 2.0 client-credentials IdP — no vendor lock-in.

**Process impact:** provisioning moves from the model-endpoint owner to the IdP administrator.
Credential rotation becomes an IdP operation. Incident response for a leaked secret is rotation at the
IdP (see `workflow.md` → Leaked Credential).

```mermaid
flowchart LR
    subgraph CAP["Capability: governed model access"]
        C1["Credential provisioning"]
        C2["Runtime authentication"]
        C3["Model consumption"]
        C4["Revocation and rotation"]
    end
    IDPADM["IdP Administrator"] --> C1
    PE["Platform Engineer"] --> C1
    C1 --> C2
    C2 --> C3
    AE["Application Engineer"] --> C3
    IDPADM --> C4
    C4 --> C2
    C2 -. "this plugin's scope" .-> PLUGIN["Model provider plugin"]
```

**Decisions:** the plugin owns runtime authentication only; provisioning and revocation stay with the
IdP administrator.
**Risks:** an IdP outage becomes a hard model-access outage — a new dependency in the critical path,
mitigated only by caching (a cached token survives a short IdP outage).

### Application Architecture

**Components and responsibilities:**

| Component | Responsibility |
|---|---|
| `AgentGatewayOAuthProfile` | The only Hermes-facing surface. Subclasses `ProviderProfile`; overrides `build_api_kwargs_extras` to return `extra_headers` with the bearer token. Holds no token logic. |
| `ClientCredentialsTokenSource` | Owns the token: exchange, cache, staleness, thread-safe refresh, bounded retry. No Hermes imports. |
| `OAuthProviderConfig` | Reads and validates configuration from the environment at load. Fails fast and completely. |
| `errors` / `redaction` | Domain exceptions and the single redaction helper every message passes through. |
| `__init__.py` | Instantiates the profile and calls `register_provider()`. The only import-time side effect. |
| `plugin.yaml` | Manifest: `name`, `kind: model-provider`, `version`, `description`, `author`. |

**Interfaces:**

- *Inbound (host → plugin):* `build_api_kwargs_extras(**context) -> (dict, dict)`; `register_provider`
  at import; `ProviderProfile` fields for discovery and the model picker.
- *Outbound (plugin → IdP):* `POST <token_url>`, form-encoded `grant_type=client_credentials`,
  `client_id`, `client_secret`; expects `access_token` and ideally `expires_in`.
- *Outbound (plugin → gateway):* none directly. The plugin only contributes a header; Hermes and the
  openai SDK own the call.

**Request flow:** Hermes builds `api_kwargs` → calls `build_api_kwargs_extras` → profile asks the token
source for a bearer (cache hit, or refresh under lock) → profile returns
`({}, {"extra_headers": {"Authorization": "Bearer …"}})` → transport merges into `api_kwargs` → openai
SDK sends the request with the header.

**Decisions:**

1. **`extra_headers` via `build_api_kwargs_extras` is the injection seam** — documented, per-request,
   no internals.
2. **Token logic is Hermes-free**, so the seam can change without touching the token implementation.
3. **`env_vars` will advertise the client secret variable** so Hermes credential resolution, `doctor`,
   and the setup wizard see a credential present. The `api_key` Hermes derives is a placeholder; the
   per-request `extra_headers` value takes precedence.
4. **No `fetch_models`** in v1; a static `fallback_models` list is used.

**Risks:**

- **`request_overrides` collision.** User config writes straight into `api_kwargs[k] = v`
  (`chat_completions.py:699`), so a user-set `extra_headers` override would clobber our `Authorization`.
  Needs a documented warning and, if detectable, a startup check.
- **`extra_headers` precedence over the `api_key`-derived `Authorization` header is assumed, not yet
  proven.** Must be confirmed by integration test before the design is considered settled.
- **No response visibility** — accepted; see the scope decision above.

### Technical Architecture

**Runtime:** an in-process Python library inside the Hermes Agent process. No service, no container, no
listening port, no scheduler. All state is in memory and per-process.

**Deployment topology:** two supported paths — a pip install exposing the
`hermes_agent.plugins` entry point, and a drop-in directory at
`$HERMES_HOME/plugins/model-providers/<name>/`. User plugins override bundled plugins of the same name
(last-writer-wins in `register_provider`).

```mermaid
flowchart TB
    subgraph OPHOST["Operator host / container"]
        subgraph PROC["Hermes Agent process"]
            PLUG["model provider plugin<br/>in-memory token cache"]
        end
        DOTENV[("$HERMES_HOME/.env<br/>secrets")]
        CFG[("$HERMES_HOME/config.yaml<br/>provider selection")]
    end
    DOTENV --> PROC
    CFG --> PROC
    PROC -->|"HTTPS 443"| IDP["Identity Provider"]
    PROC -->|"HTTPS 443"| AGW["agentgateway"]
    AGW --> MODELS["Upstream model backends"]
```

**Technology choices:** Python 3.11–3.13 (matching upstream's window); `uv` toolchain with a committed
`uv.lock`; `httpx` for the token POST (already host-provided); `PyJWT` only for the `exp` fallback;
`hatchling` build backend. Permissive version ranges, never exact pins, for host-provided packages — a
competing `==` pin breaks pip resolution inside the host environment.

**Non-functional characteristics:**

| Concern | Target / approach |
|---|---|
| Latency overhead | Zero added round trips on a cache hit — the common case. One token round trip per token lifetime, amortised to near zero. |
| Availability | Inherits IdP availability for token acquisition; a cached token keeps the session alive through a short IdP outage. Bounded retry with backoff absorbs transient failures. |
| Concurrency | Thread-safe cache with double-checked locking; one in-flight refresh maximum, other callers wait. |
| Scalability | Per-process cache. N processes means N token exchanges — acceptable, and worth noting to IdP administrators sizing rate limits. |
| Observability | Debug-level logs for acquisition and refresh with values redacted. No new telemetry dependency. |
| Environments | Configuration entirely by environment variable, so dev/staging/prod differ only in values. |
| Supported versions | CI matrix over Python 3.11, 3.12, 3.13 against a pinned Hermes Agent version. |

**Decisions:** no persistent token store; no background refresh thread (refresh happens inline on the
request that observes staleness, keeping the model simple and avoiding a thread in someone else's
process).
**Risks:** upstream contract drift on `providers.base`.

#### Verified upstream findings (Phase 2 gate, 2026-08-04)

**1. The injection seam is proven.** `tests/test_seam_extra_headers.py` asserts against the real
`openai` SDK that a per-request `extra_headers` `Authorization` **overrides** the client-level header
derived from `api_key`, that the `api_key` is used when no override is supplied (control case), and that
the override is applied per request rather than cached on the client. Verified on **`openai==2.24.0`**
— the version Hermes Agent pins — and on 2.53.0. Design decision 3 (advertising a placeholder
credential via `env_vars`) therefore stands.

**2. A synchronous refresh cannot block an event loop — no async token source is needed.**
`build_api_kwargs_extras` has exactly two non-plugin, non-test callers, and **both are plain
synchronous `def`s**:

- `agent/transports/chat_completions.py` — the main chat path. `AsyncOpenAI` appears nowhere in this
  module or in `agent/chat_completion_helpers.py`; concurrency is achieved by running the sync call in a
  background thread (`interruptible_api_call`, `chat_completion_helpers.py:629`).
- `_build_call_kwargs` in `agent/auxiliary_client.py:~7957` — the auxiliary/compression path.

**Decision:** implement a plain synchronous, lock-guarded refresh with double-checked locking. The
hazard the `agency_sdk` reference acknowledges does not apply on this host, because there is no event
loop on the hook path. This resolves design open question 2.

**3. NEW GAP — the async auxiliary client path bypasses the per-request seam.**
`resolve_provider_client` (`auxiliary_client.py:5659`) builds both sync and async clients. For the
**async** client it sources provider headers from `profile.default_headers`
(`auxiliary_client.py:5621-5632`) and does **not** call `build_api_kwargs_extras`. `default_headers` is a
static dataclass field, so a rotating token cannot ride on it as declared.

*Mitigation to evaluate in Phase 5:* `default_headers` is read as an **attribute at client-construction
time** (`dict(_ph_async.default_headers)`), not captured once at import. Exposing it as a **property**
that mints the current bearer token would therefore cover this path with a per-client-construction
token. This needs care because `ProviderProfile` is a dataclass, and it is weaker than the per-request
guarantee: a long-lived async client would still freeze its token.

*Separately:* `trajectory_compressor.py` constructs `AsyncOpenAI` directly
(`trajectory_compressor.py:415-428`) and consults no profile at all, so it cannot be covered by any
plugin-side mechanism.

### Data Architecture

**Entities:**

| Entity | Lifetime | Store | Source of truth |
|---|---|---|---|
| `OAuthProviderConfig` | Process | Memory (read from env at load) | Operator environment / `.env` |
| Access token + expiry | Token lifetime | Memory only | Identity Provider |
| `TokenResponse` | Transient | Memory (not retained) | Identity Provider |

**Persistence: none.** The plugin writes nothing to disk — no token cache file, no config file, no log
file of its own. This is a deliberate decision: it removes an entire class of credential-at-rest risk,
at the cost of one token exchange per process start.

**Flow and lineage:** operator environment → `OAuthProviderConfig` (load time); IdP → `TokenResponse` →
in-memory token + derived expiry → `Authorization` header on outbound requests. Nothing flows back into
the plugin from the gateway.

**Expiry derivation** is the one non-trivial data rule, in strict order: `expires_in` from the token
response → unverified JWT `exp` → a conservative default. Recorded because getting this order wrong is
the reference implementation's most consequential defect.

**Classification:**

| Data | Classification | Handling |
|---|---|---|
| Client secret | **Secret** | Env only; never logged, persisted, or included in an exception; redaction helper mandatory. |
| Access token | **Secret** (short-lived) | Memory only; never logged or persisted. |
| Token URL, base URL, client ID | Configuration (low sensitivity) | May appear in logs; still excluded from the public repo as concrete values. |
| Prompts and completions | **Potentially PHI/PII** | **The plugin never reads, parses, transforms, or logs message content.** It contributes a header only. |

**PHI note:** in a healthcare deployment, prompt and completion traffic passing through agentgateway may
contain PHI. This plugin sits in that path but is not a processor of it — it does not touch bodies. The
binding rule that follows: **never log request or response bodies**, not even at debug level, and never
in a test fixture.

**Retention and governance:** no plugin-owned retention. Token issuance is auditable at the IdP;
request-level audit belongs to agentgateway. The plugin's audit contribution is limited to redacted
lifecycle events.

```mermaid
flowchart LR
    ENV[("Operator env / .env<br/>Secret")] -->|"load time"| CFG["OAuthProviderConfig<br/>memory"]
    CFG -->|"client_id + secret"| EX["Token exchange"]
    IDP["Identity Provider<br/>source of truth"] -->|"access_token, expires_in"| EX
    EX --> CACHE[("In-memory token + expiry<br/>Secret, no persistence")]
    CACHE -->|"Bearer header only"| REQ["Outbound request"]
    MSG["Prompts / completions<br/>potential PHI"] -.->|"passes through Hermes,<br/>never read by plugin"| REQ
    REQ --> AGW["agentgateway"]
```

**Decisions:** memory-only token storage; `expires_in` first for expiry.
**Risks:** a token could reach a log through a careless exception path — mitigated by the mandatory
redaction helper plus a regression test asserting redaction.

### Security Architecture

**Authentication and authorization:** the plugin is an OAuth 2.0 **client** performing the
client-credentials grant (RFC 6749 §4.4). It authenticates the *workload*, not a user. Authorization is
entirely the gateway's decision based on the presented token; the plugin makes no authorization
decisions and must not attempt to interpret token claims for access control.

**Data protection:**

- **In transit:** HTTPS required for both the token URL and the gateway base URL. A non-HTTPS token URL
  must be rejected at configuration time — sending a client secret over plaintext is unacceptable, and
  the failure must be loud rather than a warning.
- **At rest:** nothing at rest. No token file, no secret written by the plugin.
- **In memory:** secrets held in a wrapper type whose `__repr__`/`__str__` are redacted, so accidental
  interpolation cannot disclose them.

**Threat model (STRIDE):**

| Threat | Vector | Mitigation |
|---|---|---|
| **Spoofing** | An attacker with the client secret impersonates the workload | Short-lived tokens limit the window; secret never leaves the process; rotation at IdP is the response |
| **Tampering** | MITM alters the token request or response | HTTPS enforced; plaintext token URL rejected at config time |
| **Repudiation** | No record of which workload obtained a token | IdP issuance logs are the audit source; plugin emits redacted lifecycle events |
| **Information disclosure** | **Highest-severity risk.** Secret or token leaked via log, exception, `repr`, traceback, CI output, test fixture, or the public repo | Single mandatory redaction helper; no secret in exceptions; redacted secret wrapper; regression test asserting redaction; no real values anywhere in the repo |
| **Information disclosure (PHI)** | Plugin logs request bodies containing PHI | Absolute rule: never log request or response bodies |
| **Denial of service** | Token stampede floods the IdP; retry storm amplifies an outage | Lock-guarded single in-flight refresh; bounded retries with backoff; cached token absorbs short outages |
| **Elevation of privilege** | Over-broad token grants more access than needed | Out of scope for v1 (scope/audience deferred) — **explicitly recorded as a residual risk**; least privilege must be configured at the IdP for now |

**Compliance:**

- **HIPAA:** the plugin is a conduit, not a processor — it neither inspects nor persists PHI. It does not
  by itself create a new PHI store or disclosure path. The body-logging prohibition is what preserves
  this property, so it is a compliance control, not a style preference.
- **AGPL-3.0, public repository:** no internal hostname, client ID, tenant identifier, or tenant routing
  header may appear anywhere in code, tests, fixtures, docs, or built artifacts. The `x-org` header from
  the `agency_sdk` reference is deliberately **not** carried over.

**Secrets management:** environment variables and `$HERMES_HOME/.env` only. No secret has a default. No
secret is accepted from a tracked config file. Missing or malformed credentials fail at load, not on the
first inference call.

**Auditing:** debug-level, fully redacted records of token acquisition and refresh (event, outcome,
expiry timestamp — never the token). Authoritative audit lives at the IdP and the gateway.

```mermaid
flowchart TB
    subgraph TB_OP["Trust boundary: operator host"]
        subgraph TB_PROC["Trust boundary: Hermes Agent process"]
            PLUG["Plugin<br/>holds secret + token in memory"]
        end
        SECRETS[("Secrets: .env<br/>filesystem permissions")]
    end
    subgraph TB_IDP["Trust boundary: Identity Provider"]
        IDP["Token endpoint"]
    end
    subgraph TB_GW["Trust boundary: agentgateway"]
        AGW["Inference endpoint<br/>validates token"]
    end

    SECRETS -->|"read at load<br/>never re-emitted"| PLUG
    PLUG -->|"HTTPS only<br/>client_id + secret"| IDP
    IDP -->|"HTTPS<br/>short-lived token"| PLUG
    PLUG -->|"HTTPS<br/>Bearer only"| AGW
    LOGS[("Logs / stderr")]
    PLUG -->|"redacted events only<br/>never bodies or secrets"| LOGS
```

**Decisions:** enforce HTTPS on the token URL at configuration time; redacted secret wrapper type;
single redaction helper; no body logging ever.
**Risks (residual):** no scope/audience means least privilege depends on IdP-side configuration; a
process memory dump would expose the secret and token (accepted — standard for any in-process
credential).

## Impact Analysis

**Codebase:** greenfield. The repository currently contains only `LICENSE` and the Sebenza workspace, so
there is no existing code to modify and no migration. This track creates the initial package layout,
`pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`, tests, CI, and README.

**Documentation to update as part of this track:**

- `product.md` — amend goal #2 to remove `401` invalidate-and-retry; add it to non-goals. **Required, a
  direct consequence of the scope decision above.**
- `tech-stack.md` — correct the `default_headers` characterisation; record the resolved injection seam
  and the newly discovered per-request client construction.

**External dependencies introduced:** a hard runtime dependency on IdP availability for token
acquisition. Worth stating plainly to operators: model access now depends on two services, not one.

**Upstream coupling:** `providers.base.ProviderProfile`, `providers.register_provider`, and the
`build_api_kwargs_extras` → `api_kwargs` contract. All are documented, which is why this seam was chosen;
the version tested must still be pinned and recorded.

**No impact on:** existing Hermes Agent providers, the host's dependency set (no new runtime package the
host lacks), or any Ground Truth Systems system.

## Open Questions for Refinement

1. ~~**Does per-request `extra_headers` override the client-level `Authorization` derived from
   `api_key`?**~~ **RESOLVED — yes.** Proven against `openai==2.24.0` and 2.53.0; see Verified upstream
   findings above.
2. ~~**Is `build_api_kwargs_extras` also called on the async path, and would a synchronous token refresh
   block the event loop?**~~ **RESOLVED — no.** Both hook call sites are synchronous, so a plain
   lock-guarded synchronous refresh is correct.
2a. ~~**NEW — how should the async auxiliary client path be handled?**~~ **RESOLVED (2026-08-04):
   document the limitation for v1.** v1 stays on the proven per-request seam. The `default_headers`
   property mitigation was considered and rejected for now: it would only refresh per client
   construction, so a long-lived async client could still hold a stale token, and it would fight the
   dataclass field it overrides — a weaker guarantee dressed as a fix. The README must state that
   auxiliary models routed through the async client are not authenticated by this plugin and recommend
   configuring a separate provider for auxiliary models. Revisit if operators hit it in practice.
3. **How should a `request_overrides` collision on `extra_headers` be handled** — startup warning,
   documented caveat, or merge strategy?
4. **Final provider `name` and `aliases`,** and the resulting `model.provider` value operators write in
   `config.yaml`.
5. **Final environment variable names**, and whether to use the `*_BASE_URL` convention the plugin docs
   describe for user base-URL override.
6. **What `fallback_models` should contain,** given `fetch_models` is deferred — a static list needs
   maintaining, or the picker shows nothing useful.
7. **What conservative default expiry** to use when neither `expires_in` nor a JWT `exp` is available.
8. **Credential rotation without restart** — is re-reading the environment on refresh desirable, or
   should rotation require a restart?
9. **Which Hermes Agent version to pin and test against**, and how CI obtains it.
10. **Upstream contribution:** open an issue proposing a response-aware auth hook in `ProviderProfile`,
    which would let `401` invalidate-and-retry return to scope.
11. **OAuth `scope` / `audience`** — deferred in v1, but most production IdPs require at least one. Likely
    the first follow-up track.
