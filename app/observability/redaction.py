import re

_SECRET_PATTERNS = (
    re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(r"\bgsk_[A-Za-z0-9_]{10,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{10,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{10,}\b"),
    re.compile(r"\bwhsec_[A-Za-z0-9_]{8,}\b"),
    re.compile(r"\bsk-(?:lf-)?[A-Za-z0-9\-_]{10,}\b"),
)


def redact_secrets(text: str) -> str:
    """Redact API keys, Bearer tokens, and webhook secrets before logging or tracing."""
    redacted = text
    for pattern in _SECRET_PATTERNS:
        redacted = pattern.sub("[REDACTED]", redacted)
    return redacted
