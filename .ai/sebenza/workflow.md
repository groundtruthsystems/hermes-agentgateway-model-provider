# Project Workflow

> Customized from the Sebenza standard workflow for a **distributed Python plugin**. The track
> lifecycle, TDD loop, checkpointing protocol, and git-notes audit trail are unchanged. Web-application
> concerns in the standard template (mobile testing, SQL injection, XSS, database migrations, backup
> restoration, analytics) have been replaced with concerns that actually apply here: host-environment
> compatibility, credential safety, and package release.

## Guiding Principles

1.  **Design First:** Every feature or system change begins with the **architect**
    (`sebenza-architect`), never with planning or code. The design examines the change from all five
    perspectives — business, application, technical, data, and security — so that system changes are
    well thought out before any commitment is made.
2.  **The Plan is the Source of Truth:** All work must be tracked in `plan.json`.
3.  **The Tech Stack is Deliberate:** Changes to the tech stack must be documented in `tech-stack.md`
    *before* implementation.
4.  **Test-Driven Development:** Write unit tests before implementing functionality.
5.  **High Code Coverage:** >80% overall, and **100% branch coverage on the credential and
    token-lifecycle modules**. A bug there is a security incident, not an inconvenience.
6.  **Invisible Developer Experience First:** This plugin succeeds when nobody notices it. Every
    decision favours the operator who configures it once and the engineer who never learns it exists.
7.  **Non-Interactive & CI-Aware:** Prefer non-interactive commands. Use `CI=true` for watch-mode tools
    (tests, linters) to ensure single execution.
8.  **We Are a Guest in Another Process:** The plugin loads inside Hermes Agent. Never add a runtime
    dependency, exact version pin, or global side effect that could destabilise the host.

## Track Lifecycle

Every track moves through a fixed sequence of stages. The order is **mandatory** and exists to ensure
changes are considered from multiple perspectives before they are built:

1.  **Architect (Design) — `sebenza-architect`:** ALWAYS the first step. Define the use cases and
    diagrams, then define **and verify** the architecture across the **business, application,
    technical, data, and security** domains (each contributed and verified by its specialist
    architect). The output is an approved `design.md`. A feature MUST NOT proceed to planning without
    one.
2.  **New Track (Spec & Plan) — `sebenza-new-track`:** Only after the design is approved. Refine
    `design.md` into a detailed `spec.md` and a phased `plan.json`. `sebenza-new-track` halts on a
    feature that has no approved `design.md` and hands off to the architect.
3.  **Implement — `sebenza-implement`:** Execute the plan's tasks following the **Task Workflow** below.
4.  **Close Out — `sebenza-implement`:** Once every phase is `done` and project docs are synchronized,
    record the track in the project-root `CHANGE_LOG.md` as a single paragraph of **at most four
    sentences**, then **delete the track** — its directory and its `tracks.json` entry. Completed
    tracks are never archived and never left in the registry; `CHANGE_LOG.md` plus git history is the
    permanent record. This step is mandatory, not optional.

**Exception:** Bugs, chores, and refactors may skip the architect stage and start at New Track, where
they are specified from scratch. Anything that changes system behaviour or structure is treated as a
feature and MUST start with the architect.

## Commit Granularity: Per Phase

**This project commits once per phase, not once per task.** This is a deliberate deviation from the
framework default, and it has consequences that must be understood:

-   Tasks within a phase accumulate as uncommitted working-tree changes. The test suite must be green
    at the end of every task regardless, so the tree is never left broken between tasks.
-   At the phase boundary, a **single functional commit** covers all of the phase's tasks.
-   Every task in that phase records the **same** `commit_sha` in `plan.json` — the phase's commit — and
    the phase's `checkpoint_sha` is that same SHA.
-   **Revert granularity is therefore phase-level.** `sebenza-revert` cannot roll back an individual
    task; the smallest revertable unit is a whole phase. Plan phases with this in mind: keep them small
    enough that losing one is acceptable.
-   Plan-metadata commits (`sebenza(plan): ...`) remain separate from functional commits.

## Task Workflow

All tasks follow a strict lifecycle:

### Standard Task Workflow

1.  **Select Task:** Choose the next available task from `plan.json` in sequential order (the first
    task whose `status` is not `done`).

