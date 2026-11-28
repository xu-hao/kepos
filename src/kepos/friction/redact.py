"""Sanitize untrusted text: strip terminal control sequences and redact secrets and identities."""

from __future__ import annotations

import re

REDACTED = "<redacted>"
MAX_INPUT = 4000

ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f  ​-‏‪-‮⁦-⁩]")

# Every pattern here runs on untrusted text, so each may only begin at a token boundary:
# an unanchored ``[...]+x`` would retry from every character and take quadratic time.
SECRET_NAME = re.compile(
    r"(?i)password|passwd|passphrase|(?<![a-z])pass(?![a-z])|secret|token|api[_-]?key|access[_-]?key|"
    r"private[_-]?key|credential|cookie"
)
# An identifier followed by an assignment, or a command-line flag followed by its operand.
LABEL = re.compile(
    r"(?<![A-Za-z0-9_.-])(?:(?P<flag>--?[A-Za-z0-9][A-Za-z0-9_.-]*)(?:\s+|=)|"
    r"(?P<name>[A-Za-z0-9_.-]+)[\"']?\s*(?:=>|=|:)\s*)"
)
VALUE = re.compile(r"\"[^\"]*\"|'[^']*'|[^\s'\",;&|)}\]]+")

# Ordered: structured formats first so generic rules cannot leave fragments behind.
TOKEN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.DOTALL),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{16,}"),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{12,}"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}"),
    re.compile(r"\bnpm_[A-Za-z0-9]{30,}"),
    re.compile(r"\bpypi-[A-Za-z0-9_-]{30,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}"),
)

# Each keeps group 1 (the label) and replaces the rest of the match.
LABELLED_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\b((?:authorization|proxy-authorization|x-api-key)\s*[:=]\s*(?:(?:bearer|basic|token)\s+)?)"
               r"[^\s'\",;]+"),
    re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{12,}"),
    re.compile(r"(\bcurl\b[^|;&\n]{0,200}?\s(?:-u|--user)\s+)\S+"),
)

URL_CREDENTIALS = re.compile(r"(?<![a-z0-9+.-])([a-z][a-z0-9+.-]{0,30}://)[^/\s'\"@]+@", re.IGNORECASE)
EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,8}\.[A-Za-z]{2,24}\b")
HOME_DIR = re.compile(r"(?<![\w.])/(?:home|Users)/[^/\s'\":]+")
OPAQUE = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+_-]{32,}={0,2}(?![A-Za-z0-9+/_-])")


def _opaque(match: re.Match[str]) -> str:
    """Redact long mixed-case alphanumeric blobs; keep hashes, UUIDs, and identifiers."""

    value = match.group(0)
    mixed = any(c.islower() for c in value) and any(c.isupper() for c in value) and any(c.isdigit() for c in value)
    return REDACTED if mixed and max(map(len, re.split(r"[_+-]", value))) >= 20 else value


def clean(text: str) -> str:
    """Remove ANSI escapes and control characters, collapsing all whitespace to single spaces."""

    return " ".join(CONTROL.sub(" ", ANSI.sub("", text)).split())


def _redact_assignments(text: str) -> str:
    """Redact the value after any identifier or flag whose name says it is a secret."""

    kept: list[str] = []
    done = 0
    for label in LABEL.finditer(text):
        if label.start() < done or not SECRET_NAME.search(label["flag"] or label["name"]):
            continue
        value = VALUE.match(text, label.end())
        if value:
            kept += [text[done : label.end()], REDACTED]
            done = value.end()
    return "".join(kept) + text[done:]


def redact(text: str) -> str:
    """Replace credential-shaped substrings, e-mail addresses, and home directory names."""

    for pattern in TOKEN_PATTERNS:
        text = pattern.sub(REDACTED, text)
    text = URL_CREDENTIALS.sub(rf"\1{REDACTED}@", text)
    for pattern in LABELLED_PATTERNS:
        text = pattern.sub(lambda m: m.group(1) + REDACTED, text)
    text = _redact_assignments(text)
    text = EMAIL.sub("<email>", text)
    text = OPAQUE.sub(_opaque, text)
    return HOME_DIR.sub("~", text)


def safe_text(text: str, limit: int = 160) -> str:
    """Return a bounded, single-line, redacted rendering of untrusted ``text``.

    Redaction runs before truncation so a cut can never expose part of a secret.
    """

    bounded = redact(clean(redact(text[:MAX_INPUT])))
    return bounded if len(bounded) <= limit else bounded[: limit - 1] + "…"
