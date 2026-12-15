"""Bounded PDF text extraction. Only byte content, page limits and extracted pages cross this boundary."""

from collections.abc import Callable
from contextlib import contextmanager
import contextvars
from dataclasses import dataclass
from io import BytesIO
from threading import RLock
import unicodedata

from pypdf import PdfReader, apply_configuration
from pypdf.errors import LimitReachedError
from pypdf.generic import (ArrayObject, ContentStream, DecodedStreamObject, DictionaryObject,
                           EncodedStreamObject, IndirectObject)
import pypdf._page as pypdf_page

from ..contracts import GatewayError
from ._pdf_rendering import ocr_pdf_page, ocr_runtime_available


MAX_PDF_BYTES = 64 * 1024 * 1024
MAX_PAGE_TEXT = 100_000
MAX_TOTAL_TEXT = 1_000_000
MAX_PAGES = 999
MAX_PDF_STREAM_BYTES = 1_000_000
MAX_PDF_FONT_STREAM_BYTES = 4_000_000
MAX_PDF_DECODED_BYTES = 32_000_000
MAX_PDF_FORM_EXPANSION_BYTES = 32_000_000
MAX_PDF_PAGE_TREE_ENTRIES = MAX_PAGES * 32
MAX_XFORM_INVOCATIONS = 64
MAX_PDF_RESOURCE_VISITS = 2_048

OCR_CANDIDATE_ORIGINS = ("pdf_text_layer_suspicious", "pdf_ocr_limit_reached",
                         "pdf_ocr_unavailable", "pdf_ocr_failed")
# The order is part of persisted mixed-document labels and does not depend on page order.
_ORIGIN_LABELS = (
    ("pdf_text_layer", "text"),
    ("pdf_ocr_derived", "ocr"),
    ("pdf_ocr_empty", "ocr_empty"),
    ("pdf_text_layer_suspicious", "suspicious"),
    ("pdf_ocr_unavailable", "ocr_unavailable"),
    ("pdf_ocr_limit_reached", "ocr_limit_reached"),
    ("pdf_ocr_failed", "ocr_failed"),
)

_PDF_LOG_CONTEXT: contextvars.ContextVar[object | None] = contextvars.ContextVar("pdf_log_context", default=None)
_PDF_DECODE_BUDGET: contextvars.ContextVar[object | None] = contextvars.ContextVar(
    "pdf_decode_budget", default=None
)
_PDF_DECODED_STREAM_ORIGIN: contextvars.ContextVar[object | None] = contextvars.ContextVar(
    "pdf_decoded_stream_origin", default=None
)
_PDF_LOG_LOCK = RLock()


class _PdfDecodedStreamBudget:
    def __init__(self) -> None:
        self.streams: dict[int, object] = {}
        self.decoded_bytes = 0


_ORIGINAL_DECODED_STREAM_GET_DATA = DecodedStreamObject.get_data
_ORIGINAL_ENCODED_STREAM_GET_DATA = EncodedStreamObject.get_data


# PdfReader decodes XRef and object streams during construction, before the
# page/Form/font preflight can inspect them. Count both encoded and already-
# decoded streams so early XRef/ObjStm bytes share the aggregate budget too.
def _record_pdf_decoded_stream(stream, size: int) -> None:
    budget = _PDF_DECODE_BUDGET.get()
    if not isinstance(budget, _PdfDecodedStreamBudget) or id(stream) in budget.streams:
        return
    if budget.decoded_bytes + size > MAX_PDF_DECODED_BYTES:
        raise LimitReachedError("PDF decoded streams exceed total size limit")
    budget.streams[id(stream)] = stream
    budget.decoded_bytes += size


def _bounded_decoded_stream_get_data(stream) -> bytes:
    data = _ORIGINAL_DECODED_STREAM_GET_DATA(stream)
    origin = _PDF_DECODED_STREAM_ORIGIN.get()
    # Count an encoded stream by its stable source identity, but only when the
    # decoded object is that stream's own cached/returned expansion. Nested
    # decoded streams (for example JBIG2Globals) retain their own identities.
    accounting_stream = origin if origin is not None and origin.decoded_self is stream else stream
    _record_pdf_decoded_stream(accounting_stream, len(data))
    return data


