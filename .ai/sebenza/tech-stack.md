# Technology Stack

## Language & runtime

- **Python `>=3.11,<3.14`** — exactly Hermes Agent's supported window. The upper bound is not
  arbitrary: upstream excludes 3.14 because Rust-backed transitive dependencies lack cp314 wheels.
- **Toolchain: `uv`.** Dependencies declared in `pyproject.toml`, a **committed `uv.lock`**, and a
  uv-managed `.venv/` in the project root that the project actually runs in. All commands run through
  `uv run` / `uv sync`.
- **Build backend: `hatchling`.** Upstream uses setuptools, but this is a separate distributable
  package and hatchling is the cleaner default for a new uv project.

## The critical dependency constraint

Hermes Agent pins **every** runtime dependency exactly (`httpx==0.28.1`, `openai==2.24.0`,
`pydantic==2.13.4`, …) to limit supply-chain surface. This plugin installs *into* that environment.
Therefore:

> **Declare permissive ranges, never exact pins, for anything the host already provides.** A competing
> `==` pin causes pip resolution failure at install time. Our `uv.lock` governs *our* development and
> CI environment only — it must never be treated as the deployment contract.

## Runtime dependencies

| Package | Constraint | Notes |
|---|---|---|
| `httpx` | `>=0.27,<1` | Token exchange **and** inference transport. Host provides 0.28.1. |
| `PyJWT[crypto]` | `>=2.8,<3` | Only to read `exp` as a fallback when the IdP returns a JWT. Host provides 2.13.0. |
| `openai` | `>=2,<3` | Host-provided (2.24.0). Declared for type/API compatibility, not vendored. |

**Explicitly not dependencies:** Hermes Agent itself. The plugin imports `providers.base` and
`register_provider` from the *host process* at load time. It is out-of-tree — never pip-depend on the
host.

**Deliberately avoided:** `requests` (the reference uses it, but httpx is already the host's
async-capable client — two HTTP stacks is unnecessary), `authlib`/`oauthlib` (the grant is one
form-encoded POST).

## Development dependencies

Unconstrained by the host, since tests run in our own `.venv`.

| Package | Purpose |
|---|---|
| `pytest`, `pytest-asyncio` | Test runner; async auth-flow tests |
| `respx` | httpx mock transport — token endpoint and inference stubbing with no network |
| `pytest-cov` | Coverage, gated at >80% |
| `ruff` | Lint + format (single tool) |
| `mypy` | Static typing, strict mode |

## Reference implementation

`agency_sdk` (`gts-agency_python-sdk`) already runs this pattern in production:
`CredentialsSupplier` (client-credentials exchange + cache) + `make_httpx_bearer_auth` (an
`httpx.Auth` that stamps a fresh bearer **per request**) + `AgencyGatewayClient` (injects
`http_client=httpx.Client(auth=...)` into `openai.OpenAI`, with `api_key` as a placeholder the hook
overrides).

**Adopt:** the per-request auth-hook approach. A static `Authorization` header set at construction
goes stale in a long-running process; `httpx.Auth` is invoked on every request, so the token can never
be stale.

**Improve on it — these are real defects to fix, not stylistic preferences:**

1. **Expiry must come from `expires_in`, not only the JWT `exp`.** The reference decodes the JWT
   unverified and treats any decode failure as expired. Against an IdP issuing **opaque** tokens, that
   means a fresh token fetch on *every single request*. Use the token response's `expires_in` as
   primary, JWT `exp` as fallback, a conservative default last.
2. **Add thread safety.** `bearer_token()` is check-then-act with no lock. Concurrent requests
   stampede the IdP. Use double-checked locking.
3. **Implement `async_auth_flow`.** The reference performs a synchronous refresh inside an async client
   and documents that it blocks the event loop. Provide a native async path.
4. **Retry the token endpoint.** A single POST with `raise_for_status()` fails the whole request on a
   transient 5xx. Add bounded retry with backoff.
5. **Handle `401` by invalidating and retrying once.** The reference has no recovery from a token the
   gateway rejects (revocation, clock skew).
6. **Guarantee secret redaction.** The POST body carries `client_secret`; raise a domain-specific error
   with redacted context rather than letting an HTTP exception surface request detail.
7. **Fail loudly on a missing token.** The hook does `if token:` and otherwise sends the request
   unauthenticated, producing a confusing downstream `401`. Raise instead.
8. **Drop `x-org`.** Ground Truth Systems-specific tenant routing. Generalize to configurable extra
   headers, or omit.

## Injection seam — RESOLVED (2026-08-04)

Settled by reading upstream source; see
`.ai/sebenza/tracks/oauth_provider_mvp_20260804/design.md` for the full analysis.

