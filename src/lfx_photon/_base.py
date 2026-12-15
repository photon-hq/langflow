"""Shared Photon API client, credential/project resolution, agent-line filtering,
combobox refresh helpers, and base component class.

This module intentionally lives outside ``components/photon/`` because ``lfx``'s
extension loader auto-registers every ``*Component`` subclass declared inside the
bundle component directory.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import mimetypes
import os
import re
from collections.abc import Mapping, Sequence
from email.utils import getaddresses
from pathlib import Path
from typing import Any
from uuid import uuid4

from lfx.custom import Component
from lfx.io import SecretStrInput, StrInput
from lfx.schema.data import Data
from lfx.schema.image import get_files
from lfx.schema.message import Message
from lfx.services.deps import get_variable_service, session_scope
from lfx.services.variable.exceptions import VariableNotFoundError
from lfx.services.variable.request_scope import get_active_request_variables, is_env_fallback_disabled
from lfx.utils.env_var_security import safe_getenv
from photon_api import ApiError, ApiVersionError, ResponseValidationError, TransportError, UploadFile
from photon_api.v2026_07_01 import AsyncPhoton
from photon_api.v2026_07_01.rpc_generated import (
    CreateOrGetSpaceInput,
    CreateOrGetUserInput,
    GetSpaceInput,
    GetUserInput,
    ListResourcesInput,
    ListSpacesInput,
    ListUsersInput,
    UploadAttachmentInput,
)
from pydantic import BaseModel, SecretStr, ValidationError

from lfx_photon import __version__

PLATFORMS: list[str] = ["imessage", "sms", "whatsapp", "whatsapp_business", "email", "telegram"]
TEXT_FORMATS: list[str] = ["plain", "markdown", "html"]

DEFAULT_API_URL = "https://api.photon.codes"
API_URL_ENV_VAR = "PHOTON_API_URL"
DEFAULT_API_KEY_VAR = "PHOTON_API_KEY"
DEFAULT_PROJECT_ID_VAR = "PHOTON_PROJECT_ID"

MAX_USER_PAGES = 5
USER_PAGE_SIZE = 100
RESOURCE_PAGE_SIZE = 200
SPACE_DROPDOWN_PAGE_SIZE = 50
MAX_PAGINATION_PAGES = 50

# Write operations whose Photon 0.13.0 (API 2026-07-01) input models accept Idempotency-Key.
KEYED_WRITE_OPERATIONS: frozenset[str] = frozenset(
    {"send_message", "upload_attachment", "create_or_get_space", "mark_space_read", "update_space"}
)


class PhotonAPIError(ValueError):
    """A deterministic 4xx error returned by the Photon API."""

    def __init__(
        self,
        message: str,
        *,
        status: int,
        code: str | None = None,
        detail: str | None = None,
        request_id: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.detail = detail
        self.request_id = request_id
        self.headers = dict(headers) if headers else {}


class UnknownOutcomeError(ValueError):
    """Photon may have handled the request, but timed out, disconnected, or returned 5xx."""

    def __init__(self, message: str, *, idempotency_key: str | None = None) -> None:
        super().__init__(message)
        self.idempotency_key = idempotency_key


class SpacePendingError(ValueError):
    """Photon accepted a new Space (202 with no body) and is still creating it, so it has no ID yet."""

    def __init__(self, message: str, *, idempotency_key: str) -> None:
        super().__init__(message)
        self.idempotency_key = idempotency_key


def api_base_url() -> str:
    """Return the Photon API base URL, overridden only via server env PHOTON_API_URL."""
    override = (os.getenv(API_URL_ENV_VAR) or "").strip()
    return override.rstrip("/") if override else DEFAULT_API_URL


def extract_text(value: Any) -> str:
    """Extract raw text from a Message, Data, or string without stripping internal formatting."""
    if value is None:
        return ""
    if isinstance(value, Message):
        return str(value.text or "")
    if isinstance(value, Data) and isinstance(value.data, Mapping):
        return str(value.data.get(value.text_key) or "")
    return str(value)


def unwrap_secret(value: Any) -> str:
    """Convert a SecretStr, Message, or string-like input into a stripped string."""
    if value is None:
        return ""
    if isinstance(value, SecretStr):
        return value.get_secret_value().strip()
    get_secret = getattr(value, "get_secret_value", None)
    if callable(get_secret):
        return str(get_secret()).strip()
    if isinstance(value, Message):
        return str(value.text or "").strip()
    if isinstance(value, Data):
        text_val = value.data.get(value.text_key, "") if isinstance(value.data, Mapping) else ""
        return str(text_val or "").strip()
    return str(value).strip()


_TRAILING_PAREN_ID_RE = re.compile(r"\(([A-Za-z0-9_-]+)\)\s*$")


def extract_prefixed_id(value: Any, prefix: str) -> str:
    """Extract a typed Photon ID (e.g. pho_prj_...) from a raw value or combobox label."""
    text = unwrap_secret(value)
    if not text:
        return ""
    if text.startswith(prefix):
        return text
    match = _TRAILING_PAREN_ID_RE.search(text)
    if match and match.group(1).startswith(prefix):
        return match.group(1)
    return text


def format_from_option(user: Mapping[str, Any]) -> str:
    """Format an owned agent user for the From combobox."""
    user_id = str(user.get("id") or "").strip()
    platform = str(user.get("platform") or "").strip()
    handle = str(user.get("handle") or "").strip()
    if platform and handle:
        return f"[{platform}] {handle} ({user_id})"
    if handle:
        return f"{handle} ({user_id})"
    return user_id


def format_space_option(space: Mapping[str, Any]) -> str:
    """Format a recent space for the Space combobox."""
    space_id = str(space.get("id") or "").strip()
    platform = str(space.get("platform") or "").strip()
    kind = str(space.get("kind") or "").strip()
    label = " ".join(part for part in (f"[{platform}]" if platform else "", kind) if part)
    return f"{label} ({space_id})" if label else space_id


def _issue_reason(issue: Mapping[str, Any]) -> str:
    field = str(issue.get("path") or "").lstrip("/")
    message = str(issue.get("message") or "")
    return f"{field}: {message}" if field else message


def format_api_error(error: ApiError) -> tuple[str, str | None, str | None]:
    """Return (formatted_message, code, detail) for an ApiError."""
    problem = error.body if isinstance(error.body, Mapping) else {}
    raw_code = problem.get("code")
    code = raw_code if isinstance(raw_code, str) and raw_code else None
    code_part = f" ({code})" if code else ""
    raw_issues = problem.get("issues")
    issues: list[str] = []
    if isinstance(raw_issues, Sequence) and not isinstance(raw_issues, str | bytes):
        for issue in raw_issues:
            if isinstance(issue, Mapping) and isinstance(issue.get("message"), str):
                issues.append(_issue_reason(issue))
    raw_detail = problem.get("detail")
    raw_title = problem.get("title")
    detail_str = (
        raw_detail
        if isinstance(raw_detail, str) and raw_detail.strip()
        else "; ".join(dict.fromkeys(issues))
        if issues
        else raw_title
        if isinstance(raw_title, str) and raw_title.strip()
        else None
    )
    if detail_str:
        return f"Photon API HTTP {error.status}{code_part}: {detail_str.rstrip('.')}.", code, detail_str
    return f"Photon API HTTP {error.status}{code_part}.", code, None


def _dump_model(result: Any) -> Any:
    if isinstance(result, bytes):
        return result
    if hasattr(result, "model_dump"):
        return result.model_dump(mode="json", by_alias=True)
    return result


def new_photon_client(api_key: str) -> AsyncPhoton:
    """Create an AsyncPhoton client configured with PHOTON_API_URL, Bearer auth, and user-agent."""
    return AsyncPhoton(
        base_url=api_base_url(),
        headers={"Authorization": f"Bearer {api_key}"},
        user_agent=f"lfx-photon/{__version__}",
    )


async def _run_sdk_call(coro: Any) -> Any:
    try:
        result = await coro
    except ApiError as error:
        formatted, code, detail = format_api_error(error)
        if error.status >= 500:
            raise UnknownOutcomeError(formatted) from None
        raise PhotonAPIError(
            formatted,
            status=error.status,
            code=code,
            detail=detail,
            request_id=error.request_id,
            headers=error.headers,
        ) from None
    except ApiVersionError as error:
        if error.origin.kind == "http":
            http_error = error.origin.error
            formatted, code, detail = format_api_error(http_error)
            raise PhotonAPIError(
                formatted,
                status=http_error.status,
                code=code or error.code,
                detail=detail,
                request_id=http_error.request_id,
                headers=http_error.headers,
            ) from None
        status = 410 if error.code == "RETIRED_API_VERSION" else 400
        raise PhotonAPIError(
            f"Photon API HTTP {status} ({error.code}): {str(error).rstrip('.')}.",
            status=status,
            code=error.code,
            detail=str(error),
        ) from None
    except TransportError:
        raise UnknownOutcomeError(f"Cannot reach Photon at {api_base_url()}, or the request timed out.") from None
    except ResponseValidationError as error:
        try:
            return json.loads(error.raw_body)
        except (ValueError, TypeError):
            raise UnknownOutcomeError(f"Photon API returned an unreadable HTTP {error.status} response.") from None
    return _dump_model(result)


async def call_project_operation(
    api_key: str,
    project_id: str,
    operation: str,
    input_type: type[BaseModel],
    *,
    client: AsyncPhoton | None = None,
    **request: Any,
) -> Any:
    """Run one project-level Photon operation and return raw JSON (lowerCamelCase) or bytes."""
    path_arg = dict(request.pop("path", {}))
    path_arg.setdefault("id", project_id)
    try:
        payload = input_type.model_validate({**request, "path": path_arg})
    except ValidationError as error:
        fields = "; ".join(f"{'.'.join(map(str, issue['loc']))}: {issue['msg']}" for issue in error.errors())
        raise ValueError(f"Invalid input for Photon: {fields}.") from None
    if client is not None:
        return await _run_sdk_call(getattr(client.projects, operation)(payload))
    async with new_photon_client(api_key) as photon:
        return await _run_sdk_call(getattr(photon.projects, operation)(payload))


async def call_project_operation_once(
    api_key: str,
    project_id: str,
    operation: str,
    input_type: type[BaseModel],
    key: str | None = None,
    *,
    retry_key: str | None = None,
    required_fields: Sequence[str] = ("id",),
    **request: Any,
) -> dict[str, Any]:
    """Run a keyed write operation with Idempotency-Key and append local idempotencyKey.

    Pass ``required_fields=()`` for operations that may answer ``202`` / ``204`` with no body;
    an empty response then returns only ``{"idempotencyKey": ...}``.
    """
    if operation not in KEYED_WRITE_OPERATIONS:
        raise ValueError(f"Operation {operation!r} does not accept Idempotency-Key.")
    idempotency_key = (key or "").strip() or str(uuid4())
    reported_retry_key = (retry_key or "").strip() or idempotency_key
    headers = dict(request.pop("headers", {}))
    headers["Idempotency-Key"] = idempotency_key
    try:
        result = await call_project_operation(
            api_key,
            project_id,
            operation,
            input_type,
            headers=headers,
            **request,
        )
    except UnknownOutcomeError as error:
        raise UnknownOutcomeError(
            f"{error} Photon may have handled this request; retry with idempotencyKey {reported_retry_key}.",
            idempotency_key=reported_retry_key,
        ) from None
    if result is None and not required_fields:
        return {"idempotencyKey": idempotency_key}
    if not isinstance(result, dict):
        raise UnknownOutcomeError(
            f"Unexpected Photon response type for {operation}: {type(result).__name__}. "
            f"Photon may have handled this request; retry with idempotencyKey {reported_retry_key}.",
            idempotency_key=reported_retry_key,
        )
    for field in required_fields:
        if not result.get(field):
            raise UnknownOutcomeError(
                f"Photon {operation} response did not include {field}. "
                f"Photon may have handled this request; retry with idempotencyKey {reported_retry_key}.",
                idempotency_key=reported_retry_key,
            )
    return {**result, "idempotencyKey": idempotency_key}


def derive_sub_key(base_key: str, suffix: str) -> str:
    """Deterministically derive a secondary idempotency key from a parent send key."""
    return f"{hashlib.sha256(base_key.encode()).hexdigest()}.{suffix}"


def is_owned_active_agent(
    user: Mapping[str, Any],
    active_resource_ids: set[str] | None,
) -> bool:
    """Platform-aware filter determining whether a Photon user is an active project agent line.

    Avoids ENG-7210:
    - Telegram: TelegramUserDetails has only ``resourceId`` (no ``managedBy``). Require
      ``details.resourceId`` to be present AND (when active resources were loaded) active,
      excluding foreign group bots (``details: {}``).
    - Other platforms (iMessage, WhatsApp, WhatsApp Business, SMS, Email): exclude entries
      with ``details.managedBy``; when ``details.resourceId`` is present, require it to be
      active (when active resources were loaded), while preserving shared lines that omit
      ``details.resourceId``.
    """
    if user.get("kind") != "agent":
        return False
    platform = str(user.get("platform") or "")
    raw_details = user.get("details")
    details: Mapping[str, Any] = raw_details if isinstance(raw_details, Mapping) else {}
    raw_resource_id = details.get("resourceId")
    resource_id = raw_resource_id.strip() if isinstance(raw_resource_id, str) and raw_resource_id.strip() else None

    if platform == "telegram":
        if resource_id is None:
            return False
        return active_resource_ids is None or resource_id in active_resource_ids

    raw_managed_by = details.get("managedBy")
    if isinstance(raw_managed_by, str) and raw_managed_by.strip():
        return False
    if raw_managed_by is not None and not isinstance(raw_managed_by, str):
        return False
    if resource_id is not None:
        return active_resource_ids is None or resource_id in active_resource_ids
    return True


async def list_active_resource_ids(
    api_key: str,
    project_id: str,
    *,
    client: AsyncPhoton | None = None,
) -> set[str] | None:
    """Paginate platforms.listResources(state='active') across all pages.

    Degrades gracefully to ``None`` when the API key lacks ``platforms:read`` (403)
    or cannot list platform resources.
    """
    active_ids: set[str] = set()
    page_token: str | None = None
    seen_tokens: set[str] = set()

    async def _scan(photon: AsyncPhoton) -> set[str] | None:
        nonlocal page_token
        for _ in range(MAX_PAGINATION_PAGES):
            query: dict[str, Any] = {"state": "active", "pageSize": RESOURCE_PAGE_SIZE}
            if page_token:
                query["pageToken"] = page_token
            payload = ListResourcesInput.model_validate({"path": {"projectId": project_id}, "query": query})
            try:
                page = await _run_sdk_call(photon.projects.platforms.list_resources(payload))
            except PhotonAPIError as error:
                if error.status in (401, 403, 404):
                    return None
                raise
            resources = page.get("resources") if isinstance(page, Mapping) else None
            if isinstance(resources, list):
                for resource in resources:
                    if isinstance(resource, Mapping):
                        res_id = resource.get("id")
                        if isinstance(res_id, str) and res_id:
                            active_ids.add(res_id)
            next_token = page.get("nextPageToken") if isinstance(page, Mapping) else None
            if not isinstance(next_token, str) or not next_token or next_token in seen_tokens:
                break
            seen_tokens.add(next_token)
            page_token = next_token
        return active_ids

    if client is not None:
        return await _scan(client)
    async with new_photon_client(api_key) as photon:
        return await _scan(photon)


async def _scan_project_agent_users(
    api_key: str,
    project_id: str,
    *,
    max_pages: int = MAX_USER_PAGES,
    platform: str | None = None,
    client: AsyncPhoton | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Scan up to ``max_pages`` pages of listUsers and return (owned_active_agents, truncated)."""

    async def _collect(photon: AsyncPhoton) -> tuple[list[dict[str, Any]], bool]:
        raw_agents: list[dict[str, Any]] = []
        page_token: str | None = None
        seen_tokens: set[str] = set()
        truncated = False
        for _ in range(max_pages):
            query: dict[str, Any] = {"pageSize": USER_PAGE_SIZE}
            if platform:
                query["platform"] = platform
            if page_token:
                query["pageToken"] = page_token
            page = await call_project_operation(
                api_key, project_id, "list_users", ListUsersInput, client=photon, query=query
            )
            items = page.get("items") if isinstance(page, Mapping) else None
            if isinstance(items, list):
                for user in items:
                    if isinstance(user, dict) and user.get("kind") == "agent":
                        raw_agents.append(user)
            next_token = page.get("nextPageToken") if isinstance(page, Mapping) else None
            if not isinstance(next_token, str) or not next_token or next_token in seen_tokens:
                break
            seen_tokens.add(next_token)
            page_token = next_token
        else:
            truncated = True

        if not raw_agents:
            return [], truncated
        active_resource_ids = await list_active_resource_ids(api_key, project_id, client=photon)
        return [user for user in raw_agents if is_owned_active_agent(user, active_resource_ids)], truncated

    if client is not None:
        return await _collect(client)
    async with new_photon_client(api_key) as photon:
        return await _collect(photon)


