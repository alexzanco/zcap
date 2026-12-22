import pytest
from pydantic import ValidationError

from clickupctl.models import CreateLeadArgs, UpdateLeadArgs
from clickupctl.results import Lead


def test_due_date_and_priority_are_public_domain_values() -> None:
    args = CreateLeadArgs(
        request_id="LEAD-1", name="Ada", due_date="2026-07-30", priority="high"
    )
    assert args.due_date == "2026-07-30"
    with pytest.raises(ValidationError):
        CreateLeadArgs(request_id="LEAD-1", name="Ada", due_date="2026-07-30T00:00:00Z")
    with pytest.raises(ValidationError):
        CreateLeadArgs(request_id="LEAD-1", name="Ada", priority="2")


def test_update_requires_a_field_and_descriptions_are_bounded() -> None:
    with pytest.raises(ValidationError, match="at least one lead field"):
        UpdateLeadArgs(lead_id="lead-1")
    lead = Lead(id="lead-1", name="Ada", status="NEW", description="x" * 2001)
    assert len(lead.description or "") == 2000
    assert lead.description_truncated is True
