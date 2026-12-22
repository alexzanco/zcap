import pytest

from clickupctl.create_state import CreateAttemptStore, CreateIdentity, digest_arguments
from zcap.errors import ConfigError


def test_claim_refuses_conflicts_and_records_no_lead_text(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))
    store = CreateAttemptStore()
    identity = CreateIdentity("default", "lead", "901", "REQ-1")
    digest = digest_arguments({"name": "SENTINEL", "description": "private"})
    store.claim(identity, digest)
    assert store.inspect(identity).state == "dispatching"
    raw = next((tmp_path / "clickupctl" / "create-attempts").iterdir()).read_text()
    assert "SENTINEL" not in raw
    with pytest.raises(ConfigError, match="uncertain"):
        store.claim(identity, digest)
    with pytest.raises(ConfigError, match="different"):
        store.claim(identity, digest_arguments({"name": "other"}))
    store.complete(identity, digest, "lead-1")
    assert store.inspect(identity).provider_task_id == "lead-1"


def test_operation_kind_separates_identical_request_ids(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))
    store = CreateAttemptStore()
    digest = digest_arguments({"title": "safe"})
    lead = CreateIdentity("default", "lead", "901", "REQ-1")
    task = CreateIdentity("default", "task", "901", "REQ-1")
    store.claim(lead, digest)
    store.claim(task, digest)
    assert store.inspect(lead).state == store.inspect(task).state == "dispatching"
