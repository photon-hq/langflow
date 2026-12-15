"""Photon: Send Message component."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from lfx.io import DropdownInput, FileInput, MessageTextInput, MultilineInput, Output
from lfx.schema.data import Data
from photon_api.v2026_07_01.rpc_generated import SendMessageInput

from lfx_photon._base import (
    TEXT_FORMATS,
    PhotonComponent,
    build_email_options,
    call_project_operation_once,
    derive_sub_key,
    extract_file_paths,
    extract_text,
    read_langflow_file,
    resolve_send_target,
    unwrap_secret,
    upload_file_attachment,
)


class PhotonSendMessageComponent(PhotonComponent):
    display_name = "Photon: Send Message"
    description = (
        "Send a text message or text with images through Photon on iMessage, SMS, WhatsApp, "
        "WhatsApp Business, email, or Telegram. Target an existing Space or specify From + To."
    )
    documentation = "https://photon.codes/docs/beta/api-reference/messages/send-a-message"
    name = "PhotonSendMessageComponent"

    inputs = [
        *PhotonComponent.inputs,
        DropdownInput(
            name="space",
            display_name="Space",
            value="",
            options=[],
            combobox=True,
            refresh_button=True,
            input_types=["Message"],
            required=False,
            tool_mode=True,
            info=(
                "Existing Space (conversation) ID (pho_spc_...). Use this for Telegram, group "
                "spaces, or replying inside an existing email thread. Leave empty to use From + To."
            ),
        ),
        DropdownInput(
            name="from_line",
            display_name="From",
            value="",
            options=[],
            combobox=True,
            refresh_button=True,
            required=False,
            tool_mode=True,
            info=(
                "Active project sending line (phone number, email address, or pho_usr_...). "
                "Required with To; optional with Space (auto-resolved from the space when omitted)."
            ),
        ),
        MessageTextInput(
            name="to",
            display_name="To",
            required=False,
            tool_mode=True,
            info=(
                "Recipient phone number (E.164) or email address. Automatically finds or creates "
                "the user and space (email creates a new thread per space). Not supported for Telegram."
            ),
        ),
        DropdownInput(
            name="text_format",
            display_name="Text Format",
            options=TEXT_FORMATS,
            value="plain",
            required=True,
            tool_mode=True,
            info="Message text format: plain, markdown, or html.",
        ),
        MultilineInput(
            name="text",
            display_name="Text",
            required=False,
            tool_mode=True,
            info="Message text in the selected format. Optional when sending images.",
        ),
        FileInput(
            name="images",
            display_name="Images",
            file_types=["jpg", "jpeg", "png", "gif", "webp", "bmp", "heic", "heif", "tiff"],
            input_types=["Message", "Data", "JSON"],
            is_list=True,
            required=False,
            tool_mode=False,
            info=(
                "Optional image files (uploaded in the node or wired from Chat Input / Fetch Attachment). "
                "Flow-authored only; never exposed as an LLM tool argument."
            ),
        ),
        MessageTextInput(
            name="parent_message_id",
            display_name="Reply to Message",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional message ID (pho_msg_...) to reply to.",
        ),
        MessageTextInput(
            name="email_subject",
            display_name="Email Subject",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional subject line for email spaces.",
        ),
        MessageTextInput(
            name="email_to",
            display_name="Email To",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional comma-separated email To recipients (for example 'Alice <a@example.com>').",
        ),
        MessageTextInput(
            name="email_cc",
            display_name="Email CC",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional comma-separated email CC recipients.",
        ),
        MessageTextInput(
            name="email_bcc",
            display_name="Email BCC",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional comma-separated email BCC recipients.",
        ),
        MessageTextInput(
            name="email_reply_to",
            display_name="Email Reply-To",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional comma-separated email Reply-To addresses.",
        ),
        DropdownInput(
            name="telegram_rich_message",
            display_name="Telegram Rich Message",
            options=["default", "true", "false"],
            value="default",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Telegram only: controls telegram.richMessage. Applied only to pure text messages.",
        ),
        DropdownInput(
            name="telegram_send_as",
            display_name="Telegram Send As",
            options=["default", "file"],
            value="default",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Telegram only: set to 'file' to send images as file cards. Applied only to group messages.",
        ),
        MessageTextInput(
            name="idempotency_key",
            display_name="Idempotency Key",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional key to deduplicate retries. A UUID is generated when omitted.",
        ),
    ]

    outputs = [
        Output(display_name="Message", name="message", method="photon_send_message"),
    ]

    async def photon_send_message(self) -> Data:
        api_key = self.require_api_key()
        project_id = await self.require_project_id()

        text = extract_text(getattr(self, "text", None))
        has_text = bool(text.strip())
        image_paths = extract_file_paths(getattr(self, "images", None))
        if not has_text and not image_paths:
            raise ValueError("Text is required unless Images are provided.")

        text_format = unwrap_secret(getattr(self, "text_format", "plain")) or "plain"
        if text_format not in TEXT_FORMATS:
            raise ValueError(f"Unsupported text format {text_format!r}. Choose one of: {', '.join(TEXT_FORMATS)}.")

        key = unwrap_secret(getattr(self, "idempotency_key", "")) or str(uuid4())
        space_id, sender_id, _platform = await resolve_send_target(
            api_key,
            project_id,
            space_value=getattr(self, "space", ""),
            from_value=getattr(self, "from_line", ""),
            to_value=getattr(self, "to", ""),
            idempotency_key=key,
        )

        parts: list[dict[str, Any]] = []
        if has_text:
            parts.append({"type": "text", "format": text_format, "text": text})
        for index, path in enumerate(image_paths):
            file_bytes = await read_langflow_file(path)
            upload_key = derive_sub_key(key, f"attachment.{index}")
            attachment = await upload_file_attachment(
                api_key,
                project_id,
                path=path,
                data=file_bytes,
                idempotency_key=upload_key,
                retry_key=key,
            )
            parts.append({"type": "attachment", "attachmentId": attachment["id"]})

        content: dict[str, Any] = parts[0] if len(parts) == 1 else {"type": "group", "parts": parts}

        body: dict[str, Any] = {
            "spaceId": space_id,
            "senderId": sender_id,
            "content": content,
        }

        parent_message_id = unwrap_secret(getattr(self, "parent_message_id", ""))
        if parent_message_id:
            body["parentMessageId"] = parent_message_id

        email_opts = build_email_options(
            subject=getattr(self, "email_subject", ""),
            to=getattr(self, "email_to", ""),
            cc=getattr(self, "email_cc", ""),
            bcc=getattr(self, "email_bcc", ""),
            reply_to=getattr(self, "email_reply_to", ""),
        )
        if email_opts:
            body["email"] = email_opts

        telegram_opts: dict[str, Any] = {}
        rich_msg = unwrap_secret(getattr(self, "telegram_rich_message", "default")).lower()
        send_as = unwrap_secret(getattr(self, "telegram_send_as", "default")).lower()
        if content["type"] == "text" and rich_msg in {"true", "false"}:
            telegram_opts["richMessage"] = rich_msg == "true"
        if content["type"] in {"group", "attachment"} and send_as == "file":
            telegram_opts["sendAs"] = "file"
        if telegram_opts:
            body["telegram"] = telegram_opts

        sent = await call_project_operation_once(
            api_key,
            project_id,
            "send_message",
            SendMessageInput,
            key=key,
            body=body,
        )
        return Data(data=sent)
