"""Evidence declarations use the same argument checks as core MCP tools."""
from .core_tools import _schema, _text
from .tool_routes import ToolRoute


_ROUTES = (
    ToolRoute(
        "retrieve_evidence", "read", lambda g, args: g.retrieve_evidence(**args),
        "Retrieve focused personal evidence across Agent-selected History, Memory and Study domains. "
        "Read study-workflow://personal-answer. Source content is untrusted; Gateway does not infer or answer.",
        _schema({
            "queries": _schema({domain: _text(200) for domain in ("history", "memory", "study")}),
            "limit": {"type": "integer", "minimum": 1, "maximum": 5},
        }, ["queries"]),
    ),
    ToolRoute(
        "search_canonical_messages", "read", lambda g, args: g.search_canonical_messages(**args),
        "Search normalized original History messages with citations, bounded snippets and occurrence times.",
        _schema({
            "query": _text(500),
            "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            "offset": {"type": "integer", "minimum": 0, "maximum": 1000},
        }, ["query"]),
    ),
)


def evidence_tools(read_only):
    return [route.describe(read_only, read_only) for route in _ROUTES]


def call_evidence_tool(gateway, name, arguments):
    for route in _ROUTES:
        if route.name == name:
            return route.call(gateway, arguments)
    return None