def _bounded_encoded_stream_get_data(stream) -> bytes:
    token = _PDF_DECODED_STREAM_ORIGIN.set(stream)
    try:
        return _ORIGINAL_ENCODED_STREAM_GET_DATA(stream)
    finally:
        _PDF_DECODED_STREAM_ORIGIN.reset(token)


DecodedStreamObject.get_data = _bounded_decoded_stream_get_data
EncodedStreamObject.get_data = _bounded_encoded_stream_get_data


@contextmanager
def _pdf_decode_budget():
    budget = _PdfDecodedStreamBudget()
    token = _PDF_DECODE_BUDGET.set(budget)
    try:
        yield budget
    finally:
        _PDF_DECODE_BUDGET.reset(token)


def _resolve_pdf_object(value):
    seen: set[int] = set()
    for _ in range(64):
        if not hasattr(value, "get_object"):
            return value
        if id(value) in seen:
            raise GatewayError("INVALID_ARGUMENT", "Cyclic PDF references are unsupported")
        seen.add(id(value))
        resolved = value.get_object()
        if resolved is value:
            return value
        value = resolved
    raise GatewayError("INVALID_ARGUMENT", "PDF reference chain exceeds limit")


def _inherited_pdf_resources(value):
    if hasattr(value, "get_inherited"):
        return value.get_inherited(key="/Resources", default=None)
    return value.get("/Resources") if hasattr(value, "get") else None


def _normalize_pdf_font_objects(reader) -> None:
    """Resolve bounded indirect font-metric members before pypdf text extraction.

    pypdf currently assumes array members in some valid font dictionaries are
    direct objects. This is particularly visible for /W, /Widths and
    /Encoding /Differences emitted by document generators.
    """
    visited_values: set[int] = set()
    visited_resources: set[int] = set()
    visits = [0]

    def normalize(value, depth: int = 0):
        visits[0] += 1
        if visits[0] > 100_000 or depth > 48:
            raise GatewayError("PAYLOAD_TOO_LARGE", "PDF font structure exceeds size limit")
        if isinstance(value, IndirectObject):
            return normalize(value.get_object(), depth + 1)
        if id(value) in visited_values:
            return value
        if isinstance(value, ArrayObject):
            visited_values.add(id(value))
            for index, member in enumerate(value):
                resolved = normalize(member, depth + 1)
                if resolved is not member:
                    value[index] = resolved
        elif isinstance(value, DictionaryObject) and not hasattr(value, "get_data"):
            visited_values.add(id(value))
            for key in tuple(value.keys()):
                member = value[key]
                resolved = normalize(member, depth + 1)
                if resolved is not member:
                    value[key] = resolved
        return value

    def visit_resources(value, depth: int = 0) -> None:
        if value is None:
            return
        resources = _resolve_pdf_object(value)
        if id(resources) in visited_resources:
            return
        if depth > 32 or len(visited_resources) >= MAX_PDF_RESOURCE_VISITS:
            raise GatewayError("PAYLOAD_TOO_LARGE", "PDF font resources exceed size limit")
        visited_resources.add(id(resources))
        fonts = _resolve_pdf_object(resources.get("/Font"))
        if hasattr(fonts, "values"):
            for font_ref in fonts.values():
                font = _resolve_pdf_object(font_ref)
                normalize(font)
        xobjects = _resolve_pdf_object(resources.get("/XObject"))
        if hasattr(xobjects, "values"):
            for reference in xobjects.values():
                obj = _resolve_pdf_object(reference)
                if hasattr(obj, "get") and obj.get("/Subtype") == "/Form":
                    visit_resources(_inherited_pdf_resources(obj), depth + 1)

    for page in reader.pages:
        if hasattr(page, "get") or hasattr(page, "get_inherited"):
            visit_resources(_inherited_pdf_resources(page))


