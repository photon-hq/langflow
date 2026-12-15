"""Photon: List Messages component."""

from __future__ import annotations

from lfx.io import DropdownInput, IntInput, MessageTextInput, Output
from lfx.schema.data import Data
from photon_api.v2026_07_01.rpc_generated import ListMessagesInput

from lfx_photon._base import PLATFORMS, PhotonComponent, call_project_operation, unwrap_secret
from lfx_photon._queries import build_messages_query


def _unset_sentinel(value: object, sentinel: str) -> str:
    text = unwrap_secret(value)
    return "" if text.lower() == sentinel else text


class PhotonListMessagesComponent(PhotonComponent):
    display_name = "Photon: List Messages"
    description = (
        "List messages in a Photon project or Space with direction, platform, time-bound, "
        "and pagination filters. Supports single-component Tool Mode."
    )
    documentation = "https://photon.codes/docs/beta/api-reference/messages/list-messages"
    name = "PhotonListMessagesComponent"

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
                "Optional Space ID (pho_spc_...). When set without Perspective User or Resource ID, "
                "automatically resolves perspectiveUserId from the space's own active agent line."
            ),
        ),
        MessageTextInput(
            name="perspective_user_id",
            display_name="Perspective User",
            required=False,
            tool_mode=True,
            info=(
                "Optional user ID (pho_usr_...) whose perspective determines message direction. "
                "Cannot be combined with Resource ID, Platform, time bounds, or order_by='updated_at'."
            ),
        ),
        MessageTextInput(
            name="resource_id",
            display_name="Resource ID",
            required=False,
            tool_mode=True,
            info=(
                "Optional platform resource ID. Can combine with Space, Platform, "
                "time bounds, and Exclude Content Types."
            ),
        ),
        DropdownInput(
            name="platform",
            display_name="Platform",
            options=["all", *PLATFORMS],
            value="all",
            combobox=True,
            required=False,
            tool_mode=True,
            info=(
                "Optional platform filter. Use 'all' (or omit) for all platforms (disallowed in user-perspective mode)."
            ),
        ),
        DropdownInput(
            name="direction",
            display_name="Direction",
            options=["all", "received", "sent"],
            value="all",
            combobox=True,
            required=False,
            tool_mode=True,
            info="Optional direction filter: all, received, or sent.",
        ),
        MessageTextInput(
            name="exclude_content_types",
            display_name="Exclude Content Types",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional comma-separated Photon content types to exclude (requires Resource ID).",
        ),
        MessageTextInput(
            name="created_since",
            display_name="Created Since",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional ISO 8601 timestamp lower bound (disallowed in user-perspective mode).",
        ),
        MessageTextInput(
            name="created_before",
            display_name="Created Before",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional ISO 8601 timestamp upper bound (disallowed in user-perspective mode).",
        ),
        MessageTextInput(
            name="updated_since",
            display_name="Updated Since",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional ISO 8601 timestamp lower bound (disallowed in user-perspective mode).",
        ),
        MessageTextInput(
            name="updated_before",
            display_name="Updated Before",
            advanced=True,
            required=False,
            tool_mode=True,
            info="Optional ISO 8601 timestamp upper bound (disallowed in user-perspective mode).",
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
            options=["default", "created_at", "updated_at"],
            value="default",
            combobox=True,
            advanced=True,
            required=False,
            tool_mode=True,
            info="Sort field: default, created_at, or updated_at (user-perspective queries only support created_at).",
        ),
        IntInput(
            name="page_size",
            display_name="Page Size",
            value=50,
            advanced=True,
            required=False,
            tool_mode=True,
            info="Maximum items per page (1–200).",
        ),
        MessageTextInput(
            name="page_token",
            display_name="Page Token",
            advanced=True,
            required=False,
            tool_mode=True,
            info="nextPageToken returned by a previous List Messages call.",
        ),
    ]

    outputs = [
        Output(display_name="Messages", name="messages", method="photon_list_messages"),
    ]

    async def photon_list_messages(self) -> Data:
        api_key = self.require_api_key()
        project_id = await self.require_project_id()
        raw_page_size = getattr(self, "page_size", None)
        page_size = int(raw_page_size) if isinstance(raw_page_size, int) and raw_page_size > 0 else None

        query = await build_messages_query(
            api_key,
            project_id,
            space_id=getattr(self, "space", ""),
            perspective_user_id=getattr(self, "perspective_user_id", ""),
            resource_id=getattr(self, "resource_id", ""),
            platform=_unset_sentinel(getattr(self, "platform", ""), "all"),
            direction=_unset_sentinel(getattr(self, "direction", ""), "all"),
            exclude_content_types=getattr(self, "exclude_content_types", ""),
            created_since=getattr(self, "created_since", ""),
            created_before=getattr(self, "created_before", ""),
            updated_since=getattr(self, "updated_since", ""),
            updated_before=getattr(self, "updated_before", ""),
            order=_unset_sentinel(getattr(self, "order", ""), "default"),
            order_by=_unset_sentinel(getattr(self, "order_by", ""), "default"),
            page_size=page_size,
            page_token=getattr(self, "page_token", ""),
        )
        result = await call_project_operation(api_key, project_id, "list_messages", ListMessagesInput, query=query)
        return Data(data=result)
