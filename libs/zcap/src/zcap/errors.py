"""Errors intended to cross a capability CLI boundary."""

from __future__ import annotations


class ZcapError(Exception):
    """Base class for errors returned in a capability CLI envelope."""

    code = "zcap_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        valid_values: list[str] | None = None,
        suggestion: str | None = None,
        help_command: str | None = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        self.valid_values = valid_values
        self.suggestion = suggestion
        self.help_command = help_command


class VendorError(ZcapError):
    """A vendor tool ran but failed or returned malformed output."""

    code = "vendor_error"


class VendorUnavailable(ZcapError):
    """A vendor tool could not be invoked.

    ``not_applied=True`` is the author's statement that the change was certainly
    not applied: the request was never sent, or the service says it did not
    process it. A change then stays ``vendor_unavailable`` and retryable instead
    of becoming ``uncertain_outcome``. Never set it after a timeout or a
    connection lost after sending.
    """

    code = "vendor_unavailable"

    def __init__(
        self,
        message: str,
        *,
        not_applied: bool = False,
        code: str | None = None,
        valid_values: list[str] | None = None,
        suggestion: str | None = None,
        help_command: str | None = None,
    ) -> None:
        super().__init__(
            message,
            code=code,
            valid_values=valid_values,
            suggestion=suggestion,
            help_command=help_command,
        )
        self.not_applied = not_applied


class UncertainOutcome(ZcapError):
    """A change may or may not have been applied; never retry it blindly."""

    code = "uncertain_outcome"


class ConfigError(ZcapError):
    """Capability configuration is missing or invalid."""

    code = "invalid_input"

__all__ = [
    "ZcapError",
    "ConfigError",
    "VendorError",
    "VendorUnavailable",
    "UncertainOutcome",
]
