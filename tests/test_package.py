"""Smoke test: the distribution is importable from the installed environment."""

import hermes_agentgateway_provider


def test_package_imports() -> None:
    assert hermes_agentgateway_provider.__doc__
