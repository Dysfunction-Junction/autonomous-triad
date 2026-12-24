"""Parse file paths out of ``diff --git`` headers, including git's C-quoted form."""

# Tags: review, protocol-contract
# Links: triad/verdicts.py, triad/egress.py
# Queries: "how are quoted git diff paths decoded", "what happens to a diff header that cannot be parsed"

from __future__ import annotations

import re
from typing import Optional, Tuple

_PREFIX = "diff --git "
_ESCAPE_RE = re.compile(rb"\\([0-7]{3}|.)", re.DOTALL)
_SIMPLE_ESCAPES = {b"a": b"\a", b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t", b"v": b"\v"}
_QUOTED = r'"(?:[^"\\]|\\.)*"'
_QUOTED_PAIR_RE = re.compile(rf"({_QUOTED}|[^\"]+?) ({_QUOTED}|[^\"]+)")
# Default a/ b/, plus the pairs git writes with diff.mnemonicPrefix.
_PREFIX_PAIRS = frozenset({"ab", "iw", "ci", "cw", "ow", "wi", "ic", "wc", "wo", "ba"})


def _unescape(match: "re.Match[bytes]") -> bytes:
    token = match.group(1)
    if len(token) == 3:
        return bytes([int(token, 8) & 0xFF])
    return _SIMPLE_ESCAPES.get(token, token)


def unquote_git_path(path: str) -> str:
    """Decode a git C-quoted path. Octal escapes are UTF-8 bytes, not code points."""
    if len(path) < 2 or not (path.startswith('"') and path.endswith('"')):
        return path
    raw = path[1:-1].encode("utf-8", errors="surrogateescape")
    return _ESCAPE_RE.sub(_unescape, raw).decode("utf-8", errors="replace")


def _strip_prefixes(old: str, new: str) -> Tuple[str, str]:
    if old[1:2] == "/" and new[1:2] == "/" and old[0] + new[0] in _PREFIX_PAIRS:
        return old[2:], new[2:]
    return old, new


def parse_diff_git_header(line: str) -> Optional[Tuple[str, str]]:
    """Return ``(old, new)`` repository paths, or None when the header is not understood.

    Callers must treat None as "a file changed and we do not know which one".
    """
    if not line.startswith(_PREFIX):
        return None
    rest = line[len(_PREFIX):].strip()
    if '"' in rest:
        match = _QUOTED_PAIR_RE.fullmatch(rest)
        if match is None:
            return None
        return _strip_prefixes(unquote_git_path(match.group(1)), unquote_git_path(match.group(2)))
    # Without a rename both sides are the same path, so the separator is the middle character.
    middle = len(rest) // 2
    if rest[middle:middle + 1] == " ":
        old, new = _strip_prefixes(rest[:middle], rest[middle + 1:])
        if old and old == new:
            return old, new
    if rest.startswith("a/") and " b/" in rest:
        old, new = rest[2:].split(" b/", 1)
        return (old, new) if old and new else None
    parts = rest.split(" ")
    if len(parts) == 2 and all(parts):
        return _strip_prefixes(parts[0], parts[1])
    return None


__all__ = ["parse_diff_git_header", "unquote_git_path"]