2.  **Mark In Progress:** Before beginning work, set the task's `status` to `"doing"` in `plan.json`,
    and sync the change to `tracks.json` (the track's `phases_summary` entry and, if this is the first
    active task, the track `status`). Refresh `updated_at`.

3.  **Write Failing Tests (Red Phase):**

    -   Create a new test file for the feature or bug fix.
    -   Write one or more unit tests that clearly define the expected behavior and acceptance criteria
        for the task.
    -   **CRITICAL:** Run the tests and confirm that they fail as expected. This is the "Red" phase of
        TDD. Do not proceed until you have failing tests.

4.  **Implement to Pass Tests (Green Phase):**

    -   Write the minimum amount of application code necessary to make the failing tests pass.
    -   Run the test suite again and confirm that all tests now pass. This is the "Green" phase.

5.  **Refactor (Optional but Recommended):**

    -   With the safety of passing tests, refactor the implementation code and the test code to improve
        clarity, remove duplication, and enhance performance without changing the external behavior.
    -   Rerun tests to ensure they still pass after refactoring.

6.  **Verify Coverage:** `uv run pytest --cov --cov-report=term-missing`. Target >80% overall, and
    **100% branch coverage** on the credential and token-lifecycle modules.

7.  **Document Deviations:** If implementation differs from tech stack:

    -   **STOP** implementation
    -   Update `tech-stack.md` with new design
    -   Add dated note explaining the change
    -   Resume implementation

8.  **Leave the Tree Green (No Task Commit):** Do **not** commit. Confirm the full suite, `ruff check`,
    `ruff format --check`, and `mypy --strict` are clean so the working tree is a valid stopping point,
    then continue to the next task. The commit happens at the phase boundary.

9.  **Record Task Completion:**

    -   In `plan.json`, set the task's `status` to `"done"`. Leave `commit_sha` unset — it is populated
        for every task in the phase when the phase commit is made.
    -   **Sync `tracks.json`:** Recalculate the track's `progress` (`total_tasks`, `completed_tasks`,
        `percentage`) and update the `phases_summary` entry. Refresh `updated_at`.

10. **Commit Plan Update:**

    -   Stage the modified `plan.json` and `tracks.json`.
    -   Commit with a descriptive message (e.g. `sebenza(plan): Mark task 'Add token cache' as
        complete`). Plan metadata commits are separate from functional commits and are not subject to
        the per-phase rule.

### Task Correction & Plan Amendment Workflows

When an implemented task or phase requires corrections, amendments, or additions, follow these standard
workflows to maintain plan integrity and avoid untracked code drift:

1.  **In-Flight Refinements:** If minor gaps are found while a task is actively in-progress
    (`status: "doing"`), make the adjustments directly in the active implementation stream and ensure
    passing tests before moving on.
2.  **Code Review Corrections (`sebenza-review`):** If issues are identified during or after a code
    review, instruct the agent to review your changes (e.g. *"run a review"*). The review agent will
    append a `Review Fixes` phase to `plan.json` so that correction tasks are formally tracked and
    checkpointed.
3.  **Logical State Reversions (`sebenza-revert`):** If an implementation is fundamentally flawed or
    needs to be redone, instruct the agent to revert the changes (e.g. *"revert the last phase"*). This
    safely rolls back the associated git commit and resets statuses in `plan.json` back to `"backlog"`
    (clearing `commit_sha`). **Because this project commits per phase, the smallest revertable unit is a
    phase, not a task.**

### Phase Completion Verification and Checkpointing Protocol

**Trigger:** This protocol is executed immediately after the last task in a phase is completed.

1.  **Announce Protocol Start:** Inform the user that the phase is complete and the verification and
    checkpointing protocol has begun.

