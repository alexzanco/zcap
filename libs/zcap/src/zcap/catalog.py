"""The built-in catalog of installable example capability CLIs."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CatalogEntry:
    """One installable capability CLI shipped from this repository."""

    name: str
    description: str
    provider: str

    @property
    def distribution(self) -> str:
        """The exact PyPI/uv distribution name; never taken from user input."""
        return f"zcap-{self.name}"

    @property
    def git_subdirectory(self) -> str:
        return f"capabilities/{self.name}"


CATALOG: tuple[CatalogEntry, ...] = (
    CatalogEntry(
        "calctl", "Audited, confirmation-bound Google Calendar management", "Google"
    ),
    CatalogEntry("clickupctl", "Audited ClickUp lead pipeline management", "ClickUp"),
    CatalogEntry("mailctl", "Audited, confirmation-bound Gmail triage", "Google"),
    CatalogEntry(
        "taskctl", "Audited, confirmation-bound Google Tasks management", "Google"
    ),
    CatalogEntry("wactl", "Experimental read-only WhatsApp access", "WhatsApp"),
)


def lookup(name: str) -> CatalogEntry | None:
    """Return the catalog entry for an exact tool name, else None."""
    return next((entry for entry in CATALOG if entry.name == name), None)


__all__ = ["CATALOG", "CatalogEntry", "lookup"]