def _preflight_pdf_streams(reader) -> tuple[bool, ...]:
    """Bound decoded page/Form/font streams before extraction can cache or expand them."""
    seen: set[int] = set()
    stream_sizes: dict[int, int] = {}
    page_form_overflow: list[bool] = []

    def count_stream(stream, maximum: int = MAX_PDF_STREAM_BYTES) -> int:
        stream = _resolve_pdf_object(stream)
        if not hasattr(stream, "get_data"):
            return 0
        if id(stream) in seen:
            size = stream_sizes[id(stream)]
            if size > maximum:
                raise GatewayError("PAYLOAD_TOO_LARGE", "PDF stream exceeds size limit")
            return size
        seen.add(id(stream))
        data = stream.get_data()
        size = len(data)
        if hasattr(stream, "decoded_self"):
            stream.decoded_self = None
        if size > maximum:
            raise GatewayError("PAYLOAD_TOO_LARGE", "PDF stream exceeds size limit")
        try:
            _record_pdf_decoded_stream(stream, size)
        except LimitReachedError:
            raise GatewayError("PAYLOAD_TOO_LARGE", "PDF decoded content exceeds size limit") from None
        stream_sizes[id(stream)] = size
        return size

    def count_font_descriptor(font) -> None:
        descriptor = _resolve_pdf_object(font.get("/FontDescriptor")) \
            if hasattr(font, "get") and font.get("/FontDescriptor") is not None else None
        if descriptor is None:
            return
        for key in ("/FontFile", "/FontFile2", "/FontFile3"):
            if key in descriptor:
                count_stream(descriptor[key], MAX_PDF_FONT_STREAM_BYTES)

    def count_font_streams(resources) -> None:
        resources = _resolve_pdf_object(resources)
        fonts = _resolve_pdf_object(resources.get("/Font")) if resources is not None else None
        if not hasattr(fonts, "values"):
            return
        for reference in fonts.values():
            font = _resolve_pdf_object(reference)
            to_unicode = font.get("/ToUnicode") if hasattr(font, "get") else None
            count_stream(to_unicode, MAX_PDF_FONT_STREAM_BYTES)
            encoding = font.get("/Encoding") if hasattr(font, "get") else None
            encoding = _resolve_pdf_object(encoding) if encoding is not None else None
            if hasattr(encoding, "get_data"):
                count_stream(encoding, MAX_PDF_FONT_STREAM_BYTES)
            descendants = _resolve_pdf_object(font.get("/DescendantFonts")) \
                if hasattr(font, "get") and font.get("/DescendantFonts") is not None else ()
            for child_reference in descendants:
                child = _resolve_pdf_object(child_reference)
                count_font_descriptor(child)
            count_font_descriptor(font)

    def visit_resources(resources, active_resources: set[int], active_forms: set[int],
                        visits: list[int], depth: int = 0) -> int:
        resources = _resolve_pdf_object(resources)
        if resources is None:
            return 0
        resource_id = id(resources)
        if resource_id in active_resources:
            raise GatewayError("INVALID_ARGUMENT", "Cyclic PDF resources are unsupported")
        if depth > 32:
            raise GatewayError("PAYLOAD_TOO_LARGE", "PDF resource nesting exceeds limit")
        visits[0] += 1
        if visits[0] > MAX_PDF_RESOURCE_VISITS:
            raise GatewayError("PAYLOAD_TOO_LARGE", "PDF resource count exceeds limit")
        active_resources.add(resource_id)
        count_font_streams(resources)
        xobjects = _resolve_pdf_object(resources.get("/XObject"))
        if not hasattr(xobjects, "items"):
            active_resources.remove(resource_id)
            return 0
        form_total = 0
        for _name, reference in xobjects.items():
            obj = _resolve_pdf_object(reference)
            if obj.get("/Subtype") == "/Form":
                decoded_size = count_stream(obj)
                form_id = id(obj)
                if form_id in active_forms:
                    raise GatewayError("INVALID_ARGUMENT", "Cyclic PDF form resources are unsupported")
                form_total += decoded_size
                if form_total * MAX_XFORM_INVOCATIONS > MAX_PDF_FORM_EXPANSION_BYTES:
                    raise GatewayError("PAYLOAD_TOO_LARGE", "PDF form expansion exceeds size limit")
                active_forms.add(form_id)
                form_total += visit_resources(_inherited_pdf_resources(obj), active_resources,
                                              active_forms, visits, depth + 1)
                active_forms.remove(form_id)
        active_resources.remove(resource_id)
        return form_total

    def count_form_invocations(streams, resources, active_forms: set[int], calls: list[int]) -> bool:
        if streams is None:
            return False
        operations = ContentStream(streams, reader).operations
        resources = _resolve_pdf_object(resources)
        xobjects = _resolve_pdf_object(resources.get("/XObject")) if resources is not None else None
        for operands, operator in operations:
            if operator != b"Do" or not operands or not hasattr(xobjects, "get"):
                continue
            obj = _resolve_pdf_object(xobjects.get(str(operands[0])))
            if not hasattr(obj, "get") or obj.get("/Subtype") != "/Form":
                continue
            calls[0] += 1
            if calls[0] > MAX_XFORM_INVOCATIONS:
                return True
            form_id = id(obj)
            if form_id in active_forms:
                raise GatewayError("INVALID_ARGUMENT", "Cyclic PDF form resources are unsupported")
            active_forms.add(form_id)
            nested_resources = _inherited_pdf_resources(obj)
            if count_form_invocations(obj, nested_resources, active_forms, calls):
                active_forms.remove(form_id)
                return True
            active_forms.remove(form_id)
        return False

    for page in reader.pages:
        contents = _resolve_pdf_object(page.get("/Contents"))
        if isinstance(contents, (list, tuple)):
            for stream in contents:
                count_stream(stream)
        else:
            count_stream(contents)
        inherited_resources = _inherited_pdf_resources(page)
        visit_resources(inherited_resources, set(), set(), [0])
        contents = page.get("/Contents")
        try:
            page_form_overflow.append(count_form_invocations(contents, inherited_resources, set(), [0]))
        except GatewayError:
            raise
        except Exception:
            # A damaged content/Form stream is eligible for OCR rather than partial extraction.
            page_form_overflow.append(True)
    return tuple(page_form_overflow)


