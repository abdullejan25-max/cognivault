"""Shared presentation boundary for untrusted source text."""
import re
import unicodedata


PATH_REDACTION = "[local path redacted]"
_ABSOLUTE_PATH_START = re.compile(
    r"(?:[A-Za-z]:[\\/](?![\\/])|(?<![\w:/\\])//(?=[^/\s])|\\\\|"
    r"\\(?=(?:Users|Documents|ProgramData|Program Files|Windows)[\\/])|"
    r"(?<![\w:/\\])/(?!/))"
)
_PATH_TERMINATORS = frozenset("!?\r\n<>[]{}()\"'")
_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
_MATH_ATOM = rf"(?:{_NUMBER}|[A-Za-z])[₀₁₂₃₄₅₆₇₈₉ₐₑₒₓₔₕₖₗₘₙₚₛₜ⁰¹²³⁴⁵⁶⁷⁸⁹]*"
_MATH_TOKEN = re.compile(_MATH_ATOM + r"|[+\-−×*()\[\]]")
_DIVIDEND = re.compile(rf"(?:^|=)[ \t]*({_NUMBER})[ \t]+\Z", re.MULTILINE)
_ASSIGNMENT = re.compile(rf"(?:^|\s){_MATH_ATOM}[ \t]*=[ \t]*\Z")
_FINAL_DIVISOR = re.compile(rf"{_NUMBER}(?=[ \t]*。?[ \t]*\r?$)", re.MULTILINE)
_DIVISION_RESULT = re.compile(
    rf"/[ \t]+{_NUMBER}[ \t]*=[ \t]*{_NUMBER}(?:[ \t]+m/s²?)?[ \t]*\r?$", re.MULTILINE
)


def _math_group_boundary(value: str, start: int, step: int) -> int | None:
    opening = {"(": ")", "[": "]"} if step == 1 else {")": "(", "]": "["}
    closing = set(opening.values())
    stack = []
    for index in range(start, min(len(value), start + 256) if step == 1 else max(-1, start - 256), step):
        char = value[index]
        if char in opening:
            stack.append(opening[char])
            if len(stack) > 2:
                return None
        elif char in closing:
            if not stack or stack.pop() != char:
                return None
            if not stack:
                return index
    return None


def _is_bounded_math_operand(value: str) -> bool:
    """At most two grouping levels; numbers/single letters, never words or paths."""
    if len(value) > 256:
        return False
    tokens = []
    offset = 0
    while offset < len(value):
        if value[offset] in " \t":
            offset += 1
            continue
        token = _MATH_TOKEN.match(value, offset)
        if token is None:
            return False
        tokens.append(token.group())
        offset = token.end()
    position = 0

    def atom(depth):
        nonlocal position
        if position < len(tokens) and tokens[position] in {"+", "-", "−"}:
            position += 1
        if position >= len(tokens):
            return False
        token = tokens[position]
        position += 1
        if token in {"(", "["}:
            if depth >= 2 or not expression(depth + 1) or position >= len(tokens) \
                    or tokens[position] != ({"(": ")", "[": "]"}[token]):
                return False
            position += 1
            return True
        return re.fullmatch(_MATH_ATOM, token) is not None

    def product(depth):
        nonlocal position
        start = position
        if not atom(depth):
            return False
        # Numeric coefficients may precede a letter/group; a single ASCII
        # letter may precede only a group, never another letter (a word).
        if position == start + 1 and position < len(tokens) and (
                tokens[start][0].isdigit() and (tokens[position][0].isalpha() or tokens[position] in {"(", "["})
                or re.fullmatch(r"[A-Za-z]", tokens[start]) and tokens[position] in {"(", "["}):
            if not atom(depth):
                return False
        while position < len(tokens) and tokens[position] in {"×", "*"}:
            position += 1
            if not atom(depth):
                return False
        return True

    def expression(depth):
        nonlocal position
        if not product(depth):
            return False
        while position < len(tokens) and tokens[position] in {"+", "-", "−"}:
            position += 1
            if not product(depth):
                return False
        return True

    return expression(0) and position == len(tokens)


