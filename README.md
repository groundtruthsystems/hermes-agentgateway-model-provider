# Hermes AgentGateway Model Provider

Lets [Hermes Agent](https://hermes-agent.nousresearch.com/) use models behind an
OAuth-protected, OpenAI-compliant [agentgateway](https://agentgateway.dev/) endpoint —
so you can drop long-lived API keys in favour of short-lived, revocable access tokens.

Hermes Agent authenticates to model endpoints with a static API key. It supports
several OAuth flows, but none of them is the OAuth 2.0 **client-credentials** grant
(RFC 6749 §4.4) — the standard way a non-interactive service authenticates itself. If
your gateway requires machine-to-machine tokens, Hermes cannot reach it at all, and the
usual workaround (minting a long-lived key) is exactly what such a gateway exists to
prevent.

This plugin closes that gap. It exchanges a client ID and secret for an access token,
caches it, refreshes it before expiry, and presents it as the bearer credential on
every chat-completions request. Once configured, nobody using Hermes needs to know it
is there.

> **Setting this up for the first time?** [AGENTGATEWAY_SETUP.md](./AGENTGATEWAY_SETUP.md)
> is a step-by-step runbook covering installation from source or the package index,
> agentgateway-side configuration, verification, and every failure mode we hit with the
> signature to recognise it.

## Prerequisites

- **Hermes Agent** installed and working, on Python 3.11, 3.12, or 3.13.
- An **OAuth 2.0 client** registered at your identity provider (IdP), enabled for the
  `client_credentials` grant, with a client ID and secret.
- The IdP's **token endpoint** URL and your gateway's **base URL**. Both must be HTTPS,
  except on loopback (`localhost`, `127.0.0.0/8`, `::1`) where plain HTTP is allowed for
  local development.

## Install

**Both steps are required.** Installing the package alone is not enough — see the note
after step 2.

### 1. Install the package into Hermes' Python environment

The plugin runs inside the Hermes Agent process, so it must be importable there.

```bash
uv pip install --python ~/.hermes/hermes-agent/venv/bin/python \
  hermes-agentgateway-model-provider
```

That path is the default for a standard install. If yours differs, the `hermes` launcher
names the interpreter it uses:

```bash
grep -o '/.*/bin/hermes' "$(command -v hermes)"   # -> <env>/bin/hermes
```

Install into that same `<env>/bin/python`. The Hermes virtualenv may not include `pip`,
which is why `uv pip install --python ...` is used rather than `python -m pip`.

### 2. Register it as a model provider

```bash
mkdir -p "${HERMES_HOME:-$HOME/.hermes}/plugins/model-providers"
cp -r dropin/agentgateway "${HERMES_HOME:-$HOME/.hermes}/plugins/model-providers/"
```

> **Why step 2 is not optional.** The package does declare a `hermes_agent.plugins` entry
> point, and `hermes plugins list` will show it. But Hermes' *model-provider* registry is
> populated by a directory scan — bundled plugins, then
> `$HERMES_HOME/plugins/model-providers/<name>/`, then legacy `providers/*.py` — and that
> scan does not read entry points. Verified against Hermes Agent v0.20.0
> (`providers/__init__.py`, `_discover_providers`). With only the pip install the provider
> is absent from `list_providers()` and unusable as a model provider.
>
> You do **not** need `hermes plugins enable agentgateway`. That flag belongs to the
> general plugin system (hooks and commands); model-provider discovery is independent of
> it, so `not enabled` in `hermes plugins list` is expected and harmless.

## Configure

Set these in `$HERMES_HOME/.env` (default `~/.hermes/.env`) or the process
environment. **Never** put the secret in `config.yaml`, which is not a secret store.

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `AGENTGATEWAY_CLIENT_ID` | yes | — | OAuth client identifier |
| `AGENTGATEWAY_CLIENT_SECRET` | yes | — | OAuth client secret |
| `AGENTGATEWAY_TOKEN_URL` | yes | — | IdP token endpoint. HTTPS, or plain HTTP on loopback. |
| `AGENTGATEWAY_BASE_URL` | yes | — | Gateway base URL, often ending `/v1`. HTTPS, or plain HTTP on loopback. |
| `AGENTGATEWAY_REFRESH_BUFFER` | no | `60` | Refresh this many seconds before expiry |
| `AGENTGATEWAY_TOKEN_TIMEOUT` | no | `30` | Timeout for the token request, in seconds |
| `AGENTGATEWAY_MAX_RETRIES` | no | `3` | Extra attempts on a transient token failure |
| `AGENTGATEWAY_DEFAULT_EXPIRY` | no | `300` | Assumed token lifetime when the IdP reports none |
| `AGENTGATEWAY_EXTRA_HEADERS` | no | `{}` | JSON object of extra headers sent with every request. Required by tenant-scoped gateways — see below. |
| `AGENTGATEWAY_MODELS` | no | — | Comma-separated concrete model ids to offer in the picker. Needed when your gateway advertises only wildcards — see below. |

```bash
# ~/.hermes/.env
AGENTGATEWAY_CLIENT_ID=your-client-id
AGENTGATEWAY_CLIENT_SECRET=your-client-secret
AGENTGATEWAY_TOKEN_URL=https://idp.example.com/oauth2/token
AGENTGATEWAY_BASE_URL=https://gateway.example.com/v1
```

### Tenant-scoped gateways

If your gateway routes by tenant, the bearer token alone is not enough: it will answer
`403 authorization failed` even though the token is valid. Supply the routing header it
expects as a JSON object:

```bash
AGENTGATEWAY_EXTRA_HEADERS={"x-org": "2"}
```

These headers are sent on **both** the inference and the model-catalog requests. The
header name is entirely yours to choose — the plugin hardcodes nothing vendor-specific.
`Authorization` is rejected here, because the provider supplies it from the access token.

### Choosing which models are available

Many gateways route by prefix and advertise **wildcards** — `bedrock/*`, `gemini/*`,
`custom/*`. Those are not callable model ids, so the plugin filters them out of the
catalog: offering an uncallable name in a picker is worse than offering nothing.

List the concrete ids your gateway actually serves:

```bash
AGENTGATEWAY_MODELS=custom/biglambda,gemini/gemini-flash-lite-latest
```

These appear first in the model picker, followed by any non-wildcard entries the
gateway reports live. They also survive a catalog failure — if the gateway is
unreachable, the configured list is still offered, which is the point of setting it.

A concrete id is `<route-prefix>/<upstream-model-id>`, because the gateway strips the
prefix before forwarding. `custom/gpt-4o-mini` sends `gpt-4o-mini` upstream.

To switch between them in chat, define aliases in `~/.hermes/config.yaml`:

```yaml
model_aliases:
  qwen:
    model: custom/biglambda
    provider: agentgateway      # REQUIRED — defaults to "custom" and would bypass this plugin
  flash:
    model: gemini/gemini-flash-lite-latest
    provider: agentgateway
```

Then `/model qwen` or `/model flash`. Omit `base_url` so `AGENTGATEWAY_BASE_URL` applies.

Do **not** add a `providers.agentgateway:` entry to `config.yaml` — that is the
URL-plus-API-key mechanism for endpoint-style providers and conflicts with this
registered provider.

Then select the provider in `~/.hermes/config.yaml`:

```yaml
model:
  provider: agentgateway
  default: your-model-name
```

The provider also answers to the aliases `agentgateway-oauth` and `agw`.

## Verify it works

The reliable check is the bundled script. Run it with the interpreter Hermes uses, so it
reads the same `.env` and dependencies:

```bash
~/.hermes/hermes-agent/venv/bin/python scripts/verify_provider.py
```

It validates configuration, exchanges a real access token, and lists models — printing
only metadata, never a credential. Add `--model NAME` to send a real chat completion.
Expect `All checks passed.` and exit `0`.

Best of all, prove the whole path through Hermes itself:

```bash
hermes chat -Q --provider agentgateway -m custom/biglambda -q "Reply with exactly: OK"
```

A normal reply means token exchange, caching, and bearer injection all work in the real
runtime.

You can also confirm the provider is registered, which is what actually matters:

```bash
cd ~/.hermes/hermes-agent && venv/bin/python -c \
  "from providers import get_provider_profile as g; print(g('agentgateway'))"
```

And that both install steps landed:

```bash
hermes plugins list | grep agentgateway   # expect rows for 'user' and 'entrypoint'
```

### Two things `hermes doctor` gets wrong about this provider

Neither indicates a real problem. Both were confirmed against Hermes Agent v0.20.0.

**1. `model.provider 'agentgateway' is not a recognised provider`** — and then it lists
`agentgateway` among the known providers, contradicting itself. The check validates the
provider against the external models.dev catalog (`doctor.py:1051`); an out-of-tree
provider is naturally absent, so it fails on that clause before ever consulting the
registry it prints. Cosmetic. Runtime routing is unaffected — the `hermes chat` command
above is the proof.

You may also see `model.default '<vendor>/<model>' uses a vendor/model slug but provider
is 'agentgateway'`. That heuristic assumes slashes imply an aggregator like OpenRouter.
Prefixed ids are exactly right here.

**2. API connectivity shows `✓ … (key configured)`, not a real connectivity result.**
This provider sets `supports_health_check=False`, so doctor skips its `/models` probe.
That probe authenticates with the resolved `api_key` — the OAuth *client secret*, not a
token — so it reported `invalid API key` on a perfectly good install whenever the gateway
required a valid JWT on `/models`, and proved nothing when it passed. `(key configured)`
is the honest claim: a credential is present, connectivity untested. Use
`scripts/verify_provider.py` for the real check.

## How it works

1. On the first request, configuration is read and validated once, then cached. Anything
   missing or non-HTTPS fails with a message naming the variable and the fix.

   Validation is deliberately *not* done at plugin-load time. Hermes discovers provider
   plugins before `$HERMES_HOME/.env` is loaded, so a plugin that validated at import
   would raise, be dropped with only a log warning, and never appear at all — even when
   correctly configured. Deferring means the provider is always visible to `hermes doctor`
   so you can actually diagnose it.
2. On each request, Hermes asks the provider for its extra API kwargs. The plugin
   returns the current access token as a per-request
   `extra_headers: {"Authorization": "Bearer ..."}`.
3. If the cached token is within the refresh buffer of expiry, it is exchanged for a
   new one first. Concurrent requests converge on a **single** exchange rather than
   each launching their own.
4. Tokens live in memory only. Nothing is written to disk.

Token lifetime is resolved in strict order: `expires_in` from the token response, then
an unverified JWT `exp` claim, then `AGENTGATEWAY_DEFAULT_EXPIRY`. This matters — an IdP
issuing **opaque** (non-JWT) tokens works correctly and is not re-fetched on every
request.

### Why your client secret appears as Hermes' API key

Worth understanding, because it explains the `hermes doctor` result above.

Hermes decides whether a provider is configured by looking at the `env_vars` a provider
declares and checking whether one of them holds a value. This provider declares
`AGENTGATEWAY_CLIENT_SECRET` there, so Hermes treats **your client secret as the
provider's `api_key`** — that is what makes the provider show up as configured in
`doctor`, the setup wizard, and credential resolution. Without it the provider would look
unconfigured and be unusable.

The consequence is that Hermes builds its client-level `Authorization` header from the
client secret. That header never reaches the gateway in normal operation: on every request
this plugin returns a per-request `extra_headers` entry, and a per-request header
overrides the client-level one. It also explains why `hermes doctor` fails — doctor
ignores the plugin and probes the gateway directly with that client-level header, so the
gateway sees a client secret where it expects an access token and answers `401`.

Two consequences worth knowing:

- **If that override were ever bypassed, the client secret rather than an access token
  would be sent to your gateway.** Because that matters, the override is pinned by a
  dedicated regression test (`tests/test_seam_extra_headers.py`) rather than assumed. It
  is verified against `openai` **2.24.0** — the version Hermes Agent pins — and **2.53.0**.
- **Treat your gateway as a party that could receive the secret** if a future upstream
  change broke that override. It is the same trust boundary the token already crosses, but
  it is not nothing.

## Known limitations

Stated plainly, because each one can surprise you in production.

- **Auxiliary tasks need explicit configuration.** With the default `provider: auto`,
  Hermes never calls this plugin's per-request hook for auxiliary tasks — measured: zero
  invocations. They read `default_headers` instead, which this plugin exposes as a property
  resolving the current token, so they work in short-lived processes. But Hermes' auxiliary
  client cache has **no time-based expiry**, so a cached client keeps its headers for the
  life of the *process*, not the life of the token — in a long-running gateway, auxiliary
  calls fail once the token expires. **Setting `auxiliary.<task>.provider` explicitly
  restores the per-request path and removes the window entirely.** See
  [AGENTGATEWAY_SETUP.md Part 5](./AGENTGATEWAY_SETUP.md#part-5--auxiliary-tasks-required-configuration)
  for per-task model recommendations. `trajectory_compressor.py` builds its client directly
  and consults no provider profile, so nothing plugin-side reaches it.
- **No recovery from an unexpected `401`.** The hook runs while a request is being
  built and never sees the response, so the plugin cannot re-authenticate and retry.
  Instead it *prevents* expiry-driven `401`s with the refresh buffer. A `401` you do see
  means something else — a revoked client, clock skew, or a gateway policy change.
- **A `request_overrides` entry for `extra_headers` or `Authorization` in your Hermes
  configuration will silently replace the credential**, leaving requests
  unauthenticated. Hermes applies those overrides after this plugin contributes its
  header, and does not pass them to the plugin, so this cannot be detected for you.
  Do not set them for this provider.
- **`hermes doctor` always flags `model.provider` as unrecognised.** It validates against
  the external models.dev catalog, where an out-of-tree provider cannot appear — while
  listing the provider among the "known" ones it just rejected. Cosmetic; runtime routing
  is unaffected. Its connectivity probe is opted out of via `supports_health_check=False`,
  so it reports `(key configured)` rather than a misleading failure. Use
  `scripts/verify_provider.py` for real verification.
- **The token cache is per process.** N Hermes processes means N token exchanges per
  lifetime. Worth mentioning to whoever sizes your IdP's rate limits.
- **No OAuth `scope` or `audience` parameter.** If your IdP requires either, this
  release will not work for you yet.
- **Client secret only.** No mTLS or private-key-JWT client authentication.
- **`chat_completions` only.** No `anthropic_messages`, `codex_responses`, or
  `bedrock_converse`.

## Troubleshooting

**`ConfigurationError: ... must use HTTPS`**
A URL is `http://` on a non-loopback host. Both the token endpoint and the gateway base URL
carry credentials, so plaintext is refused rather than warned about. Use `https://`.

Plain HTTP **is** allowed for `localhost`, `127.0.0.0/8`, and `::1`, so a local dev stack
(Keycloak and agentgateway in Docker) works without certificates. The exemption is loopback
only: a LAN address such as `http://192.168.1.10` is still rejected, and so is a hostname
that merely resolves to a loopback address, since the check is on the literal host.

**`ConfigurationError: AGENTGATEWAY_... is not set or is empty`**
The named variable is missing from Hermes' environment. Check `$HERMES_HOME/.env`. Note
this surfaces on the first request rather than at startup — see *How it works* for why.
`hermes doctor` triggers it too, so it is the quickest way to check.

**`hermes doctor` shows `✗ agentgateway (OAuth) (invalid API key)`**
Hermes reached the provider but the token exchange failed. Its hint names
`AGENTGATEWAY_CLIENT_SECRET` because that is what the provider advertises, but the cause
may be any of the four required values. Check the secret first, then the token URL.

**The provider does not appear in `hermes doctor` at all**
Step 2 of Install was skipped — the drop-in directory is what registers a model provider.
Confirm `$HERMES_HOME/plugins/model-providers/agentgateway/__init__.py` exists. If it does,
look for a `Failed to load user provider plugin agentgateway` line in the output, which
names the underlying error.

**`ConfigurationError: this plugin must be loaded by Hermes Agent`**
The package was imported outside the host process. Install it into the environment
Hermes runs in, and let Hermes load it.

**`TokenExchangeError: the identity provider rejected the client credentials`**
The IdP returned a 4xx. The client ID or secret is wrong, or the client is not enabled
for the `client_credentials` grant. This is *not* retried, deliberately — repeated
attempts with a bad secret can trip an account lockout.

**`TokenExchangeError: could not reach the identity provider`**
Network or DNS failure reaching the token endpoint, after exhausting retries. Check
egress from the Hermes host and that `AGENTGATEWAY_TOKEN_URL` is correct.

**`TokenExchangeError: the identity provider response was not valid JSON`**
The token URL probably points at a login page or a proxy error page rather than an
OAuth 2.0 token endpoint.

**`TokenExchangeError: ... contained no usable access_token`**
The endpoint answered but returned no `access_token`. Confirm it implements the
client-credentials grant.

**`403 authorization failed` from the gateway, with the token exchange succeeding**
The token is valid but the gateway wants more than a bearer token — almost always a
tenant or routing header. Set `AGENTGATEWAY_EXTRA_HEADERS` (see *Tenant-scoped gateways*).
A quick way to confirm: the catalog request fails the same way, so `hermes doctor` and an
empty model picker usually appear together.

**A `401` from the gateway, with the token exchange succeeding**
The token is being issued but rejected. Check clock skew on the Hermes host, whether
the client was revoked, and whether the gateway requires a scope or audience this
release does not send.

**The model picker is empty**
The catalog request failed. It is authenticated with the bearer token and returns
nothing rather than failing startup, so check that your gateway serves `/models` at the
configured base URL.

**Credentials appear in a log**
They should not — report it as a security bug. Every credential passes through a single
redaction helper, request and response bodies are never logged, and this is covered by
regression tests.

### Rotating a leaked secret

Rotate at the IdP. The plugin re-reads credentials from the environment on **each
refresh**, so a new secret takes effect at the next refresh without restarting Hermes.
Update `$HERMES_HOME/.env` at the same time so the change survives a restart.

## Security notes

- Credentials are read only from the environment. None has a default, and none is read
  from a tracked file.
- The client secret and access token are held in memory only, wrapped in a type whose
  `repr` and `str` are redacted, so accidental interpolation cannot disclose them.
- Redaction uses a fixed mask — no prefixes, no "last 4".
- **Request and response bodies are never logged**, at any level. In a healthcare
  deployment, prompt and completion traffic may contain PHI; this plugin passes it
  through without reading or storing it, and that prohibition is what keeps it a
  conduit rather than a processor.
- HTTPS is enforced on both URLs at load time.

## Development

```bash
uv sync --all-extras          # create .venv from the lockfile
uv run pytest                 # unit tests; no network access
uv run pytest -m integration  # live IdP/gateway tests (needs credentials)
uv run ruff check . && uv run ruff format --check .
uv run mypy --strict .
uv run python scripts/check_coverage.py   # 100% on the credential path
```

Hermes Agent is the *host*, not a dependency, so it cannot be installed for tests.
`tests/hermes_stub.py` mirrors `providers.base.ProviderProfile`, and
`typings/providers/` declares the same contract for `mypy` — so drift in how we call it
becomes a type error rather than an untyped hole.

## License

GNU Affero General Public License v3.0 only. See [LICENSE](./LICENSE).
