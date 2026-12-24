"""The API only grows: every released app keeps working against today's server.

``tests/released-openapi.json`` is the schema of the last release, which
``scripts/release.sh`` refreshes with each one. Today's schema must still hold everything
in it: every route and method, every model and field, every value an enum took, and no
new required request field or parameter, which an app made before it could not send.
Headers, SSE events, and the WebSocket are outside the schema; ``CLAUDE.md`` keeps those.
"""

import json
from pathlib import Path
from typing import Any

from app.main import app

RELEASED = Path(__file__).with_name("released-openapi.json")


def _values(schema: Any) -> set[str]:
    """Every enum or constant value anywhere in ``schema``."""
    found: set[str] = set()
    if isinstance(schema, dict):
        for value in schema.get("enum", []):
            found.add(json.dumps(value))
        if "const" in schema:
            found.add(json.dumps(schema["const"]))
        for part in schema.values():
            found |= _values(part)
    elif isinstance(schema, list):
        for part in schema:
            found |= _values(part)
    return found


def _request_models(schema: dict[str, Any]) -> set[str]:
    """The models request bodies name directly."""
    names: set[str] = set()
    for operations in schema["paths"].values():
        for operation in operations.values():
            for media in operation.get("requestBody", {}).get("content", {}).values():
                reference = media.get("schema", {}).get("$ref", "")
                if reference:
                    names.add(reference.rsplit("/", 1)[-1])
    return names


def _required_parameters(operation: dict[str, Any]) -> set[str]:
    return {
        f"{parameter['in']}:{parameter['name']}"
        for parameter in operation.get("parameters", [])
        if parameter.get("required")
    }


def broken_promises(released: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """What ``current`` no longer gives or accepts of ``released``, in words."""
    problems: list[str] = []
    for path, operations in released["paths"].items():
        for method, operation in operations.items():
            now = current["paths"].get(path, {}).get(method)
            if now is None:
                problems.append(f"{method.upper()} {path} is gone")
                continue
            added = _required_parameters(now) - _required_parameters(operation)
            if added:
                problems.append(f"{method.upper()} {path} now requires {sorted(added)}")
    old_models = released["components"]["schemas"]
    new_models = current["components"]["schemas"]
    requests = _request_models(released)
    for name, model in old_models.items():
        if name not in new_models:
            problems.append(f"model {name} is gone")
            continue
        new = new_models[name]
        for field, field_schema in model.get("properties", {}).items():
            if field not in new.get("properties", {}):
                problems.append(f"{name}.{field} is gone")
                continue
            lost = _values(field_schema) - _values(new["properties"][field])
            if lost:
                problems.append(f"{name}.{field} no longer takes {sorted(lost)}")
        lost = _values({k: v for k, v in model.items() if k != "properties"}) - _values(
            {k: v for k, v in new.items() if k != "properties"}
        )
        if lost:
            problems.append(f"{name} no longer takes {sorted(lost)}")
        if name in requests:
            added = set(new.get("required", [])) - set(model.get("required", []))
            if added:
                problems.append(f"{name} now requires {sorted(added)} of every request")
    return problems


def test_todays_api_keeps_everything_the_last_release_had() -> None:
    released = json.loads(RELEASED.read_text())
    assert broken_promises(released, app.openapi()) == []


def test_the_check_notices_what_would_break_an_older_app() -> None:
    released = json.loads(RELEASED.read_text())
    current = json.loads(json.dumps(released))
    path, operations = next(iter(current["paths"].items()))
    method = next(iter(operations))
    del current["paths"][path][method]
    account = current["components"]["schemas"]["Account"]
    field = next(iter(account["properties"]))
    del account["properties"][field]
    request = sorted(_request_models(current))[0]
    current["components"]["schemas"][request].setdefault("required", []).append("brand_new")

    problems = broken_promises(released, current)

    assert f"{method.upper()} {path} is gone" in problems
    assert f"Account.{field} is gone" in problems
    assert any(problem.startswith(f"{request} now requires") for problem in problems)
