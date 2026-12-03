"""
A tiny in-process GraphQL service for the GraphQL adapter tests: a Flask
app that executes each POSTed document with graphql-core against a small
schema, so the tests run offline against a real GraphQL executor (errors
arrays, partial data, variable coercion) rather than canned responses.
"""

from __future__ import annotations

from flask import Flask, jsonify, request
from graphql import build_schema, graphql_sync

SDL = """
type Invoice {
  id: ID!
  total: Float!
  status: String!
}

type Query {
  invoice(id: ID!): Invoice
  invoices(status: String, limit: Int = 10): [Invoice!]!
  broken: String
}

type Mutation {
  cancelInvoice(id: ID!): Invoice
}
"""

_INVOICES = {
    "1": {"id": "1", "total": 42.5, "status": "paid"},
    "2": {"id": "2", "total": 10.0, "status": "open"},
}


def _broken(*_: object) -> str:
    raise RuntimeError("database is down")


class _Root:
    def invoice(self, info, id):
        return _INVOICES.get(id)

    def invoices(self, info, status=None, limit=10):
        rows = [i for i in _INVOICES.values() if status is None or i["status"] == status]
        return rows[:limit]

    broken = _broken

    def cancelInvoice(self, info, id):
        invoice = _INVOICES.get(id)
        return None if invoice is None else {**invoice, "status": "cancelled"}


# Every document POSTed to /graphql, so a test can check exactly what
# reached the server (the server runs in a thread of the test process).
RECEIVED: list[str] = []


def create_app(token: str | None = None) -> Flask:
    app = Flask(__name__)
    schema = build_schema(SDL)

    @app.post("/graphql")
    def graphql_endpoint():
        if token is not None and request.headers.get("Authorization") != f"Bearer {token}":
            return jsonify({"errors": [{"message": "unauthorized"}]}), 401
        body = request.get_json(silent=True) or {}
        RECEIVED.append(body.get("query", ""))
        result = graphql_sync(
            schema,
            body.get("query", ""),
            root_value=_Root(),
            variable_values=body.get("variables"),
            operation_name=body.get("operationName"),
        )
        payload: dict = {"data": result.data}
        if result.errors:
            payload["errors"] = [e.formatted for e in result.errors]
        return jsonify(payload)

    @app.post("/not-graphql")
    def not_graphql():
        return "<html>oops</html>", 502

    return app
