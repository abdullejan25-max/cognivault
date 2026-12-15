"""Explicit local asset and document registry with deterministic text extraction."""

import hashlib
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3
import stat
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

from ..contracts import GatewayError
from ..provenance import (ReportedIdentity, ensure_provenance_schema, get_provenance,
                          insert_provenance)
from ._pdf_extraction import (
    MAX_PAGES, MAX_PAGE_TEXT, MAX_PDF_BYTES, MAX_TOTAL_TEXT, OCR_CANDIDATE_ORIGINS,
    PdfExtractor, PdfReader, _preflight_pdf_streams, pdf_document_origin as _document_origin,
)
from ._pdf_rendering import (
    ocr_pdf_page as _ocr_pdf_page,
    ocr_pdf_pages as _ocr_pdf_pages,
    ocr_runtime_available as _ocr_runtime_available,
    render_pdf_page,
)
from ._substring_search import MAX_SEARCH_OFFSET, SubstringIndex, search_page, search_snapshot

# Keep existing parser diagnostics and limits importable from this adapter.
from ._pdf_extraction import (
    MAX_PDF_DECODED_BYTES, MAX_PDF_FONT_STREAM_BYTES, MAX_PDF_FORM_EXPANSION_BYTES,
    MAX_PDF_PAGE_TREE_ENTRIES, MAX_PDF_RESOURCE_VISITS, MAX_PDF_STREAM_BYTES,
    MAX_XFORM_INVOCATIONS, _normalize_pdf_font_objects, _pdf_decode_budget,
    _resolve_pdf_object, _suspicious_text_layer, pypdf_page,
)
from ._pdf_rendering import MAX_OCR_PIXELS, MAX_RENDER_BYTES, MAX_RENDER_PIXELS, PAGE_RENDER_DPI


MAX_ASSET_BYTES = 2_097_152
MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_OCR_PAGES = 8
MAX_OCR_PAGES_PER_BATCH = 16
MAX_BATCH = 16
MAX_FETCH_BYTES = 65_536
_CHUNK_INDEX = SubstringIndex("chunk_search", "chunks", "uri", "s.text")
_MEDIA = frozenset({"text/plain", "application/pdf", "image/png", "image/jpeg", "image/webp", "application/octet-stream"})

_DOC_URI = re.compile(r"document://sha256/[0-9a-f]{64}\Z")
_ASSET_URI = re.compile(r"asset://sha256/[0-9a-f]{64}\Z")


