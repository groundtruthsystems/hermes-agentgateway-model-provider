"""The single place credentials are masked, and the wrapper that enforces it.

Everything that could carry a client secret or access token into human-readable
output goes through here. Redaction is centralised deliberately: masking written
by hand at each call site is masking that gets forgotten at one of them.

The mask is *fixed*. No prefix, no suffix, no "last 4 characters" — a short-lived
access token is still a credential, and partial disclosure is still disclosure.
"""

from __future__ import annotations

REDACTED = "***REDACTED***"
"""Fixed mask substituted for any credential. Never value-derived."""

UNSET = "<unset>"
"""Marker for an absent credential.

Distinct from :data:`REDACTED` on purpose: an operator debugging a missing
variable must be able to tell "not set" from "set but hidden", or they will read a
mask as proof the value is present.
"""


def redact(value: str | None) -> str:
    """Return the fixed mask for *value*, or :data:`UNSET` if it is absent.

    The return value never depends on the input beyond whether it is empty, so
    neither the length nor any character of a credential can be inferred.
    """
    if not value:
        return UNSET
    return REDACTED


def scrub(text: str, *secrets: str | None) -> str:
    """Replace every occurrence of each secret in *text* with the fixed mask.

    Used when text that may embed a credential must still be surfaced — an
    upstream error string, for instance. Empty and ``None`` secrets are skipped;
    replacing on an empty needle would insert the mask between every character.
    """
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    return text


class SecretValue:
    """A string that will not disclose itself when printed or interpolated.

    ``__repr__``, ``__str__``, and therefore f-string interpolation and
    :meth:`str.format` all yield the fixed mask. Call :meth:`reveal` at the point
    of use — which makes every real read of the credential greppable.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        """Wrap *value* so it cannot be disclosed by printing."""
        self._value = value

    def reveal(self) -> str:
        """Return the real value. The only way to read it."""
        return self._value

    def __repr__(self) -> str:
        """Return the mask, so containers holding this stay safe to log."""
        return f"SecretValue({REDACTED})"

    def __str__(self) -> str:
        """Return the mask, covering f-strings and ``str.format``."""
        return REDACTED

    def __bool__(self) -> bool:
        """Return whether a non-empty value is held."""
        return bool(self._value)

    def __eq__(self, other: object) -> bool:
        """Compare only against another :class:`SecretValue`.

        Refusing to compare equal to a bare ``str`` discourages writing the raw
        credential into a comparison or an assertion message.
        """
        if not isinstance(other, SecretValue):
            return NotImplemented
        return self._value == other._value

    def __hash__(self) -> int:
        """Hash the underlying value so instances work in sets and dict keys."""
        return hash(self._value)
