"""Shared query-building helpers for List Messages, List Spaces, and Photon: Toolkit."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from photon_api.v2026_07_01.rpc_generated import GetSpaceInput

from lfx_photon._base import (
    call_project_operation,
    extract_prefixed_id,
    resolve_space_own_agent,
    unwrap_secret,
)

CONTROL_CONTENT_TYPES: frozenset[str] = frozenset({"message.read", "typing", "space.typing.update"})


async def build_messages_query(
    api_key: str,
    project_id: str,
    *,
    space_id: Any = None,
    perspective_user_id: Any = None,
    resource_id: Any = None,
    platform: Any = None,
    direction: Any = None,
    exclude_content_types: Any = None,
    created_since: Any = None,
    created_before: Any = None,
    updated_since: Any = None,
    updated_before: Any = None,
    order: Any = None,
    order_by: Any = None,
    page_size: int | None = None,
    page_token: Any = None,
    interval: Any = None,
    time_zone: Any = None,
    preferred_from: Any = None,
) -> dict[str, Any]:
    """Build and validate a Photon listMessages / countMessages query dict per API 2026-07-01."""
    clean_space = extract_prefixed_id(space_id, "pho_spc_")
    clean_perspective = extract_prefixed_id(perspective_user_id, "pho_usr_")
    clean_resource = unwrap_secret(resource_id)
    clean_platform = unwrap_secret(platform)
    clean_direction = unwrap_secret(direction)
    clean_exclude = unwrap_secret(exclude_content_types)
    clean_created_since = unwrap_secret(created_since)
    clean_created_before = unwrap_secret(created_before)
    clean_updated_since = unwrap_secret(updated_since)
    clean_updated_before = unwrap_secret(updated_before)
    clean_order = unwrap_secret(order)
    clean_order_by = unwrap_secret(order_by)
    clean_page_token = unwrap_secret(page_token)
    clean_interval = unwrap_secret(interval)
    clean_time_zone = unwrap_secret(time_zone)

    if clean_perspective and clean_resource:
        raise ValueError("Cannot combine perspective_user_id with resource_id; supply one or the other.")

    if clean_exclude and not clean_resource:
        raise ValueError("exclude_content_types requires resource_id.")

    uses_user_perspective = bool(clean_perspective) or (bool(clean_space) and not clean_resource)
    if uses_user_perspective:
        disallowed: list[str] = []
        if clean_platform:
            disallowed.append("platform")
        if clean_created_since:
            disallowed.append("created_since")
        if clean_created_before:
            disallowed.append("created_before")
        if clean_updated_since:
            disallowed.append("updated_since")
        if clean_updated_before:
            disallowed.append("updated_before")
        if clean_order_by == "updated_at":
            disallowed.append("order_by='updated_at'")
        if disallowed:
            joined = ", ".join(disallowed)
            raise ValueError(
                f"User-perspective message queries cannot use {joined}. "
                "Omit those filters, or supply resource_id instead of a user perspective."
            )

    if clean_space and not clean_perspective and not clean_resource:
        space = await call_project_operation(
            api_key, project_id, "get_space", GetSpaceInput, path={"spaceId": clean_space}
        )
        if not isinstance(space, Mapping):
            raise ValueError(f"Could not load space {clean_space}.")
        agent = await resolve_space_own_agent(api_key, project_id, space, preferred_from=preferred_from)
        clean_perspective = str(agent["id"])

    query: dict[str, Any] = {}
    pairs: tuple[tuple[str, Any], ...] = (
        ("spaceId", clean_space),
        ("perspectiveUserId", clean_perspective),
        ("resourceId", clean_resource),
        ("platform", clean_platform),
        ("direction", clean_direction),
        ("excludeContentTypes", clean_exclude),
        ("createdSince", clean_created_since),
        ("createdBefore", clean_created_before),
        ("updatedSince", clean_updated_since),
        ("updatedBefore", clean_updated_before),
        ("order", clean_order),
        ("orderBy", clean_order_by),
        ("pageToken", clean_page_token),
        ("interval", clean_interval),
        ("timeZone", clean_time_zone),
    )
    for key, val in pairs:
        if val:
            query[key] = val
    if page_size is not None and page_size > 0:
        query["pageSize"] = int(page_size)
    return query


def build_spaces_query(
    *,
    platform: Any = None,
    participant_handle: Any = None,
    participant_id: Any = None,
    message_direction: Any = None,
    message_resource_id: Any = None,
    message_exclude_content_types: Any = None,
    message_created_since: Any = None,
    message_created_before: Any = None,
    created_since: Any = None,
    created_before: Any = None,
    updated_since: Any = None,
    updated_before: Any = None,
    order: Any = None,
    order_by: Any = None,
    page_size: int | None = None,
    page_token: Any = None,
) -> dict[str, Any]:
    """Build a Photon listSpaces / countSpaces query dict."""
    query: dict[str, Any] = {}
    pairs: tuple[tuple[str, Any], ...] = (
        ("platform", unwrap_secret(platform)),
        ("participantHandle", unwrap_secret(participant_handle)),
        ("participantId", extract_prefixed_id(participant_id, "pho_usr_")),
        ("messageDirection", unwrap_secret(message_direction)),
        ("messageResourceId", unwrap_secret(message_resource_id)),
        ("messageExcludeContentTypes", unwrap_secret(message_exclude_content_types)),
        ("messageCreatedSince", unwrap_secret(message_created_since)),
        ("messageCreatedBefore", unwrap_secret(message_created_before)),
        ("createdSince", unwrap_secret(created_since)),
        ("createdBefore", unwrap_secret(created_before)),
        ("updatedSince", unwrap_secret(updated_since)),
        ("updatedBefore", unwrap_secret(updated_before)),
        ("order", unwrap_secret(order)),
        ("orderBy", unwrap_secret(order_by)),
        ("pageToken", unwrap_secret(page_token)),
    )
    for key, val in pairs:
        if val:
            query[key] = val
    if page_size is not None and page_size > 0:
        query["pageSize"] = int(page_size)
    return query


def build_users_query(
    *,
    platform: Any = None,
    message_direction: Any = None,
    message_resource_id: Any = None,
    message_exclude_content_types: Any = None,
    message_created_since: Any = None,
    message_created_before: Any = None,
    created_since: Any = None,
    created_before: Any = None,
    updated_since: Any = None,
    updated_before: Any = None,
    order: Any = None,
    order_by: Any = None,
    page_size: int | None = None,
    page_token: Any = None,
) -> dict[str, Any]:
    """Build a Photon listUsers / countUsers query dict."""
    query: dict[str, Any] = {}
    pairs: tuple[tuple[str, Any], ...] = (
        ("platform", unwrap_secret(platform)),
        ("messageDirection", unwrap_secret(message_direction)),
        ("messageResourceId", unwrap_secret(message_resource_id)),
        ("messageExcludeContentTypes", unwrap_secret(message_exclude_content_types)),
        ("messageCreatedSince", unwrap_secret(message_created_since)),
        ("messageCreatedBefore", unwrap_secret(message_created_before)),
        ("createdSince", unwrap_secret(created_since)),
        ("createdBefore", unwrap_secret(created_before)),
        ("updatedSince", unwrap_secret(updated_since)),
        ("updatedBefore", unwrap_secret(updated_before)),
        ("order", unwrap_secret(order)),
        ("orderBy", unwrap_secret(order_by)),
        ("pageToken", unwrap_secret(page_token)),
    )
    for key, val in pairs:
        if val:
            query[key] = val
    if page_size is not None and page_size > 0:
        query["pageSize"] = int(page_size)
    return query


def filter_control_messages(page: Mapping[str, Any]) -> dict[str, Any]:
    """Drop message.read and typing (or legacy space.typing.update) control records from a message page."""
    raw_items = page.get("items")
    if not isinstance(raw_items, list):
        return dict(page)
    filtered = []
    for item in raw_items:
        if isinstance(item, Mapping):
            content = item.get("content")
            if isinstance(content, Mapping):
                content_type = content.get("type")
                if isinstance(content_type, str) and content_type in CONTROL_CONTENT_TYPES:
                    continue
        filtered.append(item)
    return {**page, "items": filtered}