def pdf_document_origin(page_origins: tuple[str, ...]) -> str:
    """Summarize a nonempty sequence of per-page origins on ingest or OCR continuation."""
    unique = set(page_origins)
    if len(unique) == 1:
        return page_origins[0]
    parts = [label for origin, label in _ORIGIN_LABELS if origin in unique]
    return "mixed_pdf_" + "_and_".join(parts) if parts else page_origins[0]


def _suspicious_text_layer(text: str) -> bool:
    """Conservatively flag deterministic Unicode corruption; never infer semantics."""
    if not text:
        return False
    characters = [character for character in text if not character.isspace()]
    if not characters:
        return False
    private_use = sum(unicodedata.category(character) == "Co" for character in characters)
    replacements = sum(character == "\ufffd" for character in characters)
    controls = sum(unicodedata.category(character) == "Cc" for character in characters)
    printable = sum(character.isprintable() for character in characters)
    if replacements or controls:
        return True
    if private_use and private_use / len(characters) >= 0.02:
        return True
    if len(characters) >= 20 and printable / len(characters) < 0.85:
        return True
    if len(characters) >= 16:
        frequencies = {}
        for character in characters:
            frequencies[character] = frequencies.get(character, 0) + 1
        if len(frequencies) <= 2 and max(frequencies.values()) / len(characters) >= 0.75:
            return True
    return False


def _complete_page_text(page) -> str:
    """Discard partial text when pypdf reports a damaged or truncated form."""
    token = object()
    incomplete = False
    with _PDF_LOG_LOCK:
        original_warning = pypdf_page.logger_warning
        context_token = _PDF_LOG_CONTEXT.set(token)

        def capture_warning(message: str, *, source: str, **values) -> None:
            nonlocal incomplete
            if (_PDF_LOG_CONTEXT.get() is token and source == "pypdf._page"
                    and message.startswith(("Impossible to decode XFormObject", "Exceeded ",
                                            "Detected cyclic form XObject reference"))):
                incomplete = True
            original_warning(message, source=source, **values)

        pypdf_page.logger_warning = capture_warning
        try:
            text = page.extract_text() or ""
        except LimitReachedError:
            raise GatewayError("PAYLOAD_TOO_LARGE", "PDF content stream exceeds size limit") from None
        except Exception:
            return ""
        finally:
            pypdf_page.logger_warning = original_warning
            _PDF_LOG_CONTEXT.reset(context_token)
    return "" if incomplete else text


