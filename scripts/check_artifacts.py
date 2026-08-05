#!/usr/bin/env python3
"""Fail if a built distribution contains anything that looks like a secret.

This package is published from a public AGPL-3.0 repository, so a credential or
environment file reaching an sdist or wheel would be a disclosure, not just an
untidy build. Run against a ``dist/`` directory after ``uv build``.

Exit codes: ``0`` clean, ``1`` suspicious entries found, ``2`` nothing to check.
"""

from __future__ import annotations

import sys
import tarfile
import zipfile
from pathlib import Path

# Substrings that must never appear in a distributed file path.
SUSPICIOUS_NAMES = (".env", "secret", "credential", "id_rsa", ".pem", ".p12")

# Internal workspace and agent-tooling paths. These are not credentials, but the
# planning workspace references a private internal repository, so shipping it
# from a public package would disclose more than intended.
INTERNAL_PATHS = (".ai/", ".claude/", ".codex/", ".opencode/")

# Files we expect and explicitly allow, so the check does not cry wolf.
ALLOWED = ("env.example", ".env.example")


def entries(path: Path) -> list[str]:
    """Return the archive member names of an sdist or wheel."""
    if path.suffix == ".whl":
        with zipfile.ZipFile(path) as zf:
            return zf.namelist()
    with tarfile.open(path) as tf:
        return tf.getnames()


def suspicious(names: list[str]) -> list[tuple[str, str]]:
    """Return ``(member, reason)`` for entries barred from a public distribution."""
    hits = []
    for name in names:
        lowered = name.lower()
        if any(ok in lowered for ok in ALLOWED):
            continue
        reason = next(
            (
                f"credential-like name ({bad})"
                for bad in SUSPICIOUS_NAMES
                if bad in lowered
            ),
            None,
        ) or next(
            (f"internal workspace path ({p})" for p in INTERNAL_PATHS if p in lowered),
            None,
        )
        if reason:
            hits.append((name, reason))
    return hits


def main(argv: list[str]) -> int:
    """Check every archive in the given directory and report the outcome."""
    dist = Path(argv[1] if len(argv) > 1 else "dist")
    archives = sorted(
        [*dist.glob("*.whl"), *dist.glob("*.tar.gz")],
    )
    if not archives:
        print(f"no archives found in {dist}/ — nothing to check")
        return 2

    failed = False
    for archive in archives:
        names = entries(archive)
        hits = suspicious(names)
        status = "SUSPICIOUS" if hits else "clean"
        print(f"{archive.name}: {len(names)} entries, {status}")
        for name, reason in hits:
            print(f"    !! {name}  <- {reason}")
        failed = failed or bool(hits)

    if failed:
        print("\nFAIL: a distribution contains a file that must not be published.")
        return 1
    print("\nOK: no credential-like or internal files in any distribution.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
