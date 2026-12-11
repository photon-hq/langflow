"""Photon: Message Received component (bot-flow only; Tool Mode disabled)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from lfx.custom import Component
from lfx.io import BoolInput, HandleInput, MessageTextInput, MultiselectInput, Output
from lfx.schema.data import Data
from lfx.schema.message import Message
from lfx.utils.constants import MESSAGE_SENDER_NAME_USER, MESSAGE_SENDER_USER

from lfx_photon._base import PLATFORMS
from lfx_photon._memory import store_deduplicated_message

CONTROL_CONTENT_TYPES: frozenset[str] = frozenset({"message.read", "space.typing.update"})

CONTENT_TYPES: list[str] = [
    "text",
    "group",
    "attachment",
    "voice",
    "reaction",
    "poll",
    "poll.vote",
    "poll.update",
    "message.update",
    "message.delete",
    "space.participants.update",
    "space.background.update",
    "space.profile.share",
]


def _parse_event_dict(raw: Any) -> dict[str, Any] | None:
    """Extract the Photon webhook JSON dict from a Data, Message, dict, or JSON string."""
    if isinstance(raw, Message):
        if isinstance(raw.data, Mapping) and ("type" in raw.data or "payload" in raw.data):
            raw = Data(data=dict(raw.data))
        elif raw.text:
            raw = raw.text
    if isinstance(raw, Data):
        if isinstance(raw.data, Mapping):
            data = dict(raw.data)
            if "type" in data:
                return data
            if isinstance(data.get("payload"), Mapping):
                return dict(data["payload"])
            if isinstance(data.get("payload"), str):
                raw = data["payload"]
            else:
                return data
        else:
            return None
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return None
        return dict(parsed) if isinstance(parsed, Mapping) else None
    return None


def extract_message_text(content: Mapping[str, Any]) -> str:
    """Extract text from a Photon ``text`` or ``group`` message content object."""
    content_type = content.get("type")
    if content_type == "text":
        raw_text = content.get("text")
        return raw_text if isinstance(raw_text, str) else ""
    if content_type == "group":
        parts = content.get("parts")
        if not isinstance(parts, list):
            return ""
        chunks: list[str] = []
        for part in parts:
            if isinstance(part, Mapping) and part.get("type") == "text":
                part_text = part.get("text")
                if isinstance(part_text, str) and part_text:
                    chunks.append(part_text)
        return "\n".join(chunks)
    return ""


class PhotonMessageReceivedComponent(Component):
    """Parse and filter Photon ``message.received`` webhooks and persist per-space user turns."""

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)  # type: ignore[no-untyped-call]

    display_name = "Photon: Message Received"
    description = (
        "Parse a Photon message.received payload from Langflow's Webhook component, apply explicit "
        "filters, isolate conversation memory per Space, and deduplicate webhook redeliveries."
    )
    documentation = "https://photon.codes/docs/beta/message-delivery/webhook"
    icon = "MessageCircle"
    name = "PhotonMessageReceivedComponent"

    inputs = [
        HandleInput(
            name="event",
            display_name="Webhook Payload",
            input_types=["Data", "JSON", "Message"],
            required=True,
            info="Output of Langflow's Webhook component receiving Photon message.received events.",
        ),
        MultiselectInput(
            name="platforms",
            display_name="Platforms",
            options=PLATFORMS,
            value=[],
            required=False,
            info="Only pass messages from these platforms. Leave empty to allow all platforms.",
        ),
        MultiselectInput(
            name="content_types",
            display_name="Content Types",
            options=CONTENT_TYPES,
            value=[],
            required=False,
            info="Only pass messages with these Photon content types. Leave empty for all non-control types.",
        ),
        BoolInput(
            name="ignore_agent_messages",
            display_name="Ignore Agent Messages",
            value=True,
            advanced=True,
            required=False,
            info=(
                "Skip messages sent by agents/bots (sentBy.kind == 'agent') to prevent reply loops. "
                "Self-sent messages (sentBy.id == receivedBy.id) are always skipped even when False."
            ),
        ),
        MessageTextInput(
            name="text_contains",
            display_name="Text Contains",
            required=False,
            info="Only pass messages whose extracted text contains this substring (case-insensitive).",
        ),
        MessageTextInput(
            name="text_regex",
            display_name="Text Regex",
            required=False,
            info="Only pass messages whose extracted text matches this regular expression.",
        ),
    ]

    outputs = [
        Output(
            display_name="Message",
            name="message",
            method="photon_message_received",
            group_outputs=True,
        ),
        Output(
            display_name="Text",
            name="text",
            method="photon_received_text",
            group_outputs=True,
        ),
    ]

    def _stop_all_branches(self, reason: str) -> None:
        self.status = reason
        if self._vertex is not None:
            self.graph.exclude_branch_conditionally(self._vertex.id)

    def _stop_text_branch(self, reason: str) -> None:
        self.status = reason
        if self._vertex is not None:
            self.graph.exclude_branch_conditionally(self._vertex.id, output_name="text")

    def _evaluate_event(self) -> tuple[dict[str, Any] | None, str | None]:
        """Validate and filter the incoming webhook payload, returning ``(message, skip_reason)``."""
        event = _parse_event_dict(getattr(self, "event", None))
        if event is None or "type" not in event:
            return None, "Skipped: webhook payload is not a valid Photon event."

        event_type = event.get("type")
        if event_type != "message.received":
            return None, f"Skipped: event type {event_type!r} is not 'message.received'."

        data_obj = event.get("data")
        message = data_obj.get("object") if isinstance(data_obj, Mapping) else None
        if not isinstance(message, Mapping):
            return None, "Skipped: malformed message.received payload (missing data.object)."

        message_id = message.get("id")
        space = message.get("space")
        space_id = space.get("id") if isinstance(space, Mapping) else None
        if not isinstance(message_id, str) or not message_id.strip():
            return None, "Skipped: malformed message.received payload (missing message id)."
        if not isinstance(space_id, str) or not space_id.strip():
            return None, "Skipped: malformed message.received payload (missing space.id)."

        status = message.get("status")
        if status != "received":
            return None, f"Skipped: message status {status!r} is not 'received'."

        content = message.get("content")
        content_type = content.get("type") if isinstance(content, Mapping) else None
        if not isinstance(content, Mapping) or not isinstance(content_type, str) or not content_type:
            return None, "Skipped: malformed message.received payload (missing content.type)."

        if content_type in CONTROL_CONTENT_TYPES:
            return None, f"Skipped: control record ({content_type})."

        raw_sent_by = message.get("sentBy")
        sent_by: Mapping[str, Any] = raw_sent_by if isinstance(raw_sent_by, Mapping) else {}
        raw_received_by = message.get("receivedBy")
        received_by: Mapping[str, Any] = raw_received_by if isinstance(raw_received_by, Mapping) else {}
        sent_by_id = sent_by.get("id")
        received_by_id = received_by.get("id")
        if (
            isinstance(sent_by_id, str)
            and sent_by_id
            and isinstance(received_by_id, str)
            and received_by_id
            and sent_by_id == received_by_id
        ):
            return None, "Skipped: self-sent message."

        ignore_agents = bool(getattr(self, "ignore_agent_messages", True))
        if ignore_agents and sent_by.get("kind") == "agent":
            return None, "Skipped: agent message ignored."

        platforms = [p for p in (getattr(self, "platforms", None) or []) if isinstance(p, str) and p]
        msg_platform = message.get("platform")
        if platforms and msg_platform not in platforms:
            return None, f"Skipped: platform {msg_platform!r} is not in Platforms filter."

        allowed_content_types = [c for c in (getattr(self, "content_types", None) or []) if isinstance(c, str) and c]
        if allowed_content_types and content_type not in allowed_content_types:
            return None, f"Skipped: content type {content_type!r} is not in Content Types filter."

        extracted_text = extract_message_text(content)
        text_contains = str(getattr(self, "text_contains", "") or "").strip()
        if text_contains and text_contains.lower() not in extracted_text.lower():
            return None, f"Skipped: text does not contain {text_contains!r}."

        text_regex = str(getattr(self, "text_regex", "") or "").strip()
        if text_regex:
            try:
                matched = re.search(text_regex, extracted_text) is not None
            except re.error as err:
                raise ValueError(f"Invalid Text Regex pattern: {err}") from None
            if not matched:
                return None, f"Skipped: text does not match regex {text_regex!r}."

        result = dict(message)
        raw_msg_project_id = result.get("projectId")
        if not isinstance(raw_msg_project_id, str) or not raw_msg_project_id.strip():
            raw_data_project_id = data_obj.get("projectId") if isinstance(data_obj, Mapping) else None
            if isinstance(raw_data_project_id, str) and raw_data_project_id.strip():
                result["projectId"] = raw_data_project_id.strip()

        return result, None

    def _get_passing_message(self) -> dict[str, Any] | None:
        message, reason = self._evaluate_event()
        if reason is not None or message is None:
            self._stop_all_branches(reason or "Skipped.")
            return None
        space_id = str(message["space"]["id"])
        if self._vertex is not None:
            self.graph.session_id = space_id
        return message

    async def photon_message_received(self) -> Data:
        message = self._get_passing_message()
        if message is None:
            return Data(data={})
        return Data(data=message)

    async def photon_received_text(self) -> Message:
        message = self._get_passing_message()
        if message is None:
            return Message(text="")

        space_id = str(message["space"]["id"])
        received_by = message.get("receivedBy")
        if not isinstance(received_by, Mapping) or not str(received_by.get("id") or "").strip():
            self._stop_text_branch("Skipped Text output: received message is missing receivedBy.")
            return Message(text="", session_id=space_id)

        content = message["content"]
        extracted_text = extract_message_text(content)
        if not extracted_text:
            content_type = content.get("type", "unknown")
            self._stop_text_branch(f"Skipped Text output: {content_type} message has no text.")
            return Message(text="", session_id=space_id)

        raw_sent_by = message.get("sentBy")
        sent_by: Mapping[str, Any] = raw_sent_by if isinstance(raw_sent_by, Mapping) else {}
        raw_handle = sent_by.get("handle")
        sender_name = (
            raw_handle.strip() if isinstance(raw_handle, str) and raw_handle.strip() else MESSAGE_SENDER_NAME_USER
        )
        message_id = str(message["id"])
        graph = self.graph if self._vertex is not None else None

        stored, _created = await store_deduplicated_message(
            graph=graph,
            text=extracted_text,
            session_id=space_id,
            sender=MESSAGE_SENDER_USER,
            sender_name=sender_name,
            session_metadata={"photon_message_id": message_id, "photon_role": "inbound"},
            photon_role="inbound",
            photon_message_id=message_id,
        )
        return stored
