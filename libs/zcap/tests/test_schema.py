from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, create_model

from zcap.schema import field_schemas, model_return_schema

ConstrainedName = Annotated[
    str,
    StringConstraints(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    ),
]


class ExampleArgs(BaseModel):
    name: ConstrainedName
    limit: int = Field(default=20, ge=1, le=100)
    due: date
    status: Literal["open", "closed"]
    labels: list[str]
    cursor: str | None = None


def test_field_schemas_preserve_validation_constraints() -> None:
    schemas = field_schemas(ExampleArgs)

    assert schemas["name"] == {
        "maxLength": 128,
        "minLength": 1,
        "pattern": r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
        "type": "string",
    }
    assert schemas["limit"] == {
        "default": 20,
        "maximum": 100,
        "minimum": 1,
        "type": "integer",
    }
    assert schemas["due"] == {"format": "date", "type": "string"}
    assert schemas["status"] == {
        "enum": ["open", "closed"],
        "type": "string",
    }
    assert schemas["labels"] == {
        "items": {"type": "string"},
        "type": "array",
    }
    assert schemas["cursor"] == {"default": None, "type": "string"}


def test_field_schemas_inline_nested_models() -> None:
    class Child(BaseModel):
        code: ConstrainedName

    class Parent(BaseModel):
        child: Child

    assert field_schemas(Parent)["child"] == {
        "properties": {
            "code": {
                "maxLength": 128,
                "minLength": 1,
                "pattern": r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
                "type": "string",
            }
        },
        "required": ["code"],
        "type": "object",
    }


def test_field_schemas_inline_optional_nested_models() -> None:
    class Child(BaseModel):
        code: str

    class Parent(BaseModel):
        child: Child | None = None

    assert field_schemas(Parent)["child"] == {
        "default": None,
        "properties": {"code": {"type": "string"}},
        "required": ["code"],
        "type": "object",
    }


def test_field_schemas_support_synthesized_models_and_strip_titles() -> None:
    synthesized = create_model("SynthesizedArgs", name=(ConstrainedName, ...))

    schemas = field_schemas(synthesized)

    assert schemas["name"]["maxLength"] == 128
    assert all("title" not in fragment for fragment in schemas.values())


def test_model_return_schema_is_self_contained_and_bounded() -> None:
    class Item(BaseModel):
        name: ConstrainedName

    class Result(BaseModel):
        items: list[Item]

    assert model_return_schema(Result) == {
        "properties": {
            "items": {
                "items": {
                    "properties": {
                        "name": {
                            "maxLength": 128,
                            "minLength": 1,
                            "pattern": r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
                            "type": "string",
                        }
                    },
                    "required": ["name"],
                    "type": "object",
                },
                "type": "array",
            }
        },
        "required": ["items"],
        "type": "object",
    }