def _math_division_start(value: str, division: int) -> int | None:
    """Recognize a numeric equation or a grouped arithmetic ratio."""
    left_end = division - 1
    while left_end >= 0 and value[left_end] in " \t":
        left_end -= 1
    if left_end >= 0 and value[left_end].isdigit():
        # A bare number alone is ambiguous. Require a spaced slash, an explicit
        # numeric result and no trailing filename, path segment or prose.
        left_number = _DIVIDEND.search(value, max(0, division - 256), division)
        if left_number and _DIVISION_RESULT.match(value, division):
            return left_number.start(1)
        return None
    if left_end < 0 or value[left_end] not in ")]":
        return None
    start = _math_group_boundary(value, left_end, -1)
    if start is None:
        return None
    if start > 0 and value[start - 1].isascii() and value[start - 1].isalpha():
        start -= 1
    while start > 0 and value[start - 1] in "0123456789.":
        start -= 1
    if start > 0 and (value[start - 1] in ":/\\_" or value[start - 1].isascii() and value[start - 1].isalnum()):
        return None
    right_start = division + 1
    while right_start < len(value) and value[right_start] in " \t":
        right_start += 1
    if right_start >= len(value):
        return None
    if value[right_start] in "([":
        right_end = _math_group_boundary(value, right_start, 1)
        if right_end is None:
            return None
        end = right_end + 1
    else:
        scalar = re.match(rf"{_NUMBER}(?=[ \t]*=)", value[right_start:])
        # A grouped calculation can also end the equation. Require an explicit
        # assignment before the group and only punctuation or whitespace after it.
        if scalar is None and _ASSIGNMENT.search(value, max(0, start - 256), start):
            scalar = _FINAL_DIVISOR.match(value[right_start:])
        if scalar is None:
            return None
        end = right_start + scalar.end()
    if end < len(value) and (value[end] in "./\\_" or value[end].isascii() and value[end].isalnum()):
        return None
    left = value[start:left_end + 1]
    right = value[right_start:end]
    if not any(operator in left + right for operator in "+-−×*") \
            or not _is_bounded_math_operand(left) or not _is_bounded_math_operand(right):
        return None
    return start


def _redact_local_paths(value: str) -> str:
    """Consume complete absolute-path tokens, including spaces and extensionless names.

    Spaces are part of the path unless followed by an explicit prose connector
    or a URL. Unquoted free text is otherwise ambiguous.
    """
    pieces = []
    position = 0
    path_seen = False
    while match := _ABSOLUTE_PATH_START.search(value, position):
        ratio_start = _math_division_start(value, match.start()) if match.group() == "/" else None
        if not path_seen and match.group() == "/" and ratio_start is not None:
            pieces.append(value[position:match.end()])
            position = match.end()
            continue
        pieces.append(value[position:match.start()])
        end = match.end()
        while end < len(value):
            char = value[end]
            if char.isspace():
                following = value[end:].lstrip()
                if following.startswith(("https://", "http://")) \
                        or re.match(r"(?:and|or|then|but)\s+", following, flags=re.IGNORECASE):
                    break
            if char in ",;" and (end + 1 == len(value) or value[end + 1].isspace()):
                break
            if char in _PATH_TERMINATORS or (char == "." and
                                               (end + 1 == len(value) or value[end + 1].isspace())):
                break
            end += 1
        pieces.append(PATH_REDACTION)
        position = end
        # Never reinterpret the suffix of an already detected path as math,
        # even when parentheses/spaces/prose-looking words occur in its name.
        path_seen = True
    pieces.append(value[position:])
    return "".join(pieces)


def clean_text(value: str) -> str:
    return " ".join("".join(" " if unicodedata.category(char).startswith("C") else char for char in value).split())
