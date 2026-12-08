"""Photon: Fetch Attachment component (flow-only; Tool Mode disabled)."""

from __future__ import annotations

import asyncio
import mimetypes
import tempfile
from pathlib import Path

from lfx.io import MessageTextInput, Output
from lfx.schema.data import Data
from lfx.schema.message import Message
from lfx.services.deps import get_storage_service
from photon_api.rpc_generated import DownloadAttachmentInput, GetAttachmentInput

from lfx_photon._base import PhotonComponent, unwrap_secret


def _flow_storage_folder(flow_id: str) -> str:
    """Use lfx's typed flow_storage_scope on lfx>=1.13.3, falling back to raw flow_id on 1.13.0-1.13.2."""
    try:
        from lfx.utils.file_path_security import flow_storage_scope

        return str(flow_storage_scope(flow_id))
    except ImportError:
        return flow_id.strip()


class PhotonFetchAttachmentComponent(PhotonComponent):
    display_name = "Photon: Fetch Attachment"
    description = (
        "Fetch an attachment's metadata and download its file into Langflow flow storage "
        "(for example to pass an inbound image to a vision model). Flow-only; Tool Mode is disabled."
    )
    documentation = "https://photon.codes/docs/beta/api-reference/attachments/get-attachment"
    name = "PhotonFetchAttachmentComponent"

    inputs = [
        *PhotonComponent.inputs,
        MessageTextInput(
            name="attachment_id",
            display_name="Attachment ID",
            required=True,
            tool_mode=False,
            info="Attachment ID (pho_att_...) from a Photon message's content.",
        ),
    ]

    outputs = [
        Output(
            display_name="Attachment",
            name="attachment",
            method="fetch_attachment",
            group_outputs=True,
        ),
        Output(
            display_name="File",
            name="file",
            method="fetch_attachment_file",
            group_outputs=True,
        ),
    ]

    async def fetch_attachment(self) -> Data:
        attachment_id = unwrap_secret(getattr(self, "attachment_id", ""))
        if not attachment_id:
            raise ValueError("Attachment ID is required.")
        path = {"attachmentId": attachment_id}
        attachment = await self.call_photon("get_attachment", GetAttachmentInput, path=path)
        if not isinstance(attachment, dict):
            raise ValueError(f"Unexpected attachment metadata for {attachment_id}.")
        content = await self.call_photon("download_attachment", DownloadAttachmentInput, path=path)
        if not isinstance(content, bytes):
            raise ValueError(f"Unexpected attachment payload for {attachment_id}.")

        safe_id = Path(str(attachment.get("id") or attachment_id)).name
        if not safe_id or safe_id in {".", ".."}:
            raise ValueError(f"Unsafe attachment id {attachment.get('id')!r}.")
        raw_content_type = str(attachment.get("contentType") or "")
        mime_type = raw_content_type.split(";", 1)[0].strip().lower()
        ext = mimetypes.guess_extension(mime_type) or ""
        file_name = f"{safe_id}{ext}"
        saved_path = await self._save_file(file_name, content)
        return Data(data={**attachment, "file_path": saved_path})

    async def fetch_attachment_file(self) -> Message:
        attachment = await self.resolve_output("attachment")
        file_path = attachment.data["file_path"]
        graph = getattr(self, "graph", None)
        session_id = str(graph.session_id) if graph is not None and getattr(graph, "session_id", None) else None
        if session_id:
            return Message(text="", files=[file_path], session_id=session_id)
        return Message(text="", files=[file_path])

    async def _save_file(self, file_name: str, data: bytes) -> str:
        """Save bytes into Langflow flow storage, falling back to a temp dir in standalone lfx."""
        storage = get_storage_service()
        save_file = getattr(storage, "save_file", None) if storage is not None else None
        graph = getattr(self, "graph", None)
        flow_id = getattr(graph, "flow_id", None) if graph is not None else None
        if not callable(save_file) or not flow_id:
            target = Path(tempfile.mkdtemp(prefix="lfx-photon-")) / file_name
            await asyncio.to_thread(target.write_bytes, data)
            return str(target)
        folder = _flow_storage_folder(str(flow_id))
        await save_file(flow_id=folder, file_name=file_name, data=data)
        return f"{folder}/{file_name}"