async def list_project_agent_users(
    api_key: str,
    project_id: str,
    *,
    client: AsyncPhoton | None = None,
) -> list[dict[str, Any]]:
    """Scan up to 5 pages (500 users) of listUsers and return owned active agent lines."""
    agents, _truncated = await _scan_project_agent_users(api_key, project_id, max_pages=MAX_USER_PAGES, client=client)
    return agents


async def list_recent_spaces(
    api_key: str, project_id: str, limit: int = SPACE_DROPDOWN_PAGE_SIZE
) -> list[dict[str, Any]]:
    """List recent spaces for the Space combobox."""
    page = await call_project_operation(
        api_key,
        project_id,
        "list_spaces",
        ListSpacesInput,
        query={"pageSize": limit, "order": "desc", "orderBy": "updated_at"},
    )
    items = page.get("items") if isinstance(page, Mapping) else None
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def _is_dedicated_agent(user: Mapping[str, Any]) -> bool:
    details = user.get("details")
    return isinstance(details, Mapping) and details.get("type") == "dedicated"


async def resolve_from_agent(
    api_key: str,
    project_id: str,
    raw_from: Any,
    *,
    agents: Sequence[dict[str, Any]] | None = None,
    platform: str | None = None,
    client: AsyncPhoton | None = None,
) -> dict[str, Any]:
    """Resolve a From field value (combobox label, pho_usr_..., or handle) to an agent user dict."""
    extracted = extract_prefixed_id(raw_from, "pho_usr_")
    if not extracted:
        raise ValueError("From line is required.")
    if extracted.startswith("pho_usr_"):
        if agents is not None:
            for agent in agents:
                if agent.get("id") == extracted:
                    return agent

        async def _direct_lookup(photon: AsyncPhoton) -> dict[str, Any]:
            user = await call_project_operation(
                api_key, project_id, "get_user", GetUserInput, client=photon, path={"userId": extracted}
            )
            if not isinstance(user, dict):
                raise ValueError(f"Could not resolve Photon sender {extracted}.")
            if user.get("kind") != "agent":
                raise ValueError(f"User {extracted} is not a project agent line.")
            details = user.get("details")
            has_resource_id = isinstance(details, Mapping) and bool(details.get("resourceId"))
            active_resource_ids = (
                await list_active_resource_ids(api_key, project_id, client=photon) if has_resource_id else None
            )
            if not is_owned_active_agent(user, active_resource_ids):
                raise ValueError(f"User {extracted} is not an active sending line owned by this project.")
            return user

        if client is not None:
            return await _direct_lookup(client)
        async with new_photon_client(api_key) as photon:
            return await _direct_lookup(photon)

    truncated = False
    if agents is not None:
        candidate_agents = [a for a in agents if not platform or a.get("platform") == platform]
    else:
        candidate_agents, truncated = await _scan_project_agent_users(
            api_key, project_id, max_pages=MAX_PAGINATION_PAGES, platform=platform, client=client
        )
    lowered = extracted.lower()
    matches = [agent for agent in candidate_agents if str(agent.get("handle") or "").strip().lower() == lowered]
    if len(matches) > 1:
        ids = ", ".join(f"{m.get('platform')}:{m.get('id')}" for m in matches)
        raise ValueError(
            f"Multiple active lines match handle {extracted!r} ({ids}). "
            "Select the exact line or paste its pho_usr_... ID."
        )
    if truncated:
        raise ValueError(
            f"Project has more users than could be scanned to uniquely resolve handle {extracted!r}. "
            "Select the line from the From dropdown or paste its pho_usr_... ID."
        )
    if len(matches) == 1:
        return matches[0]
    raise ValueError(
        f"No active project line matched {extracted!r}. Refresh the From dropdown or paste a pho_usr_... ID."
    )


