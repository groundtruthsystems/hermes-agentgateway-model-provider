"""Tests for the single shared redaction helper and the secret wrapper.

These are the controls that keep a client secret or access token out of logs,
exception messages, and tracebacks. FR-12 requires a *fixed* mask: no prefix, no
suffix, no "last 4" — partial disclosure of a short-lived token is still
disclosure.
"""

from __future__ import annotations

import pytest

from hermes_agentgateway_provider.redaction import REDACTED, SecretValue, redact, scrub

SECRET = "s3cr3t-client-secret-value"  # noqa: S105


class TestRedact:
    def test_redacts_a_non_empty_value_to_the_fixed_mask(self) -> None:
        assert redact(SECRET) == REDACTED

    def test_mask_leaks_no_part_of_the_value(self) -> None:
        masked = redact(SECRET)
        assert SECRET not in masked
        # No fragment of the secret may survive, so nothing recognisable leaks.
        for fragment in (SECRET[:4], SECRET[-4:]):
            assert fragment not in masked

    def test_identical_mask_for_different_values(self) -> None:
        """A length-revealing or value-derived mask would leak information."""
        assert redact("short") == redact("a-much-longer-secret-value")

    @pytest.mark.parametrize("empty", ["", None])
    def test_marks_absent_values_distinctly(self, empty: str | None) -> None:
        """An unset credential must be distinguishable from a redacted one.

        Otherwise an operator debugging a missing variable sees a mask and
        assumes a value is present.
        """
        assert redact(empty) == "<unset>"


class TestScrub:
    def test_removes_every_occurrence_of_a_secret_from_text(self) -> None:
        text = f"POST failed with body client_secret={SECRET} and retry {SECRET}"
        cleaned = scrub(text, SECRET)
        assert SECRET not in cleaned
        assert cleaned.count(REDACTED) == 2

    def test_handles_multiple_secrets(self) -> None:
        cleaned = scrub(f"{SECRET} and tok-abc", SECRET, "tok-abc")
        assert SECRET not in cleaned
        assert "tok-abc" not in cleaned

    def test_ignores_empty_secrets_rather_than_masking_everything(self) -> None:
        """Scrubbing on an empty needle would replace between every character."""
        text = "nothing sensitive here"
        assert scrub(text, "", None) == text

    def test_returns_text_unchanged_when_no_secret_present(self) -> None:
        assert scrub("all clear", SECRET) == "all clear"


class TestSecretValue:
    def test_repr_is_redacted(self) -> None:
        assert SECRET not in repr(SecretValue(SECRET))
        assert REDACTED in repr(SecretValue(SECRET))

    def test_str_is_redacted(self) -> None:
        assert SECRET not in str(SecretValue(SECRET))
        assert REDACTED in str(SecretValue(SECRET))

    def test_f_string_interpolation_is_redacted(self) -> None:
        """Accidental interpolation is the most likely disclosure path."""
        assert SECRET not in f"secret={SecretValue(SECRET)}"

    def test_format_is_redacted(self) -> None:
        assert SECRET not in "secret={}".format(SecretValue(SECRET))  # noqa: UP032

    def test_reveal_returns_the_real_value(self) -> None:
        """The value must still be usable, or the wrapper is useless."""
        assert SecretValue(SECRET).reveal() == SECRET

    def test_equality_compares_underlying_values(self) -> None:
        assert SecretValue(SECRET) == SecretValue(SECRET)
        assert SecretValue(SECRET) != SecretValue("other")

    def test_not_equal_to_a_bare_string(self) -> None:
        """Comparing against a raw string invites leaking it into assertions."""
        assert SecretValue(SECRET) != SECRET

    def test_is_falsy_when_empty(self) -> None:
        assert not SecretValue("")
        assert SecretValue(SECRET)

    def test_is_hashable_and_hashes_by_value(self) -> None:
        """Defining __eq__ without __hash__ would make instances unhashable."""
        assert len({SecretValue(SECRET), SecretValue(SECRET)}) == 1
        assert {SecretValue(SECRET): "ok"}[SecretValue(SECRET)] == "ok"

    def test_has_no_instance_dict_so_the_value_cannot_be_stashed(self) -> None:
        """__slots__ keeps the secret from being copied onto the instance."""
        with pytest.raises(AttributeError):
            SecretValue(SECRET).leaked = SECRET  # type: ignore[attr-defined]