def _is_reparse_point(path: Path) -> bool:
    """Detect symlinks and Windows junction/mount-point reparse attributes."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return path.is_symlink() or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _path_has_reparse_point(path: Path) -> bool:
    current = Path(path.anchor)
    if _is_reparse_point(current):
        return True
    for part in path.parts[1:]:
        current = current / part
        if _is_reparse_point(current):
            return True
    return False


def _audit(con: sqlite3.Connection, operation: str, resource_type: str,
           resource_id: str, outcome: str = "success") -> None:
    occurred_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    con.execute("INSERT INTO operation_audit(operation, resource_type, resource_id, occurred_at, outcome) "
                "VALUES (?, ?, ?, ?, ?)", (operation, resource_type, resource_id, occurred_at, outcome))


def _file_signature(info) -> tuple[int, int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size,
            getattr(info, "st_mtime_ns", int(info.st_mtime * 1_000_000_000)),
            getattr(info, "st_ctime_ns", int(info.st_ctime * 1_000_000_000)))


def _stream_signature(stream) -> tuple[int, ...]:
    info = os.fstat(stream.fileno())
    signature = _file_signature(info)
    if os.name == "nt":
        import ctypes
        import msvcrt

        class FileBasicInfo(ctypes.Structure):
            _fields_ = [("CreationTime", ctypes.c_longlong), ("LastAccessTime", ctypes.c_longlong),
                        ("LastWriteTime", ctypes.c_longlong), ("ChangeTime", ctypes.c_longlong),
                        ("FileAttributes", ctypes.c_ulong)]

        basic = FileBasicInfo()
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        get_basic_info = kernel.GetFileInformationByHandleEx
        get_basic_info.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        get_basic_info.restype = ctypes.c_int
        ok = get_basic_info(
            ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno())), 0,
            ctypes.byref(basic), ctypes.sizeof(basic),
        )
        return (*signature, int(basic.ChangeTime) if ok else None)
    return (*signature, info.st_ctime_ns if hasattr(info, "st_ctime_ns") else int(info.st_ctime * 1e9))


def _opened_file_path(stream) -> Path | None:
    """Return the path resolved by the already-open OS file handle, when supported."""
    if os.name == "nt":
        import ctypes
        import msvcrt

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        get_final_path = kernel.GetFinalPathNameByHandleW
        get_final_path.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32]
        get_final_path.restype = ctypes.c_uint32
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno()))
        buffer = ctypes.create_unicode_buffer(32_768)
        length = get_final_path(handle, buffer, len(buffer), 0)
        if not length or length >= len(buffer):
            return None
        result = buffer.value
        if result.startswith("\\\\?\\UNC\\"):
            result = "\\\\" + result[8:]
        elif result.startswith("\\\\?\\"):
            result = result[4:]
        return Path(result)
    if os.name == "posix":
        handle_link = Path(f"/proc/self/fd/{stream.fileno()}")
        if handle_link.exists():
            return Path(os.readlink(handle_link))
    return None


@dataclass(frozen=True)
class DocumentInput:
    title: str
    media_type: str
    content: bytes
    supplied_pages: tuple[str, ...] | None = None
    supplied_page_origin: str | None = None


@dataclass(frozen=True)
class AssetRecord:
    uri: str
    media_type: str
    size: int
    sha256: str


@dataclass(frozen=True)
class DocumentRecord:
    uri: str
    asset_uri: str
    title: str
    media_type: str
    page_count: int
    text_origin: str

    @property
    def text_layer_status(self) -> str:
        return _text_layer_status(self.text_origin)


@dataclass(frozen=True)
class PageRecord:
    document_uri: str
    page_number: int
    text: str
    text_origin: str

    @property
    def text_layer_status(self) -> str:
        return _text_layer_status(self.text_origin)


@dataclass(frozen=True)
class ChunkRecord:
    uri: str
    document_uri: str
    page_number: int
    section: str
    text: str
    source_asset_uri: str | None = None
    text_origin: str | None = None
    media_type: str | None = None


@dataclass(frozen=True)
class SearchPage:
    items: tuple[ChunkRecord, ...]
    total: int
    has_more: bool


def _validate_asset(data: bytes, media_type: str) -> tuple[str, str]:
    if type(data) is not bytes or not data:
        raise GatewayError("INVALID_ARGUMENT", "Invalid asset")
    if type(media_type) is not str or media_type not in _MEDIA:
        raise GatewayError("UNSUPPORTED_MEDIA_TYPE", "Media type is unsupported")
    size_limit = (MAX_PDF_BYTES if media_type == "application/pdf" else
                  MAX_IMAGE_BYTES if media_type in {"image/png", "image/jpeg", "image/webp"} else
                  MAX_ASSET_BYTES)
    if len(data) > size_limit:
        raise GatewayError("PAYLOAD_TOO_LARGE", "Asset exceeds size limit")
    if media_type == "text/plain":
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise GatewayError("INVALID_ARGUMENT", "Invalid UTF-8 text") from None
        if b"\x00" in data:
            raise GatewayError("INVALID_ARGUMENT", "Invalid UTF-8 text")
    if media_type == "application/pdf" and not data.startswith(b"%PDF-"):
        raise GatewayError("INVALID_ARGUMENT", "Invalid PDF header")
    if media_type == "image/png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise GatewayError("INVALID_ARGUMENT", "Invalid image header")
    if media_type == "image/jpeg" and not data.startswith(b"\xff\xd8"):
        raise GatewayError("INVALID_ARGUMENT", "Invalid image header")
    if media_type == "image/webp" and not (data.startswith(b"RIFF") and data[8:12] == b"WEBP"):
        raise GatewayError("INVALID_ARGUMENT", "Invalid image header")
    digest = hashlib.sha256(data).hexdigest()
    return digest, "asset://sha256/" + digest


def _extract_pdf_pages(content: bytes, max_ocr_pages: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Resolve the adapter's existing reader and OCR hooks for each extraction."""
    extractor = PdfExtractor(
        reader_factory=PdfReader,
        preflight=_preflight_pdf_streams,
        ocr_available=_ocr_runtime_available,
        ocr_page=_ocr_pdf_page,
    )
    return extractor.extract(content, max_ocr_pages)


def _text_layer_status(origin: str) -> str:
    if "ocr_empty" in origin:
        return "ocr_empty"
    if "ocr_derived" in origin:
        return "ocr_derived"
    if "ocr_unavailable" in origin:
        return "ocr_unavailable"
    if "ocr_limit_reached" in origin:
        return "ocr_limit_reached"
    if "ocr_failed" in origin:
        return "ocr_failed"
    if "suspicious" in origin:
        return "suspicious"
    if origin.startswith("mixed_"):
        return "mixed"
    if "pdf_text_layer" in origin:
        return "unverified"
    return "not_applicable"


