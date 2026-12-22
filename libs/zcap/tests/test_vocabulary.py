from __future__ import annotations

import pytest

from zcap.cli import Command, Option
from zcap.vocabulary import validate_command


def test_noncanonical_leaf_requires_a_reason() -> None:
    with pytest.raises(ValueError, match="noncanonical"):
        Command(path=("mail", "fetch"), operation="mail.fetch")


def test_paginated_command_requires_limit() -> None:
    with pytest.raises(ValueError, match="--limit"):
        Command(path=("things", "list"), operation="things.list", paginated=True)


def test_common_json_and_delivery_flags_are_automatic() -> None:
    command = Command(
        path=("things", "get"),
        operation="things.get",
        options=(Option("--id", required=True),),
    )

    assert {option.name for option in command.all_options} >= {
        "--json",
        "--deliver",
        "--config",
    }


def test_mutation_modes_expose_only_their_honest_lifecycle_flags() -> None:
    immediate = Command(
        path=("things", "create"),
        operation="things.create",
        mode="mutation",
    )
    confirmed = Command(
        path=("things", "delete"),
        operation="things.delete",
        mode="confirmed_mutation",
    )

    assert {option.name for option in immediate.all_options} >= {"--dry-run"}
    assert "--confirmation-id" not in {
        option.name for option in immediate.all_options
    }
    assert {option.name for option in confirmed.all_options} >= {
        "--dry-run",
        "--confirmation-id",
    }


def test_immediate_mutation_rejects_a_confirmation_flag() -> None:
    with pytest.raises(ValueError, match="must not advertise --confirmation-id"):
        Command(
            path=("things", "create"),
            operation="things.create",
            options=(Option("--confirmation-id"),),
            mode="mutation",
        )


def test_confirmed_mutation_requires_a_confirmation_flag() -> None:
    class InvalidCommand:
        path = ("things", "delete")
        all_options = (Option("--json"), Option("--dry-run"))
        noncanonical_reason = None
        returns_data = True
        paginated = False
        consequential = True
        requires_confirmation = True

    with pytest.raises(ValueError, match="requires --confirmation-id"):
        validate_command(InvalidCommand())
