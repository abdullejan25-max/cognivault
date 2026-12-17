"""Private-data-free startup identity, not authenticated build attestation."""
import hashlib
from importlib.metadata import PackageNotFoundError, version
import os
from pathlib import Path
import stat
from uuid import uuid4


def _regular(metadata, directory=False):
    return (not stat.S_ISLNK(metadata.st_mode)
            and not getattr(metadata, 'st_file_attributes', 0) & 0x400
            and (stat.S_ISDIR(metadata.st_mode) if directory else
                 stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1))


def _signature(metadata):
    # Access time may change because this diagnostic itself reads source bytes.
    return (metadata.st_dev, metadata.st_ino, metadata.st_size,
            metadata.st_mtime_ns, metadata.st_ctime_ns)


_RUNTIME_ASSETS = frozenset({
    "workflows/personal_answer.md", "workflows/wrong_answer.md",
    "orchestration/harness_runtime.mjs",
})


def source_fingerprint(root: Path) -> str | None:
    """Original byte-exact Python hash used by existing clients."""
    return _fingerprints(root)[0]


def code_fingerprint(root: Path) -> str | None:
    """Compare Python, workflows and the Harness runtime across LF/CRLF checkouts."""
    return _fingerprints(root)[1]


def _fingerprints(root: Path) -> tuple[str | None, str | None]:
    """One bounded startup scan. Never hash configuration or user data."""
    try:
        if not _regular(root.lstat(), directory=True):
            return None, None
        paths = []
        pending = [(root, 0)]
        entries, directories = 0, 1
        while pending:
            parent, depth = pending.pop()
            with os.scandir(parent) as children:
                for child in children:
                    entries += 1
                    if entries > 1024:
                        return None, None
                    if child.name == '__pycache__':
                        continue
                    # Windows DirEntry metadata can report st_nlink=0. Use
                    # lstat for the real link count and reparse attributes.
                    metadata = Path(child.path).lstat()
                    if stat.S_ISDIR(metadata.st_mode):
                        directories += 1
                        if (directories > 128 or depth >= 8
                                or not _regular(metadata, directory=True)):
                            return None, None
                        pending.append((Path(child.path), depth + 1))
                    elif (child.name.endswith('.py') or
                          Path(child.path).relative_to(root).as_posix() in _RUNTIME_ASSETS):
                        if not _regular(metadata):
                            return None, None
                        paths.append(Path(child.path))
                        if len(paths) > 256:
                            return None, None
                    elif stat.S_ISLNK(metadata.st_mode) or getattr(metadata, 'st_file_attributes', 0) & 0x400:
                        return None, None
        if not paths:
            return None, None
        digest = hashlib.sha256()
        normalized = {}
        total = 0
        for path in sorted(paths):
            before = path.lstat()
            if not _regular(before) or before.st_size > 512 * 1024:
                return None, None
            total += before.st_size
            if total > 8 * 1024 * 1024:
                return None, None
            with path.open('rb') as stream:
                opened = os.fstat(stream.fileno())
                if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != (
                        before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
                    return None, None
                content = stream.read(512 * 1024 + 1)
                after = os.fstat(stream.fileno())
            if (len(content) != before.st_size or _signature(opened) != _signature(after)
                    or _signature(path.lstat()) != _signature(before)):
                return None, None
            name = path.relative_to(root).as_posix().encode('utf-8') + b'\0'
            if path.name.endswith('.py'):
                digest.update(name)
                digest.update(len(content).to_bytes(8, 'big') + content)
            normalized[name] = hashlib.sha256(content.replace(b'\r\n', b'\n')).digest()
        if not any(name.endswith(b'.py\0') for name in normalized):
            return None, None
        portable = hashlib.sha256()
        for name in sorted(normalized):
            portable.update(name + normalized[name])
        return digest.hexdigest(), portable.hexdigest()
    except (OSError, ValueError, RuntimeError):
        return None, None


# Source identity belongs to the retained Python process, not a later Gateway
# construction. In particular health/construction must not rescan disk sources.
_STARTUP_SOURCE_SHA256, _STARTUP_CODE_SHA256 = _fingerprints(Path(__file__).parent)
try:
    _PACKAGE_VERSION = version("cognivault")
except PackageNotFoundError:
    _PACKAGE_VERSION = None


def startup_identity() -> dict:
    return {'instance_id': uuid4().hex,
            'package_version': _PACKAGE_VERSION,
            'startup_code_sha256': _STARTUP_CODE_SHA256,
            'startup_source_sha256': _STARTUP_SOURCE_SHA256}