**Chosen seam: `build_api_kwargs_extras` returning `extra_headers`.**
`top_level_kwargs` is merged straight into `api_kwargs` (`agent/transports/chat_completions.py:672`),
and `api_kwargs` is documented as *"Build `chat.completions.create()` kwargs"* (same file, `:356`).
Because the hook runs during the per-request build, it stamps a freshly-read cached token on every call
using only the public contract. The bundled Vercel `ai-gateway` provider
(`plugins/model-providers/ai-gateway/__init__.py`) is the structural template.

Two earlier claims in this document were **wrong** and are corrected here:

- **`default_headers` is not an inference injection point.** It is consumed by `fetch_models` — the model
  *catalog* request (`providers/base.py:228`).
- **The OpenAI client is built and closed per request**
  (`agent/chat_completion_helpers.py:592`, `:623`), so the "long-lived client freezes a stale token"
  problem that shaped the `agency_sdk` reference does not apply to this host.

**Known limitation of the chosen seam:** it never observes responses, so `401` invalidate-and-retry is
not implementable through the documented contract. v1 prevents expiry-driven `401`s with a refresh buffer
instead; recorded as a non-goal in `product.md`.

**Newly discovered risk:** `request_overrides` from user config writes directly into `api_kwargs[k] = v`
(`chat_completions.py:699`), so a user-configured `extra_headers` override would silently clobber the
`Authorization` header.

## Quality gates

`ruff` clean · `mypy --strict` clean · `pytest` green · coverage >80% · CI on GitHub Actions across
Python 3.11/3.12/3.13.

## Verified against a live Hermes Agent (2026-08-04)

Verification moved from simulation to the real host once Hermes Agent was installed
locally. Tested against **v0.20.0** (Python 3.11.15), and earlier against v0.15.1.

**Host pins observed** — matching what this document predicted: `httpx` 0.28.1,
`openai` 2.24.0, `pydantic` 2.13.4, `PyJWT` 2.13.0.

**NFR-4 confirmed.** `uv pip install` of the wheel into the Hermes virtualenv reported
"Installed 1 package" with **zero** dependency changes; every host pin was byte-identical
afterwards. The permissive-ranges rule works as intended. Note the Hermes virtualenv has
no `pip`, so `uv pip install --python <interp>` is required.

**Injection seam confirmed in the shipped source**, at the exact locations this document
cites: `api_kwargs.update(top_level_from_profile)` at
`agent/transports/chat_completions.py:672`, and the "Build chat.completions.create()
kwargs" docstring at `:356`. v0.15.1 had the same seam at different line numbers and did
not pass `base_url` into the hook — our `**context` signature absorbs that difference.

**Discovery finding that changed the install story.** The documented
`hermes_agent.plugins` entry point does **not** register a model provider:
`_discover_providers` scans only plugin directories and legacy modules, and the entry-point
group is consumed by the separate hooks/commands plugin system whose loader returns the
callable without invoking it. Both the pip install (importability) and the drop-in
directory (discovery) are therefore required. Recorded in `spec.md` as an FR-14 amendment.

**End-to-end behaviour observed in the real host:** provider count 37 → 38 after the
drop-in; `agentgateway` resolvable by name and both aliases; `hermes doctor` performs a
real token exchange and reports `agentgateway (OAuth)` by display name; and with
configuration absent, our `ConfigurationError` message appears verbatim in Hermes' warning
log while the other 37 providers keep working — `_import_plugin_dir` is failure-isolated.

## Host integration contract (promoted from the closed MVP track, 2026-08-05)

These are the findings the first track paid for. They are recorded here because the
track's `design.md` and `spec.md` were deleted at close-out, and every one of them is a
trap that costs a day to rediscover. All were measured against a live Hermes Agent
v0.20.0, not inferred from documentation.

### Configuration must be loaded lazily, never at import

Hermes runs provider discovery **before** `$HERMES_HOME/.env` is loaded into the
environment. A plugin that reads configuration at import time therefore sees an empty
environment and raises; `_import_plugin_dir` catches that, logs a warning, and **drops the
plugin**. A perfectly configured provider then never appears at all.

Measured: `.env` loaded before discovery → `list_providers()` returns 38 with
`agentgateway` present. Discovery first, which is what the CLI does → 37 and the provider
is absent.

So `register()` must not validate. It registers a profile wired to a lazy source that
loads and validates on first use, under a lock, cached. This reverses the intuitive
"fail fast at load" rule: here, failing at load means *disappearing*, and a provider that
is visible-but-erroring is far more diagnosable than one that is missing.

### Registration requires the drop-in directory; the pip entry point is not enough

