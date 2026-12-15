"""Photon: Toolkit multi-tool Agent component."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any

from langchain_core.tools import StructuredTool
from lfx.io import BoolInput, DropdownInput, Output, StrInput
from lfx.schema.data import Data
from photon_api.v2026_07_01.rpc_generated import (
    CountMessagesInput,
    CountSpacesInput,
    CountUsersInput,
    CreateOrGetUserInput,
    GetAttachmentInput,
    GetMessageInput,
    GetSpaceInput,
    GetUserInput,
    ListAttachmentsInput,
    ListMessagesInput,
    ListSpacesInput,
    ListUsersInput,
    MarkSpaceReadInput,
    SendMessageInput,
    UpdateSpaceInput,
)

from lfx_photon import _base
from lfx_photon._base import (
    PhotonAPIError,
    PhotonComponent,
    SpacePendingError,
    UnknownOutcomeError,
    build_email_options,
    call_project_operation,
    call_project_operation_once,
    create_or_get_space_once,
    extract_prefixed_id,
    order_space_participants,
    resolve_from_agent,
    resolve_space_own_agent,
    unwrap_secret,
)
from lfx_photon._queries import build_messages_query, build_spaces_query, build_users_query, filter_control_messages
from lfx_photon._toolkit_schemas import (
    ALL_TOOLS,
    DEFAULT_READ_TOOLS,
    DEFAULT_TOOLS,
    NON_RETRYABLE_ERROR_HINTS,
    READ_TOOLS,
    SPACE_BACKGROUND_PRESETS,
    CountMessagesArgs,
    CountSpacesArgs,
    CountUsersArgs,
    CreateOrGetSpaceArgs,
    CreateOrGetUserArgs,
    DeleteMessageArgs,
    GetAttachmentArgs,
    GetMessageArgs,
    GetSpaceArgs,
    GetUserArgs,
    ListAttachmentsArgs,
    ListMessagesArgs,
    ListSpacesArgs,
    ListUsersArgs,
    MarkMessageReadArgs,
    SendMessageArgs,
    SetChatBackgroundArgs,
    SetSpaceTypingArgs,
    ShareContactProfileArgs,
)

if TYPE_CHECKING:
    from lfx.field_typing import Tool

MAX_PARTICIPANT_LOOKUP = 50
PARTICIPANT_LOOKUP_CONCURRENCY = 5


def _format_tool_error(error: Exception) -> str:
    payload: dict[str, Any]
    if isinstance(error, PhotonAPIError):
        payload = {"error": str(error), "status": error.status}
        if error.code:
            payload["code"] = error.code
            hint = NON_RETRYABLE_ERROR_HINTS.get(error.code)
            if hint:
                payload["hint"] = hint
    elif isinstance(error, UnknownOutcomeError):
        payload = {
            "error": str(error),
            "hint": (
                "The outcome is uncertain and Photon may have accepted this write. "
                "Check list_messages or get_message before retrying."
            ),
        }
        if error.idempotency_key:
            payload["idempotencyKey"] = error.idempotency_key
    elif isinstance(error, SpacePendingError):
        payload = {
            "error": str(error),
            "status": 202,
            "code": "SPACE_CREATION_PENDING",
            "idempotencyKey": error.idempotency_key,
            "hint": (
                "Photon accepted this Space and is creating it in the background, so there is no space_id yet. "
                "Do not replay the same idempotency_key (it will continue returning 202). "
                "Wait briefly and call list_spaces (or watch the space.created webhook) to find the Space ID."
            ),
        }
    else:
        payload = {"error": str(error)}
    return json.dumps(payload, ensure_ascii=False)


class PhotonToolkitComponent(PhotonComponent):
    display_name = "Photon: Toolkit"
    description = (
        "All-in-one Photon messaging toolset for Langflow Agents. Enables 6 core tools by default "
        "with 13 optional read/write actions in the Actions panel and a hard Read Only switch."
    )
    documentation = "https://photon.codes/docs/beta/api-reference"
    name = "PhotonToolkitComponent"

    # Enables Langflow's native Tool Mode toggle and Actions panel.
    add_tool_output = True

    inputs = [
        *PhotonComponent.inputs,
        DropdownInput(
            name="from_line",
            display_name="Default From",
            value="",
            options=[],
            combobox=True,
            refresh_button=True,
            required=False,
            tool_mode=False,
            info=(
                "Optional default active project sending line (phone, email, or pho_usr_...). "
                "Used when the model omits sender_id; auto-resolved from the target Space when empty."
            ),
        ),
        BoolInput(
            name="read_only",
            display_name="Read Only",
            value=False,
            real_time_refresh=True,
            required=False,
            tool_mode=False,
            info=(
                "When enabled, removes all 8 write/mutating tools at source and exposes only the "
                "11 strictly read-only GET tools (3 enabled by default)."
            ),
        ),
        # Synthetic hidden input so the node header displays the Tool Mode toggle without hiding
        # real configuration fields (api_key, project, from_line, read_only stay tool_mode=False).
        StrInput(
            name="tool_mode_trigger",
            display_name="",
            show=False,
            tool_mode=True,
            required=False,
        ),
    ]

    outputs = [
        Output(
            display_name="JSON",
            name="metadata",
            method="build_metadata",
            types=["Data"],
        ),
    ]

    @property
    def enabled_tools(self) -> list[str] | None:
        if bool(getattr(self, "read_only", False)):
            return list(DEFAULT_READ_TOOLS)
        return list(DEFAULT_TOOLS)

    async def update_build_config(
        self,
        build_config: dict[str, Any],
        field_value: Any,
        field_name: str | None = None,
    ) -> dict[str, Any]:
        if field_name == "read_only":
            self.read_only = bool(field_value)
        elif isinstance(build_config.get("read_only"), Mapping) and "value" in build_config["read_only"]:
            self.read_only = bool(build_config["read_only"]["value"])
        return await super().update_build_config(build_config, field_value, field_name)

    def build_metadata(self) -> Data:
        """Return pure local introspective metadata with zero network I/O."""
        is_read_only = bool(getattr(self, "read_only", False))
        available = list(READ_TOOLS if is_read_only else ALL_TOOLS)
        defaults = list(DEFAULT_READ_TOOLS if is_read_only else DEFAULT_TOOLS)
        raw_project = unwrap_secret(getattr(self, "project", ""))
        return Data(
            data={
                "read_only": is_read_only,
                "default_tools": defaults,
                "available_tools": available,
                "project_configured": extract_prefixed_id(raw_project, "pho_prj_").startswith("pho_prj_"),
                "from_configured": bool(unwrap_secret(getattr(self, "from_line", ""))),
            }
        )

    async def _run_tool(self, fn: Callable[[], Awaitable[dict[str, Any]]]) -> str:
        try:
            result = await fn()
            return json.dumps(result, ensure_ascii=False)
        except Exception as error:
            return _format_tool_error(error)

    async def _resolve_credentials(self) -> tuple[str, str]:
        return self.require_api_key(), await self.require_project_id()

    async def _resolve_sender_for_space(
        self,
        api_key: str,
        project_id: str,
        space_id: str,
        explicit_sender_id: str | None,
    ) -> str:
        if explicit_sender_id and explicit_sender_id.strip():
            return extract_prefixed_id(explicit_sender_id, "pho_usr_")
        space = await call_project_operation(
            api_key, project_id, "get_space", GetSpaceInput, path={"spaceId": space_id}
        )
        if not isinstance(space, Mapping):
            raise ValueError(f"Could not load space {space_id}.")
        agent = await resolve_space_own_agent(
            api_key,
            project_id,
            space,
            preferred_from=getattr(self, "from_line", ""),
        )
        return str(agent["id"])

    async def _resolve_agent_for_space_creation(
        self,
        api_key: str,
        project_id: str,
        platform: str,
        participant_ids: list[str],
        explicit_sender_id: str | None,
    ) -> dict[str, Any] | None:
        participant_set = {pid.strip() for pid in participant_ids if pid.strip()}
        async with _base.new_photon_client(api_key) as photon:
            agents, truncated = await _base._scan_project_agent_users(
                api_key, project_id, max_pages=_base.MAX_USER_PAGES, platform=platform, client=photon
            )
            on_platform = [a for a in agents if a.get("platform") == platform]

            # Detect any owned active project agents already present in participant_ids.
            existing_agents = [a for a in on_platform if a.get("id") in participant_set]
            found_ids = {str(a.get("id")) for a in existing_agents}
            if truncated and participant_set - found_ids:
                active_resource_ids = await _base.list_active_resource_ids(api_key, project_id, client=photon)
                for pid in participant_ids:
                    clean_pid = pid.strip()
                    if not clean_pid or clean_pid in found_ids:
                        continue
                    try:
                        user = await call_project_operation(
                            api_key, project_id, "get_user", GetUserInput, client=photon, path={"userId": clean_pid}
                        )
                    except PhotonAPIError:
                        continue
                    if (
                        isinstance(user, dict)
                        and user.get("platform") == platform
                        and _base.is_owned_active_agent(user, active_resource_ids)
                    ):
                        existing_agents.append(user)
                        found_ids.add(clean_pid)

            if explicit_sender_id and explicit_sender_id.strip():
                sender = await resolve_from_agent(
                    api_key,
                    project_id,
                    explicit_sender_id,
                    agents=None if truncated else agents,
                    platform=platform,
                    client=photon,
                )
                sender_platform = str(sender.get("platform") or "")
                if sender_platform and sender_platform != platform:
                    raise ValueError(
                        f"sender_id {sender.get('id')} is on platform {sender_platform!r}, not {platform!r}."
                    )
                conflicting = [str(a.get("id")) for a in existing_agents if a.get("id") != sender.get("id")]
                if conflicting:
                    raise ValueError(
                        f"sender_id {sender.get('id')} conflicts with agent line(s) already in participant_ids "
                        f"({', '.join(conflicting)}). Omit sender_id or include only one sending line."
                    )
                return sender

            if existing_agents:
                dedicated_existing = [
                    a
                    for a in existing_agents
                    if isinstance(a.get("details"), Mapping) and a["details"].get("type") == "dedicated"
                ]
                return dedicated_existing[0] if dedicated_existing else existing_agents[0]

            default_from = unwrap_secret(getattr(self, "from_line", ""))
            if default_from:
                try:
                    agent = await resolve_from_agent(
                        api_key,
                        project_id,
                        default_from,
                        agents=None if truncated else agents,
                        platform=platform,
                        client=photon,
                    )
                except ValueError:
                    agent = None
                if agent is not None and agent.get("platform") == platform:
                    return agent
            if len(on_platform) == 1:
                return on_platform[0]
            dedicated = [
                a
                for a in on_platform
                if isinstance(a.get("details"), Mapping) and a["details"].get("type") == "dedicated"
            ]
            if len(dedicated) == 1:
                return dedicated[0]
            return on_platform[0] if on_platform else None

    async def _get_tools(self) -> list[Tool]:
        """Build StructuredTool wrappers with zero network I/O and deferred credential validation."""
        is_read_only = bool(getattr(self, "read_only", False))
        tools: list[Tool] = []

        if not is_read_only:
            tools.append(self._tool_send_message())
        tools.append(self._tool_list_messages())
        tools.append(self._tool_get_message())
        tools.append(self._tool_list_spaces())
        if not is_read_only:
            tools.append(self._tool_create_or_get_user())
            tools.append(self._tool_create_or_get_space())

        # Optional read tools (8)
        tools.extend(
            [
                self._tool_get_space(),
                self._tool_list_users(),
                self._tool_get_user(),
                self._tool_list_attachments(),
                self._tool_get_attachment(),
                self._tool_count_messages(),
                self._tool_count_spaces(),
                self._tool_count_users(),
            ]
        )

        # Optional write tools (5) — completely omitted when Read Only is enabled.
        if not is_read_only:
            tools.extend(
                [
                    self._tool_delete_message(),
                    self._tool_mark_message_read(),
                    self._tool_set_space_typing(),
                    self._tool_share_contact_profile(),
                    self._tool_set_chat_background(),
                ]
            )
        return tools

    # ------------------------------------------------------------------
    # Core default tools (6; 3 read + 3 write)
    # ------------------------------------------------------------------

    def _tool_send_message(self) -> StructuredTool:
        async def _impl(
            space_id: str,
            text: str,
            format: str = "plain",
            parent_message_id: str | None = None,
            sender_id: str | None = None,
            email_subject: str | None = None,
            email_to: str | None = None,
            email_cc: str | None = None,
            email_bcc: str | None = None,
            email_reply_to: str | None = None,
            telegram_rich_message: bool | None = None,
            idempotency_key: str | None = None,
        ) -> str:
            async def _call() -> dict[str, Any]:
                if not text or not text.strip():
                    raise ValueError("text is required.")
                api_key, project_id = await self._resolve_credentials()
                clean_space = extract_prefixed_id(space_id, "pho_spc_")
                resolved_sender = await self._resolve_sender_for_space(api_key, project_id, clean_space, sender_id)
                body: dict[str, Any] = {
                    "spaceId": clean_space,
                    "senderId": resolved_sender,
                    "content": {"type": "text", "format": format, "text": text},
                }
                if parent_message_id:
                    body["parentMessageId"] = parent_message_id
                email_opts = build_email_options(
                    subject=email_subject,
                    to=email_to,
                    cc=email_cc,
                    bcc=email_bcc,
                    reply_to=email_reply_to,
                )
                if email_opts:
                    body["email"] = email_opts
                if telegram_rich_message is not None:
                    body["telegram"] = {"richMessage": telegram_rich_message}
                return await call_project_operation_once(
                    api_key, project_id, "send_message", SendMessageInput, key=idempotency_key, body=body
                )

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="send_message",
            description=(
                "Send a text message to an existing Photon Space. To reach a new contact first, call "
                "create_or_get_user, then create_or_get_space, then send_message. Does not accept file paths or URLs."
            ),
            coroutine=_impl,
            args_schema=SendMessageArgs,
            tags=["send_message"],
        )

    def _tool_list_messages(self) -> StructuredTool:
        async def _impl(
            space_id: str | None = None,
            perspective_user_id: str | None = None,
            resource_id: str | None = None,
            platform: str | None = None,
            direction: str | None = None,
            exclude_content_types: str | None = None,
            created_since: str | None = None,
            created_before: str | None = None,
            updated_since: str | None = None,
            updated_before: str | None = None,
            order: str | None = None,
            order_by: str | None = None,
            page_size: int | None = None,
            page_token: str | None = None,
            include_control_messages: bool = False,
        ) -> str:
            async def _call() -> dict[str, Any]:
                api_key, project_id = await self._resolve_credentials()
                query = await build_messages_query(
                    api_key,
                    project_id,
                    space_id=space_id,
                    perspective_user_id=perspective_user_id,
                    resource_id=resource_id,
                    platform=platform,
                    direction=direction,
                    exclude_content_types=exclude_content_types,
                    created_since=created_since,
                    created_before=created_before,
                    updated_since=updated_since,
                    updated_before=updated_before,
                    order=order,
                    order_by=order_by,
                    page_size=page_size,
                    page_token=page_token,
                    preferred_from=getattr(self, "from_line", ""),
                )
                page = await call_project_operation(
                    api_key, project_id, "list_messages", ListMessagesInput, query=query
                )
                if not isinstance(page, Mapping):
                    raise ValueError("Unexpected list_messages response.")
                return dict(page) if include_control_messages else filter_control_messages(page)

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="list_messages",
            description=(
                "List Photon messages, excluding typing updates and read receipts by default. "
                "When space_id is given without resource_id, auto-resolves perspectiveUserId "
                "(omit platform, time bounds, and order_by='updated_at' in user-perspective mode)."
            ),
            coroutine=_impl,
            args_schema=ListMessagesArgs,
            tags=["list_messages"],
        )

    def _tool_get_message(self) -> StructuredTool:
        async def _impl(message_id: str) -> str:
            async def _call() -> dict[str, Any]:
                api_key, project_id = await self._resolve_credentials()
                result = await call_project_operation(
                    api_key, project_id, "get_message", GetMessageInput, path={"messageId": message_id}
                )
                return dict(result)

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="get_message",
            description="Fetch a single Photon message by ID, including its delivery status and failure reason.",
            coroutine=_impl,
            args_schema=GetMessageArgs,
            tags=["get_message"],
        )

    def _tool_list_spaces(self) -> StructuredTool:
        async def _impl(
            platform: str | None = None,
            participant_handle: str | None = None,
            participant_id: str | None = None,
            message_direction: str | None = None,
            message_resource_id: str | None = None,
            message_exclude_content_types: str | None = None,
            message_created_since: str | None = None,
            message_created_before: str | None = None,
            created_since: str | None = None,
            created_before: str | None = None,
            updated_since: str | None = None,
            updated_before: str | None = None,
            order: str | None = None,
            order_by: str | None = None,
            page_size: int | None = None,
            page_token: str | None = None,
        ) -> str:
            async def _call() -> dict[str, Any]:
                api_key, project_id = await self._resolve_credentials()
                query = build_spaces_query(
                    platform=platform,
                    participant_handle=participant_handle,
                    participant_id=participant_id,
                    message_direction=message_direction,
                    message_resource_id=message_resource_id,
                    message_exclude_content_types=message_exclude_content_types,
                    message_created_since=message_created_since,
                    message_created_before=message_created_before,
                    created_since=created_since,
                    created_before=created_before,
                    updated_since=updated_since,
                    updated_before=updated_before,
                    order=order,
                    order_by=order_by,
                    page_size=page_size,
                    page_token=page_token,
                )
                result = await call_project_operation(api_key, project_id, "list_spaces", ListSpacesInput, query=query)
                return dict(result)

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="list_spaces",
            description=(
                "List Photon conversations (Spaces) filtered by platform, participant, timestamps, and pagination."
            ),
            coroutine=_impl,
            args_schema=ListSpacesArgs,
            tags=["list_spaces"],
        )

    def _tool_create_or_get_user(self) -> StructuredTool:
        async def _impl(platform: str, handle: str) -> str:
            async def _call() -> dict[str, Any]:
                api_key, project_id = await self._resolve_credentials()
                # createOrGetUser does NOT accept Idempotency-Key.
                result = await call_project_operation(
                    api_key,
                    project_id,
                    "create_or_get_user",
                    CreateOrGetUserInput,
                    body={"platform": platform, "handle": handle},
                )
                return dict(result)

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="create_or_get_user",
            description=(
                "Find or create a Photon contact user by platform and phone/email handle. "
                "Note: Telegram does not support proactive user creation and returns OPERATION_UNAVAILABLE."
            ),
            coroutine=_impl,
            args_schema=CreateOrGetUserArgs,
            tags=["create_or_get_user"],
        )

    def _tool_create_or_get_space(self) -> StructuredTool:
        async def _impl(
            platform: str,
            participant_ids: list[str],
            sender_id: str | None = None,
            idempotency_key: str | None = None,
        ) -> str:
            async def _call() -> dict[str, Any]:
                if platform == "telegram":
                    raise ValueError(
                        "Telegram does not support creating spaces proactively (OPERATION_UNAVAILABLE). "
                        "Wait for the user to message first or use list_spaces."
                    )
                api_key, project_id = await self._resolve_credentials()
                agent = await self._resolve_agent_for_space_creation(
                    api_key, project_id, platform, participant_ids, sender_id
                )
                ordered = order_space_participants(platform, agent, participant_ids)
                if not ordered:
                    raise ValueError("participant_ids must contain at least one valid user ID.")
                return await create_or_get_space_once(
                    api_key,
                    project_id,
                    platform=platform,
                    participant_ids=ordered,
                    actor_id=str(agent["id"]) if agent else None,
                    key=idempotency_key,
                )

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="create_or_get_space",
            description=(
                "Find or create a direct or group Space on iMessage (2–1000), SMS (2–9), Email (1–51), or "
                "WhatsApp / WhatsApp Business (2-party only). Automatically includes the project's sending line "
                "when omitted. A new Space may be created asynchronously (SPACE_CREATION_PENDING): do not replay "
                "the same idempotency_key; check list_spaces once it is ready. Not supported for proactive "
                "Telegram chats."
            ),
            coroutine=_impl,
            args_schema=CreateOrGetSpaceArgs,
            tags=["create_or_get_space"],
        )

    # ------------------------------------------------------------------
    # Optional read tools (8)
    # ------------------------------------------------------------------

    def _tool_get_space(self) -> StructuredTool:
        async def _impl(space_id: str, include_participants: bool = False) -> str:
            async def _call() -> dict[str, Any]:
                api_key, project_id = await self._resolve_credentials()
                clean_space = extract_prefixed_id(space_id, "pho_spc_")
                async with _base.new_photon_client(api_key) as photon:
                    space = await call_project_operation(
                        api_key, project_id, "get_space", GetSpaceInput, client=photon, path={"spaceId": clean_space}
                    )
                    result = dict(space)
                    if include_participants:
                        raw_ids = result.get("participantIds")
                        ids = (
                            [str(pid) for pid in raw_ids if isinstance(pid, str) and pid]
                            if isinstance(raw_ids, list)
                            else []
                        )
                        capped = ids[:MAX_PARTICIPANT_LOOKUP]
                        sem = asyncio.Semaphore(PARTICIPANT_LOOKUP_CONCURRENCY)

                        async def _fetch_user(uid: str) -> dict[str, Any]:
                            async with sem:
                                try:
                                    user = await call_project_operation(
                                        api_key,
                                        project_id,
                                        "get_user",
                                        GetUserInput,
                                        client=photon,
                                        path={"userId": uid},
                                    )
                                    return dict(user)
                                except PhotonAPIError as err:
                                    return {"id": uid, "error": str(err)}

                        participants = await asyncio.gather(*(_fetch_user(uid) for uid in capped))
                        result["participants"] = list(participants)
                        if len(ids) > MAX_PARTICIPANT_LOOKUP:
                            result["participantsTruncated"] = True
                return result

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="get_space",
            description=(
                "Fetch a Photon Space by ID. Set include_participants=True to also resolve up to "
                "50 participant profiles."
            ),
            coroutine=_impl,
            args_schema=GetSpaceArgs,
            tags=["get_space"],
        )

    def _tool_list_users(self) -> StructuredTool:
        async def _impl(
            platform: str | None = None,
            message_direction: str | None = None,
            message_resource_id: str | None = None,
            message_exclude_content_types: str | None = None,
            message_created_since: str | None = None,
            message_created_before: str | None = None,
            created_since: str | None = None,
            created_before: str | None = None,
            updated_since: str | None = None,
            updated_before: str | None = None,
            order: str | None = None,
            order_by: str | None = None,
            page_size: int | None = None,
            page_token: str | None = None,
        ) -> str:
            async def _call() -> dict[str, Any]:
                api_key, project_id = await self._resolve_credentials()
                query = build_users_query(
                    platform=platform,
                    message_direction=message_direction,
                    message_resource_id=message_resource_id,
                    message_exclude_content_types=message_exclude_content_types,
                    message_created_since=message_created_since,
                    message_created_before=message_created_before,
                    created_since=created_since,
                    created_before=created_before,
                    updated_since=updated_since,
                    updated_before=updated_before,
                    order=order,
                    order_by=order_by,
                    page_size=page_size,
                    page_token=page_token,
                )
                result = await call_project_operation(api_key, project_id, "list_users", ListUsersInput, query=query)
                return dict(result)

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="list_users",
            description="List users (contacts and project agent lines) in the Photon project.",
            coroutine=_impl,
            args_schema=ListUsersArgs,
            tags=["list_users"],
        )

    def _tool_get_user(self) -> StructuredTool:
        async def _impl(user_id: str) -> str:
            async def _call() -> dict[str, Any]:
                api_key, project_id = await self._resolve_credentials()
                result = await call_project_operation(
                    api_key, project_id, "get_user", GetUserInput, path={"userId": user_id}
                )
                return dict(result)

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="get_user",
            description="Fetch a single Photon user by ID (pho_usr_...).",
            coroutine=_impl,
            args_schema=GetUserArgs,
            tags=["get_user"],
        )

    def _tool_list_attachments(self) -> StructuredTool:
        async def _impl(
            created_since: str | None = None,
            created_before: str | None = None,
            updated_since: str | None = None,
            updated_before: str | None = None,
            order: str | None = None,
            order_by: str | None = None,
            page_size: int | None = None,
            page_token: str | None = None,
        ) -> str:
            async def _call() -> dict[str, Any]:
                api_key, project_id = await self._resolve_credentials()
                query: dict[str, Any] = {}
                for key, val in (
                    ("createdSince", created_since),
                    ("createdBefore", created_before),
                    ("updatedSince", updated_since),
                    ("updatedBefore", updated_before),
                    ("order", order),
                    ("orderBy", order_by),
                    ("pageSize", page_size),
                    ("pageToken", page_token),
                ):
                    if val is not None and val != "":
                        query[key] = val
                result = await call_project_operation(
                    api_key, project_id, "list_attachments", ListAttachmentsInput, query=query
                )
                return dict(result)

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="list_attachments",
            description="List attachment metadata records in the Photon project (metadata only, no downloads).",
            coroutine=_impl,
            args_schema=ListAttachmentsArgs,
            tags=["list_attachments"],
        )

    def _tool_get_attachment(self) -> StructuredTool:
        async def _impl(attachment_id: str) -> str:
            async def _call() -> dict[str, Any]:
                api_key, project_id = await self._resolve_credentials()
                result = await call_project_operation(
                    api_key,
                    project_id,
                    "get_attachment",
                    GetAttachmentInput,
                    path={"attachmentId": attachment_id},
                )
                return dict(result)

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="get_attachment",
            description="Fetch metadata (filename, contentType, sizeBytes) for an attachment without downloading it.",
            coroutine=_impl,
            args_schema=GetAttachmentArgs,
            tags=["get_attachment"],
        )

    def _tool_count_messages(self) -> StructuredTool:
        async def _impl(
            space_id: str | None = None,
            perspective_user_id: str | None = None,
            resource_id: str | None = None,
            platform: str | None = None,
            direction: str | None = None,
            exclude_content_types: str | None = None,
            created_since: str | None = None,
            created_before: str | None = None,
            updated_since: str | None = None,
            updated_before: str | None = None,
            interval: str | None = None,
            time_zone: str | None = None,
        ) -> str:
            async def _call() -> dict[str, Any]:
                api_key, project_id = await self._resolve_credentials()
                query = await build_messages_query(
                    api_key,
                    project_id,
                    space_id=space_id,
                    perspective_user_id=perspective_user_id,
                    resource_id=resource_id,
                    platform=platform,
                    direction=direction,
                    exclude_content_types=exclude_content_types,
                    created_since=created_since,
                    created_before=created_before,
                    updated_since=updated_since,
                    updated_before=updated_before,
                    interval=interval,
                    time_zone=time_zone,
                    preferred_from=getattr(self, "from_line", ""),
                )
                result = await call_project_operation(
                    api_key, project_id, "count_messages", CountMessagesInput, query=query
                )
                return dict(result)

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="count_messages",
            description="Count Photon messages matching optional filters, optionally grouped by day.",
            coroutine=_impl,
            args_schema=CountMessagesArgs,
            tags=["count_messages"],
        )

    def _tool_count_spaces(self) -> StructuredTool:
        async def _impl(
            platform: str | None = None,
            participant_handle: str | None = None,
            participant_id: str | None = None,
            message_direction: str | None = None,
            message_resource_id: str | None = None,
            message_exclude_content_types: str | None = None,
            message_created_since: str | None = None,
            message_created_before: str | None = None,
            created_since: str | None = None,
            created_before: str | None = None,
            updated_since: str | None = None,
            updated_before: str | None = None,
        ) -> str:
            async def _call() -> dict[str, Any]:
                api_key, project_id = await self._resolve_credentials()
                query = build_spaces_query(
                    platform=platform,
                    participant_handle=participant_handle,
                    participant_id=participant_id,
                    message_direction=message_direction,
                    message_resource_id=message_resource_id,
                    message_exclude_content_types=message_exclude_content_types,
                    message_created_since=message_created_since,
                    message_created_before=message_created_before,
                    created_since=created_since,
                    created_before=created_before,
                    updated_since=updated_since,
                    updated_before=updated_before,
                )
                result = await call_project_operation(
                    api_key, project_id, "count_spaces", CountSpacesInput, query=query
                )
                return dict(result)

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="count_spaces",
            description="Count Photon Spaces matching optional platform, participant, and time filters.",
            coroutine=_impl,
            args_schema=CountSpacesArgs,
            tags=["count_spaces"],
        )

    def _tool_count_users(self) -> StructuredTool:
        async def _impl(
            platform: str | None = None,
            message_direction: str | None = None,
            message_resource_id: str | None = None,
            message_exclude_content_types: str | None = None,
            message_created_since: str | None = None,
            message_created_before: str | None = None,
            created_since: str | None = None,
            created_before: str | None = None,
            updated_since: str | None = None,
            updated_before: str | None = None,
        ) -> str:
            async def _call() -> dict[str, Any]:
                api_key, project_id = await self._resolve_credentials()
                query = build_users_query(
                    platform=platform,
                    message_direction=message_direction,
                    message_resource_id=message_resource_id,
                    message_exclude_content_types=message_exclude_content_types,
                    message_created_since=message_created_since,
                    message_created_before=message_created_before,
                    created_since=created_since,
                    created_before=created_before,
                    updated_since=updated_since,
                    updated_before=updated_before,
                )
                result = await call_project_operation(api_key, project_id, "count_users", CountUsersInput, query=query)
                return dict(result)

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="count_users",
            description="Count users in the Photon project matching optional filters.",
            coroutine=_impl,
            args_schema=CountUsersArgs,
            tags=["count_users"],
        )

    # ------------------------------------------------------------------
    # Optional write tools (5)
    # ------------------------------------------------------------------

    def _tool_delete_message(self) -> StructuredTool:
        async def _impl(
            space_id: str,
            parent_message_id: str,
            scope: str | None = None,
            reason: str | None = None,
            sender_id: str | None = None,
            idempotency_key: str | None = None,
        ) -> str:
            async def _call() -> dict[str, Any]:
                api_key, project_id = await self._resolve_credentials()
                clean_space = extract_prefixed_id(space_id, "pho_spc_")
                resolved_sender = await self._resolve_sender_for_space(api_key, project_id, clean_space, sender_id)
                content: dict[str, Any] = {"type": "message.delete"}
                if scope:
                    content["scope"] = scope
                if reason:
                    content["reason"] = reason
                body = {
                    "spaceId": clean_space,
                    "senderId": resolved_sender,
                    "parentMessageId": parent_message_id,
                    "content": content,
                }
                return await call_project_operation_once(
                    api_key, project_id, "send_message", SendMessageInput, key=idempotency_key, body=body
                )

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="delete_message",
            description="Delete or unsend a message in a Space (message.delete).",
            coroutine=_impl,
            args_schema=DeleteMessageArgs,
            tags=["delete_message"],
        )

    def _tool_mark_message_read(self) -> StructuredTool:
        async def _impl(message_id: str, idempotency_key: str | None = None) -> str:
            async def _call() -> dict[str, Any]:
                api_key, project_id = await self._resolve_credentials()
                clean_message = extract_prefixed_id(message_id, "pho_msg_")
                message = await call_project_operation(
                    api_key, project_id, "get_message", GetMessageInput, path={"messageId": clean_message}
                )
                space = message.get("space") if isinstance(message, Mapping) else None
                space_id = str(space.get("id") or "") if isinstance(space, Mapping) else ""
                if not space_id:
                    raise ValueError(f"Could not find the Space of message {clean_message}.")
                received_by = message.get("receivedBy")
                reader_id = str(received_by.get("id") or "") if isinstance(received_by, Mapping) else ""
                if not reader_id:
                    reader_id = await self._resolve_sender_for_space(api_key, project_id, space_id, None)
                if message.get("platform") == "imessage":
                    # iMessage reads a whole conversation: Photon marks the Space read for the reading line.
                    marked = await call_project_operation_once(
                        api_key,
                        project_id,
                        "mark_space_read",
                        MarkSpaceReadInput,
                        key=idempotency_key,
                        required_fields=(),
                        path={"spaceId": space_id},
                        query={"actorId": reader_id},
                    )
                    return {"messageId": clean_message, "spaceId": space_id, "read": True, **marked}
                # Other platforms read one message: a message.read Message that replies to it.
                return await call_project_operation_once(
                    api_key,
                    project_id,
                    "send_message",
                    SendMessageInput,
                    key=idempotency_key,
                    body={
                        "spaceId": space_id,
                        "senderId": reader_id,
                        "parentMessageId": clean_message,
                        "content": {"type": "message.read"},
                    },
                )

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="mark_message_read",
            description=(
                "Send a read receipt for an inbound Photon message. On iMessage this marks the whole Space read."
            ),
            coroutine=_impl,
            args_schema=MarkMessageReadArgs,
            tags=["mark_message_read"],
        )

    def _tool_set_space_typing(self) -> StructuredTool:
        async def _impl(space_id: str, typing: bool = True, sender_id: str | None = None) -> str:
            async def _call() -> dict[str, Any]:
                api_key, project_id = await self._resolve_credentials()
                clean_space = extract_prefixed_id(space_id, "pho_spc_")
                resolved_sender = await self._resolve_sender_for_space(api_key, project_id, clean_space, sender_id)
                return await call_project_operation_once(
                    api_key,
                    project_id,
                    "send_message",
                    SendMessageInput,
                    body={
                        "spaceId": clean_space,
                        "senderId": resolved_sender,
                        "content": {"type": "typing", "active": typing},
                    },
                )

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="set_space_typing",
            description="Show or hide the typing indicator in a Photon Space.",
            coroutine=_impl,
            args_schema=SetSpaceTypingArgs,
            tags=["set_space_typing"],
        )

    def _tool_share_contact_profile(self) -> StructuredTool:
        async def _impl(space_id: str, sender_id: str | None = None) -> str:
            async def _call() -> dict[str, Any]:
                api_key, project_id = await self._resolve_credentials()
                clean_space = extract_prefixed_id(space_id, "pho_spc_")
                resolved_sender = await self._resolve_sender_for_space(api_key, project_id, clean_space, sender_id)
                return await call_project_operation_once(
                    api_key,
                    project_id,
                    "send_message",
                    SendMessageInput,
                    body={"spaceId": clean_space, "senderId": resolved_sender, "content": {"type": "profile"}},
                )

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="share_contact_profile",
            description="Share the sending line's contact name and avatar profile with a Space.",
            coroutine=_impl,
            args_schema=ShareContactProfileArgs,
            tags=["share_contact_profile"],
        )

    def _tool_set_chat_background(self) -> StructuredTool:
        async def _impl(
            space_id: str,
            preset: str | None = None,
            clear: bool = False,
            sender_id: str | None = None,
            idempotency_key: str | None = None,
        ) -> str:
            async def _call() -> dict[str, Any]:
                if clear and preset and preset != "none":
                    raise ValueError("Pass either a built-in preset or clear=True, not both.")
                background: dict[str, Any] | None
                if clear or preset == "none":
                    background = None
                elif preset in SPACE_BACKGROUND_PRESETS:
                    background = {"type": "preset", "preset": preset}
                else:
                    raise ValueError(
                        "Provide a built-in background preset or set clear=True. "
                        f"Allowed presets: {', '.join(SPACE_BACKGROUND_PRESETS)}."
                    )
                api_key, project_id = await self._resolve_credentials()
                clean_space = extract_prefixed_id(space_id, "pho_spc_")
                resolved_sender = await self._resolve_sender_for_space(api_key, project_id, clean_space, sender_id)
                result = await call_project_operation_once(
                    api_key,
                    project_id,
                    "update_space",
                    UpdateSpaceInput,
                    key=idempotency_key,
                    required_fields=(),
                    path={"spaceId": clean_space},
                    query={"actorId": resolved_sender},
                    body={"background": background},
                )
                return {"spaceId": clean_space, "background": background, "accepted": True, **result}

            return await self._run_tool(_call)

        return StructuredTool.from_function(
            name="set_chat_background",
            description=(
                "Set a Space's chat background to one of Photon's 24 built-in presets or clear it "
                "(clear=True / preset='none'). Photon applies it in the background. "
                "Does not accept local image files or external URLs."
            ),
            coroutine=_impl,
            args_schema=SetChatBackgroundArgs,
            tags=["set_chat_background"],
        )
