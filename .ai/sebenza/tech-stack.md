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