2.  **Ensure Test Coverage for Phase Changes:**

    -   **Step 2.1: Determine Phase Scope:** Read `plan.json` to find the previous phase's
        `checkpoint_sha`. If no previous checkpoint exists, the scope is all changes since the first
        commit.
    -   **Step 2.2: List Changed Files:** Execute `git diff --name-only <previous_checkpoint_sha> HEAD`
        plus `git status --porcelain` (this phase's work is still uncommitted) to get a precise list of
        all files modified during this phase.
    -   **Step 2.3: Verify and Create Tests:** For each file in the list:
        -   **CRITICAL:** First, check its extension. Exclude non-code files (e.g. `.json`, `.md`,
            `.yaml`, `.toml`).
        -   For each remaining code file, verify a corresponding test file exists.
        -   If a test file is missing, you **must** create one. Before writing the test, **first analyze
            other test files in the repository to determine the correct naming convention and testing
            style.** The new tests **must** validate the functionality described in this phase's tasks
            (`plan.json`).

3.  **Execute Automated Checks with Proactive Debugging:**

    -   Before execution, you **must** announce the exact shell commands you will use.
    -   **Example Announcement:** "I will now run the full verification suite. **Commands:**
        `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict . && CI=true uv run
        pytest --cov --cov-report=term-missing`"
    -   Execute the announced commands.
    -   If anything fails, you **must** inform the user and begin debugging. You may attempt to propose
        a fix a **maximum of two times**. If it still fails after your second proposed fix, you **must
        stop**, report the persistent failure, and ask the user for guidance.

4.  **Propose a Detailed, Actionable Manual Verification Plan:**

    -   **CRITICAL:** To generate the plan, first analyze `product.md`, `product-guidelines.md`, and
        `plan.json` to determine the operator-facing goals of the completed phase.
    -   You **must** generate a step-by-step plan with commands and specific expected outcomes.
    -   The plan **must** follow this format:

        **For a plugin-behaviour change:**
        ```
        The automated checks have passed. For manual verification, please follow these steps:

        **Manual Verification Steps:**
        1. **Install the plugin into a Hermes Agent environment:**
           `uv run pip install -e . --target "$HERMES_HOME/plugins/model-providers/"`
        2. **Confirm the provider is discovered:** `hermes doctor`
        3. **Confirm that you see:** the provider listed as healthy, with the token endpoint reachable
           and no credential values echoed in the output.
        ```

        **For a token-lifecycle change:**
        ```
        The automated checks have passed. For manual verification, please follow these steps:

        **Manual Verification Steps:**
        1. **Start a Hermes Agent session against the gateway** and send one message.
        2. **Confirm that you receive:** a normal model response.
        3. **Wait past the token's lifetime** (or set a short `expires_in` on the test client) and send
           a second message.
        4. **Confirm that you receive:** a normal model response with no re-authentication prompt, and
           that logs show a refresh with the token value redacted.
        ```

5.  **Await Explicit User Feedback:**

    -   After presenting the detailed plan, ask: "**Does this meet your expectations? Please confirm
        with yes or provide feedback on what needs to be changed.**"
    -   **PAUSE** and await the user's response. Do not proceed without an explicit yes.

6.  **Create the Phase Commit:**

    -   Stage all functional changes made during this phase.
    -   Commit once, with a message describing the phase as a whole (e.g.
        `feat(auth): Add client-credentials token supplier with caching`).
    -   This single commit is both the phase's functional commit and its checkpoint target. Do NOT
        create an empty commit for checkpointing.

7.  **Attach Auditable Verification Report using Git Notes:**

    -   **Step 7.1: Draft Note Content:** Create a detailed verification report including the automated
        commands run, the manual verification steps, and the user's confirmation.
    -   **Step 7.2: Attach Note:** `git notes add -m "<report>" <commit_hash>`.
    -   **Step 7.3: Push Notes:** Git notes are **not** pushed by default. Push them explicitly:
        `git push origin refs/notes/commits`. An audit trail that only exists locally is not an audit
        trail.

8.  **Record Phase Checkpoint and Task SHAs:**

    -   **Step 8.1: Get Commit Hash:** `git log -1 --format="%H"`.
    -   **Step 8.2: Update Plan:** In `plan.json`, set the phase's `status` to `"done"` and its
        `checkpoint_sha` to the first 7 characters of the hash. Set the **same** value as `commit_sha`
        on every task in the phase.
    -   **Step 8.3: Sync `tracks.json`:** Update the phase's `phases_summary` entry and refresh
        `updated_at`.

9.  **Commit Plan Update:**

    -   Stage the modified `plan.json` and `tracks.json`.
    -   Commit with the format `sebenza(plan): Mark phase '<PHASE NAME>' as complete`.

10. **Announce Completion:** Inform the user that the phase is complete and the checkpoint has been
    created, with the detailed verification report attached and pushed as a git note.

### Quality Gates

Before marking any task complete, verify:

-   [ ] All tests pass (`CI=true uv run pytest`)
-   [ ] Coverage meets requirements: >80% overall, 100% branch on credential/token modules
-   [ ] Code follows the project's style guidelines (`code_styleguides/`, including
        `project-overrides.md`)
