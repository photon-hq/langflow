"""Photon: Reply component (bot-flow only; Tool Mode disabled)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from lfx.io import DropdownInput, HandleInput, MultilineInput, Output
from lfx.schema.data import Data
from lfx.utils.constants import MESSAGE_SENDER_AI, MESSAGE_SENDER_NAME_AI
from photon_api.rpc_generated import SendMessageInput

from lfx_photon._base import (
    TEXT_FORMATS,
    PhotonAPIError,
    PhotonComponent,
    api_key_input,
    call_project_operation_once,
    extract_prefixed_id,
    extract_text,
    resolve_project_id,
    unwrap_secret,
)
from lfx_photon._memory import store_deduplicated_message


def _extract_received_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Data) and isinstance(raw.data, Mapping):
        return dict(raw.data)
    if isinstance(raw, Mapping):
        return dict(raw)
    raise ValueError("Received Message must be a Photon message object from Message Received.")


class PhotonReplyComponent(PhotonComponent):
    display_name = "Photon: Reply"
    description = (
        "Answer a received Photon message in its project and space using the receiving line, "
        "enforcing at-most-once reply delivery and redelivery-safe per-space Langflow conversation memory."
    )
    documentation = "https://photon.codes/docs/beta/api-reference/messages/send-a-message"
    name = "PhotonReplyComponent"

    inputs = [
        api_key_input(),
        HandleInput(
            name="received_message",
            display_name="Received Message",
            input_types=["Data", "JSON"],
            required=True,
            info="The Message output of Photon: Message Received.",
        ),
        DropdownInput(
            name="text_format",
            display_name="Text Format",
            options=TEXT_FORMATS,
            value="plain",
            required=True,
            info="Reply text format: plain, markdown, or html.",
        ),
        MultilineInput(
            name="text",
            display_name="Text",
            required=True,
            info="The reply text, for example an Agent's response. Empty text sends nothing.",
        ),
    ]

    outputs = [
        Output(display_name="Message", name="message", method="photon_reply"),
    ]

    def _stop_downstream(self, reason: str) -> None:
        self.status = reason
        if self._vertex is not None:
            self.graph.exclude_branch_conditionally(self._vertex.id)

    async def photon_reply(self) -> Data:
        reply_text = extract_text(getattr(self, "text", None))
        if not reply_text or not reply_text.strip():
            self._stop_downstream("Nothing sent: the reply text is empty.")
            return Data(data={})

        received = _extract_received_dict(getattr(self, "received_message", None))
        inbound_message_id = str(received.get("id") or "").strip()
        space_obj = received.get("space")
        space_id = str(space_obj.get("id") or "").strip() if isinstance(space_obj, Mapping) else ""
        received_by = received.get("receivedBy")
        sender_id = str(received_by.get("id") or "").strip() if isinstance(received_by, Mapping) else ""

        if not inbound_message_id:
            raise ValueError("Received Message is missing id.")
        if not space_id:
            raise ValueError("Received Message is missing space.id.")
        if not sender_id:
            raise ValueError("Received Message is missing receivedBy.id.")

        raw_project_id = received.get("projectId")
        project_id = (
            extract_prefixed_id(raw_project_id, "pho_prj_")
            if isinstance(raw_project_id, str) and raw_project_id.strip()
            else ""
        )
        if not project_id:
            project_id = await resolve_project_id(self)
        if not project_id:
            raise ValueError("Received Message is missing projectId, and PHOTON_PROJECT_ID is not set.")

        text_format = unwrap_secret(getattr(self, "text_format", "plain")) or "plain"
        if text_format not in TEXT_FORMATS:
            raise ValueError(f"Unsupported text format {text_format!r}. Choose one of: {', '.join(TEXT_FORMATS)}.")

        api_key = self.require_api_key()
        idempotency_key = f"{inbound_message_id}.reply"
        body: dict[str, Any] = {
            "spaceId": space_id,
            "senderId": sender_id,
            "content": {"type": "text", "format": text_format, "text": reply_text},
        }

        try:
            reply = await call_project_operation_once(
                api_key,
                project_id,
                "send_message",
                SendMessageInput,
                key=idempotency_key,
                body=body,
            )
        except PhotonAPIError as error:
            if error.status == 422 and error.code == "IDEMPOTENCY_KEY_REUSED":
                self._stop_downstream("Skipped: this message was already replied to.")
                return Data(data={})
            if error.status == 409 and error.code == "IDEMPOTENCY_REQUEST_IN_PROGRESS":
                raise PhotonAPIError(
                    f"{error} Retry later once the in-flight reply finishes.",
                    status=error.status,
                    code=error.code,
                    detail=error.detail,
                    request_id=error.request_id,
                    headers=error.headers,
                ) from None
            raise

        sent_message_id = str(reply.get("id") or "").strip() or None
        graph = self.graph if self._vertex is not None else None
        await store_deduplicated_message(
            graph=graph,
            text=reply_text,
            session_id=space_id,
            sender=MESSAGE_SENDER_AI,
            sender_name=MESSAGE_SENDER_NAME_AI,
            session_metadata={
                "photon_reply_to_message_id": inbound_message_id,
                "photon_message_id": sent_message_id,
                "photon_role": "reply",
            },
            photon_role="reply",
            photon_message_id=sent_message_id,
            photon_reply_to_message_id=inbound_message_id,
        )
        return Data(data=reply)