@dataclass(frozen=True)
class PdfExtractor:
    """Extract text and origin per physical page without a document registry."""

    reader_factory: Callable[..., PdfReader] = PdfReader
    preflight: Callable[[PdfReader], tuple[bool, ...]] = _preflight_pdf_streams
    ocr_available: Callable[[], bool] = ocr_runtime_available
    ocr_page: Callable[[bytes, int], str] = ocr_pdf_page

    def extract(self, content: bytes, max_ocr_pages: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
        try:
            with _pdf_decode_budget(), apply_configuration(
                maximum_declared_stream_length=MAX_PDF_BYTES,
                array_based_stream_maximum_output_length=MAX_PDF_FONT_STREAM_BYTES,
                zlib_maximum_output_length=MAX_PDF_FONT_STREAM_BYTES,
                lzw_maximum_output_length=MAX_PDF_FONT_STREAM_BYTES,
                run_length_maximum_output_length=MAX_PDF_FONT_STREAM_BYTES,
                jbig2_maximum_output_length=MAX_PDF_FONT_STREAM_BYTES,
                image_maximum_buffer_size=MAX_PDF_STREAM_BYTES,
                xmp_maximum_input_length=MAX_PDF_STREAM_BYTES,
                xmp_maximum_element_count=10_000,
                page_tree_maximum_entries=MAX_PDF_PAGE_TREE_ENTRIES,
                page_tree_maximum_depth=32,
                outline_maximum_entries=10_000,
                outline_maximum_depth=32,
                xform_maximum_invocations_per_extraction=MAX_XFORM_INVOCATIONS,
            ):
                pages, origins = self._text_layers(content)
                self._recover_with_ocr(content, max_ocr_pages, pages, origins)
                return tuple(pages), tuple(origins)
        except GatewayError:
            raise
        except LimitReachedError:
            raise GatewayError("PAYLOAD_TOO_LARGE", "PDF stream exceeds size limit") from None
        except Exception:
            raise GatewayError("INVALID_ARGUMENT", "PDF could not be parsed") from None

    def _text_layers(self, content: bytes) -> tuple[list[str], list[str]]:
        reader = self.reader_factory(BytesIO(content), strict=True, root_object_recovery_limit=2_048)
        if reader.is_encrypted:
            try:
                decrypted = reader.decrypt("")
            except Exception:
                decrypted = 0
            if not decrypted:
                raise GatewayError("UNSUPPORTED_MEDIA_TYPE", "PDF requires an unavailable password")
        page_count = len(reader.pages)
        if not 1 <= page_count <= MAX_PAGES:
            raise GatewayError("PAYLOAD_TOO_LARGE", "Document page count exceeds limit")
        _normalize_pdf_font_objects(reader)
        page_form_overflow = self.preflight(reader)
        pages: list[str] = []
        origins: list[str] = []
        total_text_bytes = 0
        for page, overflow in zip(reader.pages, page_form_overflow, strict=True):
            text = "" if overflow else _complete_page_text(page)
            if text.strip() and not _suspicious_text_layer(text):
                page_bytes = len(text.encode("utf-8"))
                if page_bytes > MAX_PAGE_TEXT:
                    raise GatewayError("PAYLOAD_TOO_LARGE", "Document page exceeds size limit")
                total_text_bytes += page_bytes
                if total_text_bytes > MAX_TOTAL_TEXT:
                    raise GatewayError("PAYLOAD_TOO_LARGE", "Document text exceeds size limit")
                pages.append(text)
                origins.append("pdf_text_layer")
            elif text.strip():
                # Never index clearly broken Unicode maps as if they were source text.
                pages.append("")
                origins.append("pdf_text_layer_suspicious")
            else:
                pages.append("")
                origins.append("pdf_ocr_unavailable")
        return pages, origins

    def _recover_with_ocr(self, content: bytes, max_ocr_pages: int,
                          pages: list[str], origins: list[str]) -> None:
        # Image-only pages take priority over suspicious text maps. Keep each page's
        # original fallback status unless an attempt succeeds or explicitly fails.
        scans = [n for n, origin in enumerate(origins, 1) if origin == "pdf_ocr_unavailable"]
        suspicious = [n for n, origin in enumerate(origins, 1) if origin == "pdf_text_layer_suspicious"]
        if not (scans or suspicious) or not self.ocr_available():
            return
        for number in scans[max_ocr_pages:]:
            origins[number - 1] = "pdf_ocr_limit_reached"
        for number in (scans + suspicious)[:max_ocr_pages]:
            try:
                text = self.ocr_page(content, number)
            except GatewayError as error:
                if error.code == "UNSUPPORTED_MEDIA_TYPE":
                    break
                if error.code != "INVALID_ARGUMENT":
                    raise
                origins[number - 1] = "pdf_ocr_failed"
                continue
            pages[number - 1] = text
            origins[number - 1] = "pdf_ocr_derived" if text.strip() else "pdf_ocr_empty"
