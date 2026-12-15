"""Photon: Send Attachment component."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from lfx.io import BoolInput, DropdownInput, FileInput, MessageTextInput, MultilineInput, Output
from lfx.schema.data import Data
from photon_api.v2026_07_01.rpc_generated import SendMessageInput

from lfx_photon._base import (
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


class PhotonSendAttachmentComponent(PhotonComponent):
    display_name = "Photon: Send Attachment"
    description = (
        "Upload and send a file or voice message through Photon to an existing Space or From + To. "
        "Photon enforces per-channel media type and file size limits."
    )
    documentation = "https://photon.codes/docs/beta/api-reference/messages/send-a-message"
    name = "PhotonSendAttachmentComponent"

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
                "the user and space. Not supported for Telegram."
            ),
        ),
        FileInput(
            name="file",
            display_name="File",
            file_types=[
                "png",
                "jpg",
                "jpeg",
                "gif",
                "webp",
                "bmp",
                "heic",
                "heif",
                "tiff",
                "pdf",
                "txt",
                "csv",
                "json",
                "md",
                "doc",
                "docx",
                "xls",
                "xlsx",
                "ppt",
                "pptx",
                "zip",
                "mp3",
                "wav",
                "ogg",
                "oga",
                "m4a",
                "aac",
                "opus",
                "flac",
                "mp4",
                "mov",
                "webm",
                "avi",
                "vcf",
                "ics",
            ],
            input_types=["Message", "Data"],
            required=True,
            tool_mode=False,
            info=(
                "File to upload and send (uploaded in the node or wired from Fetch Attachment). "
                "Flow-authored only; never exposed as an LLM tool argument."
            ),
        ),
        BoolInput(
            name="send_as_voice",
            display_name="Send as Voice Message",
            value=False,
            required=False,
            tool_mode=True,
            info="Send the uploaded audio file as a native voice message (omits Telegram caption and sendAs).",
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
            info="Optional comma-separated email To recipients.",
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
        MultilineInput(
            name="caption",
            display_name="Caption",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional caption (Telegram only). Omitted when sending as a voice message.",
        ),
        DropdownInput(
            name="telegram_send_as",
            display_name="Telegram Send As",
            options=["default", "file"],
            value="default",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Telegram only: set to 'file' to send as a file card. Omitted for voice messages.",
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
        Output(display_name="Message", name="message", method="photon_send_attachment"),
    ]

    async def photon_send_attachment(self) -> Data:
        api_key = self.require_api_key()
        project_id = await self.require_project_id()

        paths = extract_file_paths(getattr(self, "file", None))
        if not paths:
            raise ValueError("A file is required.")
        if len(paths) > 1:
            raise ValueError("Send Attachment accepts one file at a time.")
        file_path = paths[0]
        file_bytes = await read_langflow_file(file_path)

        key = unwrap_secret(getattr(self, "idempotency_key", "")) or str(uuid4())
        space_id, sender_id, _platform = await resolve_send_target(
            api_key,
            project_id,
            space_value=getattr(self, "space", ""),
            from_value=getattr(self, "from_line", ""),
            to_value=getattr(self, "to", ""),
            idempotency_key=key,
        )

        upload_key = derive_sub_key(key, "attachment")
        attachment = await upload_file_attachment(
            api_key,
            project_id,
            path=file_path,
            data=file_bytes,
            idempotency_key=upload_key,
            retry_key=key,
        )

        is_voice = bool(getattr(self, "send_as_voice", False))
        content: dict[str, Any]
        if is_voice:
            content = {"type": "voice", "attachmentId": attachment["id"]}
        else:
            content = {"type": "attachment", "attachmentId": attachment["id"]}
            caption = extract_text(getattr(self, "caption", None))
            if caption.strip():
                content["metadata"] = {"caption": {"format": "plain", "text": caption}}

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

        send_as = unwrap_secret(getattr(self, "telegram_send_as", "default")).lower()
        if not is_voice and send_as == "file":
            body["telegram"] = {"sendAs": "file"}

        sent = await call_project_operation_once(
            api_key,
            project_id,
            "send_message",
            SendMessageInput,
            key=key,
            body=body,
        )
        return Data(data=sent)
