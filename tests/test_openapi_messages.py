import json
import re
from pathlib import Path

from api.main import app

ROOT = Path(__file__).resolve().parent.parent

NEW = {
    ("get", "/messages"): "listMessages",
    ("get", "/messages/{id}"): "getMessage",
    ("post", "/messages/search"): "searchMessages",
    ("get", "/conversations"): "listConversations",
    ("get", "/conversations/{id}"): "getConversation",
    ("get", "/conversations/{id}/messages"): "listConversationMessages",
    ("get", "/handles"): "listHandles",
    ("get", "/handles/{handle}"): "getHandle",
    ("get", "/senders"): "listSenders",
}

PREFIXES = ("/messages", "/conversations", "/handles", "/senders")


def test_new_routes_have_their_operation_ids():
    paths = app.openapi()["paths"]
    for (method, path), op in NEW.items():
        assert paths[path][method]["operationId"] == op


def test_agent_routes_are_not_published():
    assert not [p for p in app.openapi()["paths"] if p.startswith("/agent")]


def test_message_is_a_union_discriminated_by_channel():
    schema = app.openapi()["components"]["schemas"]["MessageList"]["properties"]["messages"][
        "items"
    ]
    assert schema["discriminator"]["propertyName"] == "channel"
    assert len(schema["oneOf"]) == 4


def test_existing_email_routes_are_unchanged():
    paths = app.openapi()["paths"]
    assert "/search" in paths and "/emails/send" in paths and "/emails/{message_id}" in paths


def _operations():
    for path, item in app.openapi()["paths"].items():
        if path.startswith(PREFIXES):
            for method, op in item.items():
                yield path, method, op


def test_published_message_operations_are_camel_case_and_typed():
    seen = list(_operations())
    assert seen
    for path, method, op in seen:
        assert re.fullmatch(r"[a-z][a-zA-Z0-9]*", op["operationId"]), (method, path)
        schema = op["responses"]["200"]["content"]["application/json"]["schema"]
        assert "$ref" in schema, (method, path)


def test_channel_and_direction_query_parameters_are_enums():
    schemas = app.openapi()["components"]["schemas"]

    def resolve(s):
        for branch in s.get("anyOf", [s]):
            if branch.get("type") == "array":
                branch = branch["items"]
            if "$ref" in branch:
                branch = schemas[branch["$ref"].rsplit("/", 1)[1]]
            yield branch

    for path, method, op in _operations():
        for param in op.get("parameters", []):
            if param["in"] == "query" and param["name"] in ("channel", "direction"):
                branches = [b for b in resolve(param["schema"]) if b.get("type") != "null"]
                assert branches and all("enum" in b for b in branches), (
                    method,
                    path,
                    param["name"],
                )


def test_committed_schema_is_current():
    assert json.loads((ROOT / "openapi.json").read_text()) == app.openapi()
