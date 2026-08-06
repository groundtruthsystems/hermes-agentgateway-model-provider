# Setting up Hermes Agent against an OAuth-protected agentgateway

A practical runbook for wiring this provider to an [agentgateway](https://agentgateway.dev/)
deployment. Everything here was learned by doing it — each trap includes the exact
signature you'll see, because most of them look like something else.

Start with the [README](./README.md) for what the plugin does. This document covers
installation, gateway configuration, verification, and the failure modes.

**Read this first:** two things account for most lost time.

1. **`AGENTGATEWAY_BASE_URL` almost certainly needs to end in `/v1`.** A gateway can
   answer on both `/chat/completions` and `/v1/chat/completions` while routing them
   *differently* — silently mis-handling some providers on the bare path. See
   [The `/v1` trap](#the-v1-trap).
2. **`hermes doctor` cannot validate this provider.** It reports two misleading lines on
   a perfect install. Use `scripts/verify_provider.py` instead. See
   [Ignore hermes doctor](#ignore-hermes-doctor).

---

## Part 1 — Installing the provider

### Both steps are mandatory

Installing the package alone is **not** enough. Hermes' model-provider registry is
populated by a *directory scan* (`providers/__init__.py::_discover_providers`) covering
bundled plugins, `$HERMES_HOME/plugins/model-providers/<name>/`, and legacy
`providers/*.py`. It never reads pip entry points.

| Step | Provides |
|---|---|
| pip install into Hermes' interpreter | **importability** |
| drop-in directory under `$HERMES_HOME` | **discovery** |

Measured on v0.20.0: pip alone → 37 providers, provider absent from `list_providers()`.
With the drop-in → 38, present. The package *is* listed by `hermes plugins list` as
`entrypoint`, which makes a pip-only install look successful. It isn't.

### Find Hermes' interpreter

The plugin runs inside the Hermes process, so it must be installed into *that*
environment — not your project venv, not the system Python.

```bash
grep -o '/.*/bin/hermes' "$(command -v hermes)"    # -> <env>/bin/hermes
```

For a default install that's `~/.hermes/hermes-agent/venv/bin/python`.

> **The Hermes virtualenv typically has no `pip`.** `python -m pip` fails with
> `No module named pip`. Use `uv pip install --python <interpreter>`.

### Install from the package index

```bash
HPY=~/.hermes/hermes-agent/venv/bin/python

uv pip install --python $HPY hermes-agentgateway-model-provider

mkdir -p "${HERMES_HOME:-$HOME/.hermes}/plugins/model-providers"
# the drop-in ships inside the sdist; if you installed the wheel, take it from a clone
```

### Install from source

```bash
git clone <this-repo> && cd hermes-agentgateway-model-provider
uv build

HPY=~/.hermes/hermes-agent/venv/bin/python
uv pip install --python $HPY --reinstall-package hermes-agentgateway-model-provider dist/*.whl

rm -rf "${HERMES_HOME:-$HOME/.hermes}/plugins/model-providers/agentgateway"
cp -r dropin/agentgateway "${HERMES_HOME:-$HOME/.hermes}/plugins/model-providers/"
```

Expect exactly this from the install, and nothing more:

```
Installed 1 package in …
 + hermes-agentgateway-model-provider==0.1.0
```

**If it reports other packages being installed, upgraded, or downgraded, stop.** This
plugin declares permissive version ranges specifically so it cannot disturb the host's
pinned dependencies. Verify with:

```bash
uv pip list --python $HPY | grep -iE '^(httpx|openai|pydantic|pyjwt) ' > /tmp/after.txt
# compare against a copy taken before installing
```

### Three upgrade traps

- **`--reinstall-package` is required** while the version is unchanged. Without it `uv`
  considers the requirement satisfied and skips, leaving old code in place.
- **The drop-in is a copy.** It does not track the package. A stale one keeps running old
  registration code while the installed package looks current. Re-copy it on every
  upgrade.
- **Upgrading Hermes recreates its virtualenv**, silently removing the plugin. After
  `hermes update`, reinstall both parts.

### Verify the install

```bash
$HPY scripts/verify_provider.py                       # config, token, catalog
$HPY scripts/verify_provider.py --model <your-model>  # plus a real completion

cd ~/.hermes/hermes-agent && venv/bin/python -c \
  "from providers import get_provider_profile as g; print(g('agentgateway'))"
```

Then the real proof — Hermes' own runtime:

```bash
hermes chat -Q --provider agentgateway -m <your-model> -q "Reply with exactly: OK"
```

> `hermes chat -q` does **not** trigger auxiliary tasks such as title generation. A clean
> run here does not prove the auxiliary path works. To test that specifically, call
> `agent.title_generator.generate_title(...)` directly.

---

## Part 2 — Configuring the provider

Set these in `$HERMES_HOME/.env`. Never in `config.yaml`, which is not a secret store.

| Variable | Required | Default | Notes |
|---|---|---|---|
| `AGENTGATEWAY_CLIENT_ID` | yes | — | |
| `AGENTGATEWAY_CLIENT_SECRET` | yes | — | |
| `AGENTGATEWAY_TOKEN_URL` | yes | — | IdP token endpoint |
| `AGENTGATEWAY_BASE_URL` | yes | — | **usually needs `/v1`** |
| `AGENTGATEWAY_EXTRA_HEADERS` | no | `{}` | JSON object; tenant routing |
| `AGENTGATEWAY_MODELS` | no | — | comma-separated concrete model ids |
| `AGENTGATEWAY_REFRESH_BUFFER` | no | `60` | seconds before expiry |
| `AGENTGATEWAY_TOKEN_TIMEOUT` | no | `30` | |
| `AGENTGATEWAY_MAX_RETRIES` | no | `3` | 4xx never retried |
| `AGENTGATEWAY_DEFAULT_EXPIRY` | no | `300` | when the IdP reports none |

```bash
AGENTGATEWAY_CLIENT_ID=your-client-id
AGENTGATEWAY_CLIENT_SECRET=your-client-secret
AGENTGATEWAY_TOKEN_URL=https://idp.example.com/realms/yourrealm/protocol/openid-connect/token
AGENTGATEWAY_BASE_URL=https://gateway.example.com/v1
AGENTGATEWAY_MODELS=custom/your-model
```

### The `/v1` trap

A gateway may serve **both** prefixes but route them differently. Observed on one
deployment:

| Request | `/v1/...` | bare `/...` |
|---|---|---|
| `GET models` | `200` | `200` |
| a `custom/*` route | `200` | `200` |
| a `gemini/*` route | **`200`** | **`404`, empty body** |
| a `bedrock/*` route | `404` + JSON error | `200` + *native AWS* JSON |

So the bare path appears to work — `models` and one provider answer correctly — while
silently breaking others. **Always include `/v1`** unless you have positively confirmed
otherwise for every route you use.

The tell for a missing `/v1`, when the gateway proxies to Google:

```
status=404  bytes=0  content-type: text/html
server: scaffolding on HTTPServer2      ← Google's frontend
```

An **empty** 404 means the URL matched no endpoint. A bad model name or bad key returns a
**JSON error body** instead. Empty vs JSON is the fastest way to tell a path problem from
a credential problem.

### Selecting models

Gateways that route by prefix advertise wildcards (`custom/*`, `bedrock/*`) which are not
callable ids. The plugin filters any id containing `*`, so list the concrete ones:

```bash
AGENTGATEWAY_MODELS=custom/your-model,gemini/gemini-flash-lite-latest
```

These appear first in the picker, then any non-wildcard live entries, and they survive a
catalog outage. A concrete id is `<route-prefix>/<upstream-model-id>` — the gateway strips
the prefix before forwarding.

Make it the default and add switchable aliases in `~/.hermes/config.yaml`:

```yaml
model:
  provider: agentgateway
  default: custom/your-model

model_aliases:
  fast:
    model: gemini/gemini-flash-lite-latest
    provider: agentgateway     # REQUIRED — omitting it defaults to "custom"
                               # and bypasses this plugin entirely
```

Then `/model fast` in chat. Omit `base_url` in aliases so `AGENTGATEWAY_BASE_URL` applies.

> **Do not add a `providers.agentgateway:` entry to `config.yaml`.** That is the
> URL-plus-API-key mechanism for endpoint-style providers and conflicts with a registered
> provider. `discover_models: false` belongs to that path; use `AGENTGATEWAY_MODELS`.

### HTTPS and local development

HTTPS is required, with **one exception**: plain HTTP is allowed for `localhost`,
`127.0.0.0/8`, and `::1`, so a Docker dev stack works without certificates. The exemption
is loopback only — a LAN address like `http://192.168.1.10` is still rejected, as is a
hostname that merely resolves to loopback.

### Tenant routing headers

Some gateways need a routing header beside the token and answer `403 authorization failed`
without it, even with a valid token:

```bash
AGENTGATEWAY_EXTRA_HEADERS={"x-org": "2"}
```

Applied to both inference and catalog requests. `Authorization` is rejected in that map —
the plugin owns it.

> Check whether your gateway **injects this itself** via
> `transformations.request.add`. If it does, setting it here is redundant and a mismatched
> value may cause a tenant conflict. It may be required for a remote deployment and
> unnecessary for a local one — the two are independent.

---

## Part 3 — Configuring agentgateway

Not exhaustive — just what interacts with this provider.

### JWT authentication

```yaml
policies:
  jwtAuth:
    mode: optional                       # or strict
    issuer: https://idp.example.com/realms/yourrealm
    audiences: [account]
    jwks:
      url: https://idp.example.com/realms/yourrealm/protocol/openid-connect/certs
    jwtValidationOptions:
      requiredClaims: [exp, aud, sub, iss]
```

**`mode: optional` means "not required, but validated if present".** Consequences worth
internalising:

- No `Authorization` header → passes (subject to your `authorization` policy)
- A valid JWT → passes, and the log carries `jwt.sub`
- A **malformed** bearer → `401 authentication failure: the token header is malformed:
  Error(InvalidToken)`

That last case is the only way a token can fail under `optional`, and it's what
`hermes doctor` triggers by probing with the client secret.

**`audiences` must match your token's `aud`.** This is the most likely production
blocker. A Keycloak service account issues `aud: account` and `scope: email profile` by
default — no gateway-specific audience or scope at all. If production sets
`audiences: [your-gateway]`, tokens from a default client **will be rejected**. Fix it at
the IdP with an *Audience* protocol mapper on the client (or a client scope carrying one).
This plugin does not send `scope` or `audience` parameters.

### Wildcard routes and prefix stripping

```yaml
llm:
  models:
    - name: custom/*
      provider:
        reference: your-upstream
      transformation:
        model: llmRequest.model.stripPrefix("custom/")
```

Wildcards keep the catalog small but mean `/v1/models` returns uncallable ids — hence
`AGENTGATEWAY_MODELS`.

### Provider blocks

A `custom` provider needs an explicit `baseUrl`; the built-in ones build their own URL:

```yaml
providers:
  - name: your-upstream
    params:
      apiKey: sk-…
      baseUrl: https://upstream.example.com
    provider:
      custom:
        formats:
          - type: completions      # OpenAI-compatible chat completions
```

If a built-in provider (`gemini`, `bedrock`) misbehaves, defining it as `custom` with an
explicit `baseUrl` routes it through the same code path as a working one. For Google's
OpenAI-compatible surface that base URL is
`https://generativelanguage.googleapis.com/v1beta/openai`, and it authenticates with
`Authorization: Bearer <key>`.

### Reasoning models burn the token budget before answering

If a model returns `finish_reason: "length"` with **empty** `content` while
`completion_tokens` is fully consumed, it's a reasoning model spending everything on
thinking. Check for a `reasoning_content` field beside `content`.

Observed: a Qwen3-class model used 161 completion tokens to answer `"OK"`. With
`max_tokens: 128` the content was empty; at `2048` it returned `content: 'OK'` and
`finish_reason: stop`.

**Budget an order of magnitude more `max_tokens` than the visible reply**, or disable
thinking upstream if supported. Hermes' token accounting doesn't know about
`reasoning_content`.

---

## Part 4 — Ignore `hermes doctor`

`doctor` reports two misleading lines on a correct install. Both are upstream
limitations — see [`docs/upstream-issue-out-of-tree-providers.md`](./docs/upstream-issue-out-of-tree-providers.md).

| Doctor says | Reality |
|---|---|
| `✗ model.provider 'agentgateway' is not a recognised provider (known: agentgateway, …)` | Validates against the external models.dev catalog, where an out-of-tree provider cannot appear. Note it lists the provider as known while rejecting it. Cosmetic. |
| `⚠ model.default '<a>/<b>' uses a vendor/model slug…` | Heuristic assuming `/` means an aggregator. Prefix-routing gateways legitimately use prefixed ids. |
| `✓ agentgateway (OAuth) (key configured)` | Not a connectivity result. The provider sets `supports_health_check=False` so doctor skips its `/models` probe, which would otherwise authenticate with the client secret and report a false `invalid API key`. Credential present, connectivity untested. |

Use instead:

```bash
$HPY scripts/verify_provider.py --model <your-model>
hermes chat -Q --provider agentgateway -m <your-model> -q "Reply with exactly: OK"
```

### Reading gateway logs

Distinguishing our traffic from noise:

| Signature | Source |
|---|---|
| `jwt.sub=<uuid>`, `protocol=llm`, `route=internal/llm:request` | **this plugin**, authenticated |
| `401 … token header is malformed: Error(InvalidToken)`, no `jwt.sub` | a non-JWT bearer — usually `hermes doctor` |
| `403 authorization failed`, no `jwt.sub` | no `Authorization` header at all |
| `403` on `/api/tags`, `/props`, `/version`, `/api/show` | Hermes probing for a local Ollama/llama.cpp server. Harmless noise. |

---

## Part 5 — Auxiliary tasks

Nine auxiliary tasks default to `provider: auto`, meaning they route to your **main**
model. Making this provider your main model therefore points all of them here:

`vision` · `web_extract` · **`compression`** · `title_generation` · `curator` ·
`background_review` · `approval` · `triage_specifier` · `kanban_decomposer` ·
`profile_describer`

Hermes never calls this plugin's per-request hook for these (measured: zero invocations).
They read `default_headers`, which this plugin exposes as a property resolving the current
token — so **they work**, but via a weaker mechanism that refreshes per client
construction rather than per request.

If you see `⚠ Auxiliary <task> failed: HTTP 403: authorization failed`, you are running a
plugin version predating that fix. Either upgrade, or route the task elsewhere:

```yaml
auxiliary:
  compression:
    provider: some-other-provider
    model: some-cheap-model
```

**`compression` matters most.** It fires when a session's context fills; failure can break
a long session rather than merely degrade it. `title_generation` is cosmetic and can be
switched off:

```bash
hermes config set auxiliary.title_generation.enabled false
```

`trajectory_compressor.py` constructs its client directly and consults no provider
profile, so nothing plugin-side can cover it.

---

## Troubleshooting index

| Symptom | Cause |
|---|---|
| `404`, **0 bytes**, `text/html` | `AGENTGATEWAY_BASE_URL` missing `/v1` |
| `404` with a **JSON** error body | genuine bad model name or route |
| `401 … token header is malformed: Error(InvalidToken)` | a non-JWT sent as bearer — usually doctor's probe |
| `403 authorization failed` + no `jwt.sub` | no `Authorization` header; check the auxiliary path or a missing tenant header |
| `403` only on some deployments | tenant routing header required — set `AGENTGATEWAY_EXTRA_HEADERS` |
| `ConfigurationError: … must use HTTPS` | non-loopback `http://` URL |
| `ConfigurationError: this plugin must be loaded by Hermes Agent` | imported outside the host process |
| `TokenExchangeError: … rejected the client credentials` | 4xx from the IdP; not retried, by design |
| Provider absent from `list_providers()` | drop-in directory missing or stale |
| Model picker shows only `*/\*` entries | plugin version predating wildcard filtering; set `AGENTGATEWAY_MODELS` |
| Empty `content`, `finish_reason: length` | reasoning model; raise `max_tokens` |
| Token works by hand, fails in Hermes | compare the **path** — bare vs `/v1` |

### Rotating a leaked secret

Rotate at the IdP. Credentials are re-read from the environment on **each refresh**, so a
new secret takes effect at the next refresh without restarting Hermes. Update
`$HERMES_HOME/.env` too so it survives a restart. Individual tokens cannot be revoked —
rely on their short lifetime.
