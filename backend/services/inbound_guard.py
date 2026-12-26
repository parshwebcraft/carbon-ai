"""Unified Inbound WhatsApp Shield (Bot-Loops, [unsupported], Hiring/CV, Vendor Pitches, Brochure Fix).

Runs BEFORE LLM execution to protect AI credits, prevent bot-vs-bot loops,
silence job/resume/vacancy inquiries, and stop cold vendor sales pitches.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, List, Optional, Tuple


_IGNORED_MSG_TYPES = {"unsupported", "reaction", "system", "ephemeral", "sticker", "contacts", "location"}

_EXTERNAL_BOT_PATTERNS = [
    re.compile(r"type\s+any\s+number\s+from\s+\d+\s*[-–to]+\s*\d+\s+to\s+make\s+a\s+selection", re.I),
    re.compile(r"multiple\s+incorrect\s+entries", re.I),
    re.compile(r"entered\s+pincode\s+is\s+not\s+valid", re.I),
    re.compile(r"please\s+enter\s+(?:a\s+valid\s+)?6[\s\-]?digit\s+pincode", re.I),
    re.compile(r"please\s+type\s+\*?claim\s+offer\*?\s+to\s+start\s+again", re.I),
    re.compile(r"i['’]?m\s+sorry,?\s+i\s+didn['’]?t\s+understand\s+that", re.I),
    re.compile(r"\b(?:invalid\s+selection|invalid\s+input|invalid\s+choice|session\s+expired)\b", re.I),
    re.compile(r"\breply\s+with\s+\d\s+(?:to|for)\b", re.I),
    re.compile(r"\bto\s+unsubscribe,?\s+reply\s+(?:stop|unsubscribe)\b", re.I),
]

_RESUME_FILENAME_RE = re.compile(
    r"(?:^|[\s_\-.])(?:resume|cv|curriculum[\s_\-]?vitae|biodata|bio[\s_\-]?data)(?:[\s_\-.]|$)",
    re.I,
)

_HIRING_PATTERNS = [
    re.compile(r"\b(?:vacancy|vaccany|vacancies|vacency|job\s+opening|open\s+position|any\s+opening)\b", re.I),
    re.compile(r"\b(?:looking\s+for\s+(?:a\s+)?(?:job|internship|opportunities|opportunity|role|placement))\b", re.I),
    re.compile(r"\b(?:apply(?:ing)?\s+for\s+(?:the\s+)?(?:post|position|role|job|internship|python|developer|full\s*stack|frontend|backend|ui|ux|ai|ml|data|intern))\b", re.I),
    re.compile(r"\b(?:are\s+you\s+hiring|is\s+there\s+any\s+hiring|hiring\s+for|we\s+are\s+hiring|job\s+application|attached\s+(?:my|is\s+my)\s+(?:resume|cv))\b", re.I),
    re.compile(r"\b(?:my\s+resume|my\s+cv|here\s+is\s+my\s+(?:resume|cv)|pfa\s+(?:my\s+)?(?:resume|cv)|please\s+find\s+attached\s+(?:my\s+)?(?:resume|cv))\b", re.I),
    re.compile(r"\b(?:fresher|immediate\s+joiner|notice\s+period|expected\s+ctc|current\s+ctc|years?\s+of\s+experience\s+in\s+(?:python|react|node|java))\b", re.I),
    re.compile(r"\b(?:koi\s+job|kaam\s+chahiye|naukri|job\s+chahiye|vacancy\s+hai|hiring\s+chal\s+rahi|internship\s+chahiye|resume\s+bhej)\b", re.I),
]

_VENDOR_PITCH_PATTERNS = [
    re.compile(r"\b(?:we\s+(?:offer|provide|deliver|specialize\s+in)\s+(?:bulk\s+(?:sms|whatsapp|email)|seo|digital\s+marketing|lead\s+generation|web\s+development|telecalling|loan|insurance|gst|trademark))\b", re.I),
    re.compile(r"\b(?:grow\s+your\s+business\s+with\s+us|boost\s+your\s+sales\s+with\s+our|promote\s+your\s+brand\s+at\s+our)\b", re.I),
    re.compile(r"\b(?:seeking\s+(?:cash\s+)?sponsorship|sponsor\s+our\s+(?:event|hackathon|fest)|partner\s+with\s+us\s+as\s+(?:a\s+)?sponsor)\b", re.I),
    re.compile(r"\b(?:at\s+(?:very\s+)?(?:lowest|affordable|cheapest)\s+price|heavy\s+discount\s+on\s+our\s+services)\b", re.I),
]

_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.I)


def is_ignored_system_type(msg_type: Optional[str], text: Optional[str]) -> bool:
    """Ignore non-human webhook payload types like [unsupported], [reaction], etc."""
    t = (msg_type or "").lower().strip()
    if t in _IGNORED_MSG_TYPES:
        return True
    cleaned = (text or "").strip().lower()
    if cleaned in ("[unsupported]", "[reaction]", "[system]", "[sticker]"):
        return True
    return False


def is_external_bot_message(text: Optional[str]) -> bool:
    """Detect messages coming from an automated third-party IVR/WhatsApp bot."""
    if not text:
        return False
    return any(p.search(text) for p in _EXTERNAL_BOT_PATTERNS)


def is_job_or_hiring_message(
    text: Optional[str],
    media_filename: Optional[str] = None,
    media_caption: Optional[str] = None,
) -> bool:
    """Detect job seekers, resumes, CVs, internships, or hiring/vacancy inquiries."""
    fname = (media_filename or "").strip()
    if fname and _RESUME_FILENAME_RE.search(fname):
        return True

    combined = " ".join(x for x in (text or "", media_caption or "") if x).strip()
    if not combined:
        return False

    if _RESUME_FILENAME_RE.search(combined) and len(combined) < 120:
        return True

    return any(p.search(combined) for p in _HIRING_PATTERNS)


def is_cold_vendor_pitch(text: Optional[str]) -> bool:
    """Fast rule check for obvious unsolicited vendor sales/sponsorship pitches."""
    if not text:
        return False
    return any(p.search(text) for p in _VENDOR_PITCH_PATTERNS)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def check_loop_or_rate_limit(history: List[Any], inbound_text: str) -> Tuple[bool, str]:
    """Detect repeated-message bot loops or rapid-fire AI ping-pong bursts.

    Returns:
        (should_break, reason)
    """
    if not history:
        return False, ""

    now = datetime.now(timezone.utc)
    recent_in = [
        (getattr(m, "message", "") or "").strip().lower()
        for m in history[-8:]
        if getattr(m, "direction", "") == "in"
    ]
    cur_norm = (inbound_text or "").strip().lower()

    # 1. Exact/near-identical repeated inbound message (e.g., IVR error repeated 2+ times)
    if cur_norm and len(cur_norm) >= 12:
        # history already contains the just-saved inbound message as last item or previous items
        dup_count = sum(1 for txt in recent_in[-4:] if txt == cur_norm)
        if dup_count >= 2:
            return True, f"Repeated automated inbound loop detected ('{cur_norm[:45]}')"

    # 2. Rapid-fire AI auto-reply burst (>= 6 AI auto-replies in last 3 minutes)
    recent_ai_out = 0
    for m in reversed(history[-20:]):
        if getattr(m, "direction", "") == "out" and "[AI AUTO]" in (getattr(m, "message", "") or ""):
            created = getattr(m, "created_at", None)
            if created and (now - _aware(created)).total_seconds() <= 180:
                recent_ai_out += 1
    if recent_ai_out >= 6:
        return True, f"Rapid-fire bot loop safety cap ({recent_ai_out} AI replies in 3 mins)"

    return False, ""


def wants_company_brochure(text: Optional[str]) -> bool:
    """True ONLY when customer genuinely asks for OUR brochure/profile/portfolio (ignores URLs)."""
    if not text:
        return False
    # Strip URLs first so links like https://isha-aanjana-portfolio.onrender.com/ never trigger brochure!
    cleaned = _URL_RE.sub("", text).lower().strip()
    if not cleaned:
        return False
    brochure_keywords = [
        "brochure",
        "company profile",
        "agency profile",
        "services pdf",
        "service list",
        "brochure bhej",
        "profile bhej",
        "your portfolio",
        "share portfolio",
        "send portfolio",
        "portfolio bhej",
        "catalog",
    ]
    return any(bk in cleaned for bk in brochure_keywords)