async def resolve_space_own_agent(
    api_key: str,
    project_id: str,
    space: Mapping[str, Any],
    preferred_from: Any = None,
) -> dict[str, Any]:
    """Resolve the project's own active agent line for an existing space.

    Shared by Send Message, Send Attachment, List Messages, and Photon: Toolkit.
    Only returns ``preferred_from`` when it is a participant of ``space`` (or when
    ``participantIds`` is unavailable); otherwise falls back to the space's own active agent.
    """
    raw_participants = space.get("participantIds")
    participant_ids = (
        [str(pid) for pid in raw_participants if isinstance(pid, str) and pid]
        if isinstance(raw_participants, list)
        else []
    )
    participant_set = set(participant_ids)

    async with new_photon_client(api_key) as photon:
        agents: list[dict[str, Any]] | None = None
        if unwrap_secret(preferred_from):
            extracted = extract_prefixed_id(preferred_from, "pho_usr_")
            # Fast-path: when preferred_from is a pho_usr_... ID already outside participant_set, skip get_user.
            if not (extracted.startswith("pho_usr_") and participant_set and extracted not in participant_set):
                if not extracted.startswith("pho_usr_"):
                    agents = await list_project_agent_users(api_key, project_id, client=photon)
                try:
                    preferred_agent = await resolve_from_agent(
                        api_key, project_id, preferred_from, agents=agents, client=photon
                    )
                except ValueError:
                    preferred_agent = None
                if preferred_agent is not None and (
                    not participant_set or preferred_agent.get("id") in participant_set
                ):
                    return preferred_agent

        space_platform = str(space.get("platform") or "").strip() or None
        if agents is None:
            agents, _truncated = await _scan_project_agent_users(
                api_key, project_id, max_pages=MAX_PAGINATION_PAGES, platform=space_platform, client=photon
            )
        in_space = [agent for agent in agents if agent.get("id") in participant_set]
        if not in_space and participant_ids:
            # Fallback when the project exceeds the listUsers scan cap on this platform.
            active_resource_ids = await list_active_resource_ids(api_key, project_id, client=photon)
            for pid in participant_ids[:50]:
                try:
                    user = await call_project_operation(
                        api_key, project_id, "get_user", GetUserInput, client=photon, path={"userId": pid}
                    )
                except PhotonAPIError:
                    continue
                if isinstance(user, dict) and is_owned_active_agent(user, active_resource_ids):
                    in_space.append(user)

    if len(in_space) == 1:
        return in_space[0]
    if len(in_space) > 1:
        dedicated = [agent for agent in in_space if _is_dedicated_agent(agent)]
        if len(dedicated) == 1:
            return dedicated[0]
        return in_space[0]

    raise ValueError(
        f"Could not determine this project's sending line for space {space.get('id')}. "
        "Select a From line or pass its pho_usr_... ID."
    )


