# Project Overrides & Additional Rules

Extends [general.md](./general.md) and [python.md](./python.md), which are copied **verbatim** from the
organisation standard and must stay that way — record every divergence here instead of editing them.

## Deviations from the standard Python guide

| Standard says | This project does | Why |
|---|---|---|
| Format with **Black**, lint with **Ruff** | **`ruff format`** for formatting, **`ruff check`** for linting | Ruff's formatter is Black-compatible, so output is effectively identical. One tool and one config instead of two removes a dev dependency and a class of Black/Ruff disagreement. Line length stays at Black's default 88. |
| "mypy **or** pyright" | **mypy**, `--strict` | Chosen explicitly; a public repo benefits from the most predictable tooling for outside contributors. |

Everything else in `python.md` applies unchanged — in particular the `uv`-only toolchain, the
committed `uv.lock`, the root `.venv/`, `.python-version`, and running everything through `uv run`.

## Secret handling

The whole point of this plugin is handling a credential, so these are review-blocking rules.

- **No credential in any output.** Never log, print, or interpolate a client secret or access token —
  including into log messages, exception messages, `__repr__`, `__str__`, assertion messages, or
  tracebacks.
- **Redact through one shared helper.** Redaction lives in a single function used everywhere. Do not
  hand-write masking at call sites; it will be forgotten in one of them.
- **Never mask partially.** No credential prefixes or suffixes, no "last 4" — a fixed mask only.
  Partial disclosure of a short-lived token is still disclosure.
- **No secret may have a default value.** A missing credential raises at configuration time. There is
  no fallback, no empty-string default, and no placeholder that could reach a live request.
- **Never let an HTTP exception escape the token path unwrapped.** The token request body contains
  `client_secret`; catch and re-raise as a domain error carrying only redacted context.

## Dependency ranges

- **Never add an exact runtime pin (`==`) for a package the Hermes Agent environment already
  provides** — currently `httpx`, `openai`, `pydantic`, `pyyaml`, `tenacity`, `python-dotenv`, `PyJWT`,
  `requests`, `certifi`. A competing pin breaks pip resolution at install time in the host
  environment. Use permissive ranges compatible with the host's pins.
- Dev dependencies are exempt — they resolve in our own `.venv` and never reach the host.
- Add and remove dependencies with `uv add` / `uv remove`, never by editing `pyproject.toml` by hand.
- Every new runtime dependency needs a justification in the pull request. The default answer is no:
  this plugin is a guest in someone else's process.

## Test fixtures

- **No real hostnames, client IDs, tenant identifiers, or tokens** in tests, fixtures, docs, or
  example configuration. Use reserved example domains (`https://idp.example.com/oauth2/token`) and
  obviously synthetic values.
- **No network access in unit tests.** Stub HTTP with `respx`. A unit test that can fail because a
  network is unavailable is not a unit test.
- Tests that genuinely need a live IdP or gateway are marked `integration` and excluded from the
  default run.
- Cover the token lifecycle explicitly: cache hit, proactive refresh before expiry, expired token,
  opaque (non-JWT) token, `401` invalidate-and-retry, and token-endpoint failure.

## Concurrency

- **Any shared mutable token state must be lock-guarded.** No check-then-act on the token cache — the
  reference implementation has exactly this defect, and it lets concurrent requests stampede the IdP.
  Use double-checked locking.
- A refresh in flight must not be duplicated by other callers; they wait for it.
- Provide a native async path (`async_auth_flow`) rather than making a blocking call inside an async
  client. Blocking the event loop on a periodic refresh is a defect, not a tradeoff.
- Expiry comparisons tolerate clock skew via an explicit refresh buffer; never compare against a raw
  deadline.