def _normalize_pages(item: DocumentInput, max_ocr_pages: int = MAX_OCR_PAGES
                     ) -> tuple[tuple[str, ...], tuple[str, ...], str]:
    if type(item) is not DocumentInput or type(item.title) is not str or not 1 <= len(item.title) <= 200 \
            or "\x00" in item.title or any(ord(c) < 32 for c in item.title):
        raise GatewayError("INVALID_ARGUMENT", "Invalid document")
    if item.media_type == "text/plain":
        if item.supplied_pages is not None or item.supplied_page_origin is not None:
            raise GatewayError("INVALID_ARGUMENT", "Plain text pages come from source bytes")
        try:
            text = item.content.decode("utf-8")
        except UnicodeDecodeError:
            raise GatewayError("INVALID_ARGUMENT", "Invalid UTF-8 text") from None
        pages = tuple(text.replace("\r\n", "\n").replace("\r", "\n").split("\f"))
        origins = ("source_text",) * len(pages)
        origin = "source_text"
    elif item.media_type == "application/pdf":
        if item.supplied_page_origin is not None and (type(item.supplied_page_origin) is not str
                                                     or item.supplied_page_origin not in {"text_layer", "ocr"}):
            raise GatewayError("INVALID_ARGUMENT", "Invalid supplied page origin")
        if item.supplied_pages is None:
            if item.supplied_page_origin is not None:
                raise GatewayError("INVALID_ARGUMENT", "Supplied page origin requires supplied pages")
            pages, origins = _extract_pdf_pages(item.content, max_ocr_pages)
            origin = _document_origin(origins)
        else:
            if type(item.supplied_pages) is not tuple or not item.supplied_pages:
                raise GatewayError("INVALID_ARGUMENT", "Invalid supplied pages")
            pages = item.supplied_pages
            origin = "supplied_ocr_derived" if item.supplied_page_origin == "ocr" else "supplied_extraction"
            origins = (origin,) * len(pages)
    else:
        raise GatewayError("UNSUPPORTED_MEDIA_TYPE", "Document media type is unsupported")
    if not 1 <= len(pages) <= MAX_PAGES or len(origins) != len(pages):
        raise GatewayError("PAYLOAD_TOO_LARGE", "Document page count exceeds limit")
    normalized = []
    total = 0
    for page, page_origin in zip(pages, origins, strict=True):
        if type(page) is not str or "\x00" in page:
            raise GatewayError("INVALID_ARGUMENT", "Invalid document page")
        text = unicodedata.normalize("NFC", page.replace("\r\n", "\n").replace("\r", "\n")).strip()
        if not text and page_origin not in {"pdf_ocr_derived", "pdf_ocr_empty", "pdf_ocr_unavailable",
                                             "pdf_ocr_limit_reached", "pdf_ocr_failed",
                                             "pdf_text_layer_suspicious"}:
            raise GatewayError("INVALID_ARGUMENT", "Empty document page")
        if len(text.encode("utf-8")) > MAX_PAGE_TEXT:
            raise GatewayError("PAYLOAD_TOO_LARGE", "Document page exceeds limit")
        total += len(text)
        if total > MAX_TOTAL_TEXT:
            raise GatewayError("PAYLOAD_TOO_LARGE", "Document text exceeds limit")
        normalized.append(text)
    return tuple(normalized), origins, origin


def _chunks(uri: str, page_number: int, text: str) -> tuple[ChunkRecord, ...]:
    sections: list[tuple[str, str]] = []
    heading = ""
    body: list[str] = []
    for line in text.split("\n"):
        if re.match(r"^#{1,6} +\S", line):
            if body:
                sections.append((heading, "\n".join(body).strip()))
            heading = line.lstrip("# ").strip()[:200]
            body = [line]
        else:
            body.append(line)
    if body:
        sections.append((heading, "\n".join(body).strip()))
    result = []
    for section, content in sections:
        for start in range(0, len(content), 1000):
            piece = content[start:start + 1000]
            digest = hashlib.sha256(f"{uri}\x00{page_number}\x00{len(result)}\x00{piece}".encode()).hexdigest()
            result.append(ChunkRecord("chunk://sha256/" + digest, uri, page_number, section, piece))
    return tuple(result)