`providers/__init__.py::_discover_providers` populates the model-provider registry from
three directory sources only — bundled `plugins/model-providers/<name>/`, user
`$HERMES_HOME/plugins/model-providers/<name>/`, and legacy `providers/<name>.py`. It never
reads entry points.

The `hermes_agent.plugins` group *is* consumed, but by `hermes_cli/plugins.py` (the
hooks/commands plugin system), and its `_load_entrypoint_module` returns `ep.load()`
**without calling it**. A pip-only install is therefore listed by `hermes plugins list`
and absent from `list_providers()`.

Both installs are required: pip provides importability, the drop-in provides discovery.
`hermes plugins enable` is irrelevant to model providers, so a `not enabled` row is
expected.

### `hermes doctor` cannot verify an OAuth provider — it is a guaranteed false negative

Doctor's provider health check probes `<base_url>/models` itself with
`Authorization: Bearer <api_key>`. For this provider the resolved `api_key` is the OAuth
*client secret*, so the gateway answers `401` and doctor prints `(invalid API key)`.
It never calls the profile's `fetch_models`. Reproduced by sending the raw secret as a
bearer by hand and observing the same `401`.

Consequence: never use `hermes doctor` as the acceptance signal for a token-exchanging
provider. `scripts/verify_provider.py` exists for that.

### Tenant-scoped gateways need a routing header alongside the token

A valid access token is not sufficient. Our agentgateway deployment answers
`403 authorization failed` without a tenant header and `200` with it. Hardcoding any
vendor's header in a public plugin would be wrong, so this is operator-configured via
`AGENTGATEWAY_EXTRA_HEADERS` (a JSON object), applied to **both** the inference and
catalog requests. `Authorization` is rejected in that map — the provider owns it.

### The `env_vars` placeholder trade-off

Declaring the client secret in `env_vars` is what makes Hermes consider the provider
configured, and it is what generates doctor's "check `AGENTGATEWAY_CLIENT_SECRET` in .env"
hint. The cost is that Hermes derives its client-level `Authorization` from the secret.
The per-request `extra_headers` override is what keeps the secret off the wire, verified
against `openai` 2.24.0 and 2.53.0 — which is why that override is pinned by a dedicated
regression test rather than assumed.

### Version cap

`requires-python` mirrors Hermes' own `">=3.11,<3.14"`. Reviewers will assume Hermes runs
on 3.14 because the *system* interpreter often does; the Hermes venv does not
(`hermes --version` reported 3.11.15). Do not widen without checking upstream.

### HTTPS enforcement carries a loopback exemption (added 2026-08-05)

The original rule required HTTPS on both URLs with no exceptions, on the reasoning that
"refusing to start beats starting insecurely". Running against a real local dev stack
showed the cost was not theoretical: Keycloak on `http://localhost:8080` and agentgateway
on `http://localhost:4000` are plain HTTP, so the provider could not load at all in
development — it failed at `AGENTGATEWAY_TOKEN_URL must use HTTPS` before doing anything.

Plain HTTP is now permitted for `localhost`, `127.0.0.0/8`, and `::1` only. That traffic
never reaches a network, so there is no path on which to intercept it, and the strict rule
bought no real security while blocking development entirely. The carve-out is deliberately
narrow and tested in both directions: a LAN address (`192.168.x.x`, `10.x.x.x`) is still
rejected, as is a hostname that merely resolves to loopback, because the check is on the
literal host rather than on resolution.

### `hermes doctor` has TWO false negatives for an out-of-tree provider (2026-08-05)

The first is documented above (the connectivity probe uses the resolved `api_key`, which
for this provider is the client secret). Whether it fires depends on the gateway: if
`/models` accepts unauthenticated or static-token access, doctor passes.

The second is unconditional. `doctor.py:1051` validates `model.provider` against the
external **models.dev** catalog; an out-of-tree provider cannot appear there, so
`catalog_provider` is `None` and the check fails on that clause *before* consulting the
provider registry — which it then prints in the error, listing `agentgateway` among the
"known" providers it just rejected. Cosmetic only.

Neither affects runtime. Proven end to end through the real product:
`hermes chat -Q --provider agentgateway -m custom/biglambda -q "Reply with exactly: OK"`
returns `OK`, exercising Hermes' own routing, our token exchange, the gateway, and the
upstream model.

### Wildcard model catalogs

A gateway that routes by prefix advertises ids like `bedrock/*`, which are not callable.
`fetch_models` filters any id containing `*`, and `AGENTGATEWAY_MODELS` lets an operator
publish the concrete ids their gateway serves. Configured ids come first, live entries
follow, and the configured list survives a catalog failure — otherwise a gateway outage
would leave the picker empty even though the operator had told us what to offer.