def order_space_participants(
    platform: str,
    agent_user: Mapping[str, Any] | None,
    participant_ids: Sequence[str],
) -> list[str]:
    """Deduplicate participant IDs and add the sending agent when missing.

    Photon API 2026-07-01 ignores participant order; ``actorId`` selects the line that creates the Space.
    """
    ordered: list[str] = []
    agent_id = str(agent_user.get("id") or "") if agent_user else ""
    if agent_id and (
        platform == "imessage" or _is_dedicated_agent(agent_user or {}) or agent_id not in participant_ids
    ):
        ordered.append(agent_id)
    for pid in participant_ids:
        clean = pid.strip()
        if clean and clean not in ordered:
            ordered.append(clean)
    return ordered


async def create_or_get_space_once(
    api_key: str,
    project_id: str,
    *,
    platform: str,
    participant_ids: Sequence[str],
    actor_id: str | None = None,
    key: str | None = None,
    retry_key: str | None = None,
) -> dict[str, Any]:
    """Create or get a Space with Idempotency-Key, passing the creating line as ``actorId``.

    Photon answers ``202`` with no body while it creates a new Space in the background, and caches
    that ``202`` response for the same ``Idempotency-Key``. There is no Space ID to use yet, so
    this raises :class:`SpacePendingError`; callers should look up the Space via ``list_spaces``
    (or the ``space.created`` webhook) instead of replaying the same key.
    """
    request: dict[str, Any] = {"body": {"platform": platform, "participantIds": list(participant_ids)}}
    if actor_id:
        request["query"] = {"actorId": actor_id}
    space = await call_project_operation_once(
        api_key,
        project_id,
        "create_or_get_space",
        CreateOrGetSpaceInput,
        key=key,
        retry_key=retry_key,
        required_fields=(),
        **request,
    )
    if not space.get("id"):
        retry = (retry_key or "").strip() or str(space["idempotencyKey"])
        raise SpacePendingError(
            "Photon accepted the Space and is creating it in the background, so it has no ID yet "
            f"(idempotencyKey {retry}). Do not replay the same Idempotency-Key (it will keep returning 202); "
            "check list_spaces or the space.created webhook, then send to the Space ID once it exists.",
            idempotency_key=retry,
        )
    return space


