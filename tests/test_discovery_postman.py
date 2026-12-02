from __future__ import annotations

import json

from legacy2mcp.discovery.postman import contract_from_postman

SECRET_TOKEN = "SECRET_abc123_DO_NOT_LEAK"

_COLLECTION = {
    "info": {"name": "test"},
    "item": [
        {
            "name": "Orders",
            "item": [
                {
                    "name": "Get Order",
                    "request": {
                        "method": "GET",
                        "url": {
                            "raw": "https://api.example.com/orders/:orderId?status=active",
                            "path": ["orders", ":orderId"],
                            "query": [{"key": "status", "value": "active"}],
                        },
                        "auth": {"type": "bearer", "bearer": [{"key": "token", "value": SECRET_TOKEN, "type": "string"}]},
                    },
                },
                {
                    "name": "Create Order",
                    "request": {
                        "method": "POST",
                        "url": {"raw": "https://api.example.com/orders", "path": ["orders"], "query": []},
                        "body": {"mode": "raw", "raw": json.dumps({"total": 9.99, "customerId": 4})},
                    },
                },
            ],
        }
    ],
}


def _write_collection(tmp_path):
    path = tmp_path / "collection.json"
    path.write_text(json.dumps(_COLLECTION))
    return str(path)


def test_walks_folders_and_builds_operations(tmp_path):
    contract = contract_from_postman(_write_collection(tmp_path))
    names = {op.name for op in contract.operations}
    assert names == {"Orders_Get_Order", "Orders_Create_Order"}


def test_request_given_as_a_url_string_is_a_get(tmp_path):
    items = [{"name": "List Users", "request": "https://api.example.com/users?limit=10"}]
    ops = contract_from_postman(_write_items(tmp_path, items)).operations
    assert [(op.name, op.method, op.path, op.side_effect) for op in ops] == [("List_Users", "GET", "/users", "read")]
    assert [(f.name, f.location, f.type) for f in ops[0].fields] == [("limit", "query", "integer")]


def test_query_keys_without_a_value_are_kept(tmp_path):
    string_url = "https://api.example.com/search?q=&debug&page=1"
    url_object = {
        "path": ["search"],
        "query": [{"key": "q", "value": ""}, {"key": "debug", "value": None}, {"key": "page", "value": "1"}],
    }
    items = [
        {"name": "From string", "request": {"method": "GET", "url": string_url}},
        {"name": "From object", "request": {"method": "GET", "url": url_object}},
    ]
    from_string, from_object = contract_from_postman(_write_items(tmp_path, items)).operations
    expected = [("q", "query", "string"), ("debug", "query", "string"), ("page", "query", "integer")]
    assert [(f.name, f.location, f.type) for f in from_string.fields] == expected
    assert [(f.name, f.location, f.type) for f in from_object.fields] == expected


def test_path_templating_and_query_param(tmp_path):
    contract = contract_from_postman(_write_collection(tmp_path))
    get_order = next(op for op in contract.operations if op.name == "Orders_Get_Order")
    assert get_order.path == "/orders/{orderId}"
    assert get_order.method == "GET"

    path_field = next(f for f in get_order.fields if f.name == "orderId")
    assert path_field.location == "path"
    assert path_field.required is True

    query_field = next(f for f in get_order.fields if f.name == "status")
    assert query_field.location == "query"
    assert query_field.required is False


def test_a_repeated_query_key_is_one_param(tmp_path):
    items = [
        {"name": "Tagged", "request": {"method": "GET", "url": "https://api.example.com/x?tag=a&tag=b"}},
        {
            "name": "Paged",
            "request": {
                "method": "GET",
                "url": {
                    "raw": "https://api.example.com/y?limit=10&limit=all&page=1&page=2.5",
                    "path": ["y"],
                    "query": [
                        {"key": "limit", "value": "10"},
                        {"key": "limit", "value": "all"},
                        {"key": "page", "value": "1"},
                        {"key": "page", "value": "2.5"},
                    ],
                },
            },
        },
    ]
    tagged, paged = contract_from_postman(_write_items(tmp_path, items)).operations
    assert [(f.name, f.location, f.type) for f in tagged.fields] == [("tag", "query", "string")]
    assert [(f.name, f.type) for f in paged.fields] == [("limit", "string"), ("page", "number")]


