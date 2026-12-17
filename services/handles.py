"""One spelling for a phone number, an address, a WhatsApp id or a LinkedIn profile.

Never logs or echoes a handle: the only error is ``ValueError("bad handle")``.
"""

import os
import re

ME = "me"

_LINKEDIN_URL = re.compile(r"linkedin\.com/in/([^/?#\s]+)", re.IGNORECASE)
_WA_PHONE = re.compile(r"\+?(\d+)(?::\d+)?@s\.whatsapp\.net", re.IGNORECASE)
_WA_LID = re.compile(r"(\d+)(?::\d+)?@lid", re.IGNORECASE)
# An address written with a display name: `Dana Okafor <dana@example.com>`.
_ANGLE = re.compile(r"[^<>]*<([^<>]*)>")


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


def _mailto(s: str) -> str:
    """`mailto:<address>`, keeping only the address inside angle brackets when
    a display name is written with it."""
    m = _ANGLE.fullmatch(s.strip())
    address = (m.group(1) if m else s).strip().lower()
    if "@" not in address or any(c.isspace() for c in address):
        raise _bad()
    return f"mailto:{address}"


def _jid(s: str) -> str | None:
    m = _WA_PHONE.fullmatch(s)
    if m:
        return _phone(m.group(1))
    m = _WA_LID.fullmatch(s)
    if m:
        return f"whatsapp:{m.group(1)}"
    return None


def _linkedin(s: str) -> str | None:
    m = _LINKEDIN_URL.search(s)
    if m:
        return f"linkedin:{m.group(1).lower()}"
    return None


def normalize(raw: str) -> str:
    s = raw.strip()
    low = s.lower()
    if low.startswith("tel:"):
        return _phone(s[4:])
    if low.startswith("mailto:"):
        return _mailto(s[7:])
    if low.startswith("linkedin:"):
        rest = s[9:].strip()
        found = _linkedin(rest)
        if found:
            return found
        slug = rest.strip("/ \t\n").lower()
        if not slug or "/" in slug or any(c.isspace() for c in slug):
            raise _bad()
        return f"linkedin:{slug}"
    if low.startswith("whatsapp:"):
        rest = s[9:].strip()
        found = _jid(rest)
        if found:
            return found
        digits = rest.lstrip("+")
        if not digits.isdigit():
            raise _bad()
        return f"whatsapp:{digits}"
    if low == ME:
        return ME
    found = _linkedin(s) or _jid(s)
    if found:
        return found
    if "@" in s:
        return _mailto(s)
    return _phone(s)


def normalize_many(raw: list[str]) -> list[str]:
    return list(dict.fromkeys(normalize(r) for r in raw))