async def resolve_send_target(
    api_key: str,
    project_id: str,
    *,
    space_value: Any,
    from_value: Any,
    to_value: Any,
    idempotency_key: str,
) -> tuple[str, str, str]:
    """Resolve (space_id, sender_id, platform) from either Space or From + To."""
    space_id = extract_prefixed_id(space_value, "pho_spc_")
    from_text = unwrap_secret(from_value)
    to_handle = unwrap_secret(to_value)

    if space_id and to_handle:
        raise ValueError("Provide either Space or From + To, not both.")
    if not space_id and not to_handle:
        raise ValueError("Provide either an existing Space or both From and To.")

    if space_id:
        space = await call_project_operation(
            api_key, project_id, "get_space", GetSpaceInput, path={"spaceId": space_id}
        )
        if not isinstance(space, dict):
            raise ValueError(f"Could not load space {space_id}.")
        platform = str(space.get("platform") or "")
        if from_text:
            sender = await resolve_from_agent(api_key, project_id, from_text)
            participant_ids = space.get("participantIds") or []
            if participant_ids and sender.get("id") not in participant_ids:
                raise ValueError(
                    f"Selected From line {sender.get('id')} is not a participant in space {space_id}. "
                    "Clear From to use the space's own sending line, or choose a line in that space."
                )
        else:
            sender = await resolve_space_own_agent(api_key, project_id, space)
        return space_id, str(sender["id"]), platform

    if not from_text:
        raise ValueError("From is required when sending to a To handle.")
    sender = await resolve_from_agent(api_key, project_id, from_text)
    platform = str(sender.get("platform") or "")
    if platform == "telegram":
        raise ValueError(
            "Telegram does not support creating new conversations from From + To. "
            "Select an existing Space initiated by the user instead."
        )
    recipient = await call_project_operation(
        api_key,
        project_id,
        "create_or_get_user",
        CreateOrGetUserInput,
        body={"platform": platform, "handle": to_handle},
    )
    if not isinstance(recipient, dict) or not recipient.get("id"):
        raise ValueError(f"Could not resolve recipient {to_handle!r} on {platform}.")
    participants = order_space_participants(platform, sender, [str(sender["id"]), str(recipient["id"])])
    space = await create_or_get_space_once(
        api_key,
        project_id,
        platform=platform,
        participant_ids=participants,
        actor_id=str(sender["id"]),
        key=derive_sub_key(idempotency_key, "space"),
        retry_key=idempotency_key,
    )
    return str(space["id"]), str(sender["id"]), platform


