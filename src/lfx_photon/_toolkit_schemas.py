"""Flat Pydantic tool schemas, background preset constants, and model-facing error hints
for Photon: Toolkit.

Lives outside ``components/photon/`` so lfx's extension loader only registers real components.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

PlatformLiteral = Literal["imessage", "sms", "whatsapp", "whatsapp_business", "email", "telegram"]
CreatablePlatformLiteral = Literal["imessage", "sms", "whatsapp", "whatsapp_business", "email"]
TextFormatLiteral = Literal["plain", "markdown", "html"]
DirectionLiteral = Literal["received", "sent"]
SortOrderLiteral = Literal["asc", "desc"]
TimestampOrderByLiteral = Literal["created_at", "updated_at"]
SpaceOrderByLiteral = Literal["created_at", "updated_at", "last_message_created_at"]

SPACE_BACKGROUND_PRESETS: tuple[str, ...] = (
    "skyDusk",
    "skyHaze",
    "skySunset",
    "skyClear",
    "skySunrise",
    "skyDawn",
    "waterLight",
    "waterDark",
    "auroraGreen",
    "auroraPurple",
    "auroraPink",
    "colorMango",
    "colorIce",
    "colorPlum",
    "colorDeepSea",
    "colorGreenApple",
    "colorCherry",
    "colorBubblegum",
    "colorTangerine",
    "colorMagenta",
    "colorLime",
    "colorSilver",
    "colorCarbon",
    "colorStone",
)

BackgroundPresetLiteral = Literal[
    "skyDusk",
    "skyHaze",
    "skySunset",
    "skyClear",
    "skySunrise",
    "skyDawn",
    "waterLight",
    "waterDark",
    "auroraGreen",
    "auroraPurple",
    "auroraPink",
    "colorMango",
    "colorIce",
    "colorPlum",
    "colorDeepSea",
    "colorGreenApple",
    "colorCherry",
    "colorBubblegum",
    "colorTangerine",
    "colorMagenta",
    "colorLime",
    "colorSilver",
    "colorCarbon",
    "colorStone",
    "none",
]

NON_RETRYABLE_ERROR_HINTS: dict[str, str] = {
    "SHARED_LINE_INBOUND_REQUIRED": (
        "Do not retry. On a shared line, the recipient must message the line first before you can reply. "
        "Inform the user."
    ),
    "OPERATION_UNAVAILABLE": (
        "Do not retry. This platform does not support this operation (for example, Telegram does not allow "
        "creating users or spaces proactively; wait for the user to message first and use their existing space_id)."
    ),
    "UNSUPPORTED_CONTENT": (
        "Do not retry with the same content type. This channel does not support that content; send plain text instead."
    ),
    "SPACE_REQUIRES_OWNED_AGENT": (
        "Do not retry creating this space on a shared line. Wait for an inbound message or call list_spaces "
        "to find an existing conversation."
    ),
    "SMS_CAMPAIGN_NOT_ELIGIBLE": (
        "Do not retry. SMS sending requires an approved 10DLC campaign on this Photon project. Inform the user."
    ),
}

DEFAULT_READ_TOOLS: tuple[str, ...] = ("list_messages", "get_message", "list_spaces")
DEFAULT_WRITE_TOOLS: tuple[str, ...] = ("send_message", "create_or_get_user", "create_or_get_space")
DEFAULT_TOOLS: tuple[str, ...] = (
    "send_message",
    "list_messages",
    "get_message",
    "list_spaces",
    "create_or_get_user",
    "create_or_get_space",
)

OPTIONAL_READ_TOOLS: tuple[str, ...] = (
    "get_space",
    "list_users",
    "get_user",
    "list_attachments",
    "get_attachment",
    "count_messages",
    "count_spaces",
    "count_users",
)

OPTIONAL_WRITE_TOOLS: tuple[str, ...] = (
    "edit_message",
    "delete_message",
    "mark_message_read",
    "set_space_typing",
    "share_contact_profile",
    "set_chat_background",
)

READ_TOOLS: tuple[str, ...] = DEFAULT_READ_TOOLS + OPTIONAL_READ_TOOLS
WRITE_TOOLS: tuple[str, ...] = DEFAULT_WRITE_TOOLS + OPTIONAL_WRITE_TOOLS
ALL_TOOLS: tuple[str, ...] = DEFAULT_TOOLS + OPTIONAL_READ_TOOLS + OPTIONAL_WRITE_TOOLS


class SendMessageArgs(BaseModel):
    space_id: str = Field(description="Existing Space ID (pho_spc_...) to send the message to.")
    text: str = Field(description="Text body to send.")
    format: TextFormatLiteral = Field(default="plain", description="Text format: plain, markdown, or html.")
    parent_message_id: str | None = Field(default=None, description="Optional message ID (pho_msg_...) to reply to.")
    sender_id: str | None = Field(
        default=None,
        description=(
            "Optional sending agent user ID (pho_usr_...). Omit to use the configured Default From or space agent."
        ),
    )
    email_subject: str | None = Field(default=None, description="Optional email subject line (email spaces only).")
    email_to: str | None = Field(default=None, description="Optional comma-separated email To recipients.")
    email_cc: str | None = Field(default=None, description="Optional comma-separated email CC recipients.")
    email_bcc: str | None = Field(default=None, description="Optional comma-separated email BCC recipients.")
    email_reply_to: str | None = Field(default=None, description="Optional comma-separated email Reply-To addresses.")
    telegram_rich_message: bool | None = Field(
        default=None, description="Optional Telegram richMessage toggle (Telegram pure text only)."
    )
    idempotency_key: str | None = Field(
        default=None,
        description=(
            "Optional idempotencyKey returned by an earlier ambiguous send failure. "
            "Reuse it only when retrying that exact same message."
        ),
    )


class ListMessagesArgs(BaseModel):
    space_id: str | None = Field(default=None, description="Optional Space ID (pho_spc_...) to list messages from.")
    perspective_user_id: str | None = Field(
        default=None, description="Optional user ID (pho_usr_...) defining message direction perspective."
    )
    resource_id: str | None = Field(
        default=None, description="Optional resource ID. Allows combining space_id with platform/time filters."
    )
    platform: PlatformLiteral | None = Field(
        default=None, description="Optional platform filter (not allowed in user-perspective mode)."
    )
    direction: DirectionLiteral | None = Field(default=None, description="Filter by received or sent.")
    exclude_content_types: str | None = Field(
        default=None, description="Comma-separated content types to exclude (requires resource_id)."
    )
    created_since: str | None = Field(default=None, description="ISO 8601 lower bound on creation time.")
    created_before: str | None = Field(default=None, description="ISO 8601 upper bound on creation time.")
    updated_since: str | None = Field(default=None, description="ISO 8601 lower bound on update time.")
    updated_before: str | None = Field(default=None, description="ISO 8601 upper bound on update time.")
    order: SortOrderLiteral | None = Field(default=None, description="Sort order: desc or asc.")
    order_by: TimestampOrderByLiteral | None = Field(
        default=None, description="Sort field: created_at or updated_at (user-perspective supports created_at only)."
    )
    page_size: int | None = Field(default=None, ge=1, le=200, description="Items per page (1–200).")
    page_token: str | None = Field(default=None, description="nextPageToken from a previous call.")
    include_control_messages: bool = Field(
        default=False,
        description="Include message.read and space.typing.update control records when True (excluded by default).",
    )


class GetMessageArgs(BaseModel):
    message_id: str = Field(description="Message ID (pho_msg_...) to inspect.")


class ListSpacesArgs(BaseModel):
    platform: PlatformLiteral | None = Field(default=None, description="Filter spaces by platform.")
    participant_handle: str | None = Field(default=None, description="Filter by participant phone, email, or username.")
    participant_id: str | None = Field(default=None, description="Filter by participant user ID (pho_usr_...).")
    message_direction: DirectionLiteral | None = Field(
        default=None, description="Filter by message activity direction."
    )
    message_resource_id: str | None = Field(default=None, description="Optional resource ID for message filters.")
    message_exclude_content_types: str | None = Field(
        default=None, description="Optional comma-separated content types excluded from message filters."
    )
    message_created_since: str | None = Field(default=None, description="ISO 8601 lower bound on message activity.")
    message_created_before: str | None = Field(default=None, description="ISO 8601 upper bound on message activity.")
    created_since: str | None = Field(default=None, description="ISO 8601 lower bound on space creation.")
    created_before: str | None = Field(default=None, description="ISO 8601 upper bound on space creation.")
    updated_since: str | None = Field(default=None, description="ISO 8601 lower bound on space update.")
    updated_before: str | None = Field(default=None, description="ISO 8601 upper bound on space update.")
    order: SortOrderLiteral | None = Field(default=None, description="Sort order: desc or asc.")
    order_by: SpaceOrderByLiteral | None = Field(
        default=None, description="Sort field: updated_at, created_at, or last_message_created_at."
    )
    page_size: int | None = Field(default=None, ge=1, le=100, description="Spaces per page (1–100).")
    page_token: str | None = Field(default=None, description="nextPageToken from a previous call.")


class CreateOrGetUserArgs(BaseModel):
    platform: CreatablePlatformLiteral = Field(
        description=(
            "Platform for the contact (imessage, sms, whatsapp, whatsapp_business, email; Telegram unsupported)."
        )
    )
    handle: str = Field(description="Phone number in E.164 format (+14155550100) or email address.")


class CreateOrGetSpaceArgs(BaseModel):
    platform: CreatablePlatformLiteral = Field(
        description="Conversation platform matching all participants (Telegram unsupported)."
    )
    participant_ids: list[str] = Field(
        min_length=1,
        description="Participant user IDs (pho_usr_...). The project's own line is added automatically if omitted.",
    )
    sender_id: str | None = Field(
        default=None, description="Optional sending agent user ID (pho_usr_...) to include in the space."
    )
    idempotency_key: str | None = Field(
        default=None,
        description=(
            "Optional idempotencyKey returned by an earlier ambiguous create_or_get_space failure. "
            "Reuse it only when retrying that exact same space creation."
        ),
    )


class GetSpaceArgs(BaseModel):
    space_id: str = Field(description="Space ID (pho_spc_...) to fetch.")
    include_participants: bool = Field(
        default=False,
        description="When True, also resolves up to 50 participant user profiles via getUser.",
    )


class ListUsersArgs(BaseModel):
    platform: PlatformLiteral | None = Field(default=None, description="Filter users by platform.")
    message_direction: DirectionLiteral | None = Field(
        default=None, description="Filter by message activity direction."
    )
    message_resource_id: str | None = Field(default=None, description="Optional resource ID for message filters.")
    message_exclude_content_types: str | None = Field(
        default=None, description="Optional comma-separated content types excluded from message filters."
    )
    message_created_since: str | None = Field(default=None, description="ISO 8601 lower bound on message activity.")
    message_created_before: str | None = Field(default=None, description="ISO 8601 upper bound on message activity.")
    created_since: str | None = Field(default=None, description="ISO 8601 lower bound on user creation.")
    created_before: str | None = Field(default=None, description="ISO 8601 upper bound on user creation.")
    updated_since: str | None = Field(default=None, description="ISO 8601 lower bound on user update.")
    updated_before: str | None = Field(default=None, description="ISO 8601 upper bound on user update.")
    order: SortOrderLiteral | None = Field(default=None, description="Sort order: desc or asc.")
    order_by: TimestampOrderByLiteral | None = Field(default=None, description="Sort field: created_at or updated_at.")
    page_size: int | None = Field(default=None, ge=1, le=100, description="Users per page (1–100).")
    page_token: str | None = Field(default=None, description="nextPageToken from a previous call.")


class GetUserArgs(BaseModel):
    user_id: str = Field(description="User ID (pho_usr_...) to fetch.")


class ListAttachmentsArgs(BaseModel):
    created_since: str | None = Field(default=None, description="ISO 8601 lower bound on creation time.")
    created_before: str | None = Field(default=None, description="ISO 8601 upper bound on creation time.")
    updated_since: str | None = Field(default=None, description="ISO 8601 lower bound on update time.")
    updated_before: str | None = Field(default=None, description="ISO 8601 upper bound on update time.")
    order: SortOrderLiteral | None = Field(default=None, description="Sort order: desc or asc.")
    order_by: TimestampOrderByLiteral | None = Field(default=None, description="Sort field: created_at or updated_at.")
    page_size: int | None = Field(default=None, ge=1, le=100, description="Attachments per page (1–100).")
    page_token: str | None = Field(default=None, description="nextPageToken from a previous call.")


class GetAttachmentArgs(BaseModel):
    attachment_id: str = Field(description="Attachment ID (pho_att_...) to inspect metadata for (does not download).")


class CountMessagesArgs(BaseModel):
    space_id: str | None = Field(
        default=None,
        description=(
            "Optional Space ID (pho_spc_...). Without resource_id, uses user-perspective mode "
            "(cannot combine with platform or time bounds)."
        ),
    )
    perspective_user_id: str | None = Field(
        default=None,
        description=(
            "Optional perspective user ID (pho_usr_...). Cannot combine with resource_id, platform, or time bounds."
        ),
    )
    resource_id: str | None = Field(
        default=None,
        description="Optional platform resource ID. Required when combining space_id with platform or time bounds.",
    )
    platform: PlatformLiteral | None = Field(
        default=None, description="Optional platform filter (not allowed in user-perspective mode)."
    )
    direction: DirectionLiteral | None = Field(default=None, description="Filter by received or sent.")
    exclude_content_types: str | None = Field(
        default=None, description="Comma-separated content types to exclude (requires resource_id)."
    )
    created_since: str | None = Field(
        default=None, description="ISO 8601 lower bound on creation time (not allowed in user-perspective mode)."
    )
    created_before: str | None = Field(
        default=None, description="ISO 8601 upper bound on creation time (not allowed in user-perspective mode)."
    )
    updated_since: str | None = Field(
        default=None, description="ISO 8601 lower bound on update time (not allowed in user-perspective mode)."
    )
    updated_before: str | None = Field(
        default=None, description="ISO 8601 upper bound on update time (not allowed in user-perspective mode)."
    )
    interval: Literal["day"] | None = Field(default=None, description="Set to 'day' for daily counts.")
    time_zone: str | None = Field(
        default=None, description="IANA time zone for daily buckets (e.g. America/Los_Angeles)."
    )


class CountSpacesArgs(BaseModel):
    platform: PlatformLiteral | None = Field(default=None, description="Filter spaces by platform.")
    participant_handle: str | None = Field(default=None, description="Filter by participant handle.")
    participant_id: str | None = Field(default=None, description="Filter by participant user ID (pho_usr_...).")
    message_direction: DirectionLiteral | None = Field(
        default=None, description="Filter by message activity direction."
    )
    message_resource_id: str | None = Field(default=None, description="Optional resource ID for message filters.")
    message_exclude_content_types: str | None = Field(default=None, description="Optional excluded content types.")
    message_created_since: str | None = Field(default=None, description="ISO 8601 lower bound on message activity.")
    message_created_before: str | None = Field(default=None, description="ISO 8601 upper bound on message activity.")
    created_since: str | None = Field(default=None, description="ISO 8601 lower bound on space creation.")
    created_before: str | None = Field(default=None, description="ISO 8601 upper bound on space creation.")
    updated_since: str | None = Field(default=None, description="ISO 8601 lower bound on space update.")
    updated_before: str | None = Field(default=None, description="ISO 8601 upper bound on space update.")


class CountUsersArgs(BaseModel):
    platform: PlatformLiteral | None = Field(default=None, description="Filter users by platform.")
    message_direction: DirectionLiteral | None = Field(
        default=None, description="Filter by message activity direction."
    )
    message_resource_id: str | None = Field(default=None, description="Optional resource ID for message filters.")
    message_exclude_content_types: str | None = Field(default=None, description="Optional excluded content types.")
    message_created_since: str | None = Field(default=None, description="ISO 8601 lower bound on message activity.")
    message_created_before: str | None = Field(default=None, description="ISO 8601 upper bound on message activity.")
    created_since: str | None = Field(default=None, description="ISO 8601 lower bound on user creation.")
    created_before: str | None = Field(default=None, description="ISO 8601 upper bound on user creation.")
    updated_since: str | None = Field(default=None, description="ISO 8601 lower bound on user update.")
    updated_before: str | None = Field(default=None, description="ISO 8601 upper bound on user update.")


class EditMessageArgs(BaseModel):
    space_id: str = Field(description="Space ID (pho_spc_...) containing the message.")
    parent_message_id: str = Field(description="ID of the previously sent message (pho_msg_...) to edit.")
    text: str = Field(description="Replacement text.")
    format: TextFormatLiteral = Field(default="plain", description="Text format: plain, markdown, or html.")
    sender_id: str | None = Field(default=None, description="Optional sending agent user ID (pho_usr_...).")
    idempotency_key: str | None = Field(
        default=None,
        description="Optional idempotencyKey from an earlier ambiguous edit_message failure to reuse on retry.",
    )


class DeleteMessageArgs(BaseModel):
    space_id: str = Field(description="Space ID (pho_spc_...) containing the message.")
    parent_message_id: str = Field(description="ID of the message (pho_msg_...) to delete or unsend.")
    scope: str | None = Field(default=None, description="Optional delete scope supported by the channel.")
    reason: str | None = Field(default=None, description="Optional delete reason.")
    sender_id: str | None = Field(default=None, description="Optional sending agent user ID (pho_usr_...).")
    idempotency_key: str | None = Field(
        default=None,
        description="Optional idempotencyKey from an earlier ambiguous delete_message failure to reuse on retry.",
    )


class MarkMessageReadArgs(BaseModel):
    message_id: str = Field(description="Inbound message ID (pho_msg_...) to mark as read.")
    idempotency_key: str | None = Field(
        default=None,
        description="Optional idempotencyKey from an earlier ambiguous mark_message_read failure to reuse on retry.",
    )


class SetSpaceTypingArgs(BaseModel):
    space_id: str = Field(description="Space ID (pho_spc_...).")
    typing: bool = Field(default=True, description="True to show typing indicator, False to hide it.")
    sender_id: str | None = Field(default=None, description="Optional sending agent user ID (pho_usr_...).")


class ShareContactProfileArgs(BaseModel):
    space_id: str = Field(description="Space ID (pho_spc_...) to share the sending line's profile with.")
    sender_id: str | None = Field(default=None, description="Optional sending agent user ID (pho_usr_...).")


class SetChatBackgroundArgs(BaseModel):
    space_id: str = Field(description="Space ID (pho_spc_...) whose background to change.")
    preset: BackgroundPresetLiteral | None = Field(
        default=None,
        description="Built-in preset name (for example 'skyDusk', 'auroraGreen', 'colorIce') or 'none' to clear.",
    )
    clear: bool = Field(default=False, description="Set True to clear the chat background.")
    sender_id: str | None = Field(default=None, description="Optional sending agent user ID (pho_usr_...).")
    idempotency_key: str | None = Field(
        default=None,
        description="Optional idempotencyKey from an earlier ambiguous set_chat_background failure to reuse on retry.",
    )
