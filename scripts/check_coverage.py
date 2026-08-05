#!/usr/bin/env python3
"""Enforce the per-module coverage floors that the project gate promises.

``fail_under`` in pyproject only covers the project as a whole, so the stricter
rule — 100% statement *and* branch coverage on the credential and token-lifecycle
modules — would otherwise be enforced by nothing but review attention. A bug in
those modules is a security incident, not an inconvenience, so the requirement is
checked here and wired into CI.

Usage::

    uv run pytest --cov --cov-report=json
    uv run python scripts/check_coverage.py

Exit codes: ``0`` all floors met, ``1`` a floor was missed, ``2`` the report is
missing or a required module is absent from it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# Modules on the credential path. Every one must be fully covered, branches
# included. Add to this list as the token layer lands.
STRICT_MODULES = (
    "src/hermes_agentgateway_provider/config.py",
    "src/hermes_agentgateway_provider/errors.py",
    "src/hermes_agentgateway_provider/redaction.py",
    "src/hermes_agentgateway_provider/tokens.py",
    "src/hermes_agentgateway_provider/profile.py",
)

REPORT = Path("coverage.json")


def _pct(summary: dict[str, float], key: str) -> float:
    """Return a percentage from a coverage summary, defaulting to 0.0."""
    return float(summary.get(key, 0.0))


def main() -> int:
    """Check every strict module against the 100% floor."""
    if not REPORT.exists():
        print(f"{REPORT} not found — run: uv run pytest --cov --cov-report=json")
        return 2

    data = json.loads(REPORT.read_text())
    files = data.get("files", {})

    failed = False
    missing = False
    for module in STRICT_MODULES:
        entry = files.get(module)
        if entry is None:
            print(f"MISSING  {module} — not present in the coverage report")
            missing = True
            continue

        summary = entry["summary"]
        statements = _pct(summary, "percent_covered")
        # A module with no branches reports 0 of 0; treat that as covered.
        total_branches = summary.get("num_branches", 0)
        covered_branches = summary.get("covered_branches", 0)
        branches = (
            100.0 if not total_branches else 100.0 * covered_branches / total_branches
        )

        ok = statements >= 100.0 and branches >= 100.0
        status = "OK      " if ok else "FAIL    "
        print(
            f"{status}{module}  statements={statements:.1f}%  "
            f"branches={branches:.1f}% ({covered_branches}/{total_branches})"
        )
        if not ok:
            for line in entry.get("missing_lines", []):
                print(f"             uncovered line {line}")
            failed = True

    if missing:
        print("\nFAIL: a module on the credential path is absent from coverage.")
        return 2
    if failed:
        print(
            "\nFAIL: the credential path requires 100% statement and branch "
            "coverage. A gap there is a security risk, not a style nit."
        )
        return 1
    print(f"\nOK: all {len(STRICT_MODULES)} credential-path modules fully covered.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