class SQLiteDocumentStore:
    """All paths remain private; callers address blobs and pages by logical IDs."""

    def __init__(self, asset_root: Path, database_path: Path) -> None:
        self.asset_root = Path(asset_root)
        self.database_path = Path(database_path)
        if not self.asset_root.is_absolute() or not self.database_path.is_absolute():
            raise ValueError("Asset root and database must be absolute")

    def _ready(self) -> None:
        if not self.asset_root.is_dir() or not self.database_path.parent.is_dir() \
                or _path_has_reparse_point(self.asset_root) \
                or _path_has_reparse_point(self.database_path.parent) \
                or _path_has_reparse_point(self.database_path):
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable")
        try:
            for suffix in ("", "-wal", "-shm", "-journal"):
                path = Path(str(self.database_path) + suffix)
                if _path_has_reparse_point(path):
                    raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable")
                try:
                    info = path.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable")
        except OSError:
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable") from None

    def _connect(self, *, write: bool = False) -> sqlite3.Connection:
        self._ready()
        if not write and not self.database_path.is_file():
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable")
        try:
            if write:
                con = sqlite3.connect(self.database_path)
            else:
                con = sqlite3.connect(self.database_path.as_uri() + "?mode=ro", uri=True)
            try:
                self._ready()
            except Exception:
                con.close()
                raise
            con.row_factory = sqlite3.Row
            return con
        except sqlite3.Error:
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable") from None

    @staticmethod
    def _schema(con: sqlite3.Connection) -> None:
        con.executescript("""
            CREATE TABLE IF NOT EXISTS assets(uri TEXT PRIMARY KEY, sha256 TEXT NOT NULL,
                media_type TEXT NOT NULL, size INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS documents(uri TEXT PRIMARY KEY, asset_uri TEXT NOT NULL,
                title TEXT NOT NULL, media_type TEXT NOT NULL, page_count INTEGER NOT NULL,
                text_origin TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS pages(document_uri TEXT NOT NULL, page_number INTEGER NOT NULL,
                text TEXT NOT NULL, text_origin TEXT NOT NULL,
                PRIMARY KEY(document_uri, page_number));
            CREATE TABLE IF NOT EXISTS chunks(uri TEXT PRIMARY KEY, document_uri TEXT NOT NULL,
                page_number INTEGER NOT NULL, section TEXT NOT NULL, text TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS chunks_source_page
                ON chunks(document_uri, page_number, uri);
            CREATE INDEX IF NOT EXISTS chunks_page ON chunks(page_number, document_uri);
            CREATE TABLE IF NOT EXISTS operation_audit(
                audit_id INTEGER PRIMARY KEY, operation TEXT NOT NULL, resource_type TEXT NOT NULL,
                resource_id TEXT NOT NULL, occurred_at TEXT NOT NULL, outcome TEXT NOT NULL);
        """)
        ensure_provenance_schema(con, "documents")

    def get_write_provenance(self, record_type: str, record_id: str,
                             version: int | None = None) -> dict | None:
        with closing(self._connect()) as con:
            return get_provenance(con, record_type, record_id, version)

    def _write_blob(self, digest: str, data: bytes, created: list[Path]) -> None:
        directory = self.asset_root / digest[:2]
        if _path_has_reparse_point(directory):
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable")
        directory.mkdir(exist_ok=True)
        if _path_has_reparse_point(directory):
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable")
        target = directory / digest
        if target.exists():
            if _path_has_reparse_point(target) or target.stat().st_nlink != 1 \
                    or not stat.S_ISREG(target.stat(follow_symlinks=False).st_mode) \
                    or target.stat().st_size != len(data):
                raise GatewayError("CONFLICT", "Asset conflicts with existing data")
            with target.open("rb") as stream:
                before = _stream_signature(stream)
                if os.fstat(stream.fileno()).st_nlink != 1:
                    raise GatewayError("CONFLICT", "Asset conflicts with existing data")
                snapshot = stream.read(len(data) + 1)
                if snapshot != data or hashlib.sha256(snapshot).hexdigest() != digest \
                        or _stream_signature(stream) != before \
                        or os.fstat(stream.fileno()).st_nlink != 1 or target.stat().st_nlink != 1 \
                        or _path_has_reparse_point(target):
                    raise GatewayError("CONFLICT", "Asset conflicts with existing data")
            return
        temporary = directory / (digest + "." + uuid4().hex + ".tmp")
        try:
            with temporary.open("xb") as stream:
                stream.write(data)
            os.replace(temporary, target)
            created.append(target)
        finally:
            temporary.unlink(missing_ok=True)

    def _insert_asset(self, con: sqlite3.Connection, data: bytes, media_type: str,
                      created: list[Path]) -> AssetRecord:
        digest, uri = _validate_asset(data, media_type)
        existing = con.execute("SELECT media_type, size FROM assets WHERE uri = ?", (uri,)).fetchone()
        if existing is not None and existing["size"] != len(data):
            raise GatewayError("CONFLICT", "Asset conflicts with existing data")
        self._write_blob(digest, data, created)
        con.execute("INSERT OR IGNORE INTO assets VALUES (?, ?, ?, ?)", (uri, digest, media_type, len(data)))
        return AssetRecord(uri, existing["media_type"] if existing is not None else media_type,
                           len(data), digest)

    def register_asset(self, data: bytes, media_type: str,
                       identity: ReportedIdentity | None = None) -> AssetRecord:
        return self._register_asset(data, media_type, identity=identity)

    def register_legacy_asset(self, data: bytes, media_type: str, *,
                              import_batch_id: str, source_ref: str,
                              identity: ReportedIdentity | None = None) -> AssetRecord:
        """Restricted internal image migration; never exposed as an MCP tool.

        A content match retains its original metadata and provenance. The
        reference records a source identity, without asserting an evidence role.
        """
        if type(media_type) is not str or media_type not in {"image/png", "image/jpeg"} \
                or type(import_batch_id) is not str \
                or re.fullmatch(r"migration-[0-9a-f]{32}", import_batch_id) is None \
                or type(source_ref) is not str \
                or re.fullmatch(r"migration-source://[A-Za-z0-9][A-Za-z0-9_-]{0,255}/"
                                r"[A-Za-z0-9][A-Za-z0-9_-]{0,255}", source_ref) is None:
            raise GatewayError("INVALID_ARGUMENT", "Invalid legacy image import")
        return self._register_asset(data, media_type, identity=identity,
                                    legacy_import=(import_batch_id, source_ref))

    def _register_asset(self, data: bytes, media_type: str, *,
                        identity: ReportedIdentity | None,
                        legacy_import: tuple[str, str] | None = None) -> AssetRecord:
        _validate_asset(data, media_type)
        identity = identity or ReportedIdentity()
        created: list[Path] = []
        con = self._connect(write=True)
        try:
            self._schema(con)
            with con:
                existing = con.execute("SELECT 1 FROM assets WHERE uri = ?",
                                        ("asset://sha256/" + hashlib.sha256(data).hexdigest(),)).fetchone()
                result = self._insert_asset(con, data, media_type, created)
                if existing is None:
                    metadata = ({"source_refs": [legacy_import[1]],
                                 "imported_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                                 "source_system": legacy_import[1].split("/")[2],
                                 "import_batch_id": legacy_import[0], "legacy_status": "imported"}
                                if legacy_import else {})
                    insert_provenance(con, record_type="asset", record_id=result.uri, version=1,
                                      data_origin="legacy_import" if legacy_import else "source",
                                      actor_type="importer" if legacy_import else "external_client",
                                      identity=identity, **metadata)
                _audit(con, "register_asset", "asset", result.uri)
            return result
        except (sqlite3.Error, OSError) as error:
            for path in created:
                path.unlink(missing_ok=True)
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable") from None
        except Exception:
            for path in created:
                path.unlink(missing_ok=True)
            raise
        finally:
            con.close()

    def _existing_document_for_source(self, asset_uri: str, media_type: str) -> DocumentRecord | None:
        if not self.database_path.is_file():
            return None
        try:
            with closing(self._connect()) as con:
                row = con.execute(
                    "SELECT * FROM documents WHERE asset_uri = ? AND media_type = ?",
                    (asset_uri, media_type),
                ).fetchone()
                return DocumentRecord(*row) if row is not None else None
        except sqlite3.Error:
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable") from None

    def ingest_documents(self, items: list[DocumentInput],
                         identity: ReportedIdentity | None = None) -> tuple[DocumentRecord, ...]:
        identity = identity or ReportedIdentity()
        if type(items) is not list or not items:
            raise GatewayError("INVALID_ARGUMENT", "Invalid document batch")
        if len(items) > MAX_BATCH:
            raise GatewayError("PAYLOAD_TOO_LARGE", "Document batch exceeds limit")
        prepared = []
        batch_bytes = 0
        remaining_ocr_pages = MAX_OCR_PAGES_PER_BATCH
        for item in items:
            if type(item) is not DocumentInput:
                raise GatewayError("INVALID_ARGUMENT", "Invalid document")
            digest, asset_uri = _validate_asset(item.content, item.media_type)
            existing = self._existing_document_for_source(asset_uri, item.media_type)
            if existing is not None:
                if existing.title != item.title:
                    raise GatewayError("CONFLICT", "Document conflicts with existing data")
                prepared.append((item, asset_uri, existing.uri, None, None, existing.text_origin, existing))
                batch_bytes += len(item.content)
                if batch_bytes > MAX_PDF_BYTES + MAX_TOTAL_TEXT:
                    raise GatewayError("PAYLOAD_TOO_LARGE", "Document batch exceeds limit")
                continue
            pages, page_origins, origin = _normalize_pages(
                item, min(MAX_OCR_PAGES, remaining_ocr_pages)
            )
            attempted_ocr_pages = (page_origins.count("pdf_ocr_derived")
                                   + page_origins.count("pdf_ocr_empty")
                                   + page_origins.count("pdf_ocr_failed")
                                   + int("pdf_ocr_unavailable" in page_origins))
            # An unavailable runtime may still report unavailable pages after exhaustion.
            # A negative slice would re-enable OCR if the runtime later recovered.
            remaining_ocr_pages = max(0, remaining_ocr_pages - attempted_ocr_pages)
            batch_bytes += len(item.content) + sum(len(p.encode("utf-8")) for p in pages)
            if batch_bytes > MAX_PDF_BYTES + MAX_TOTAL_TEXT:
                raise GatewayError("PAYLOAD_TOO_LARGE", "Document batch exceeds limit")
            uri = "document://sha256/" + hashlib.sha256(
                (item.media_type + "\x00" + digest).encode("utf-8")
            ).hexdigest()
            prepared.append((item, asset_uri, uri, pages, page_origins, origin, None))
        created: list[Path] = []
        con = self._connect(write=True)
        try:
            self._schema(con)
            results = []
            with con:
                for item, asset_uri, uri, pages, page_origins, origin, existing in prepared:
                    asset_exists = con.execute("SELECT 1 FROM assets WHERE uri = ?", (asset_uri,)).fetchone()
                    self._insert_asset(con, item.content, item.media_type, created)
                    if asset_exists is None:
                        insert_provenance(con, record_type="asset", record_id=asset_uri, version=1,
                                          data_origin="source", actor_type="external_client",
                                          identity=identity)
                    if existing is not None:
                        results.append(existing)
                        _audit(con, "ingest_document_duplicate", "document", existing.uri)
                        continue
                    existing_row = con.execute("SELECT * FROM documents WHERE uri = ?", (uri,)).fetchone()
                    if existing_row is not None and existing_row["title"] != item.title:
                        raise GatewayError("CONFLICT", "Document conflicts with existing data")
                    if existing_row is None:
                        con.execute("INSERT INTO documents VALUES (?, ?, ?, ?, ?, ?)",
                                    (uri, asset_uri, item.title, item.media_type, len(pages), origin))
                        insert_provenance(con, record_type="document", record_id=uri, version=1,
                                          data_origin="deterministic_derived", actor_type="system",
                                          source_refs=[asset_uri], identity=identity)
                        for number, (text, page_origin) in enumerate(zip(pages, page_origins, strict=True), 1):
                            con.execute("INSERT INTO pages VALUES (?, ?, ?, ?)",
                                        (uri, number, text, page_origin))
                            for chunk in _chunks(uri, number, text):
                                con.execute("INSERT INTO chunks VALUES (?, ?, ?, ?, ?)",
                                            (chunk.uri, uri, number, chunk.section, chunk.text))
                            insert_provenance(con, record_type="document_page",
                                              record_id=f"{uri}#page={number}", version=1,
                                              data_origin="deterministic_derived", actor_type="system",
                                              source_refs=[uri, asset_uri], identity=identity)
                    results.append(DocumentRecord(uri, asset_uri, item.title, item.media_type,
                                                  len(pages), origin))
                    _audit(con, "ingest_document", "document", uri)
                _CHUNK_INDEX.refresh(con)
            return tuple(results)
        except (sqlite3.Error, OSError):
            for path in created:
                path.unlink(missing_ok=True)
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable") from None
        except Exception:
            for path in created:
                path.unlink(missing_ok=True)
            raise
        finally:
            con.close()

    def fetch_asset_record(self, uri: str) -> AssetRecord | None:
        if type(uri) is not str or _ASSET_URI.fullmatch(uri) is None:
            raise GatewayError("INVALID_ARGUMENT", "Invalid asset URI")
        with closing(self._connect()) as con:
            row = con.execute("SELECT * FROM assets WHERE uri = ?", (uri,)).fetchone()
            return AssetRecord(row["uri"], row["media_type"], row["size"], row["sha256"]) if row else None

    def fetch_asset(self, uri: str, offset: int = 0, length: int = MAX_FETCH_BYTES) -> bytes:
        if type(offset) is not int or offset < 0 or type(length) is not int or length < 1:
            raise GatewayError("INVALID_ARGUMENT", "Invalid asset range")
        if length > MAX_FETCH_BYTES:
            raise GatewayError("PAYLOAD_TOO_LARGE", "Asset result exceeds limit")
        record = self.fetch_asset_record(uri)
        if record is None:
            raise GatewayError("RESOURCE_NOT_FOUND", "Asset was not found")
        snapshot = self._verified_asset_snapshot(record)
        return snapshot[offset:offset + length]

    def _verified_asset_snapshot(self, record: AssetRecord) -> bytes:
        if type(record) is not AssetRecord or type(record.sha256) is not str \
                or re.fullmatch(r"[0-9a-f]{64}", record.sha256) is None \
                or record.uri != "asset://sha256/" + record.sha256 \
                or type(record.media_type) is not str or record.media_type not in _MEDIA \
                or type(record.size) is not int:
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable")
        size_limit = (MAX_PDF_BYTES if record.media_type == "application/pdf" else
                      MAX_IMAGE_BYTES if record.media_type in {"image/png", "image/jpeg", "image/webp"} else
                      MAX_ASSET_BYTES)
        if not 1 <= record.size <= size_limit:
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable")
        path = self.asset_root / record.sha256[:2] / record.sha256
        if _path_has_reparse_point(path):
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable")
        try:
            info = path.stat(follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable")
            with path.open("rb") as stream:
                before = _stream_signature(stream)
                if os.fstat(stream.fileno()).st_nlink != 1 or before[2] != record.size \
                        or _file_signature(path.stat())[:4] != before[:4]:
                    raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable")
                snapshot = stream.read(record.size + 1)
                if len(snapshot) != record.size or hashlib.sha256(snapshot).hexdigest() != record.sha256 \
                        or _stream_signature(stream) != before \
                        or os.fstat(stream.fileno()).st_nlink != 1 or path.stat().st_nlink != 1 \
                        or _path_has_reparse_point(path):
                    raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable")
                return snapshot
        except OSError:
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable") from None

    def list_ocr_candidates(self, uri: str, limit: int = MAX_PAGES, offset: int = 0) -> tuple[int, ...]:
        if type(uri) is not str or _DOC_URI.fullmatch(uri) is None \
                or type(limit) is not int or not 1 <= limit <= MAX_PAGES \
                or type(offset) is not int or not 0 <= offset <= MAX_PAGES:
            raise GatewayError("INVALID_ARGUMENT", "Invalid OCR candidate query")
        placeholders = ",".join("?" for _ in OCR_CANDIDATE_ORIGINS)
        with closing(self._connect()) as con:
            rows = con.execute(
                f"SELECT page_number FROM pages WHERE document_uri = ? "
                f"AND text_origin IN ({placeholders}) ORDER BY page_number LIMIT ? OFFSET ?",
                (uri, *OCR_CANDIDATE_ORIGINS, limit, offset),
            ).fetchall()
            if not rows and con.execute("SELECT 1 FROM documents WHERE uri = ?", (uri,)).fetchone() is None:
                raise GatewayError("RESOURCE_NOT_FOUND", "Document was not found")
            return tuple(row["page_number"] for row in rows)

    def process_ocr_pages(self, uri: str, page_numbers: list[int],
                          identity: ReportedIdentity | None = None) -> DocumentRecord:
        identity = identity or ReportedIdentity()
        if type(page_numbers) is list and len(page_numbers) > MAX_OCR_PAGES_PER_BATCH:
            raise GatewayError("PAYLOAD_TOO_LARGE", "OCR page batch exceeds limit")
        if type(uri) is not str or _DOC_URI.fullmatch(uri) is None \
                or type(page_numbers) is not list or not page_numbers \
                or any(type(number) is not int or not 1 <= number <= MAX_PAGES for number in page_numbers) \
                or len(set(page_numbers)) != len(page_numbers):
            raise GatewayError("INVALID_ARGUMENT", "Invalid OCR page batch")
        document = self.fetch_document(uri)
        if document is None:
            raise GatewayError("RESOURCE_NOT_FOUND", "Document was not found")
        if document.media_type != "application/pdf":
            raise GatewayError("UNSUPPORTED_MEDIA_TYPE", "OCR is available only for PDF documents")
        pages = [self.fetch_page(uri, number) for number in page_numbers]
        if any(page is None for page in pages):
            raise GatewayError("RESOURCE_NOT_FOUND", "Document page was not found")
        if any(page.text_origin not in OCR_CANDIDATE_ORIGINS for page in pages):
            raise GatewayError("CONFLICT", "Page is not pending OCR")
        if not _ocr_runtime_available():
            raise GatewayError("UNSUPPORTED_MEDIA_TYPE", "PDF OCR support is unavailable")
        asset = self.fetch_asset_record(document.asset_uri)
        if asset is None or asset.media_type != "application/pdf":
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable")
        source = self._verified_asset_snapshot(asset)
        derived = _ocr_pdf_pages(source, tuple(page_numbers))
        normalized = {}
        for number in page_numbers:
            text = unicodedata.normalize("NFC", (derived[number] or "").replace("\r\n", "\n").replace("\r", "\n")).strip()
            if "\x00" in text or len(text.encode("utf-8")) > MAX_PAGE_TEXT:
                raise GatewayError("PAYLOAD_TOO_LARGE", "OCR page exceeds size limit")
            normalized[number] = text

        con = self._connect(write=True)
        try:
            self._schema(con)
            with con:
                current = con.execute("SELECT * FROM documents WHERE uri = ?", (uri,)).fetchone()
                if current is None or current["asset_uri"] != document.asset_uri:
                    raise GatewayError("CONFLICT", "Document source changed during OCR")
                for number in page_numbers:
                    current_page = con.execute(
                        "SELECT text_origin FROM pages WHERE document_uri = ? AND page_number = ?",
                        (uri, number),
                    ).fetchone()
                    if current_page is None or current_page["text_origin"] not in OCR_CANDIDATE_ORIGINS:
                        raise GatewayError("CONFLICT", "Page changed during OCR")
                total = con.execute(
                    "SELECT COALESCE(SUM(length(CAST(text AS BLOB))), 0) AS bytes "
                    "FROM pages WHERE document_uri = ?", (uri,),
                ).fetchone()["bytes"]
                total += sum(len(text.encode("utf-8")) for text in normalized.values())
                total -= sum(len(page.text.encode("utf-8")) for page in pages if page.text)
                if total > MAX_TOTAL_TEXT:
                    raise GatewayError("PAYLOAD_TOO_LARGE", "Document text exceeds size limit")
                for number, text in normalized.items():
                    origin = "pdf_ocr_derived" if text else "pdf_ocr_empty"
                    record_id = f"{uri}#page={number}"
                    previous = get_provenance(con, "document_page", record_id)
                    next_version = previous["version"] + 1 if previous else 1
                    con.execute("UPDATE pages SET text = ?, text_origin = ? "
                                "WHERE document_uri = ? AND page_number = ?",
                                (text, origin, uri, number))
                    con.execute("DELETE FROM chunks WHERE document_uri = ? AND page_number = ?",
                                (uri, number))
                    for chunk in _chunks(uri, number, text):
                        con.execute("INSERT INTO chunks VALUES (?, ?, ?, ?, ?)",
                                    (chunk.uri, uri, number, chunk.section, chunk.text))
                    insert_provenance(
                        con, record_type="document_page", record_id=record_id, version=next_version,
                        data_origin="deterministic_derived", actor_type="system",
                        source_refs=[uri, document.asset_uri],
                        identity=identity,
                        supersedes_provenance_id=previous["provenance_id"] if previous else None,
                    )
                origins = tuple(row["text_origin"] for row in con.execute(
                    "SELECT text_origin FROM pages WHERE document_uri = ? ORDER BY page_number", (uri,)
                ).fetchall())
                aggregate = _document_origin(origins)
                con.execute("UPDATE documents SET text_origin = ? WHERE uri = ?", (aggregate, uri))
                _audit(con, "process_document_ocr", "document", uri)
                _CHUNK_INDEX.refresh(con)
            return DocumentRecord(uri, document.asset_uri, document.title, document.media_type,
                                  document.page_count, aggregate)
        except sqlite3.Error:
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable") from None
        finally:
            con.close()

    def render_page_image(self, uri: str, page_number: int) -> tuple[bytes, int, int, str]:
        if type(uri) is not str or _DOC_URI.fullmatch(uri) is None \
                or type(page_number) is not int or not 1 <= page_number <= MAX_PAGES:
            raise GatewayError("INVALID_ARGUMENT", "Invalid document page")
        document = self.fetch_document(uri)
        if document is None:
            raise GatewayError("RESOURCE_NOT_FOUND", "Document was not found")
        if document.media_type != "application/pdf" or page_number > document.page_count:
            raise GatewayError("RESOURCE_NOT_FOUND", "PDF page was not found")
        asset = self.fetch_asset_record(document.asset_uri)
        if asset is None or asset.media_type != "application/pdf":
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable")
        source = self._verified_asset_snapshot(asset)
        content, width, height = render_pdf_page(source, page_number)
        return content, width, height, document.asset_uri

    def fetch_document(self, uri: str) -> DocumentRecord | None:
        if type(uri) is not str or _DOC_URI.fullmatch(uri) is None:
            raise GatewayError("INVALID_ARGUMENT", "Invalid document URI")
        with closing(self._connect()) as con:
            row = con.execute("SELECT * FROM documents WHERE uri = ?", (uri,)).fetchone()
            return DocumentRecord(*row) if row else None

    def pages(self, uri: str) -> tuple[PageRecord, ...]:
        if self.fetch_document(uri) is None:
            raise GatewayError("RESOURCE_NOT_FOUND", "Document was not found")
        with closing(self._connect()) as con:
            rows = con.execute("SELECT * FROM pages WHERE document_uri = ? ORDER BY page_number", (uri,)).fetchall()
            return tuple(PageRecord(*row) for row in rows)

    def fetch_page(self, uri: str, page_number: int) -> PageRecord | None:
        if type(page_number) is not int or not 1 <= page_number <= MAX_PAGES:
            raise GatewayError("INVALID_ARGUMENT", "Invalid page number")
        if type(uri) is not str or _DOC_URI.fullmatch(uri) is None:
            raise GatewayError("INVALID_ARGUMENT", "Invalid document URI")
        with closing(self._connect()) as con:
            row = con.execute("SELECT * FROM pages WHERE document_uri = ? AND page_number = ?",
                              (uri, page_number)).fetchone()
            return PageRecord(*row) if row else None

    def search(self, query: str, limit: int = 5, offset: int = 0, *,
               source_ids: list[str] | None = None, page_range: list[int] | None = None) -> SearchPage:
        """Intersect canonical sources and inclusive physical pages before pagination."""
        if type(query) is not str or not 1 <= len(query.strip()) <= 500 or "\x00" in query \
                or type(limit) is not int or not 1 <= limit <= 20 \
                or type(offset) is not int or not 0 <= offset <= MAX_SEARCH_OFFSET:
            raise GatewayError("INVALID_ARGUMENT", "Invalid document search")
        if source_ids is not None and (type(source_ids) is not list or not 1 <= len(source_ids) <= 64
                or any(type(uri) is not str or _DOC_URI.fullmatch(uri) is None for uri in source_ids)):
            raise GatewayError("INVALID_ARGUMENT", "Invalid document source scope")
        if page_range is not None and (type(page_range) is not list or len(page_range) != 2
                or any(type(page) is not int or not 1 <= page <= MAX_PAGES for page in page_range)
                or page_range[0] > page_range[1]):
            raise GatewayError("INVALID_ARGUMENT", "Invalid document page scope")
        words = query.casefold().split()
        filters = []
        params = []
        if source_ids:
            sources = sorted(set(source_ids))
            filters.append("c.document_uri IN (" + ",".join("?" for _ in sources) + ")")
            params.extend(sources)
        if page_range:
            filters.append("c.page_number BETWEEN ? AND ?")
            params.extend(page_range)
        tables = ("FROM chunks c JOIN documents d ON d.uri = c.document_uri "
                  "JOIN pages p ON p.document_uri = c.document_uri AND p.page_number = c.page_number ")
        order = "ORDER BY c.document_uri, c.page_number, c.uri"
        with closing(self._connect()) as con, search_snapshot(con, words):
            # Scoped searches should not enumerate an unrelated global posting list.
            if not filters and (candidates := _CHUNK_INDEX.candidates(con, words, params)):
                filters.append("c.uri" + candidates)
            filters.append("cv_matches(c.text)")
            hits = (f"SELECT c.rowid, row_number() OVER ({order}) {tables}WHERE "
                    + " AND ".join(filters))
            fetch = ("SELECT c.uri, c.document_uri, c.page_number, c.section, c.text, "
                     "d.asset_uri, p.text_origin, d.media_type "
                     + tables + "WHERE c.rowid IN ({ids}) " + order)
            rows, total = search_page(con, hits, params, limit, offset, fetch)
            return SearchPage(tuple(ChunkRecord(*row) for row in rows), total, offset + limit < total)
