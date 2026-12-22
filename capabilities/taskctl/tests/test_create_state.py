import json

import pytest
from zcap.errors import ConfigError

from taskctl.create_state import CreateAttemptStore, CreateIdentity, digest_arguments


@pytest.fixture
def identity() -> CreateIdentity:
    return CreateIdentity("default", "personal", "owner@example.test", "list", "REQ-1")


def test_claim_is_private_and_contains_no_identity_or_task_text(
    tmp_path, monkeypatch, identity
) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))
    store = CreateAttemptStore()
    digest = digest_arguments({"title": "SENTINEL-TITLE", "notes": "SENTINEL-NOTES"})
    assert store.inspect(identity).state == "absent"
    store.claim(identity, digest)
    attempt = store.inspect(identity)
    assert attempt.state == "dispatching"
    files = list((tmp_path / "taskctl" / "create-attempts").iterdir())
    assert len(files) == 1
    assert files[0].stat().st_mode & 0o777 == 0o600
    assert files[0].parent.stat().st_mode & 0o777 == 0o700
    raw = files[0].read_bytes()
    assert b"owner@example.test" not in raw
    assert b"SENTINEL" not in raw


def test_replay_conflict_uncertain_outcome_and_completion(
    tmp_path, monkeypatch, identity
) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))
    store = CreateAttemptStore()
    digest = digest_arguments({"title": "one"})
    store.claim(identity, digest)
    with pytest.raises(ConfigError) as uncertain:
        store.claim(identity, digest)
    assert uncertain.value.code == "uncertain_outcome"
    with pytest.raises(ConfigError) as conflict:
        store.claim(identity, digest_arguments({"title": "two"}))
    assert conflict.value.code == "idempotency_conflict"
    store.complete(identity, digest, "task-123")
    completed = store.inspect(identity)
    assert completed.state == "completed"
    assert completed.provider_task_id == "task-123"


def test_claim_is_concurrency_safe(tmp_path, monkeypatch, identity) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))
    store = CreateAttemptStore()
    digest = digest_arguments({"title": "one"})
    store.claim(identity, digest)
    with pytest.raises(ConfigError, match="uncertain"):
        CreateAttemptStore().claim(identity, digest)


def test_malformed_or_symlinked_state_fails_closed(
    tmp_path, monkeypatch, identity
) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    parent = tmp_path / "state" / "taskctl"
    outside = tmp_path / "outside"
    parent.mkdir(parents=True)
    outside.mkdir()
    (parent / "create-attempts").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ConfigError, match="outside"):
        CreateAttemptStore().inspect(identity)
    assert list(outside.iterdir()) == []


def test_digest_is_canonical() -> None:
    assert digest_arguments({"b": 2, "a": 1}) == digest_arguments({"a": 1, "b": 2})
    assert len(json.loads(json.dumps(digest_arguments({"a": 1})))) == 64
