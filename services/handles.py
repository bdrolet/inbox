"""One spelling for a phone number, an address, a WhatsApp id or a LinkedIn profile.

Never logs or echoes a handle: the only error is ``ValueError("bad handle")``.
"""

import os
import re

ME = "me"

_LINKEDIN_URL = re.compile(r"linkedin\.com/in/([^/?#\s]+)", re.IGNORECASE)
_WA_PHONE = re.compile(r"(\d+)@s\.whatsapp\.net", re.IGNORECASE)
_WA_LID = re.compile(r"(\d+)@lid", re.IGNORECASE)


def _bad() -> ValueError:
    return ValueError("bad handle")


def _phone(raw: str) -> str:
    s = raw.strip()
    plus = s.startswith("+")
    digits = re.sub(r"\D", "", s)
    if not digits:
        raise _bad()
    if plus:
        return f"tel:+{digits}"
    cc = os.environ.get("INBOX_DEFAULT_COUNTRY_CODE", "1")
    if len(digits) == 10:
        return f"tel:+{cc}{digits}"
    if len(digits) == 10 + len(cc) and digits.startswith(cc):
        return f"tel:+{digits}"
    if len(digits) < 7:
        return f"tel:{digits}"
    return f"tel:+{digits}"


def normalize(raw: str) -> str:
    s = raw.strip()
    if not s:
        raise _bad()
    low = s.lower()
    if low.startswith("tel:"):
        return _phone(s[4:])
    if low.startswith("mailto:"):
        rest = s[7:].strip().lower()
        if not rest:
            raise _bad()
        return f"mailto:{rest}"
    if low.startswith("linkedin:"):
        rest = s[9:].strip().lower()
        if not rest:
            raise _bad()
        return f"linkedin:{rest}"
    if low.startswith("whatsapp:"):
        rest = s[9:].strip().lower()
        if not rest:
            raise _bad()
        return f"whatsapp:{rest}"
    if low == ME:
        return ME
    m = _LINKEDIN_URL.search(s)
    if m:
        return f"linkedin:{m.group(1).lower()}"
    m = _WA_PHONE.fullmatch(s)
    if m:
        return _phone(m.group(1))
    m = _WA_LID.fullmatch(s)
    if m:
        return f"whatsapp:{m.group(1)}"
    if "@" in s:
        return f"mailto:{low}"
    return _phone(s)


def normalize_many(raw: list[str]) -> list[str]:
    return list(dict.fromkeys(normalize(r) for r in raw))
