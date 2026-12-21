"""Pre-LLM OTP & Verification Code Shield.

Detects OTP / 2FA / security verification codes arriving on WhatsApp Cloud API numbers
so they are NEVER sent to third-party LLM APIs, NEVER replied to by the AI bot,
NEVER leaked in emails/push notifications, and NEVER followed up by drip campaigns.
"""
from __future__ import annotations

import re

# Keywords strongly indicative of automated OTP / 2FA / verification messages
_OTP_KEYWORDS_RE = re.compile(
    r"\b("
    r"otp|one[\s\-]?time\s+pass(?:word|code)|"
    r"verification\s+code|security\s+code|login\s+code|confirmation\s+code|"
    r"auth(?:entication)?\s+code|2fa\s+code|two[\s\-]?factor|passcode|"
    r"instagram\s+code|facebook\s+code|whatsapp\s+code|telegram\s+code|"
    r"google\s+(?:verification\s+)?code|meta\s+(?:verification\s+)?code|"
    r"account\s+verification|verify\s+your\s+(?:account|login|phone|email)"
    r")\b",
    re.IGNORECASE,
)

# Secondary anti-sharing / expiry cues commonly bundled with OTPs
_OTP_CAUTION_RE = re.compile(
    r"(?:"
    r"don['’]?t\s+share|do\s+not\s+share|never\s+share|share\s+(?:it|this)\s+with\s+anyone|"
    r"expires?\s+in\s+\d+\s*(?:min|sec|hour)|valid\s+for\s+\d+\s*(?:min|sec|hour)|"
    r"is\s+your\s+(?:[a-z0-9_]+\s+){0,2}code\b"
    r")",
    re.IGNORECASE,
)

# Matches 4-8 digit numeric codes (or 3-3 hyphenated WhatsApp codes like 123-456 / G-123456)
_CODE_TOKEN_RE = re.compile(
    r"(?<![\d+])(?:\b[A-Z]-)?\d{3}[-\s]?\d{3}\b|\b\d{4,8}\b(?![\d])"
)


def is_otp_or_verification_msg(text: str) -> bool:
    """Return True if text appears to be an automated OTP / 2FA / security code message."""
    if not text or not isinstance(text, str):
        return False

    cleaned = text.strip()
    if not cleaned:
        return False

    has_code_token = bool(_CODE_TOKEN_RE.search(cleaned))
    if not has_code_token:
        return False

    if _OTP_KEYWORDS_RE.search(cleaned):
        return True

    if _OTP_CAUTION_RE.search(cleaned):
        return True

    return False


def redact_sensitive_otp(text: str) -> str:
    """Mask 4-8 digit OTP tokens in sensitive verification messages while keeping context."""
    if not text or not isinstance(text, str):
        return text or ""

    if not is_otp_or_verification_msg(text):
        return text

    return _CODE_TOKEN_RE.sub("[OTP-REDACTED]", text)
