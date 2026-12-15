"""Bounded reads of explicitly authorized, relative files."""
import os
from pathlib import Path, PurePosixPath, PureWindowsPath

from ..contracts import GatewayError
from .documents import _opened_file_path, _path_has_reparse_point, _stream_signature


def read_verified_file(configured_root: Path, relative_path: str, *,
                      max_bytes: int, source: str, action: str,
                      resolve_handle=_opened_file_path, single_link: bool = False) -> tuple[bytes, str]:
    """Read only a verified, unchanged file below the configured inbox."""
    if type(relative_path) is not str or not 1 <= len(relative_path) <= 500 \
            or "\x00" in relative_path or any(ord(char) < 32 for char in relative_path):
        raise GatewayError("INVALID_ARGUMENT", f"Invalid {source.lower()} source")
    windows_path = PureWindowsPath(relative_path)
    posix_path = PurePosixPath(relative_path)
    parts = windows_path.parts
    if windows_path.anchor or posix_path.is_absolute() \
            or not parts or any(part in {"", ".", ".."} or ":" in part for part in parts):
        raise GatewayError("INVALID_ARGUMENT", f"Invalid {source.lower()} source")
    root = Path(configured_root)
    candidate = root.joinpath(*parts)
    try:
        if _path_has_reparse_point(root) or _path_has_reparse_point(candidate):
            raise GatewayError("OUTSIDE_ALLOWLIST", f"{source} source is outside the allowed root")
        canonical_root = root.resolve(strict=True)
        canonical_file = candidate.resolve(strict=True)
        if not canonical_file.is_relative_to(canonical_root) or not canonical_file.is_file():
            raise GatewayError("OUTSIDE_ALLOWLIST", f"{source} source is outside the allowed root")
        with canonical_file.open("rb") as stream:
            opened_path = resolve_handle(stream)
            if opened_path is None:
                raise GatewayError("STORAGE_UNAVAILABLE", f"{source} source cannot be verified")
            try:
                opened_path = opened_path.resolve(strict=True)
            except (OSError, RuntimeError):
                raise GatewayError("OUTSIDE_ALLOWLIST", f"{source} source is outside the allowed root") from None
            if opened_path != canonical_file or not opened_path.is_relative_to(canonical_root) \
                    or (single_link and os.fstat(stream.fileno()).st_nlink != 1):
                raise GatewayError("OUTSIDE_ALLOWLIST", f"{source} source is outside the allowed root")
            before = _stream_signature(stream)
            size = before[2]
            if size <= 0 or size > max_bytes:
                raise GatewayError("PAYLOAD_TOO_LARGE", f"{source} source exceeds size limit")
            content = stream.read(max_bytes + 1)
            if len(content) != size or len(content) > max_bytes \
                    or _stream_signature(stream) != before:
                raise GatewayError("CONFLICT", f"{source} source changed during {action}")
    except GatewayError:
        raise
    except (OSError, RuntimeError, ValueError):
        raise GatewayError("RESOURCE_NOT_FOUND", f"{source} source was not found") from None
    return content, canonical_file.stem