def parse_email_mailboxes(raw: Any, field_label: str) -> list[dict[str, str]] | None:
    """Parse comma-separated email addresses ('a@b.com, Name <c@d.com>') into Photon mailboxes."""
    text = unwrap_secret(raw)
    if not text:
        return None
    mailboxes: list[dict[str, str]] = []
    for display_name, address in getaddresses([text]):
        addr = address.strip()
        if not addr:
            continue
        item: dict[str, str] = {"address": addr}
        name = display_name.strip()
        if name:
            item["name"] = name
        mailboxes.append(item)
    if not mailboxes:
        raise ValueError(f"{field_label} does not contain a valid email address.")
    return mailboxes


def build_email_options(
    *,
    subject: Any = None,
    to: Any = None,
    cc: Any = None,
    bcc: Any = None,
    reply_to: Any = None,
) -> dict[str, Any] | None:
    """Build Photon SendEmailOptions dict if any email field is provided."""
    options: dict[str, Any] = {}
    subject_str = unwrap_secret(subject)
    if subject_str:
        options["subject"] = subject_str
    for key, raw, label in (
        ("to", to, "Email To"),
        ("cc", cc, "Email CC"),
        ("bcc", bcc, "Email BCC"),
        ("replyTo", reply_to, "Email Reply-To"),
    ):
        parsed = parse_email_mailboxes(raw, label)
        if parsed:
            options[key] = parsed
    return options or None


