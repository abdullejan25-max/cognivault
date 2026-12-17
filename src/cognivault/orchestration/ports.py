"""Fixed Gateway operations for application workflows and existing Host sessions."""
from copy import deepcopy
from inspect import signature
from typing import Protocol

from ..contracts import ERROR_CODES, GatewayError


class GatewayPort(Protocol):
    async def call(self, name: str, arguments: dict) -> dict: ...


# The formal MCP transport adds a named envelope only for this operation.
# Other single-field SDK records (item/page/analysis/candidate) must stay intact.
_MCP_UNWRAP = {'get_wrong_answer_bundle': 'bundle'}
_MCP_RESULT_SHAPES = {
    'search_learning': {'status': str, 'domains': dict, 'candidates': list, 'answer_generated': bool},
    'get_practice': {'source_id': str, 'topics': list, 'attempts': list, 'version': int,
                     'analysis_version': int, 'has_more': bool},
    'record_practice': {'source_id': str, 'attempt': dict, 'version': int, 'reused': bool},
    'plan_review': {'as_of': str, 'items': list, 'topics': list, 'queue': list, 'due_count': int,
                    'has_more': bool, 'partial': bool, 'week': dict, 'handoff': dict},
    'get_wrong_answer_bundle': {'source':dict, 'analyses':list, 'total':int, 'has_more':bool},
    'save_wrong_answer_analysis': {'analysis':dict},
    'fetch_history_item': {'item':dict},
    'fetch_canonical_message': {'message':dict, 'content_base64':str, 'content_bytes':int,
                                'content_sha256':str, 'offset':int, 'has_more':bool},
    'search_memory': {'memories':list, 'total':int},
    'propose_memory_candidate': {'candidate':dict, 'reused':bool},
    'fetch_memory_candidate': {'candidate':dict, 'competing_memories':list},
    'search_study': {'backend':str, 'results':list, 'partial':bool, 'truncated':bool,
                     'unavailable_source_count':int},
    'check_study_quote': {'status':str},
    'retrieve_evidence': {'status':str, 'evidence':list, 'domains':dict},
    'ingest_history_sources': {'results':list, 'errors':int, 'has_more':bool,
                               'manifest_sha256':str, 'canonical_messages_created':int},
    'fetch_history_source': {'source':dict, 'offset':int, 'content_base64':str, 'has_more':bool},
    'verify_history_source': {'verified':bool, 'sha256':str, 'byte_count':int},
    'fetch_document_page': {'page':dict},
    'fetch_asset': {'asset_uri':str, 'media_type':str, 'size':int, 'offset':int,
                    'content_base64':str, 'has_more':bool},
}


# Only operations with an explicit result contract can be invoked.
_ALLOWED = frozenset(_MCP_RESULT_SHAPES)


def _checked_result(name, value):
    if type(value) is not dict or any(type(value.get(key)) is not kind
            for key, kind in _MCP_RESULT_SHAPES[name].items()):
        raise GatewayError('BACKEND_BAD_OUTPUT', 'Invalid Gateway response')
    if name == 'check_study_quote':
        if value['status'] == 'QUOTE_FOUND':
            if (type(value.get('source_id')) is not str or not value['source_id'].startswith('study:')
                    or value.get('support_status') != 'needs_review'):
                raise GatewayError('BACKEND_BAD_OUTPUT', 'Invalid quote response')
        elif value['status'] not in ('QUOTE_MISMATCH', 'CANDIDATE_MISSING') or set(value) != {'status'}:
            raise GatewayError('BACKEND_BAD_OUTPUT', 'Invalid quote response')
    return deepcopy(value)


def _allowed(name, arguments):
    if type(name) is not str or name not in _ALLOWED:
        raise GatewayError('PERMISSION_DENIED', 'Operation is not allowed')
    if type(arguments) is not dict or any(type(key) is not str for key in arguments):
        raise GatewayError('INVALID_ARGUMENT', 'Invalid Gateway arguments')


class InProcessGatewayPort:
    """Explicit SDK port for isolated synthetic acceptance, not Host evidence."""
    def __init__(self, gateway):
        self.gateway = gateway

    async def call(self, name: str, arguments: dict) -> dict:
        _allowed(name, arguments)
        operation = getattr(self.gateway, name)
        try:
            signature(operation).bind(**arguments)
        except TypeError:
            raise GatewayError('INVALID_ARGUMENT', 'Invalid Gateway arguments') from None
        return _checked_result(name, operation(**deepcopy(arguments)))


class MCPGatewayPort:
    """Uses only the supplied, already connected Host session."""
    def __init__(self, session):
        self.session = session

    async def call(self, name: str, arguments: dict) -> dict:
        _allowed(name, arguments)
        response = await self.session.call_tool(name, deepcopy(arguments))
        payload = getattr(response, 'structuredContent', None)
        if type(payload) is not dict or type(payload.get('ok')) is not bool:
            raise GatewayError('BACKEND_BAD_OUTPUT', 'Invalid Gateway response')
        if payload['ok'] is False:
            error = payload.get('error', {})
            code = error.get('code') if type(error) is dict else None
            raise GatewayError(code if type(code) is str and code in ERROR_CODES else 'INTERNAL_ERROR', 'Gateway operation failed')
        if getattr(response, 'isError', False):
            raise GatewayError('BACKEND_BAD_OUTPUT', 'Invalid Gateway response')
        if 'error' in payload:
            raise GatewayError('BACKEND_BAD_OUTPUT', 'Invalid Gateway response')
        envelope = _MCP_UNWRAP.get(name)
        if envelope is not None:
            if set(payload) != {'ok', envelope}:
                raise GatewayError('BACKEND_BAD_OUTPUT', 'Invalid Gateway response')
            value = payload[envelope]
        else:
            value = {k: v for k, v in payload.items() if k != 'ok'}
        return _checked_result(name, value)
