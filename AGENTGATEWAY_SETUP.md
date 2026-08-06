# Setting up Hermes Agent against an OAuth-protected agentgateway

A practical runbook for wiring this provider to an [agentgateway](https://agentgateway.dev/)
deployment. Everything here was learned by doing it — each trap includes the exact
signature you'll see, because most of them look like something else.

Start with the [README](./README.md) for what the plugin does. This document covers
installation, gateway configuration, verification, and the failure modes.

**Read this first:** three things account for most lost time.

1. **`AGENTGATEWAY_BASE_URL` almost certainly needs to end in `/v1`.** A gateway can
   answer on both `/chat/completions` and `/v1/chat/completions` while routing them
   *differently* — silently mis-handling some providers on the bare path. See
   [The `/v1` trap](#the-v1-trap).
2. **You must configure auxiliary tasks explicitly.** Eleven of them default to
   `provider: auto`, which routes through a path where this plugin's credential hook is
   never called. This is required configuration, not tuning. See
   [Part 5](#part-5--auxiliary-tasks-required-configuration).
3. **`hermes doctor` cannot validate this provider.** It reports two misleading lines on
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

## Part 5 — Auxiliary tasks (required configuration)

> **If this provider is your main model, you must configure auxiliary tasks explicitly.**
> Leaving them on the default `provider: auto` is not merely suboptimal — it routes them
> through a code path where this plugin's per-request credential hook is never called.

### Why `auto` is not enough

Eleven auxiliary tasks ship with `provider: auto`, which resolves to *your main model*. That
sounds like what you want, and for a bundled provider it is. But Hermes passes the literal
string `"auto"` into its request-kwargs builder rather than the concrete backend it chose,
so `get_provider_profile("auto")` misses and `build_api_kwargs_extras` is skipped. Measured:

| `auxiliary.<task>.provider` | `build_api_kwargs_extras` invocations |
|---|---|
| `auto` (default) | **0** |
| an explicit provider name | **1** |

This plugin ships a fallback for that case — `default_headers` is a property resolving the
current token, and Hermes *does* read it when constructing a client. But it is materially
weaker, and the reason matters:

> Hermes' auxiliary client cache (`_CLIENT_CACHE_MAX_SIZE = 64`) has **no time-based
> expiry** — only FIFO eviction under size pressure. A cached client therefore keeps the
> headers it was built with for the **life of the process**, not the life of the token. In a
> short-lived process (`hermes chat -q`) that is invisible. In a long-running gateway the
> token expires and every auxiliary call fails from then on.

Setting an explicit provider restores the per-request path: a fresh token on every call, no
staleness window at all. That is why this is required configuration rather than a
preference.

Related: the same helper Hermes uses to refresh credentials on a cached client after an
auth error (`_auth_refresh_provider_for_route`) infers the provider from a hardcoded host
list, so an out-of-tree provider is excluded from that recovery path too.

### The minimum configuration

```yaml
auxiliary:
  title_generation:
    provider: agentgateway          # explicit — never leave this as "auto"
    model: gemini/gemini-flash-lite-latest
```

Repeat for every task you use. Provider stays `agentgateway`; only the model varies.

### Choose the model per task

Auxiliary tasks differ enormously in what they need. Pointing all of them at one cheap
model is better than leaving them on `auto`, but it is worth ten minutes to match them.

#### Model classes used below

Referred to by class rather than exact id, since your gateway exposes its own names and
vendor version numbers move quickly. Treat the examples as illustrative of the *tier*.

| Class | Roughly | Examples from major vendors |
|---|---|---|
| **Small/fast** | cheapest chat-capable tier; short outputs, high throughput | Gemini Flash-Lite · Claude Haiku · OpenAI `*-mini` · Llama 8B-class · Ministral / Mistral Small |
| **Mid** | solid general model; good instruction-following without frontier cost | Gemini Flash · Claude Sonnet · OpenAI standard (non-mini) tier · Llama 70B-class · Mistral Large |
| **Capable** | your best general model; multi-step and tool use | Claude Opus or Sonnet · Gemini Pro · OpenAI frontier tier · DeepSeek-V3-class |
| **Multimodal** | accepts images, not only text | Gemini Flash / Pro · Claude Sonnet · OpenAI `4o`/`4.1`-class · Llama Vision variants |
| **Long-context** | comfortably ≥200k tokens | Gemini (≈1M+) · Claude (≈200k) · OpenAI `4.1`-class (≈1M) · Llama 4-class |
| **Reasoning — avoid here** | spends a hidden thinking budget before answering | OpenAI `o`-series · DeepSeek-R1 · Qwen "thinking" modes · Claude with extended thinking enabled |

Most vendors' *Flash*/*Haiku*/*mini* tier is multimodal and long-context these days, so a
single small/fast multimodal model often covers seven of the eleven tasks.

**First, the cost argument for not using a reasoning model.** Same prompt, same gateway:

| Model | completion tokens | reasoning chars | reply |
|---|---|---|---|
| a Qwen3-class reasoning model | **102** | 369 | `OK` |
| a Flash-Lite class model | **1** | 0 | `OK` |

Roughly 100× for identical output. Auxiliary tasks fire constantly, so a reasoning model
here is pure waste — and on a small `max_tokens` it returns **empty content** because the
budget is consumed before the answer starts.

| Task | What it does | Characteristics | Model to pick |
|---|---|---|---|
| `title_generation` | Names a session after the first exchange | Trivial, tiny output, cosmetic. Failure costs nothing | **Small/fast** — Gemini Flash-Lite, Claude Haiku, an OpenAI `*-mini`. Or disable it |
| `web_extract` | Summarises fetched web pages | Very large input, small output. Throughput matters | **Small/fast + long-context** — Gemini Flash-Lite or Flash, Claude Haiku, OpenAI `4.1-mini` |
| `compression` | Compacts a long conversation to stay inside the context window | **Largest input of all**, and the highest-stakes: a poor summary silently degrades everything after it. Fires when you are deepest into a session | **Mid + long-context** — Gemini Flash, Claude Sonnet, OpenAI standard tier. The one place to spend a little; a tiny model here degrades every later turn |
| `vision` | Image and screenshot analysis | **Must be multimodal** — a text-only model fails outright | **Multimodal**, small/fast is plenty — Gemini Flash-Lite/Flash, Claude Haiku or Sonnet, OpenAI `4o`/`4.1`-class |
| `approval` | Uses the auxiliary LLM to assess risk and decide whether to approve an action | **Security-relevant judgement**, blocks the loop while it runs | **Mid**, favouring latency — Gemini Flash, Claude Sonnet, OpenAI standard tier. Do not put your weakest model on a risk decision |
| `curator` | Background skill maintenance — spawns a forked agent that can pin, archive, consolidate and patch skills via `skill_manage` | **Genuinely agentic**: multi-step, tool-calling, makes writes | **Capable** — Claude Sonnet or Opus, Gemini Pro, OpenAI frontier tier. Small/fast is the wrong choice; it is doing real work, not summarising. The one task where a reasoning model can earn its cost |
| `kanban_decomposer` | Breaks work into kanban items | Structured output, benefits from planning ability | **Mid** — Gemini Flash, Claude Sonnet. Only worth more if you use kanban seriously |
| `triage_specifier` | Triage and classification for kanban | Short structured output; classification accuracy matters | **Small/fast** — Gemini Flash-Lite, Claude Haiku. Step up to Mid if you see misclassification |
| `skills_hub` | Skill selection, with tool-calling support | Short, but **needs reliable function calling** | **Small/fast with proven tool-calling** — Gemini Flash-Lite, Claude Haiku, an OpenAI `*-mini`. Verify it actually emits tool calls |
| `mcp` | MCP-related processing | Short | **Small/fast** — any of the above |
| `profile_describer` | Generates profile descriptions | Short, cosmetic | **Small/fast** — any of the above |

Rules of thumb, if you would rather not think per task:

- **Never a reasoning model** for anything here except `curator`.
- **Longest context window** you have for `compression` and `web_extract`.
- **Multimodal** for `vision`, or it fails rather than degrades.
- **Capable** for `curator`; it is an agent, not a summariser.
- **Do not economise** on `compression` and `approval` — one protects your session, the
  other makes security decisions.
- If you want one model for everything, pick a **small/fast multimodal long-context** one
  (a Flash-Lite / Haiku / `*-mini` tier) and override only `curator`, `compression` and
  `approval`. That is three lines of config for most of the benefit.

### A pragmatic starting point

Model ids must be whatever **your gateway** actually serves — concrete, never wildcards.
Check with `scripts/verify_provider.py`. Below, `<small>`, `<mid>` and `<capable>` stand for
one id from each class above.

```yaml
auxiliary:
  # small/fast — cosmetic, classification, or short-output work
  title_generation:   { provider: agentgateway, model: <small> }
  profile_describer:  { provider: agentgateway, model: <small> }
  mcp:                { provider: agentgateway, model: <small> }
  triage_specifier:   { provider: agentgateway, model: <small> }
  skills_hub:         { provider: agentgateway, model: <small> }
  web_extract:        { provider: agentgateway, model: <small> }   # prefer long-context
  vision:             { provider: agentgateway, model: <small> }   # MUST be multimodal

  # worth a better model
  compression:        { provider: agentgateway, model: <mid> }     # prefer long-context
  approval:           { provider: agentgateway, model: <mid> }
  kanban_decomposer:  { provider: agentgateway, model: <mid> }

  # agentic — needs real capability
  curator:            { provider: agentgateway, model: <capable> }
```

Worked example, for a gateway fronting Google models with a prefix-routing `gemini/*` route:

```yaml
auxiliary:
  title_generation:   { provider: agentgateway, model: gemini/gemini-flash-lite-latest }
  compression:        { provider: agentgateway, model: gemini/gemini-flash-latest }
  curator:            { provider: agentgateway, model: gemini/gemini-pro-latest }
```

The same shape with other vendors behind the gateway — substitute your route prefix:

| Class | Google | Anthropic | OpenAI |
|---|---|---|---|
| `<small>` | `gemini-flash-lite` | `claude-haiku` | `*-mini` tier |
| `<mid>` | `gemini-flash` | `claude-sonnet` | standard tier |
| `<capable>` | `gemini-pro` | `claude-opus` / `claude-sonnet` | frontier tier |

Set them from the shell if you prefer:

```bash
SMALL=<your-small-model>
for t in title_generation profile_describer mcp triage_specifier skills_hub web_extract vision; do
  hermes config set auxiliary.$t.provider agentgateway
  hermes config set auxiliary.$t.model "$SMALL"
done
```

Then override the three that matter:

```bash
hermes config set auxiliary.compression.model <your-mid-model>
hermes config set auxiliary.approval.model    <your-mid-model>
hermes config set auxiliary.curator.model     <your-capable-model>
```

### Verifying an auxiliary task actually works

`hermes chat -q` does **not** trigger auxiliary tasks, so a clean run proves nothing. Drive
one directly:

```bash
cd ~/.hermes/hermes-agent && venv/bin/python -c "
from dotenv import load_dotenv; import os
load_dotenv(os.path.expanduser('~/.hermes/.env'), override=True)
from agent.title_generator import generate_title
print(generate_title(user_message='ping', assistant_response='pong', timeout=120))
"
```

A returned title means the credential reached the auxiliary path. `HTTP 403` or
`401` means it did not — check that the task has an explicit `provider`.

### Tasks you cannot fix from configuration

`trajectory_compressor.py` builds its own client and consults no provider profile, so
neither an explicit provider nor `default_headers` reaches it. It is a standalone utility
rather than part of the live agent loop, so this is unlikely to affect you.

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
| `⚠ Auxiliary <task> failed: HTTP 403` | that task is on `provider: auto`; set it explicitly ([Part 5](#part-5--auxiliary-tasks-required-configuration)) |
| Auxiliary tasks work at first, then fail | cached auxiliary client froze an expired token — set an explicit provider |
| Auxiliary reply empty, tokens consumed | a reasoning model on a side task; use a Flash-class model |

### Rotating a leaked secret

Rotate at the IdP. Credentials are re-read from the environment on **each refresh**, so a
new secret takes effect at the next refresh without restarting Hermes. Update
`$HERMES_HOME/.env` too so it survives a restart. Individual tokens cannot be revoked —
rely on their short lifetime.