def extract_file_paths(value: Any) -> list[str]:
    """Extract Langflow file paths from a FileInput value, Message, Data, or list thereof."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, Path):
        return [str(value)]
    if isinstance(value, Message):
        return [str(getattr(file, "path", file)) for file in (value.files or []) if file]
    if isinstance(value, Data):
        if isinstance(value.data, Mapping) and value.data.get("file_path"):
            return [str(value.data["file_path"])]
        return []
    if isinstance(value, Mapping):
        if value.get("file_path"):
            return [str(value["file_path"])]
        return []
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        paths: list[str] = []
        for item in value:
            paths.extend(extract_file_paths(item))
        return paths
    return []


async def read_langflow_file(path: str) -> bytes:
    """Read file bytes from Langflow storage or a local file path."""
    try:
        loaded = await get_files([path])
        if loaded and isinstance(loaded[0], bytes):
            return loaded[0]
    except FileNotFoundError:
        pass
    local = Path(path)
    if local.is_file():
        return await asyncio.to_thread(local.read_bytes)
    raise FileNotFoundError(f"File not found: {path}")


async def upload_file_attachment(
    api_key: str,
    project_id: str,
    *,
    path: str,
    data: bytes,
    idempotency_key: str,
    retry_key: str | None = None,
) -> dict[str, Any]:
    """Upload raw bytes to Photon using photonhq-api UploadFile and Idempotency-Key."""
    content_type = mimetypes.guess_type(path)[0] or "application/octet-stream"
    filename = Path(path).name or "attachment"
    upload = UploadFile(data=data, content_type=content_type, filename=filename)
    return await call_project_operation_once(
        api_key,
        project_id,
        "upload_attachment",
        UploadAttachmentInput,
        key=idempotency_key,
        retry_key=retry_key,
        body=upload,
    )


async def _lookup_global_variable(component: Component, var_name: str, field_name: str) -> str:
    """Resolve a Langflow Global Variable across DB, request_scope/VariableService, and env."""
    # Layer 1: Langflow DB / graph.context["request_variables"] via Component.get_variable.
    try:
        async with session_scope() as session:
            val = await component.get_variable(var_name, field_name, session)
        resolved = unwrap_secret(val)
        if resolved:
            return resolved
    except (VariableNotFoundError, ValueError, TypeError, AttributeError, RuntimeError):
        pass

    # Layer 2: Request-scoped variables & standalone lfx VariableService.
    active_request_vars = get_active_request_variables()
    if active_request_vars:
        header_key = f"x-langflow-global-var-{var_name.lower().replace('_', '-')}"
        for key in (var_name, header_key):
            resolved = unwrap_secret(active_request_vars.get(key))
            if resolved:
                return resolved
    variable_service = get_variable_service()
    if variable_service is not None:
        try:
            svc_val = await variable_service.get_variable(var_name)
            resolved = unwrap_secret(svc_val)
            if resolved:
                return resolved
        except (VariableNotFoundError, ValueError, TypeError, AttributeError):
            pass

    # Layer 3: Process environment fallback (honoring no_env_fallback).
    if not is_env_fallback_disabled():
        env_val = safe_getenv(var_name)
        resolved = unwrap_secret(env_val)
        if resolved:
            return resolved

    return ""


def _vertex_project_template(component: Component) -> tuple[bool, str]:
    """Return ``(load_from_db, value)`` from the component's Langflow vertex template when present."""
    vertex = getattr(component, "_vertex", None)
    data = getattr(vertex, "data", None)
    if not isinstance(data, Mapping):
        return False, ""
    node = data.get("node")
    template = node.get("template") if isinstance(node, Mapping) else None
    project_cfg = template.get("project") if isinstance(template, Mapping) else None
    if not isinstance(project_cfg, Mapping):
        return False, ""
    return bool(project_cfg.get("load_from_db")), unwrap_secret(project_cfg.get("value", ""))


async def resolve_project_id(
    component: Component,
    raw_project: Any = None,
    *,
    load_from_db: bool | None = None,
) -> str:
    """Resolve the Photon project ID with crash-safe 3-layer Generic Global Variable fallback.

    1. Explicit ``pho_prj_...`` ID (or legacy ``Name (pho_prj_...)`` label).
    2. Global Variable lookup when ``load_from_db=True`` or when ``project`` equals
       ``PHOTON_PROJECT_ID``:
       - Langflow ``Component.get_variable(var_name, "project", session)`` (note: Langflow's
         ``StrInput`` accepts Generic Global Variables and rejects Credential variables).
       - Standalone ``lfx`` request_scope / ``get_variable_service().get_variable(var_name)``.
       - Process environment ``safe_getenv(var_name)`` when ``not is_env_fallback_disabled()``.
    3. When the component's template binds ``project`` to an explicit Global Variable
       (for example ``STAGING_PROJECT_ID``) and Langflow hydration set the field to ``None``
       because that variable was missing, resolve only that selected variable and return ``""``
       rather than falling back to ``PHOTON_PROJECT_ID``. Default fallback to
       ``PHOTON_PROJECT_ID`` applies only when ``project`` is deliberately empty or absent.
    """
    tpl_load_from_db, tpl_value = _vertex_project_template(component) if raw_project is None else (False, "")
    effective_load_from_db = tpl_load_from_db if load_from_db is None else load_from_db

    candidate = unwrap_secret(raw_project if raw_project is not None else getattr(component, "project", ""))
    if candidate:
        extracted = extract_prefixed_id(candidate, "pho_prj_")
        if extracted.startswith("pho_prj_"):
            return extracted
        if effective_load_from_db or candidate == DEFAULT_PROJECT_ID_VAR:
            resolved = await _lookup_global_variable(component, candidate, "project")
            return extract_prefixed_id(resolved, "pho_prj_") if resolved else ""
        return extracted

    if tpl_load_from_db and tpl_value:
        resolved = await _lookup_global_variable(component, tpl_value, "project")
        return extract_prefixed_id(resolved, "pho_prj_") if resolved else ""

    resolved = await _lookup_global_variable(component, DEFAULT_PROJECT_ID_VAR, "project")
    return extract_prefixed_id(resolved, "pho_prj_") if resolved else ""


def api_key_input(*, real_time_refresh: bool = True) -> SecretStrInput:
    """Return the shared Photon API Key input."""
    return SecretStrInput(
        name="api_key",
        display_name="Photon API Key",
        value=DEFAULT_API_KEY_VAR,
        load_from_db=True,
        real_time_refresh=real_time_refresh,
        required=True,
        info=(
            "Photon project API key (pho_sk_...) or account service key (pho_ask_...). "
            "Defaults to the Langflow Credential Variable PHOTON_API_KEY."
        ),
    )


def project_input() -> StrInput:
    """Return the shared Photon Project ID input backed by Generic Global Variables."""
    return StrInput(
        name="project",
        display_name="Project",
        value=DEFAULT_PROJECT_ID_VAR,
        load_from_db=True,
        real_time_refresh=True,
        required=False,
        tool_mode=False,
        info=(
            "Photon project ID (pho_prj_...). Defaults to the Langflow Generic Global Variable "
            "PHOTON_PROJECT_ID (not Credential); select a Generic Global Variable or click × to paste a project ID."
        ),
    )


