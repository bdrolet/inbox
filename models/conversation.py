from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

Channel = Literal["email", "imessage", "whatsapp", "linkedin"]
StoredChannel = Literal["imessage", "whatsapp", "linkedin"]
AgentState = Literal["ok", "paused", "down"]
SenderStateName = Literal["ok", "paused", "down", "silent"]
SenderReason = Literal[
    "sending off",
    "ceiling",
    "no Full Disk Access",
    "no Automation permission",
    "Messages not responding",
    "bridge down",
    "auth_required",
    "browser_unavailable",
    "rate_limited",
    "browser_busy",
    "account paused",
    "no heartbeat",
    "graph sign-in failing",
]
Direction = Literal["in", "out"]
MessageKind = Literal["text", "reaction", "system"]
ConversationKind = Literal["direct", "group"]


class IMessageDetails(BaseModel):
    model_config = ConfigDict(extra="ignore")
    service: Literal["iMessage", "SMS", "RCS"] | None = None
    delivered_at: AwareDatetime | None = None
    read_at: AwareDatetime | None = None
    edited: bool = False


class WhatsAppDetails(BaseModel):
    model_config = ConfigDict(extra="ignore")


class LinkedInDetails(BaseModel):
    model_config = ConfigDict(extra="ignore")
    subject: str | None = None


class EmailDetails(BaseModel):
    model_config = ConfigDict(extra="ignore")
    subject: str = ""
    to: list[str] = []
    cc: list[str] = []
    mailbox: str = "me"
    category: str | None = None
    importance: str | None = None
    is_meeting_message: bool = False
    web_link: str | None = None
    graph_message_id: str
    graph_conversation_id: str | None = None
    partial: bool = False


class MessageBase(BaseModel):
    id: str
    conversation_id: str | None
    direction: Direction
    sender: str
    text: str
    occurred_at: AwareDatetime
    external_id: str
    kind: MessageKind
    has_attachments: bool
    send_id: str | None = None


class IMessageMessage(MessageBase):
    channel: Literal["imessage"]
    imessage: IMessageDetails


class WhatsAppMessage(MessageBase):
    channel: Literal["whatsapp"]
    whatsapp: WhatsAppDetails


class LinkedInMessage(MessageBase):
    channel: Literal["linkedin"]
    linkedin: LinkedInDetails


class EmailMessage(MessageBase):
    channel: Literal["email"]
    email: EmailDetails


MessageOut = Annotated[
    IMessageMessage | WhatsAppMessage | LinkedInMessage | EmailMessage,
    Field(discriminator="channel"),
]


class ConversationOut(BaseModel):
    id: str
    channel: Channel
    kind: ConversationKind
    name: str | None
    participants: list[str]
    last_message_at: AwareDatetime | None
    message_count: int


DETAILS: dict[str, type[BaseModel]] = {
    "imessage": IMessageDetails,
    "whatsapp": WhatsAppDetails,
    "linkedin": LinkedInDetails,
}
