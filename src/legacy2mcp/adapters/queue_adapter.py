"""
Queue adapter (RabbitMQ so far).

Exposes up to two tools per queue listed in config, and nothing else -- no
tool takes a queue name as an argument, so the LLM can't reach a queue
that isn't in config:

  * `peek_<queue>` (queues with direction `read` or `both`): read-only. It
    takes up to `max_messages` messages without acknowledging them and
    hands every one straight back to the queue (on RabbitMQ:
    `basic_get(auto_ack=False)` N times, then `basic_nack(multiple=True,
    requeue=True)`), stopping early at `timeout_seconds`. Handing a message
    back is not free: RabbitMQ marks it `redelivered`, and on a quorum queue
    with a `delivery-limit` each peek counts as a delivery, so repeated
    peeks can dead-letter it. The tool's description says so, and a queue
    can turn its peek tool off with `peek: false`.
  * `publish_<queue>` (direction `write` or `both`): a write, so it only
    exists when `allow_write_operations: true`. The body is the tool's
    arguments as a JSON object, validated against the queue's `fields`.

Each call opens its own connection, does one bounded operation and closes
it (in a worker thread, so the event loop isn't blocked). There are no
background consumers and nothing outlives the call. Consuming for real
(acking a message off the queue) is not offered.

The broker client sits behind the small `QueueBroker` protocol so tests can
inject an in-memory fake, the same way `DbAdapter` takes a dialect. `pika`
is only imported inside `RabbitMqBroker`, when a call is made.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from legacy2mcp.adapters.base import AdapterError, BaseAdapter, ToolDefinition
from legacy2mcp.config import QueueAdapterSettings, QueueSettings, queue_tool_suffix

logger = logging.getLogger("legacy2mcp.queue")

_FIELD_TYPE_TO_JSONSCHEMA = {
    "string": {"type": "string"},
    "integer": {"type": "integer"},
    "number": {"type": "number"},
    "boolean": {"type": "boolean"},
    "object": {"type": "object"},
    "array": {"type": "array"},
}


@dataclass
class QueueMessage:
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)
    redelivered: bool = False


class QueueBroker(Protocol):
    def publish(self, queue: str, body: bytes, headers: dict[str, str]) -> str | None:
        """Send one message to `queue`; return its message id, if any."""

    def peek(self, queue: str, max_messages: int, timeout_s: float) -> list[QueueMessage]:
        """Return up to `max_messages` messages from `queue`, leaving all of them on it."""

    def close(self) -> None: ...


class RabbitMqBroker:
    """RabbitMQ through pika's BlockingConnection, one connection per call.
    The URL is read from the environment at call time, so `inspect` and
    tool listing work without broker credentials."""

    def __init__(self, settings: QueueAdapterSettings):
        self.settings = settings

    def _pika(self) -> Any:
        try:
            import pika
        except ImportError as exc:
            raise AdapterError(
                "The queue adapter needs pika: pip install 'legacy2mcp[queue]'"
            ) from exc
        return pika

    def _connect(self, pika: Any) -> Any:
        try:
            url = self.settings.resolve_url()
        except ValueError as exc:
            raise AdapterError(str(exc)) from exc
        try:
            params = pika.URLParameters(url)
        except Exception as exc:
            # Don't echo the URL: it carries the broker password.
            raise AdapterError(
                f"The broker URL in '{self.settings.url_env}' could not be parsed."
            ) from exc
        timeout = self.settings.timeout_seconds
        params.socket_timeout = timeout
        params.stack_timeout = timeout
        params.blocked_connection_timeout = timeout
        params.connection_attempts = 1
        try:
            return pika.BlockingConnection(params)
        except Exception as exc:
            raise AdapterError(
                f"Could not connect to the broker in '{self.settings.url_env}': "
                f"{type(exc).__name__}"
            ) from exc

    def publish(self, queue: str, body: bytes, headers: dict[str, str]) -> str | None:
        pika = self._pika()
        message_id = uuid.uuid4().hex
        conn = self._connect(pika)
        try:
            channel = conn.channel()
            # Publisher confirms + mandatory: a message the broker can't route
            # (no such queue) raises instead of being dropped silently.
            channel.confirm_delivery()
            channel.basic_publish(
                exchange="",
                routing_key=queue,
                body=body,
                properties=pika.BasicProperties(
                    content_type="application/json",
                    delivery_mode=2,
                    message_id=message_id,
                    headers=headers or None,
                ),
                mandatory=True,
            )
        except pika.exceptions.UnroutableError as exc:
            raise AdapterError(f"Queue '{queue}' does not exist on the broker.") from exc
        except pika.exceptions.AMQPError as exc:
            raise AdapterError(f"Publishing to queue '{queue}' failed: {exc!r}") from exc
        finally:
            _close_quietly(conn)
        return message_id

    def peek(self, queue: str, max_messages: int, timeout_s: float) -> list[QueueMessage]:
        pika = self._pika()
        deadline = time.monotonic() + timeout_s
        conn = self._connect(pika)
        messages: list[QueueMessage] = []
        try:
            channel = conn.channel()
            last_tag = None
            try:
                while len(messages) < max_messages and time.monotonic() < deadline:
                    method, properties, body = channel.basic_get(queue=queue, auto_ack=False)
                    if method is None:
                        break  # the queue has no more ready messages
                    last_tag = method.delivery_tag
                    messages.append(
                        QueueMessage(
                            body=body or b"",
                            headers=_string_headers(getattr(properties, "headers", None)),
                            redelivered=bool(method.redelivered),
                        )
                    )
            finally:
                # Hand every taken message back, even after a partial failure.
                # (Closing the channel would requeue them too; this is explicit.)
                if last_tag is not None and channel.is_open:
                    channel.basic_nack(delivery_tag=last_tag, multiple=True, requeue=True)
        except pika.exceptions.ChannelClosedByBroker as exc:
            if exc.reply_code == 404:
                raise AdapterError(f"Queue '{queue}' does not exist on the broker.") from exc
            raise AdapterError(f"Peeking at queue '{queue}' failed: {exc!r}") from exc
        except pika.exceptions.AMQPError as exc:
            raise AdapterError(f"Peeking at queue '{queue}' failed: {exc!r}") from exc
        finally:
            _close_quietly(conn)
        return messages

    def close(self) -> None:
        return None  # nothing is held between calls


def _close_quietly(conn: Any) -> None:
    try:
        if conn.is_open:
            conn.close()
    except Exception:  # pragma: no cover - best effort; the broker requeues on disconnect anyway
        logger.debug("Closing the broker connection failed.", exc_info=True)


def _string_headers(headers: Any) -> dict[str, str]:
    if not isinstance(headers, dict):
        return {}
    out = {}
    for key, value in headers.items():
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        out[str(key)] = value if isinstance(value, str) else str(value)
    return out


def build_broker(settings: QueueAdapterSettings) -> QueueBroker:
    if settings.broker == "rabbitmq":
        return RabbitMqBroker(settings)
    raise ValueError(f"Unsupported queue broker: '{settings.broker}'")


class QueueAdapter(BaseAdapter):
    adapter_type = "queue"

    def __init__(
        self, adapter_id: str, settings: QueueAdapterSettings, broker: QueueBroker | None = None
    ):
        super().__init__(adapter_id, settings.model_dump())
        self.settings = settings
        self.broker = broker or build_broker(settings)
        # tool name -> ("peek" | "publish", queue settings)
        self._tool_index: dict[str, tuple[str, QueueSettings]] = {}

    def _tool_name(self, action: str, queue: QueueSettings) -> str:
        return f"{self.adapter_id}_{action}_{queue_tool_suffix(queue.name)}"

    def discover_tools(self) -> list[ToolDefinition]:
        tools: list[ToolDefinition] = []
        for queue in self.settings.queues:
            if queue.direction in ("read", "both"):
                if queue.peek:
                    tools.append(self._peek_tool(queue))
                else:
                    logger.info(
                        "Skipping peek tool for queue '%s' on adapter '%s': peek is false.",
                        queue.name,
                        self.adapter_id,
                    )
            if queue.direction in ("write", "both"):
                if self.settings.allow_write_operations:
                    tools.append(self._publish_tool(queue))
                else:
                    logger.info(
                        "Skipping publish tool for queue '%s' on adapter '%s': publishing is a "
                        "write and allow_write_operations is false.",
                        queue.name,
                        self.adapter_id,
                    )
        return tools

    def _metadata(self, queue: QueueSettings, operation: str, write: bool) -> dict[str, Any]:
        return {
            "adapter_type": "queue",
            "adapter_id": self.adapter_id,
            "broker": self.settings.broker,
            "queue_name": queue.name,
            "queue_operation": operation,
            "write": write,
            "side_effect": "write" if write else "read",
        }

    def _peek_tool(self, queue: QueueSettings) -> ToolDefinition:
        name = self._tool_name("peek", queue)
        self._tool_index[name] = ("peek", queue)
        return ToolDefinition(
            name=name,
            description=(
                f"Look at up to {queue.max_messages} message(s) waiting on queue '{queue.name}' "
                f"(adapter: {self.adapter_id}) without removing them: each one is returned to "
                f"the queue. Returning them is a requeue, so the broker marks them redelivered, "
                f"and on a quorum queue with a delivery-limit each peek counts toward it (repeated "
                f"peeks can dead-letter a message). {queue.description}"
            ).strip(),
            input_schema={
                "type": "object",
                "properties": {
                    "max_messages": {"type": "integer", "minimum": 1, "maximum": queue.max_messages}
                },
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "messages": {"type": "array"},
                    "count": {"type": "integer"},
                    "truncated": {"type": "boolean"},
                },
            },
            metadata=self._metadata(queue, "peek", write=False),
        )

    def _publish_tool(self, queue: QueueSettings) -> ToolDefinition:
        name = self._tool_name("publish", queue)
        self._tool_index[name] = ("publish", queue)
        properties: dict[str, Any] = {}
        for f in queue.fields:
            schema = dict(_FIELD_TYPE_TO_JSONSCHEMA[f.type])
            if f.description:
                schema["description"] = f.description
            properties[f.name] = schema
        return ToolDefinition(
            name=name,
            description=(
                f"Publish one JSON message to queue '{queue.name}' (adapter: {self.adapter_id}). "
                f"{queue.description}"
            ).strip(),
            input_schema={
                "type": "object",
                "properties": properties,
                "required": [f.name for f in queue.fields if f.required],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {"published": {"type": "boolean"}, "message_id": {"type": "string"}},
            },
            metadata=self._metadata(queue, "publish", write=True),
        )

    async def invoke(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        if tool_name not in self._tool_index:
            raise AdapterError(f"Unknown tool '{tool_name}' for adapter '{self.adapter_id}'.")
        kind, queue = self._tool_index[tool_name]
        try:
            if kind == "peek":
                return await asyncio.to_thread(self._peek, queue, arguments)
            return await asyncio.to_thread(self._publish, queue, arguments)
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError(f"Queue error on tool '{tool_name}': {exc!r}") from exc

    def _publish(self, queue: QueueSettings, arguments: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(arguments, separators=(",", ":")).encode("utf-8")
        if len(body) > self.settings.max_body_bytes:
            raise AdapterError(
                f"Message for queue '{queue.name}' is {len(body)} bytes, over max_body_bytes "
                f"({self.settings.max_body_bytes})."
            )
        message_id = self.broker.publish(queue.name, body, {})
        return {"published": True, "message_id": message_id}

    def _peek(self, queue: QueueSettings, arguments: dict[str, Any]) -> dict[str, Any]:
        limit = min(arguments.get("max_messages", queue.max_messages), queue.max_messages)
        found = self.broker.peek(queue.name, limit, self.settings.timeout_seconds)[:limit]
        messages = [self._message_view(m) for m in found]
        return {
            "messages": messages,
            "count": len(messages),
            # Hit the limit, so more may be waiting.
            "truncated": len(messages) >= limit,
        }

    def _message_view(self, message: QueueMessage) -> dict[str, Any]:
        raw = message.body
        cut = len(raw) > self.settings.max_body_bytes
        text = raw[: self.settings.max_body_bytes].decode("utf-8", errors="replace")
        body: Any = text
        if not cut:
            try:
                body = json.loads(text)
            except ValueError:
                pass  # not JSON: return it as text
        view: dict[str, Any] = {
            "body": body,
            "headers": message.headers,
            "redelivered": message.redelivered,
        }
        if cut:
            view["body_truncated"] = True
        return view

    def close(self) -> None:
        self.broker.close()