-   [ ] All public modules, classes, and functions have PEP 257 docstrings
-   [ ] `uv run mypy --strict` is clean; type hints on all public signatures
-   [ ] `uv run ruff check .` and `uv run ruff format --check .` are clean
-   [ ] **No credential appears in any log, exception, `__repr__`, or test output**
-   [ ] **No new runtime dependency, and no exact pin on a host-provided package**
-   [ ] No real hostnames, client IDs, or tokens in code, tests, fixtures, or docs
-   [ ] Documentation updated if needed

## Development Commands

### Setup

```bash
uv python install                 # provision the pinned interpreter (.python-version)
uv sync --all-extras              # create .venv and install from uv.lock
```

### Daily Development

```bash
uv run pytest                     # unit tests (integration excluded by default)
uv run pytest -m integration      # live IdP / gateway tests (requires credentials)
uv run pytest --cov --cov-report=term-missing
uv run ruff check . --fix         # lint
uv run ruff format .              # format
uv run mypy --strict .            # type check
uv add <pkg> / uv remove <pkg>    # dependency changes — never edit pyproject.toml by hand
```

### Before Committing

```bash
uv run ruff format --check . && \
uv run ruff check . && \
uv run mypy --strict . && \
CI=true uv run pytest --cov --cov-report=term-missing
```

## Testing Requirements

### Unit Testing

-   Every module must have corresponding tests.
-   Use pytest fixtures for setup/teardown.
-   **Mock all HTTP with `respx`. No unit test may touch the network.**
-   Test both success and failure cases.
-   The token lifecycle must be covered explicitly: cache hit, proactive refresh before expiry, expired
    token, **opaque (non-JWT) token**, `401` invalidate-and-retry, token-endpoint 5xx with retry, and
    concurrent access under a lock.

### Integration Testing

-   Marked `integration` and excluded from the default run.
-   Test a real client-credentials exchange against a real identity provider.
-   Test a real chat completion through agentgateway.
-   Test survival across at least one real token expiry.
-   Never commit the credentials these tests need; read them from the environment and skip cleanly when
    absent.

### Host Compatibility Testing

Replaces the standard template's mobile testing — this is the equivalent "does it work on the real
target" gate.

-   Verify the plugin installs into a real Hermes Agent environment **without pip resolution
    conflicts**.
-   Verify discovery: the provider appears in `hermes doctor` and the model picker.
-   Verify against the **pinned** Hermes Agent version recorded in `tech-stack.md`, and note the version
    tested in the phase verification report.
-   Verify on each supported Python version (3.11, 3.12, 3.13) in CI.

## Code Review Process

### Self-Review Checklist

Before requesting review:

1.  **Functionality**
    -   Feature works as specified
    -   Edge cases handled
    -   Error messages name what failed, why, and the one next action

2.  **Code Quality**
    -   Follows style guide
    -   DRY principle applied
    -   Clear names
    -   Comments explain *why*, not *what*

3.  **Testing**
    -   Unit tests comprehensive, no network access
    -   Coverage adequate (>80%; 100% on the token path)
    -   Failure paths tested, not just happy paths

4.  **Security**
    -   **No hardcoded secrets, and no secret in any log, exception, or repr**
    -   Redaction goes through the single shared helper
    -   Credentials validated at configuration time, not first use
    -   Token cache access is lock-guarded
    -   No secret written to disk or to a tracked file
    -   Nothing Ground Truth Systems-specific leaked into a public repository

5.  **Host Safety**
    -   No new runtime dependency without justification
    -   No exact pin competing with a host-provided package
    -   No global side effects at import time beyond `register_provider`
    -   No blocking call on the async path

6.  **Reliability**
    -   Timeouts set on every outbound request
    -   Retries bounded, with backoff
    -   Clock skew tolerated via an explicit refresh buffer

## Commit Guidelines

### Message Format

```
<type>(<scope>): <description>

[optional body]

[optional footer]
```

### Types

