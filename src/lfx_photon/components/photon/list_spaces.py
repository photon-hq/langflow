"""Photon: List Spaces component."""

from __future__ import annotations

from lfx.io import DropdownInput, IntInput, MessageTextInput, Output
from lfx.schema.data import Data
from photon_api.v2026_07_01.rpc_generated import ListSpacesInput

from lfx_photon._base import PLATFORMS, PhotonComponent, unwrap_secret
from lfx_photon._queries import build_spaces_query


def _unset_sentinel(value: object, sentinel: str) -> str:
    text = unwrap_secret(value)
    return "" if text.lower() == sentinel else text


class PhotonListSpacesComponent(PhotonComponent):
    display_name = "Photon: List Spaces"
    description = (
        "List conversations (Spaces) in a Photon project filtered by platform, participant, "
        "message activity, timestamps, and pagination. Supports single-component Tool Mode."
    )
    documentation = "https://photon.codes/docs/beta/api-reference/spaces/list-spaces"
    name = "PhotonListSpacesComponent"

    inputs = [
        *PhotonComponent.inputs,
        DropdownInput(
            name="platform",
            display_name="Platform",
            options=["all", *PLATFORMS],
            value="all",
            combobox=True,
            required=False,
            tool_mode=True,
            info="Optional platform filter. Use 'all' (or omit) for all platforms.",
        ),
        MessageTextInput(
            name="participant_handle",
            display_name="Participant Handle",
            required=False,
            tool_mode=True,
            info="Filter spaces containing a participant with this phone number, email, or username.",
        ),
        MessageTextInput(
            name="participant_id",
            display_name="Participant ID",
            required=False,
            tool_mode=True,
            info="Filter spaces containing this participant user ID (pho_usr_...).",
        ),
        DropdownInput(
            name="message_direction",
            display_name="Message Direction",
            options=["all", "received", "sent"],
            value="all",
            combobox=True,
            advanced=True,
            required=False,
            tool_mode=True,
            info="Filter spaces by recent message direction: all, received, or sent.",
        ),
        MessageTextInput(
            name="message_resource_id",
            display_name="Message Resource ID",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional resource ID for message-activity filters.",
        ),
        MessageTextInput(
            name="message_exclude_content_types",
            display_name="Message Exclude Content Types",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional comma-separated content types excluded from message-activity filters.",
        ),
        MessageTextInput(
            name="message_created_since",
            display_name="Message Created Since",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional ISO 8601 timestamp lower bound on space message activity.",
        ),
        MessageTextInput(
            name="message_created_before",
            display_name="Message Created Before",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional ISO 8601 timestamp upper bound on space message activity.",
        ),
        MessageTextInput(
            name="created_since",
            display_name="Created Since",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional ISO 8601 timestamp lower bound on space creation time.",
        ),
        MessageTextInput(
            name="created_before",
            display_name="Created Before",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional ISO 8601 timestamp upper bound on space creation time.",
        ),
        MessageTextInput(
            name="updated_since",
            display_name="Updated Since",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional ISO 8601 timestamp lower bound on space update time.",
        ),
        MessageTextInput(
            name="updated_before",
            display_name="Updated Before",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional ISO 8601 timestamp upper bound on space update time.",
        ),
        DropdownInput(
            name="order",
            display_name="Order",
            options=["default", "desc", "asc"],
            value="default",
            combobox=True,
            advanced=True,
            required=False,
            tool_mode=True,
            info="Sort order: default, desc, or asc.",
        ),
        DropdownInput(
            name="order_by",
            display_name="Order By",
            options=["default", "updated_at", "created_at", "last_message_created_at"],
            value="default",
            combobox=True,
            advanced=True,
            required=False,
            tool_mode=True,
            info="Sort field: default, updated_at, created_at, or last_message_created_at.",
        ),
        IntInput(
            name="page_size",
            display_name="Page Size",
            value=50,
            advanced=True,
            required=False,
            tool_mode=True,
            info="Maximum spaces per page (1–100).",
        ),
        MessageTextInput(
            name="page_token",
            display_name="Page Token",
            advanced=True,
            required=False,
            tool_mode=True,
            info="nextPageToken returned by a previous List Spaces call.",
        ),
    ]

    outputs = [
        Output(display_name="Spaces", name="spaces", method="photon_list_spaces"),
    ]

    async def photon_list_spaces(self) -> Data:
        raw_page_size = getattr(self, "page_size", None)
        page_size = int(raw_page_size) if isinstance(raw_page_size, int) and raw_page_size > 0 else None
        query = build_spaces_query(
            platform=_unset_sentinel(getattr(self, "platform", ""), "all"),
            participant_handle=getattr(self, "participant_handle", ""),
            participant_id=getattr(self, "participant_id", ""),
            message_direction=_unset_sentinel(getattr(self, "message_direction", ""), "all"),
            message_resource_id=getattr(self, "message_resource_id", ""),
            message_exclude_content_types=getattr(self, "message_exclude_content_types", ""),
            message_created_since=getattr(self, "message_created_since", ""),
            message_created_before=getattr(self, "message_created_before", ""),
            created_since=getattr(self, "created_since", ""),
            created_before=getattr(self, "created_before", ""),
            updated_since=getattr(self, "updated_since", ""),
            updated_before=getattr(self, "updated_before", ""),
            order=_unset_sentinel(getattr(self, "order", ""), "default"),
            order_by=_unset_sentinel(getattr(self, "order_by", ""), "default"),
            page_size=page_size,
            page_token=getattr(self, "page_token", ""),
        )
        result = await self.call_photon("list_spaces", ListSpacesInput, query=query)
        return Data(data=result)