class PhotonComponent(Component):
    """Base class for Photon components that call the Photon API."""

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)  # type: ignore[no-untyped-call]

    icon = "MessageCircle"
    inputs = [
        api_key_input(),
        project_input(),
    ]

    def require_api_key(self) -> str:
        key = unwrap_secret(getattr(self, "api_key", ""))
        if not key or key == DEFAULT_API_KEY_VAR:
            raise ValueError(
                "Photon API Key is required. Configure the PHOTON_API_KEY Credential Variable or enter a key."
            )
        return key

    async def require_project_id(self) -> str:
        project_id = await resolve_project_id(self)
        if not project_id:
            tpl_load_from_db, tpl_value = _vertex_project_template(self)
            if tpl_load_from_db and tpl_value and tpl_value != DEFAULT_PROJECT_ID_VAR:
                raise ValueError(
                    f"Photon Project ID is required. Generic Global Variable {tpl_value!r} could not be resolved; "
                    "configure it in Langflow Global Variables or enter a pho_prj_... project ID."
                )
            raise ValueError(
                "Photon Project ID is required. Configure the PHOTON_PROJECT_ID Generic Global Variable "
                "or enter a pho_prj_... project ID."
            )
        return project_id

    async def call_photon(self, operation: str, input_type: type[BaseModel], **request: Any) -> Any:
        api_key = self.require_api_key()
        project_id = await self.require_project_id()
        return await call_project_operation(api_key, project_id, operation, input_type, **request)

    async def call_photon_once(
        self,
        operation: str,
        input_type: type[BaseModel],
        key: str | None = None,
        **request: Any,
    ) -> dict[str, Any]:
        api_key = self.require_api_key()
        project_id = await self.require_project_id()
        return await call_project_operation_once(api_key, project_id, operation, input_type, key=key, **request)

    def _read_build_config_candidate(
        self,
        build_config: Mapping[str, Any],
        target: str,
        field_value: Any,
        changed_field: str | None,
        *,
        hydrated_prefixes: tuple[str, ...],
    ) -> tuple[str, bool]:
        field_cfg = build_config.get(target)
        load_from_db = bool(field_cfg.get("load_from_db")) if isinstance(field_cfg, Mapping) else False
        if changed_field == target:
            return unwrap_secret(field_value), load_from_db
        self_val = unwrap_secret(getattr(self, target, ""))
        # In Langflow /custom_component/update, set_attributes() may have already hydrated
        # a load_from_db variable into self.<target> while build_config still holds its variable name.
        if load_from_db and self_val.startswith(hydrated_prefixes):
            return self_val, True
        if isinstance(field_cfg, Mapping):
            return unwrap_secret(field_cfg.get("value", "")), load_from_db
        return self_val, load_from_db

    async def _resolve_build_config_api_key(
        self, build_config: dict[str, Any], field_value: Any, field_name: str | None
    ) -> str:
        candidate, load_from_db = self._read_build_config_candidate(
            build_config,
            "api_key",
            field_value,
            field_name,
            hydrated_prefixes=("pho_sk_", "pho_ask_"),
        )
        if candidate.startswith(("pho_sk_", "pho_ask_")):
            return candidate
        if candidate and (load_from_db or candidate == DEFAULT_API_KEY_VAR):
            resolved = await _lookup_global_variable(self, candidate, "api_key")
            if resolved:
                return resolved
        return candidate

    async def _resolve_build_config_project_id(
        self, build_config: dict[str, Any], field_value: Any, field_name: str | None
    ) -> str:
        candidate, load_from_db = self._read_build_config_candidate(
            build_config,
            "project",
            field_value,
            field_name,
            hydrated_prefixes=("pho_prj_",),
        )
        return await resolve_project_id(self, raw_project=candidate, load_from_db=load_from_db)

    async def update_build_config(
        self,
        build_config: dict[str, Any],
        field_value: Any,
        field_name: str | None = None,
    ) -> dict[str, Any]:
        """Refresh From and Space comboboxes gracefully without blocking editing."""
        if field_name in {"api_key", "project"}:
            for dependent in ("from_line", "space"):
                if dependent in build_config:
                    build_config[dependent]["options"] = []

        if "from_line" not in build_config and "space" not in build_config:
            return build_config

        try:
            api_key = await self._resolve_build_config_api_key(build_config, field_value, field_name)
        except Exception:
            return build_config

        if not api_key or not api_key.startswith(("pho_sk_", "pho_ask_")):
            return build_config

        try:
            project_id = await self._resolve_build_config_project_id(build_config, field_value, field_name)
        except Exception:
            project_id = ""

        if not project_id or not project_id.startswith("pho_prj_"):
            return build_config

        if "from_line" in build_config and field_name in {"api_key", "project", "from_line"}:
            try:
                agents = await list_project_agent_users(api_key, project_id)
                build_config["from_line"]["options"] = [format_from_option(agent) for agent in agents]
            except Exception:
                pass

        if "space" in build_config and field_name in {"api_key", "project", "space"}:
            try:
                spaces = await list_recent_spaces(api_key, project_id)
                build_config["space"]["options"] = [format_space_option(space) for space in spaces]
            except Exception:
                pass

        return build_config
