from datetime import datetime, timezone


def make(occurred_at: datetime, id: str) -> str:
    utc = occurred_at.astimezone(timezone.utc)
    return f"{utc.isoformat().removesuffix('+00:00')}Z~{id}"


def parse(value: str) -> tuple[datetime, str | None]:
    time_part, sep, id_part = value.partition("~")
    try:
        when = datetime.fromisoformat(time_part)
    except ValueError as exc:
        raise ValueError("unreadable cursor") from exc
    if when.tzinfo is None:
        raise ValueError("cursor time has no offset")
    return when.astimezone(timezone.utc), (id_part if sep else None)