-   `feat`: New feature
-   `fix`: Bug fix
-   `docs`: Documentation only
-   `style`: Formatting
-   `refactor`: Code change that neither fixes a bug nor adds a feature
-   `test`: Adding missing tests
-   `chore`: Maintenance tasks
-   `sebenza`: Plan and track metadata

### Suggested Scopes

`auth` (token exchange, caching, refresh) · `provider` (`ProviderProfile`, registration) ·
`transport` (header/client injection) · `config` (settings, validation) · `packaging` (pyproject,
entry points) · `ci`

### Examples

```bash
git commit -m "feat(auth): Add client-credentials token supplier with expiry buffer"
git commit -m "fix(auth): Use expires_in before falling back to JWT exp for opaque tokens"
git commit -m "test(auth): Cover concurrent refresh under lock"
git commit -m "sebenza(plan): Mark phase 'Token lifecycle' as complete"
```

## Definition of Done

A task is complete when:

1.  All code implemented to specification
2.  Unit tests written and passing
3.  Coverage meets project requirements (>80%; 100% on the token path)
4.  Documentation complete (docstrings; README updated if operator-facing)
5.  `ruff` and `mypy --strict` clean
6.  No credential is observable in any output
7.  Task marked `done` in `plan.json`, with `commit_sha` populated at the phase commit
8.  The working tree is green and a valid stopping point

A **phase** is complete when, additionally, the phase commit exists, the git note is attached **and
pushed**, and `checkpoint_sha` is recorded.

## Emergency Procedures

### Leaked Credential

The most likely serious incident in this project.

1.  **Rotate the OAuth client secret at the identity provider immediately.** Do this before anything
    else — before investigating, before fixing code.
2.  Revoke outstanding access tokens if the identity provider supports it.
3.  Identify the leak path: logs, exception output, a committed file, CI output, a test fixture.
4.  If a secret was committed, treat the git history as compromised and purge it; rotation in step 1
    still stands regardless.
5.  Patch the leak, and add a regression test asserting the value is redacted.
6.  Document the incident and update the secret-handling rules in
    `code_styleguides/project-overrides.md`.

### Upstream Breaking Change

1.  Pin to the last known-good Hermes Agent version and record it in `tech-stack.md`.
2.  Reproduce with a minimal failing test against the new version.
3.  Determine whether the break is in a documented contract or an internal we depended on. If internal,
    prefer migrating to a documented seam over restoring the old behaviour.
4.  Open an upstream issue if the documented contract changed.
5.  Release a compatibility fix with the supported version range updated.

### Critical Bug in a Released Version

1.  Branch from the release tag, not `main`.
2.  Write a failing test for the bug.
3.  Implement the minimal fix.
4.  Verify against every supported Python version and the pinned Hermes Agent version.
5.  Release a patch version and yank the broken release if it is unsafe to run.
6.  Document in `plan.json` and `CHANGE_LOG.md`.

## Release Workflow

Replaces the standard template's deployment workflow — this project ships a package, it does not deploy
a service.

### Pre-Release Checklist

-   [ ] All tests passing on Python 3.11, 3.12, and 3.13
-   [ ] Coverage >80% (100% on the token path)
-   [ ] `ruff` and `mypy --strict` clean
-   [ ] Host compatibility verified against the pinned Hermes Agent version
-   [ ] Installs cleanly into a real Hermes Agent environment with no resolution conflict
-   [ ] `CHANGE_LOG.md` updated
-   [ ] Version bumped in `pyproject.toml`
-   [ ] `uv.lock` committed and current
-   [ ] No credential, internal hostname, or tenant identifier anywhere in the sdist or wheel

### Release Steps

1.  Merge to `main`.
2.  Tag the release (`vX.Y.Z`).
3.  `uv build` — produce the sdist and wheel.
4.  **Inspect the built artifacts** for accidentally included files before publishing.
5.  Publish to the package index.
6.  Verify a clean install from the index into a fresh Hermes Agent environment.
7.  Confirm provider discovery and one live completion.

### Post-Release

1.  Confirm the published artifact installs on all supported Python versions.
2.  Watch for upstream Hermes Agent releases that could break compatibility.
3.  Gather operator feedback on configuration friction.
4.  Plan the next iteration.

## Continuous Improvement

-   Review the workflow when it causes friction, not on a calendar.
-   Update based on pain points.
-   Document lessons learned.
-   Keep things simple and maintainable.
