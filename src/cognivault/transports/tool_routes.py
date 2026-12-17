"""MCP argument handling for the core Gateway operations."""

from collections.abc import Callable
from dataclasses import dataclass
import re
from typing import Literal

from mcp import types

from ..contracts import GatewayError
from ..gateway import Gateway


MAX_QUERY_LENGTH = 500
MAX_SEARCH_LIMIT = 20
MAX_HISTORY_OFFSET = 1000


@dataclass(frozen=True)
class ToolRoute:
    name: str
    capability: Literal["read", "projection", "ingest", "write"]
    handler: Callable[[Gateway, dict], dict]
    description: str
    schema: dict
    available: Callable[[Gateway], bool] | None = None

    def visible(self, gateway: Gateway, capabilities: frozenset[str]) -> bool:
        return ("admin" in capabilities or self.capability in capabilities) and (
            self.available is None or self.available(gateway)
        )

    def describe(self, read_only: types.ToolAnnotations, write_only: types.ToolAnnotations) -> types.Tool:
        return types.Tool(
            name=self.name, description=self.description, inputSchema=self.schema,
            annotations=read_only if self.capability in {"read", "projection"} else write_only,
        )

    def call(self, gateway: Gateway, arguments: dict) -> dict:
        # The SDK's validation errors can echo private input. Check the declared
        # shape here, then leave domain validation and authorization to Gateway.
        properties = self.schema["properties"]
        required = set(self.schema.get("required", ()))
        if (type(arguments) is not dict or arguments.keys() - properties.keys()
                or not required.issubset(arguments)):
            raise GatewayError("INVALID_ARGUMENT", "Invalid tool arguments")
        defaults = {key: prop["default"] for key, prop in properties.items() if "default" in prop}
        return self.handler(gateway, {**defaults, **arguments})


def _validate_history_search(arguments: dict) -> None:
    query, limit = arguments["query"], arguments["limit"]
    if (type(query) is not str or not 1 <= len(query.strip()) <= MAX_QUERY_LENGTH or "\x00" in query
            or type(limit) is not int or not 1 <= limit <= MAX_SEARCH_LIMIT):
        raise GatewayError("INVALID_ARGUMENT", "Invalid tool arguments")


def search_history(gateway: Gateway, arguments: dict) -> dict:
    from ..adapters.history import valid_logical_id

    _validate_history_search(arguments)
    offset = arguments["offset"]
    if (type(offset) is not int or not 0 <= offset <= MAX_HISTORY_OFFSET
            or any(key in arguments and not valid_logical_id(arguments[key])
                   for key in ("source_id", "conversation_id"))):
        raise GatewayError("INVALID_ARGUMENT", "Invalid tool arguments")
    return gateway.search_history(**arguments)


def search_legacy_sources(gateway: Gateway, arguments: dict) -> dict:
    if "source_id" in arguments and arguments["source_id"] is None:
        raise GatewayError("INVALID_ARGUMENT", "Invalid tool arguments")
    return gateway.search_legacy_sources(**arguments)


def search_learning(gateway: Gateway, arguments: dict) -> dict:
    if "domains" in arguments and arguments["domains"] is None:
        raise GatewayError("INVALID_ARGUMENT", "Invalid learning scope")
    return gateway.search_learning(**arguments)


def has_practice(gateway: Gateway) -> bool:
    return (getattr(gateway, "memory_store", None) is not None
            and getattr(gateway, "document_store", None) is not None)


def record_practice(gateway: Gateway, arguments: dict) -> dict:
    if "provenance" in arguments and arguments["provenance"] is None:
        raise GatewayError("INVALID_ARGUMENT", "Invalid provenance")
    return gateway.record_practice(**arguments)


def search_documents(gateway: Gateway, arguments: dict) -> dict:
    # Explicit JSON null must not broaden the search by becoming an omitted scope.
    if any(field in arguments and arguments[field] is None for field in ("source_ids", "page_range")):
        raise GatewayError("INVALID_ARGUMENT", "Invalid document scope")
    return gateway.search_documents(**arguments)


def fetch_history_item(gateway: Gateway, arguments: dict) -> dict:
    item_id = arguments["item_id"]
    if type(item_id) is not str or not re.fullmatch(r"history:[0-9a-f]{64}", item_id):
        raise GatewayError("INVALID_ARGUMENT", "Invalid tool arguments")
    return gateway.fetch_history_item(item_id)


def projection_snapshot(gateway: Gateway, arguments: dict) -> dict:
    if (any(type(arguments[key]) is not str for key in ("domain", "operation"))
            or any(key in arguments and type(arguments[key]) is not str for key in ("snapshot_token", "source_id"))
            or any(key in arguments and type(arguments[key]) is not int for key in ("cursor", "limit"))):
        raise GatewayError("INVALID_ARGUMENT", "Invalid tool arguments")
    return gateway.projection_snapshot(**arguments)


def has_asset_inbox(gateway: Gateway) -> bool:
    return getattr(getattr(gateway, "config", None), "asset_ingest_root", None) is not None


def register_asset(gateway: Gateway, arguments: dict) -> dict:
    if ("content_base64" in arguments) == ("relative_path" in arguments):
        raise GatewayError("INVALID_ARGUMENT", "Invalid tool arguments")
    if "relative_path" in arguments:
        if not has_asset_inbox(gateway) or type(arguments["relative_path"]) is not str:
            raise GatewayError("INVALID_ARGUMENT", "Invalid tool arguments")
        return gateway.register_asset_from_file(**arguments)
    if type(arguments["content_base64"]) is not str:
        raise GatewayError("INVALID_ARGUMENT", "Invalid tool arguments")
    return gateway.register_asset(**arguments)


def ingest_document_file(gateway: Gateway, arguments: dict) -> dict:
    if type(arguments["relative_path"]) is not str or ("title" in arguments and type(arguments["title"]) is not str):
        raise GatewayError("INVALID_ARGUMENT", "Invalid tool arguments")
    return gateway.ingest_document_file(**arguments)
