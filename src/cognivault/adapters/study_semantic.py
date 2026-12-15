"""Local hybrid retrieval for an explicit, bounded list of Study notes."""
from hashlib import sha256
import math
from pathlib import Path, PureWindowsPath
import re
from threading import Lock
from time import monotonic

from ..chinese_study import conflicting_concept, missing_question_target
from ..contracts import BackendStudyHit, GatewayError
from ..learning_retrieval import study_queries
from ..study_conditions import QuestionConditions
from ._verified_files import read_verified_file


MODEL_REVISION = "75c43b069aac4d136ba6bc1122f995fedcfd2781"
MODEL_FILES = {
    "model_quantized.onnx": (24010842, "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc"),
    "tokenizer.json": (439125, "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26"),
}
_MIN_COSINE = 0.68
_LEAD_MIN = 0.50
_LEAD_MARGIN = 0.08
_MAX_CHUNKS = 1024
_DEADLINE = 45


def _unavailable():
    return GatewayError("STUDY_UNAVAILABLE", "Local Study search is unavailable")


def _model_file(directory: Path, name: str) -> bytes:
    size, digest = MODEL_FILES[name]
    with (directory / name).open("rb") as stream:
        data = stream.read(size + 1)
    if len(data) != size or sha256(data).hexdigest() != digest:
        raise _unavailable()
    return data


class BgeEncoder:
    """Import optional packages lazily. Load only the pinned local bytes."""

    def __init__(self, directory: Path):
        weights = _model_file(directory, "model_quantized.onnx")
        vocabulary = _model_file(directory, "tokenizer.json")
        from tokenizers import Tokenizer
        import onnxruntime as ort

        self.tokenizer = Tokenizer.from_buffer(vocabulary)
        self.tokenizer.enable_truncation(max_length=512)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(weights, sess_options=options, providers=["CPUExecutionProvider"])

    def encode(self, text: str):
        import numpy as np

        tokens = self.tokenizer.encode(text)
        inputs = {name: np.asarray([values], dtype=np.int64) for name, values in (
            ("input_ids", tokens.ids), ("token_type_ids", tokens.type_ids),
            ("attention_mask", tokens.attention_mask))}
        cls = self.session.run(["last_hidden_state"], inputs)[0][0, 0]
        norm = float(np.linalg.norm(cls))
        if not math.isfinite(norm) or norm <= 0:
            raise _unavailable()
        return cls / norm


def _allowed(name):
    return (type(name) is str and 1 <= len(name) <= 500
            and not re.search(r'[\x00-\x1f\\:*?"<>|]', name)
            and name.lower().endswith((".md", ".txt"))
            and all(part and part == part.rstrip(" .") and not PureWindowsPath(part).is_reserved()
                    for part in name.split("/")))


def _chunks(text):
    # Preserve text around paragraph boundaries, including terms at a cut.
    for start in range(0, len(text), 300):
        chunk = text[start:start + 360].strip()
        if chunk:
            yield chunk
        if start + 360 >= len(text):
            break


def _contains_term(text: str, term: str) -> bool:
    """Match English words at letter boundaries, including beside Chinese text."""
    if term not in text:
        return False
    left = r"(?<![a-z])" if "a" <= term[:1] <= "z" else ""
    right = r"(?![a-z])" if "a" <= term[-1:] <= "z" else ""
    return not (left or right) or re.search(left + re.escape(term) + right, text) is not None


class SemanticHits(list):
    """Only normal results are iterable. A weak lead must be handled separately."""

    def __init__(self, hits, *, related=None):
        super().__init__(hits)
        self.related = related


class SemanticStudyBackend:
    name = "local-bge"
    handles_rewrites = True

    def __init__(self, root: Path, model_dir: Path, sources: list[str]):
        if (not root.is_absolute() or not model_dir.is_absolute()
                or type(sources) is not list or not 1 <= len(sources) <= 512
                or not all(_allowed(name) for name in sources)
                or len({name.casefold() for name in sources}) != len(sources)):
            raise ValueError("Invalid semantic Study configuration")
        self.root = root
        self.model_dir = model_dir
        self.sources = tuple(sources)
        self._encoder = None
        self._vectors = {}
        self._lock = Lock()
        self._native_unavailable = False

    def prepare_native_dependencies(self):
        # On Windows a first NumPy import can hang while the SDK is blocked
        # reading stdin. Keep weights, tokenizer and notes lazy and local.
        try:
            import numpy  # noqa: F401
        except (ImportError, OSError):
            self._native_unavailable = True

    def _notes(self):
        remaining = 4 * 1024 * 1024
        for source in self.sources:
            data, title = read_verified_file(
                self.root, source, max_bytes=min(remaining, 1024 * 1024),
                source="Study", action="retrieval", single_link=True)
            remaining -= len(data)
            for chunk in _chunks(data.decode("utf-8-sig")):
                yield source, title, chunk

    def search(self, query, limit):
        deadline = monotonic() + _DEADLINE
        if not self._lock.acquire(timeout=_DEADLINE):
            raise TimeoutError
        try:
            return self._search(query, limit, deadline)
        except GatewayError as exc:
            if exc.code in {"OUTSIDE_ALLOWLIST", "PAYLOAD_TOO_LARGE"}:
                raise
            raise _unavailable() from None
        except TimeoutError:
            raise
        except Exception:
            # Never expose model/runtime paths, a missing file name or query text.
            raise _unavailable() from None
        finally:
            self._lock.release()

    def _search(self, query, limit, deadline):
        if self._native_unavailable:
            raise _unavailable()
        notes = []
        for note in self._notes():
            if monotonic() >= deadline:
                raise TimeoutError
            if len(notes) >= _MAX_CHUNKS:
                raise GatewayError("PAYLOAD_TOO_LARGE", "Study collection exceeds size limits")
            notes.append(note)
        if self._encoder is None:
            self._encoder = BgeEncoder(self.model_dir)
        query_vector = self._encoder.encode(query)
        terms = [variant.casefold().split() for variant in study_queries(query)]
        conditions = QuestionConditions.parse(query)
        current, best = {}, {}
        for source, title, chunk in notes:
            if monotonic() >= deadline:
                raise TimeoutError
            if conflicting_concept(query, chunk) or conditions.conflicts(chunk):
                continue
            # Cache only vectors by exact content. Always reauthorize and reread
            # the configured sources. Never reuse a stale excerpt or file name.
            key = sha256(chunk.encode("utf8")).digest()
            vector = current.get(key, self._vectors.get(key))
            if vector is None:
                vector = self._encoder.encode(chunk)
            current[key] = vector
            score = float(vector @ query_vector)
            folded = chunk.casefold()
            exact = _contains_term(folded, query.casefold())
            lexical = any(words and all(_contains_term(folded, word) for word in words) for words in terms)
            supported = ((lexical or score >= _MIN_COSINE)
                         and not missing_question_target(query, chunk)
                         and not conditions.missing_target(chunk))
            rank = (supported, exact, lexical, score)
            if source not in best or rank > best[source][0]:
                best[source] = (rank, BackendStudyHit(title, chunk, f"study:{source}", source, score))
        if monotonic() >= deadline:
            raise TimeoutError
        self._vectors = current
        ordered = sorted(best.values(), key=lambda item: item[0], reverse=True)
        hits = [hit for rank, hit in ordered[:limit] if rank[0]]
        lead = None
        if not hits and ordered:
            candidate = ordered[0][1]
            if candidate.score >= _LEAD_MIN and (
                    len(ordered) == 1 or candidate.score - ordered[1][1].score >= _LEAD_MARGIN):
                lead = candidate
        return SemanticHits(hits, related=lead)
