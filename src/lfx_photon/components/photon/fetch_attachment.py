"""Photon: Fetch Attachment component (flow-only; Tool Mode disabled)."""

from __future__ import annotations

import asyncio
import contextlib
import mimetypes
import os
import tempfile
from pathlib import Path

from lfx.io import MessageTextInput, Output
from lfx.schema.data import Data
from lfx.schema.message import Message
from lfx.services.deps import get_settings_service, get_storage_service
from photon_api.v2026_07_01.rpc_generated import DownloadAttachmentInput, GetAttachmentInput

from lfx_photon._base import PhotonComponent, unwrap_secret


def _flow_storage_folder(flow_id: str) -> str:
    """Use lfx's typed flow_storage_scope on lfx>=1.13.3, falling back to raw flow_id on 1.13.0-1.13.2."""
    try:
        from lfx.utils.file_path_security import flow_storage_scope

        return str(flow_storage_scope(flow_id))
    except ImportError:
        return flow_id.strip()


def _component_storage_scopes(component: object) -> tuple[str, ...]:
    """Return lfx file-access scopes on lfx>=1.13.3, or an empty tuple on 1.13.0-1.13.2."""
    try:
        from lfx.utils.file_path_security import component_file_access_scopes

        return tuple(component_file_access_scopes(component))
    except ImportError:
        return ()


def _permitted_fallback_root(folder: str | None) -> Path | None:
    """Return an lfx-permitted directory inside settings.config_dir when available."""
    try:
        settings_service = get_settings_service()
        raw_config_dir = getattr(getattr(settings_service, "settings", None), "config_dir", None)
    except Exception:
        return None
    if not raw_config_dir:
        return None
    base_root = Path(str(raw_config_dir)).resolve()
    if folder and folder not in {".", ".."} and not any(ch in folder for ch in ("/", "\\", "\x00")):
        scoped = (base_root / folder).resolve()
        if scoped.is_relative_to(base_root):
            return scoped
    return base_root


def _write_fallback_file(parent_root: Path | None, file_name: str, data: bytes) -> str:
    if parent_root is not None:
        target_dir = parent_root / "lfx-photon"
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / file_name
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(target_dir))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp_path, target)
        except Exception:
            with contextlib.suppress(OSError):
                tmp_path.unlink()
            raise
        return str(target)
    target_dir = Path(tempfile.mkdtemp(prefix="lfx-photon-"))
    target = target_dir / file_name
    target.write_bytes(data)
    return str(target)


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
        """Save bytes into Langflow flow storage, or into lfx's permitted config_dir in standalone lfx."""
        storage = get_storage_service()
        save_file = getattr(storage, "save_file", None) if storage is not None else None
        graph = getattr(self, "graph", None)
        flow_id = getattr(graph, "flow_id", None) if graph is not None else None
        folder: str | None = _flow_storage_folder(str(flow_id)) if flow_id else None
        if not folder:
            scopes = _component_storage_scopes(self)
            folder = scopes[0] if scopes else None
        if callable(save_file) and folder:
            await save_file(flow_id=folder, file_name=file_name, data=data)
            return f"{folder}/{file_name}"
        parent_root = _permitted_fallback_root(folder)
        return await asyncio.to_thread(_write_fallback_file, parent_root, file_name, data)