def test_body_fields_inferred_from_raw_json_example(tmp_path):
    contract = contract_from_postman(_write_collection(tmp_path))
    create_order = next(op for op in contract.operations if op.name == "Orders_Create_Order")
    assert create_order.method == "POST"
    assert create_order.side_effect == "write"

    by_name = {f.name: f for f in create_order.fields}
    assert by_name["total"].type == "number"
    assert by_name["customerId"].type == "integer"
    assert by_name["total"].needs_review is True  # required-ness is only ever a guess from one example


def test_bearer_token_is_never_persisted(tmp_path):
    contract = contract_from_postman(_write_collection(tmp_path))
    rendered = contract.model_dump_json()
    assert SECRET_TOKEN not in rendered

    get_order = next(op for op in contract.operations if op.name == "Orders_Get_Order")
    assert any("auth" in note.lower() for note in get_order.notes)
    assert get_order.needs_review is True


def test_raises_on_non_collection_json(tmp_path):
    import pytest

    from legacy2mcp.discovery.contract import ContractError

    path = tmp_path / "not-a-collection.json"
    path.write_text(json.dumps({"foo": "bar"}))
    with pytest.raises(ContractError):
        contract_from_postman(str(path))


def _write_items(tmp_path, items):
    path = tmp_path / "collection.json"
    path.write_text(json.dumps({"info": {"name": "test"}, "item": items}))
    return str(path)


def test_string_url_with_a_variable_host_keeps_only_the_path(tmp_path):
    items = [{"name": "Get User", "request": {"method": "GET", "url": "{{baseUrl}}/users/:userId?verbose=true"}}]
    op = contract_from_postman(_write_items(tmp_path, items)).operations[0]
    assert op.path == "/users/{userId}"
    by_name = {f.name: f for f in op.fields}
    assert by_name["userId"].location == "path"
    assert by_name["verbose"].location == "query"


def test_string_url_without_a_scheme_drops_the_host(tmp_path):
    items = [{"name": "List Items", "request": {"method": "GET", "url": "api.example.com/v1/items"}}]
    op = contract_from_postman(_write_items(tmp_path, items)).operations[0]
    assert op.path == "/v1/items"


def test_string_url_that_is_only_a_path_is_kept(tmp_path):
    items = [{"name": "Get Order", "request": {"method": "GET", "url": "/orders/:orderId"}}]
    op = contract_from_postman(_write_items(tmp_path, items)).operations[0]
    assert op.path == "/orders/{orderId}"


def test_url_path_given_as_a_string_is_split_into_segments(tmp_path):
    items = [
        {
            "name": "Get User",
            "request": {"method": "GET", "url": {"raw": "https://api.example.com/users/:userId", "path": "users/:userId"}},
        }
    ]
    op = contract_from_postman(_write_items(tmp_path, items)).operations[0]
    assert op.path == "/users/{userId}"
    assert [(f.name, f.location) for f in op.fields] == [("userId", "path")]


def test_url_path_segments_given_as_objects_use_their_value(tmp_path):
    items = [
        {
            "name": "Get User",
            "request": {
                "method": "GET",
                "url": {
                    "raw": "https://api.example.com/users/:userId",
                    "path": ["users", {"type": "string", "value": ":userId"}],
                },
            },
        }
    ]
    op = contract_from_postman(_write_items(tmp_path, items)).operations[0]
    assert op.path == "/users/{userId}"
    assert [(f.name, f.location) for f in op.fields] == [("userId", "path")]
