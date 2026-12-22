"""Bounded JSON-Schema projections for capability declarations."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

_ALLOWED_KEYS = frozenset(
    {
        "additionalProperties",
        "anyOf",
        "const",
        "default",
        "description",
        "enum",
        "exclusiveMaximum",
        "exclusiveMinimum",
        "format",
        "items",
        "maxItems",
        "maxLength",
        "maximum",
        "minItems",
        "minLength",
        "minimum",
        "multipleOf",
        "pattern",
        "properties",
        "required",
        "type",
    }
)


def _project(
    value: Any,
    *,
    definitions: dict[str, Any],
    seen: frozenset[str] = frozenset(),
) -> Any:
    if isinstance(value, list):
        return [_project(item, definitions=definitions, seen=seen) for item in value]
    if not isinstance(value, dict):
        return value

    any_of = value.get("anyOf")
    if isinstance(any_of, list):
        non_null = [
            item
            for item in any_of
            if not (isinstance(item, dict) and item.get("type") == "null")
        ]
        if len(non_null) == 1 and len(non_null) != len(any_of):
            value = {
                **non_null[0],
                **{key: item for key, item in value.items() if key != "anyOf"},
            }

    reference = value.get("$ref")
    if isinstance(reference, str):
        if reference in seen:
            resolved: dict[str, Any] = {"type": "object"}
        else:
            name = reference.removeprefix("#/$defs/")
            target = definitions.get(name, {})
            resolved = _project(
                target,
                definitions=definitions,
                seen=seen | {reference},
            )
        siblings = {key: item for key, item in value.items() if key != "$ref"}
        value = {**resolved, **siblings}

    projected: dict[str, Any] = {}
    for key in sorted(value):
        if key not in _ALLOWED_KEYS:
            continue
        item = value[key]
        if key == "properties" and isinstance(item, dict):
            projected[key] = {
                name: _project(fragment, definitions=definitions, seen=seen)
                for name, fragment in sorted(item.items())
            }
        else:
            projected[key] = _project(item, definitions=definitions, seen=seen)
    return projected


def field_schemas(
    args_model: type[BaseModel],
) -> dict[str, dict[str, Any]]:
    """Return one self-contained validation schema fragment per model field."""
    schema = args_model.model_json_schema(mode="validation")
    definitions = schema.get("$defs", {})
    return {
        name: _project(fragment, definitions=definitions)
        for name, fragment in sorted(schema.get("properties", {}).items())
    }


def model_return_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Return a bounded, self-contained serialization schema for a result model."""
    schema = model.model_json_schema(mode="serialization")
    return _project(schema, definitions=schema.get("$defs", {}))
