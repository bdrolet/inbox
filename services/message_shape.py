from models.conversation import (
    DETAILS,
    ConversationOut,
    EmailDetails,
    EmailMessage,
    IMessageMessage,
    LinkedInMessage,
    WhatsAppMessage,
)
from services import message_ids


def _s(value: object) -> str | None:
    return None if value is None else str(value)


def stored_message(row: dict) -> IMessageMessage | WhatsAppMessage | LinkedInMessage:
    channel = row["channel"]
    details = DETAILS[channel].model_validate(row.get("details") or {})
    data = {
        "id": str(row["id"]),
        "conversation_id": _s(row["conversation_id"]),
        "channel": channel,
        "direction": row["direction"],
        "sender": row["sender"],
        "text": row["text"],
        "occurred_at": row["occurred_at"],
        "external_id": row["external_id"],
        "kind": row["kind"],
        "has_attachments": row["has_attachments"],
        "send_id": _s(row.get("send_id")),
        channel: details,
    }
    if channel == "imessage":
        return IMessageMessage.model_validate(data)
    if channel == "whatsapp":
        return WhatsAppMessage.model_validate(data)
    return LinkedInMessage.model_validate(data)


def conversation(row: dict) -> ConversationOut:
    return ConversationOut(
        id=str(row["id"]),
        channel=row["channel"],
        kind=row["kind"],
        name=row["name"],
        participants=list(row["participants"] or []),
        last_message_at=row["last_message_at"],
        message_count=row["message_count"],
    )


def classified_email(row: dict) -> EmailMessage:
    return EmailMessage(
        id=message_ids.encode_email_id(row["external_id"]),
        conversation_id=None,
        channel="email",
        direction="in",
        sender=f"mailto:{row['sender'].lower()}",
        text=row["body"] or "",
        occurred_at=row["received_at"],
        external_id=row["external_id"],
        kind="text",
        has_attachments=False,
        email=EmailDetails(
            subject=row["subject"] or "",
            category=row.get("category"),
            importance=row.get("importance"),
            graph_message_id=row["external_id"],
            partial=True,
        ),
    )
