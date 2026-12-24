"""Last-mile cloud disclosure controls. No network or credential loading here."""

# Tags: egress, protocol-contract
# Links: triad/advisor_manager.py, triad/nous_bridge.py
# Queries: "what is stripped before a cloud call", "which secrets never leave the machine", "what does the redaction cover"

import fnmatch
import os
import re
from pathlib import Path

try:
    from triad.diff_paths import parse_diff_git_header, unquote_git_path
except ImportError:
    from diff_paths import parse_diff_git_header, unquote_git_path  # type: ignore

DEFAULT_IGNORES = ("eval/", "*.jsonl", "*.db", "*.sqlite*", ".env*", "secrets/")
_REDACTED = "[REDACTED]"


def ignore_patterns(root=None):
    patterns = list(DEFAULT_IGNORES)
    path = Path(root or Path.cwd()) / ".triadignore"
    if path.is_file():
        patterns.extend(
            line.strip()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        )
    return patterns


def ignored_path(path, patterns):
    path = path.replace("\\", "/").lstrip("/")
    if path.startswith(("a/", "b/")):
        path = path[2:]
    for pattern in patterns:
        pattern = pattern.replace("\\", "/").lstrip("/")
        if pattern.endswith("/"):
            if pattern.rstrip("/") in path.split("/") or path.startswith(pattern):
                return True
        elif fnmatch.fnmatchcase(path, pattern) or fnmatch.fnmatchcase(path.rsplit("/", 1)[-1], pattern):
            return True
    return False


def _is_ignored_git_block(block, patterns):
    if not block.startswith("diff --git "):
        return False
    header = block.splitlines()[0]
    parsed = parse_diff_git_header(header)
    if parsed is None:
        return True  # Unknown path: do not send it. The coverage manifest reports it as omitted.
    raw_paths = re.findall(r"^(?:--- |\+\+\+ |rename from |rename to )(.+)$", block, re.MULTILINE)
    paths = [unquote_git_path(path.split("\t", 1)[0].strip()) for path in raw_paths]
    paths.extend(parsed)
    paths.extend(token for path in (header[len("diff --git ") :], *parsed) for token in path.split())
    return any(ignored_path(path, patterns) for path in paths)


def _is_ignored_unified_section(section, patterns):
    if not section.startswith("--- "):
        return False
    paths = [unquote_git_path(line[4:].split("\t", 1)[0].strip()) for line in section.splitlines()[:2]]
    return any(ignored_path(path, patterns) for path in paths)


def filter_diff(text, root=None):
    """Remove complete git diff sections, including renamed source/destination paths."""
    patterns = ignore_patterns(root)
    blocks = re.split(r"(?=^diff --git )", text, flags=re.MULTILINE)
    result = []
    for block in blocks:
        if _is_ignored_git_block(block, patterns):
            continue
        # Provider callers may supply standard unified diffs without git's
        # extended header. Apply the same exclusions before accepting hunks.
        unified = re.split(r"(?=^--- [^\n]+\n\+\+\+ )", block, flags=re.MULTILINE)
        result.extend(section for section in unified if not _is_ignored_unified_section(section, patterns))
    return "".join(result)


_SECRET_FIELD = re.compile(
    r"(?:api[_-]?key|(?:access|refresh)[_-]?token|token|secret|password|authorization)",
    re.IGNORECASE,
)
_ASSIGNMENT_SEPARATOR = re.compile(r'''\s*(?:["']\s*)?[:=]\s*''')
_SECRET_VALUE = re.compile(r'''(?:"[^"]*"|'[^']*'|[^\s`,;}]+)''')


def _redact_assignments(text):
    fragments = []
    previous_end = 0
    for field in _SECRET_FIELD.finditer(text):
        if field.start() < previous_end:
            continue
        separator = _ASSIGNMENT_SEPARATOR.match(text, field.end())
        if separator is None:
            continue
        value = _SECRET_VALUE.match(text, separator.end())
        if value is not None:
            fragments.extend((text[previous_end:separator.end()], _REDACTED))
            previous_end = value.end()
    fragments.append(text[previous_end:])
    return "".join(fragments)


def _redact_email_token(match):
    token = match[0]
    addresses = token.split("@")
    for user, remainder in zip(addresses, addresses[1:]):
        domain = re.match(r"[A-Za-z0-9.-]+", remainder)
        if not user or not domain:
            continue
        host, dot, suffix = domain[0].rstrip(".").rpartition(".")
        if host and dot and re.match(r"[A-Za-z]{2}", suffix):
            return "[EMAIL]" + token[len(token.rstrip(".")):]
    return token


def redact(text):
    text = re.sub(
        r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----.*?-----END (?:[A-Z ]+ )?PRIVATE KEY-----",
        "[REDACTED PRIVATE KEY]",
        text,
        flags=re.S,
    )
    text = re.sub(r"\bBearer\s+[^\s\"'`,;]+", "Bearer [REDACTED]", text, flags=re.I)
    text = _redact_assignments(text)
    text = re.sub(r"\b(?:sk-|ghp_|github_pat_)[A-Za-z0-9_-]+", _REDACTED, text)
    text = re.sub(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b", _REDACTED, text)
    text = re.sub(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", _REDACTED, text)
    text = re.sub(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~@-]+", _redact_email_token, text)
    text = re.sub(
        r"(?<!\w)\+?\d[\d ().-]{5,}\d(?!\w)",
        lambda m: "[PHONE]" if 7 <= sum(c.isdigit() for c in m[0]) <= 15 else m[0],
        text,
    )
    # Also remove configured secrets wherever they appear without a field label.
    for key, value in os.environ.items():
        if re.search(r"(?:TOKEN|SECRET|PASSWORD|API_KEY)$", key) and len(value) >= 8:
            text = text.replace(value, _REDACTED)
    return text


def sanitize_egress(text, root=None):
    return redact(filter_diff(text or "", root))


def memory_query_allowed(text):
    """Mem0 recall remains enabled, but security findings never enter cloud memory."""
    return not re.search(
        r"security|finding|vulnerabilit|credential|secret|bearer|api[_ -]?key|"
        r"\b(?:CWE|CVE)[-_ ]?\d|\b(?:XSS|SQLi|RCE|CSRF|SSRF)\b|exploit|"
        r"injection|path traversal|auth(?:entication|orization)?[ -]bypass|"
        r"privilege escalation|private key|password",
        text,
        re.I,
    )
