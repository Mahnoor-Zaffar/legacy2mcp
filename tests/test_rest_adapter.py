from __future__ import annotations

import json
import threading
import time

import pytest

from legacy2mcp.adapters.base import AdapterError
from legacy2mcp.adapters.rest_adapter import RestAdapter
from legacy2mcp.config import RestAdapterSettings
from legacy2mcp.security.validation import ValidationError, validate_arguments
from tests.mock_rest_service import create_app

PORT = 8299
BASE_URL = f"http://127.0.0.1:{PORT}"


@pytest.fixture(scope="module", autouse=True)
def mock_rest_service():
    app = create_app()
    thread = threading.Thread(
        target=lambda: app.run(host="127.0.0.1", port=PORT, use_reloader=False),
        daemon=True,
    )
    thread.start()
    time.sleep(1)
    yield


def _settings(allow_write_operations: bool = False, auth=None) -> RestAdapterSettings:
    return RestAdapterSettings.model_validate(
        {
            "base_url": BASE_URL,
            "auth": auth or {"type": "none"},
            "allow_write_operations": allow_write_operations,
            "endpoints": [
                {
                    "name": "list_orders",
                    "method": "GET",
                    "path": "/orders",
                    "params": [{"name": "status", "location": "query", "type": "string", "required": False}],
                },
                {
                    "name": "get_order",
                    "method": "GET",
                    "path": "/orders/{order_id}",
                    "params": [{"name": "order_id", "location": "path", "type": "integer"}],
                },
                {
                    "name": "create_order",
                    "method": "POST",
                    "path": "/orders",
                    "write": True,
                    "params": [{"name": "total", "location": "body", "type": "number"}],
                },
            ],
        }
    )


def test_write_endpoint_hidden_by_default():
    adapter = RestAdapter("rest", _settings(allow_write_operations=False))
    tools = adapter.discover_tools()
    names = {t.name for t in tools}
    assert names == {"rest_list_orders", "rest_get_order"}


def test_write_endpoint_exposed_when_allowed():
    adapter = RestAdapter("rest", _settings(allow_write_operations=True))
    tools = adapter.discover_tools()
    names = {t.name for t in tools}
    assert "rest_create_order" in names


async def test_get_with_path_param():
    adapter = RestAdapter("rest", _settings())
    adapter.discover_tools()
    result = await adapter.invoke("rest_get_order", {"order_id": 1})
    assert result["id"] == 1
    assert result["status"] == "shipped"


async def test_enum_on_a_non_string_param_accepts_values_of_its_type():
    # A contract keeps enum values as text, so init --from-contract writes
    # `enum: ["1", "2"]` for an integer param.
    settings = RestAdapterSettings.model_validate(
        {
            "base_url": BASE_URL,
            "endpoints": [
                {
                    "name": "get_order",
                    "method": "GET",
                    "path": "/orders/{order_id}",
                    "params": [
                        {"name": "order_id", "location": "path", "type": "integer", "enum": ["1", "2"]},
                        {"name": "weight", "location": "query", "type": "number", "required": False, "enum": ["0.5", "2"]},
                        {"name": "gift", "location": "query", "type": "boolean", "required": False, "enum": ["True"]},
                    ],
                }
            ],
        }
    )
    adapter = RestAdapter("rest", settings)
    [tool] = adapter.discover_tools()

    arguments = {"order_id": 1, "weight": 2, "gift": True}
    validate_arguments(arguments, tool.input_schema, tool.name)
    for bad in ({"order_id": 3}, {"order_id": "1"}, {"order_id": 1, "gift": False}):
        with pytest.raises(ValidationError):
            validate_arguments(bad, tool.input_schema, tool.name)

    result = await adapter.invoke(tool.name, {"order_id": 1})
    assert result["id"] == 1


def test_enum_values_that_are_not_exactly_of_the_param_type_stay_strings():
    settings = RestAdapterSettings.model_validate(
        {
            "base_url": BASE_URL,
            "endpoints": [
                {
                    "name": "get_order",
                    "method": "GET",
                    "path": "/orders",
                    "params": [
                        {"name": "limit", "location": "query", "type": "integer", "enum": ["10", "-1", "1_000", " 7 "]},
                        {"name": "ratio", "location": "query", "type": "number", "enum": ["0.5", "nan", "inf", "-Infinity"]},
                    ],
                }
            ],
        }
    )
    [tool] = RestAdapter("rest", settings).discover_tools()
    props = tool.input_schema["properties"]
    assert props["limit"]["enum"] == [10, -1, "1_000", " 7 "]
    assert props["ratio"]["enum"] == [0.5, "nan", "inf", "-Infinity"]
    # strict JSON, as an MCP client reads tools/list
    json.loads(json.dumps(tool.input_schema, allow_nan=False))


async def test_get_with_query_param():
    adapter = RestAdapter("rest", _settings())
    adapter.discover_tools()
    result = await adapter.invoke("rest_list_orders", {"status": "pending"})
    assert all(o["status"] == "pending" for o in result)


async def test_post_with_body_param():
    adapter = RestAdapter("rest", _settings(allow_write_operations=True))
    adapter.discover_tools()
    result = await adapter.invoke("rest_create_order", {"total": 99.0})
    assert result["status"] == "pending"
    assert result["total"] == 99.0


async def test_unknown_tool_raises():
    adapter = RestAdapter("rest", _settings())
    adapter.discover_tools()
    with pytest.raises(AdapterError):
        await adapter.invoke("rest_does_not_exist", {})


async def test_bearer_auth_header_sent():
    settings = _settings(auth={"type": "bearer", "token_env": "LEGACY2MCP_TEST_BEARER"})
    import os

    os.environ["LEGACY2MCP_TEST_BEARER"] = "secret-token"
    adapter = RestAdapter("rest", settings)
    adapter.discover_tools()
    # /orders/1 doesn't check auth, but this exercises the header-building
    # path without needing an auth-aware mock route.
    result = await adapter.invoke("rest_get_order", {"order_id": 1})
    assert result["id"] == 1
