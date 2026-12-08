"""Redelivery-safe per-space Langflow session memory helpers shared by Message Received and Reply."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from lfx.memory import aget_messages, astore_message
from lfx.memory.flow_context import coerce_flow_id, resolve_message_owner_id
from lfx.schema.message import Message

DEDUP_HISTORY_LIMIT = 50


def resolve_memory_scope(graph: Any) -> tuple[UUID | None, UUID | None]:
    """Return ``(flow_id, user_id)`` scoped identically to Langflow's Component._store_message."""
    if graph is None:
        return None, None
    flow_id = coerce_flow_id(getattr(graph, "flow_id", None))
    user_id = resolve_message_owner_id(graph)
    return flow_id, user_id


async def find_stored_photon_message(
    *,
    session_id: str,
    sender: str,
    flow_id: UUID | None,
    user_id: UUID | None,
    photon_role: str,
    photon_message_id: str | None = None,
    photon_reply_to_message_id: str | None = None,
    limit: int = DEDUP_HISTORY_LIMIT,
) -> Message | None:
    """Find an already-persisted Langflow message matching Photon deduplication metadata."""
    recent = await aget_messages(
        session_id=session_id,
        sender=sender,
        flow_id=flow_id,
        user_id=user_id,
        order_by="timestamp",
        order="DESC",
        limit=limit,
    )
    for item in recent or ():
        if not isinstance(item, Message):
            continue
        meta = getattr(item, "session_metadata", None)
        if not isinstance(meta, Mapping):
            continue
        if meta.get("photon_role") != photon_role:
            continue
        if photon_reply_to_message_id and meta.get("photon_reply_to_message_id") == photon_reply_to_message_id:
            return item
        if photon_message_id and meta.get("photon_message_id") == photon_message_id:
            return item
    return None


async def store_deduplicated_message(
    *,
    graph: Any,
    text: str,
    session_id: str,
    sender: str,
    sender_name: str,
    session_metadata: dict[str, Any],
    photon_role: str,
    photon_message_id: str | None = None,
    photon_reply_to_message_id: str | None = None,
) -> tuple[Message, bool]:
    """Persist a message once per Photon key, returning ``(message, was_stored_now)``.

    Explicitly populates ``session_id``, ``sender``, and non-empty ``sender_name`` so both
    ``langflow.memory`` (``MessageTable.from_message``) and ``lfx.memory.stubs`` succeed, and
    avoids ``Component._ensure_message_required_fields`` coercing ``pho_spc_...`` as a UUID.
    """
    flow_id, user_id = resolve_memory_scope(graph)
    existing = await find_stored_photon_message(
        session_id=session_id,
        sender=sender,
        flow_id=flow_id,
        user_id=user_id,
        photon_role=photon_role,
        photon_message_id=photon_message_id,
        photon_reply_to_message_id=photon_reply_to_message_id,
    )
    if existing is not None:
        return existing, False

    message = Message(
        text=text,
        sender=sender,
        sender_name=sender_name,
        session_id=session_id,
        session_metadata=dict(session_metadata),
    )
    stored = await astore_message(message, flow_id=flow_id, user_id=user_id)
    if stored:
        return stored[0], True
    return message, True
