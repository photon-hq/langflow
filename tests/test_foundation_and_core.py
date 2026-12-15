"""Unit tests for ENG-6580: bundle foundation and core send/attachment components."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from lfx.extension import validate_extension
from lfx.extension.loader._detection import collect_component_classes
from lfx.io import StrInput
from lfx.schema.data import Data
from lfx.schema.message import Message
from lfx.services.variable.exceptions import VariableNotFoundError
from lfx.services.variable.request_scope import (
    activate_no_env_fallback,
    activate_request_variables,
    reset_no_env_fallback,
    reset_request_variables,
)
from photon_api import UploadFile
from photon_api.v2026_07_01.rpc_generated import CreateOrGetUserInput, GetMessageInput, SendMessageInput
from pydantic import SecretStr

from lfx_photon._base import (
    PhotonAPIError,
    SpacePendingError,
    UnknownOutcomeError,
    api_base_url,
    call_project_operation,
    call_project_operation_once,
    is_owned_active_agent,
    list_project_agent_users,
    resolve_from_agent,
    resolve_project_id,
    resolve_space_own_agent,
)
from lfx_photon.components.photon.fetch_attachment import PhotonFetchAttachmentComponent
from lfx_photon.components.photon.send_attachment import PhotonSendAttachmentComponent
from lfx_photon.components.photon.send_message import PhotonSendMessageComponent
from tests.conftest import (
    make_api_error,
    make_api_version_error,
    make_response_validation_error,
    make_transport_error,
    patch_photon,
)


class _DummyStorage:
    def __init__(self) -> None:
        self.saved: list[tuple[str, str, bytes]] = []

    async def save_file(self, *, flow_id: str, file_name: str, data: bytes) -> None:
        self.saved.append((flow_id, file_name, data))


# ---------------------------------------------------------------------------
# Bundle discovery & Tool Mode boundaries
# ---------------------------------------------------------------------------


def test_extension_validation_and_registered_components() -> None:
    package_root = Path(__file__).resolve().parents[1] / "src" / "lfx_photon"
    report = validate_extension(package_root, execute_imports=False)
    assert report.ok, [e.to_dict() for e in report.errors.errors]

    bundle_dir = package_root / "components" / "photon"
    discovered: list[str] = []
    for py_file in sorted(bundle_dir.glob("*.py")):
        if py_file.name == "__init__.py":
            continue
        mod = importlib.import_module(f"lfx_photon.components.photon.{py_file.stem}")
        discovered.extend(cls.__name__ for cls in collect_component_classes(mod))

    component_modules = [p for p in bundle_dir.glob("*.py") if p.name != "__init__.py"]
    assert len(discovered) == len(component_modules)
    assert {
        "PhotonFetchAttachmentComponent",
        "PhotonSendAttachmentComponent",
        "PhotonSendMessageComponent",
    } <= set(discovered)
    assert all(name.startswith("Photon") and name.endswith("Component") for name in discovered)
    assert "PhotonComponent" not in discovered


@pytest.mark.asyncio
async def test_tool_mode_configuration_boundaries() -> None:
    send_msg = PhotonSendMessageComponent()
    send_msg_tool_inputs = {inp.name for inp in send_msg.inputs if getattr(inp, "tool_mode", False)}
    assert "images" not in send_msg_tool_inputs
    assert "api_key" not in send_msg_tool_inputs
    assert "project" not in send_msg_tool_inputs
    assert {"space", "from_line", "to", "text", "text_format"} <= send_msg_tool_inputs
    tools_send = await send_msg.to_toolkit()
    assert len(tools_send) == 1
    assert "images" not in tools_send[0].args
    assert "text" in tools_send[0].args

    send_att = PhotonSendAttachmentComponent()
    send_att_tool_inputs = {inp.name for inp in send_att.inputs if getattr(inp, "tool_mode", False)}
    assert "file" not in send_att_tool_inputs
    assert "api_key" not in send_att_tool_inputs
    assert "project" not in send_att_tool_inputs
    assert "telegram_rich_message" not in {inp.name for inp in send_att.inputs}
    tools_att = await send_att.to_toolkit()
    assert len(tools_att) == 1
    assert tools_att[0].name == "photon_send_attachment"
    assert "file" not in tools_att[0].args

    fetch_att = PhotonFetchAttachmentComponent()
    assert not any(getattr(inp, "tool_mode", False) for inp in fetch_att.inputs)
    assert not getattr(fetch_att, "add_tool_output", False)
    assert not any(inp.name == "base_url" for inp in (*send_msg.inputs, *send_att.inputs, *fetch_att.inputs))


# ---------------------------------------------------------------------------
# PHOTON_API_URL & PHOTON_PROJECT_ID 3-layer fallback
# ---------------------------------------------------------------------------


def test_staging_url_override_via_env_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PHOTON_API_URL", raising=False)
    assert api_base_url() == "https://api.photon.codes"
    monkeypatch.setenv("PHOTON_API_URL", "https://api.staging.photon.codes/")
    assert api_base_url() == "https://api.staging.photon.codes"


@pytest.mark.asyncio
async def test_project_id_fallback_generic_var_and_explicit(monkeypatch: pytest.MonkeyPatch) -> None:
    comp = PhotonSendMessageComponent()
    project_inp = next(inp for inp in comp.inputs if inp.name == "project")
    assert isinstance(project_inp, StrInput)
    assert project_inp.load_from_db is True
    assert project_inp.value == "PHOTON_PROJECT_ID"
    assert project_inp.real_time_refresh is True
    assert project_inp.tool_mode is False
    assert "Generic Global Variable" in (project_inp.info or "")

    comp.project = "My Project (pho_prj_explicit)"
    assert await resolve_project_id(comp) == "pho_prj_explicit"

    async def _fake_get_var(name: str, field: str, session: Any) -> Any:
        assert field == "project"
        # StrInput(load_from_db=True) accepts Generic Global Variables (plain str) and rejects Credential variables.
        if name == "PHOTON_PROJECT_ID":
            return "pho_prj_from_db"
        if name == "STAGING_PROJECT_ID":
            return "pho_prj_staging_var"
        raise VariableNotFoundError(name)

    monkeypatch.setattr(comp, "get_variable", _fake_get_var)
    monkeypatch.setenv("PHOTON_PROJECT_ID", "pho_prj_from_env")

    # Empty project or unresolved default variable name resolves PHOTON_PROJECT_ID.
    comp.project = ""
    assert await resolve_project_id(comp) == "pho_prj_from_db"
    comp.project = "PHOTON_PROJECT_ID"
    assert await resolve_project_id(comp) == "pho_prj_from_db"

    # Custom Global Variable name resolves when load_from_db=True.
    assert await resolve_project_id(comp, raw_project="STAGING_PROJECT_ID", load_from_db=True) == "pho_prj_staging_var"
    # Missing variable returns empty string instead of treating the variable name as a literal ID.
    assert await resolve_project_id(comp, raw_project="MISSING_PROJECT_VAR", load_from_db=True) == ""

    # Unresolved custom Global Variable in vertex template (Langflow hydrated self.project=None)
    # must NOT silently fall back to PHOTON_PROJECT_ID.
    comp._vertex = cast(
        Any,
        SimpleNamespace(
            data={"node": {"template": {"project": {"load_from_db": True, "value": "MISSING_PROJECT_VAR"}}}}
        ),
    )
    comp.project = None
    assert await resolve_project_id(comp) == ""
    with pytest.raises(ValueError, match="MISSING_PROJECT_VAR"):
        await comp.require_project_id()

    # Unhydrated standalone value with load_from_db=True in template also resolves via variable lookup (never literal).
    comp.project = "MISSING_PROJECT_VAR"
    assert await resolve_project_id(comp) == ""

    # Resolvable custom Global Variable in template succeeds even when self.project was hydrated to None.
    comp._vertex = cast(
        Any,
        SimpleNamespace(
            data={"node": {"template": {"project": {"load_from_db": True, "value": "STAGING_PROJECT_ID"}}}}
        ),
    )
    comp.project = None
    assert await resolve_project_id(comp) == "pho_prj_staging_var"

    # Deliberately blank literal project (load_from_db=False, value="") still falls back to PHOTON_PROJECT_ID.
    comp._vertex = cast(
        Any,
        SimpleNamespace(data={"node": {"template": {"project": {"load_from_db": False, "value": ""}}}}),
    )
    comp.project = ""
    assert await resolve_project_id(comp) == "pho_prj_from_db"


@pytest.mark.asyncio
async def test_project_id_fallback_standalone_non_uuid_and_no_env_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    comp = PhotonSendMessageComponent()
    comp.project = ""

    # Simulate Component.get_variable raising ValueError for missing/non-UUID user_id.
    async def _broken_get_var(name: str, field: str, session: Any) -> Any:
        raise ValueError("badly formed hexadecimal UUID string")

    monkeypatch.setattr(comp, "get_variable", _broken_get_var)
    monkeypatch.setenv("PHOTON_PROJECT_ID", "pho_prj_from_env")

    # Request-scoped variable (layer 2) takes precedence over process env.
    req_token = activate_request_variables({"PHOTON_PROJECT_ID": "pho_prj_from_req"})
    try:
        assert await resolve_project_id(comp) == "pho_prj_from_req"
    finally:
        reset_request_variables(req_token)

    # Without request variables, falls back to process env when env fallback is enabled.
    assert await resolve_project_id(comp) == "pho_prj_from_env"

    # When env fallback is disabled (serving plane), must NOT read os.environ.
    no_env_token = activate_no_env_fallback(disabled=True)
    try:
        assert await resolve_project_id(comp) == ""
    finally:
        reset_no_env_fallback(no_env_token)


@pytest.mark.asyncio
async def test_project_id_fallback_variable_not_found_degrades_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    comp = PhotonSendMessageComponent()
    comp.project = ""

    async def _missing_var(name: str, field: str, session: Any) -> Any:
        raise VariableNotFoundError("PHOTON_PROJECT_ID not found")

    class _DbLikeService:
        async def get_variable(self, user_id: UUID, name: str, field: str, session: Any) -> str:
            raise AssertionError("Should fail with TypeError when called with 1 arg")

    monkeypatch.setattr(comp, "get_variable", _missing_var)
    monkeypatch.setattr("lfx_photon._base.get_variable_service", lambda: _DbLikeService())
    monkeypatch.setenv("PHOTON_PROJECT_ID", "pho_prj_layer3")

    assert await resolve_project_id(comp) == "pho_prj_layer3"


# ---------------------------------------------------------------------------
# Paginated listResources (>50 resources) & platform-aware From filtering
# ---------------------------------------------------------------------------


def test_is_owned_active_agent_platform_rules() -> None:
    active = {"res_tg_active", "res_imsg_active"}

    # Telegram: requires resourceId AND active membership; excludes foreign bots (details: {}).
    assert is_owned_active_agent(
        {"id": "pho_usr_tg1", "kind": "agent", "platform": "telegram", "details": {"resourceId": "res_tg_active"}},
        active,
    )
    assert not is_owned_active_agent(
        {"id": "pho_usr_tg_foreign", "kind": "agent", "platform": "telegram", "details": {}},
        active,
    )
    assert not is_owned_active_agent(
        {"id": "pho_usr_tg_retired", "kind": "agent", "platform": "telegram", "details": {"resourceId": "res_retired"}},
        active,
    )
    # Telegram degrades when active_resource_ids is None, still requiring resourceId.
    assert is_owned_active_agent(
        {"id": "pho_usr_tg1", "kind": "agent", "platform": "telegram", "details": {"resourceId": "res_tg_active"}},
        None,
    )
    assert not is_owned_active_agent(
        {"id": "pho_usr_tg_foreign", "kind": "agent", "platform": "telegram", "details": {}},
        None,
    )

    # iMessage / WhatsApp: preserve shared lines without resourceId/managedBy; exclude managedBy.
    assert is_owned_active_agent(
        {"id": "pho_usr_im_shared", "kind": "agent", "platform": "imessage", "details": {"type": "shared"}},
        active,
    )
    assert is_owned_active_agent(
        {"id": "pho_usr_wa_shared", "kind": "agent", "platform": "whatsapp", "details": {}},
        active,
    )
    assert not is_owned_active_agent(
        {
            "id": "pho_usr_im_other",
            "kind": "agent",
            "platform": "imessage",
            "details": {"managedBy": "pho_prj_other"},
        },
        active,
    )
    assert not is_owned_active_agent(
        {
            "id": "pho_usr_im_retired",
            "kind": "agent",
            "platform": "imessage",
            "details": {"resourceId": "res_retired"},
        },
        active,
    )
    assert not is_owned_active_agent(
        {"id": "pho_usr_person", "kind": "person", "platform": "imessage", "details": {}},
        active,
    )


@pytest.mark.asyncio
async def test_list_project_agent_users_paginates_over_50_active_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = patch_photon(monkeypatch)
    page1_resources = [{"id": f"res_{i}", "state": "active"} for i in range(60)]
    page2_resources = [{"id": "res_60_tg", "state": "active"}]

    def _list_resources(_op: str, payload: Any) -> dict[str, Any]:
        dumped = payload.model_dump(mode="json", by_alias=True)
        assert dumped["path"]["projectId"] == "pho_prj_1"
        assert dumped["query"]["state"] == "active"
        if dumped["query"].get("pageToken") == "tok_2":
            return {"resources": page2_resources}
        return {"resources": page1_resources, "nextPageToken": "tok_2"}

    state.on("projects.platforms", "list_resources", _list_resources)
    state.on(
        "projects",
        "list_users",
        lambda _op, _p: {
            "items": [
                {
                    "id": "pho_usr_tg_owned",
                    "kind": "agent",
                    "platform": "telegram",
                    "handle": "my_bot",
                    "details": {"resourceId": "res_60_tg"},
                },
                {
                    "id": "pho_usr_tg_foreign",
                    "kind": "agent",
                    "platform": "telegram",
                    "handle": "foreign_bot",
                    "details": {},
                },
                {
                    "id": "pho_usr_im_shared",
                    "kind": "agent",
                    "platform": "imessage",
                    "handle": "+14155550100",
                    "details": {"type": "shared"},
                },
            ]
        },
    )

    agents = await list_project_agent_users("pho_sk_test", "pho_prj_1")
    assert [a["id"] for a in agents] == ["pho_usr_tg_owned", "pho_usr_im_shared"]
    res_calls = [c for c in state.calls if c.operation == "list_resources"]
    assert len(res_calls) == 2


@pytest.mark.asyncio
async def test_list_project_agent_users_degrades_on_403_platforms_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = patch_photon(monkeypatch)
    state.on(
        "projects.platforms",
        "list_resources",
        lambda _op, _p: (_ for _ in ()).throw(make_api_error(403, code="FORBIDDEN", detail="missing platforms:read")),
    )
    state.on(
        "projects",
        "list_users",
        lambda _op, _p: {
            "items": [
                {
                    "id": "pho_usr_tg_owned",
                    "kind": "agent",
                    "platform": "telegram",
                    "handle": "my_bot",
                    "details": {"resourceId": "res_1"},
                },
                {
                    "id": "pho_usr_tg_foreign",
                    "kind": "agent",
                    "platform": "telegram",
                    "handle": "other_bot",
                    "details": {},
                },
            ]
        },
    )

    agents = await list_project_agent_users("pho_sk_test", "pho_prj_1")
    assert [a["id"] for a in agents] == ["pho_usr_tg_owned"]


# ---------------------------------------------------------------------------
# update_build_config (Global Variable resolution, Space & From refresh, graceful errors)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_build_config_resolves_global_vars_and_handles_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    state = patch_photon(monkeypatch)
    state.on("projects.platforms", "list_resources", lambda _op, _p: {"resources": [{"id": "res_1"}]})
    state.on(
        "projects",
        "list_users",
        lambda _op, _p: {
            "items": [
                {
                    "id": "pho_usr_agent",
                    "kind": "agent",
                    "platform": "imessage",
                    "handle": "+14155550100",
                    "details": {"resourceId": "res_1", "type": "dedicated"},
                }
            ]
        },
    )
    state.on(
        "projects",
        "list_spaces",
        lambda _op, _p: {"items": [{"id": "pho_spc_1", "platform": "imessage", "kind": "direct"}]},
    )

    comp = PhotonSendMessageComponent()

    async def _fake_get_var(name: str, field: str, session: Any) -> Any:
        mapping = {
            "PHOTON_API_KEY": SecretStr("pho_sk_from_var"),
            "PHOTON_PROJECT_ID": "pho_prj_from_var",
            "STAGING_PROJECT_ID": "pho_prj_staging",
        }
        if name in mapping:
            return mapping[name]
        raise VariableNotFoundError(name)

    monkeypatch.setattr(comp, "get_variable", _fake_get_var)

    build_config: dict[str, Any] = {
        "api_key": {"value": "PHOTON_API_KEY", "load_from_db": True},
        "project": {"value": "PHOTON_PROJECT_ID", "load_from_db": True},
        "from_line": {"value": "", "options": []},
        "space": {"value": "", "options": []},
    }

    # Incomplete literal key does not raise or hit the API.
    result = await comp.update_build_config(
        {**build_config, "api_key": {"value": "pho_", "load_from_db": False}},
        "pho_",
        "api_key",
    )
    assert result["from_line"]["options"] == []
    assert result["space"]["options"] == []
    assert len(state.calls) == 0

    # Incomplete literal project ID clears stale options and does not hit the API.
    incomplete_project_cfg = {
        **build_config,
        "project": {"value": "pho_", "load_from_db": False},
        "from_line": {"value": "", "options": ["[imessage] stale (pho_usr_stale)"]},
        "space": {"value": "", "options": ["[imessage] direct (pho_spc_stale)"]},
    }
    result = await comp.update_build_config(incomplete_project_cfg, "pho_", "project")
    assert result["from_line"]["options"] == []
    assert result["space"]["options"] == []
    assert len(state.calls) == 0

    # Default PHOTON_API_KEY + PHOTON_PROJECT_ID Global Variables populate From and Space.
    result = await comp.update_build_config(build_config, "PHOTON_API_KEY", "api_key")
    assert result["from_line"]["options"] == ["[imessage] +14155550100 (pho_usr_agent)"]
    assert result["space"]["options"] == ["[imessage] direct (pho_spc_1)"]
    assert any(c.dumped["path"]["id"] == "pho_prj_from_var" for c in state.calls if c.operation == "list_spaces")

    # Switching Project to another Global Variable refreshes From and Space for that project.
    state.calls.clear()
    build_config["project"] = {"value": "STAGING_PROJECT_ID", "load_from_db": True}
    result = await comp.update_build_config(build_config, "STAGING_PROJECT_ID", "project")
    assert result["from_line"]["options"] == ["[imessage] +14155550100 (pho_usr_agent)"]
    assert any(c.dumped["path"]["id"] == "pho_prj_staging" for c in state.calls if c.operation == "list_spaces")

    # Pasting a literal pho_prj_... ID (load_from_db=False) also refreshes From and Space.
    state.calls.clear()
    build_config["project"] = {"value": "pho_prj_literal", "load_from_db": False}
    result = await comp.update_build_config(build_config, "pho_prj_literal", "project")
    assert any(c.dumped["path"]["id"] == "pho_prj_literal" for c in state.calls if c.operation == "list_spaces")

    # Refreshing From or Space directly uses build_config['project']['value'] (not shadowed by default self.project).
    state.calls.clear()
    result = await comp.update_build_config(build_config, "", "from_line")
    assert result["from_line"]["options"] == ["[imessage] +14155550100 (pho_usr_agent)"]
    assert any(c.dumped["path"]["id"] == "pho_prj_literal" for c in state.calls if c.operation == "list_users")
    state.calls.clear()
    result = await comp.update_build_config(build_config, "", "space")
    assert result["space"]["options"] == ["[imessage] direct (pho_spc_1)"]
    assert any(c.dumped["path"]["id"] == "pho_prj_literal" for c in state.calls if c.operation == "list_spaces")

    # When Langflow /custom_component/update already hydrated self.api_key / self.project for load_from_db=True,
    # refreshing From reuses the hydrated values even if the variable name is not in local get_variable.
    state.calls.clear()
    hydrated_comp = PhotonSendMessageComponent()
    hydrated_comp.api_key = "pho_sk_hydrated"
    hydrated_comp.project = "pho_prj_hydrated"
    hydrated_cfg: dict[str, Any] = {
        "api_key": {"value": "UNMAPPED_KEY_VAR", "load_from_db": True},
        "project": {"value": "UNMAPPED_PROJECT_VAR", "load_from_db": True},
        "from_line": {"value": "", "options": []},
        "space": {"value": "", "options": []},
    }
    hydrated_res = await hydrated_comp.update_build_config(hydrated_cfg, "", "from_line")
    assert hydrated_res["from_line"]["options"] == ["[imessage] +14155550100 (pho_usr_agent)"]
    assert any(c.dumped["path"]["id"] == "pho_prj_hydrated" for c in state.calls if c.operation == "list_users")

    # Auth / network errors never raise out of update_build_config (and actually attempt the refresh calls).
    state.calls.clear()
    state.on("projects", "list_users", lambda _op, _p: (_ for _ in ()).throw(make_transport_error()))
    state.on(
        "projects",
        "list_spaces",
        lambda _op, _p: (_ for _ in ()).throw(make_api_error(401, code="UNAUTHORIZED", detail="bad key")),
    )
    res = await comp.update_build_config(build_config, "pho_ask_bad", "api_key")
    assert res is build_config
    assert any(c.operation == "list_spaces" and c.dumped["path"]["id"] == "pho_prj_literal" for c in state.calls)


# ---------------------------------------------------------------------------
# Idempotency-Key casing & error formatting
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_idempotency_key_casing_and_error_formatting(monkeypatch: pytest.MonkeyPatch) -> None:
    state = patch_photon(monkeypatch)
    state.on(
        "projects",
        "send_message",
        lambda _op, _p: {"id": "pho_msg_1", "space": {"id": "pho_spc_1"}, "status": "dispatched"},
    )
    out = await call_project_operation_once(
        "pho_sk_test",
        "pho_prj_1",
        "send_message",
        SendMessageInput,
        key="idem-123",
        body={
            "spaceId": "pho_spc_1",
            "senderId": "pho_usr_1",
            "content": {"type": "text", "format": "plain", "text": "hello"},
        },
    )
    assert out["idempotencyKey"] == "idem-123"
    assert state.calls[-1].dumped["headers"] == {"Idempotency-Key": "idem-123"}

    # Non-keyed write operation must reject call_project_operation_once and send no Idempotency-Key.
    with pytest.raises(ValueError, match="does not accept Idempotency-Key"):
        await call_project_operation_once(
            "pho_sk_test",
            "pho_prj_1",
            "create_or_get_user",
            CreateOrGetUserInput,
            body={"platform": "imessage", "handle": "+14155550199"},
        )

    # 4xx error format: Photon API HTTP <status> (<code>): <detail>.
    state.on(
        "projects",
        "send_message",
        lambda _op, _p: (_ for _ in ()).throw(
            make_api_error(422, code="UNSUPPORTED_CONTENT", detail="Channel does not support this")
        ),
    )
    with pytest.raises(
        PhotonAPIError, match=r"^Photon API HTTP 422 \(UNSUPPORTED_CONTENT\): Channel does not support this\.$"
    ):
        await call_project_operation_once(
            "pho_sk_test",
            "pho_prj_1",
            "send_message",
            SendMessageInput,
            key="idem-422",
            body={
                "spaceId": "pho_spc_1",
                "senderId": "pho_usr_1",
                "content": {"type": "text", "format": "plain", "text": "hello"},
            },
        )

    # 4xx ApiVersionError (400 INVALID_API_VERSION / 410 RETIRED_API_VERSION) unwraps to PhotonAPIError.
    for status, err_code, detail in (
        (400, "INVALID_API_VERSION", "Unknown API version 2025-01-01"),
        (410, "RETIRED_API_VERSION", "API version 2026-07-01 has been retired"),
    ):
        err = make_api_version_error(status, code=err_code, detail=detail)

        def _raise_ver(_op: str, _p: Any, exc: Exception = err) -> Any:
            raise exc

        state.on("projects", "get_message", _raise_ver)
        with pytest.raises(PhotonAPIError, match=rf"^Photon API HTTP {status} \({err_code}\): {detail}\.$") as ver_exc:
            await call_project_operation(
                "pho_sk_test", "pho_prj_1", "get_message", GetMessageInput, path={"messageId": "pho_msg_1"}
            )
        assert ver_exc.value.status == status
        assert ver_exc.value.code == err_code
        assert ver_exc.value.request_id == "req_ver"

    # 5xx / transport timeout includes retry idempotencyKey.
    state.on("projects", "send_message", lambda _op, _p: (_ for _ in ()).throw(make_transport_error()))
    with pytest.raises(UnknownOutcomeError, match="idem-retry-1") as exc_info:
        await call_project_operation_once(
            "pho_sk_test",
            "pho_prj_1",
            "send_message",
            SendMessageInput,
            key="idem-retry-1",
            body={
                "spaceId": "pho_spc_1",
                "senderId": "pho_usr_1",
                "content": {"type": "text", "format": "plain", "text": "hello"},
            },
        )
    assert exc_info.value.idempotency_key == "idem-retry-1"

    # ResponseValidationError falls back to raw JSON body when valid JSON...
    state.on(
        "projects",
        "get_message",
        lambda _op, _p: (_ for _ in ()).throw(make_response_validation_error(json.dumps({"id": "pho_msg_future"}))),
    )
    raw = await call_project_operation(
        "pho_sk_test", "pho_prj_1", "get_message", GetMessageInput, path={"messageId": "pho_msg_future"}
    )
    assert raw == {"id": "pho_msg_future"}

    # ...and turns non-JSON ResponseValidationError (e.g. HTML 200) into UnknownOutcomeError preserving idempotencyKey.
    state.on(
        "projects",
        "send_message",
        lambda _op, _p: (_ for _ in ()).throw(make_response_validation_error("<html>502 gateway</html>")),
    )
    with pytest.raises(UnknownOutcomeError, match="idem-html-1") as html_exc:
        await call_project_operation_once(
            "pho_sk_test",
            "pho_prj_1",
            "send_message",
            SendMessageInput,
            key="idem-html-1",
            body={
                "spaceId": "pho_spc_1",
                "senderId": "pho_usr_1",
                "content": {"type": "text", "format": "plain", "text": "hello"},
            },
        )
    assert html_exc.value.idempotency_key == "idem-html-1"


@pytest.mark.asyncio
async def test_resolve_space_own_agent_ignores_non_participant_preferred_from(monkeypatch: pytest.MonkeyPatch) -> None:
    state = patch_photon(monkeypatch)
    state.on("projects.platforms", "list_resources", lambda _op, _p: {"resources": [{"id": "res_a"}, {"id": "res_b"}]})
    state.on(
        "projects",
        "list_users",
        lambda _op, _p: {
            "items": [
                {
                    "id": "pho_usr_a",
                    "kind": "agent",
                    "platform": "imessage",
                    "handle": "+14155550101",
                    "details": {"resourceId": "res_a", "type": "dedicated"},
                },
                {
                    "id": "pho_usr_b",
                    "kind": "agent",
                    "platform": "imessage",
                    "handle": "+14155550102",
                    "details": {"resourceId": "res_b", "type": "dedicated"},
                },
            ]
        },
    )
    space = {
        "id": "pho_spc_b",
        "platform": "imessage",
        "kind": "direct",
        "participantIds": ["pho_usr_b", "pho_usr_customer"],
    }

    # Same-platform preferred_from NOT in participantIds must fall back to the space's own agent (pho_usr_b).
    resolved = await resolve_space_own_agent(
        "pho_sk_test",
        "pho_prj_1",
        space,
        preferred_from="[imessage] +14155550101 (pho_usr_a)",
    )
    assert resolved["id"] == "pho_usr_b"

    # Unresolvable/retired preferred_from handle also falls back cleanly instead of raising.
    resolved_fallback = await resolve_space_own_agent(
        "pho_sk_test",
        "pho_prj_1",
        space,
        preferred_from="+19999999999",
    )
    assert resolved_fallback["id"] == "pho_usr_b"


def test_require_api_key_rejects_unexpanded_default_placeholder() -> None:
    comp = PhotonSendMessageComponent()
    comp.api_key = "PHOTON_API_KEY"
    with pytest.raises(ValueError, match="Photon API Key is required"):
        comp.require_api_key()


# ---------------------------------------------------------------------------
# Photon: Send Message (iMessage, Email, Telegram, Images, Space combobox)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_message_imessage_from_to_dedicated_agent_first(monkeypatch: pytest.MonkeyPatch) -> None:
    state = patch_photon(monkeypatch)
    state.on("projects.platforms", "list_resources", lambda _op, _p: {"resources": [{"id": "res_ded"}]})
    state.on(
        "projects",
        "list_users",
        lambda _op, _p: {
            "items": [
                {
                    "id": "pho_usr_agent_ded",
                    "kind": "agent",
                    "platform": "imessage",
                    "handle": "+14155550100",
                    "details": {"resourceId": "res_ded", "type": "dedicated"},
                }
            ]
        },
    )
    state.on(
        "projects",
        "create_or_get_user",
        lambda _op, _p: {"id": "pho_usr_recip", "kind": "person", "platform": "imessage", "handle": "+14155550199"},
    )
    state.on(
        "projects",
        "create_or_get_space",
        lambda _op, _p: {
            "id": "pho_spc_im",
            "platform": "imessage",
            "kind": "direct",
            "participantIds": ["pho_usr_agent_ded", "pho_usr_recip"],
        },
    )
    state.on(
        "projects",
        "send_message",
        lambda _op, _p: {"id": "pho_msg_im", "space": {"id": "pho_spc_im"}, "status": "dispatched"},
    )

    comp = PhotonSendMessageComponent()
    comp.api_key = SecretStr("pho_sk_test")
    comp.project = "pho_prj_1"
    comp.from_line = "+14155550100"
    comp.to = "+14155550199"
    comp.text_format = "markdown"
    comp.text = "Hello **world**"
    comp.idempotency_key = "msg-im-1"

    result = await comp.photon_send_message()
    assert result.data["id"] == "pho_msg_im"
    assert result.data["idempotencyKey"] == "msg-im-1"

    create_user_call = next(c for c in state.calls if c.operation == "create_or_get_user")
    assert "headers" not in create_user_call.dumped or not create_user_call.dumped.get("headers")

    create_space_call = next(c for c in state.calls if c.operation == "create_or_get_space")
    assert create_space_call.dumped["body"]["participantIds"] == ["pho_usr_agent_ded", "pho_usr_recip"]
    assert create_space_call.dumped["query"] == {"actorId": "pho_usr_agent_ded"}
    assert "Idempotency-Key" in create_space_call.dumped["headers"]

    send_call = next(c for c in state.calls if c.operation == "send_message")
    assert send_call.dumped["headers"] == {"Idempotency-Key": "msg-im-1"}
    assert send_call.dumped["body"]["content"] == {"type": "text", "format": "markdown", "text": "Hello **world**"}


@pytest.mark.asyncio
async def test_send_message_from_to_stops_while_new_space_is_pending(monkeypatch: pytest.MonkeyPatch) -> None:
    state = patch_photon(monkeypatch)
    state.on("projects.platforms", "list_resources", lambda _op, _p: {"resources": [{"id": "res_ded"}]})
    state.on(
        "projects",
        "list_users",
        lambda _op, _p: {
            "items": [
                {
                    "id": "pho_usr_agent_ded",
                    "kind": "agent",
                    "platform": "imessage",
                    "handle": "+14155550100",
                    "details": {"resourceId": "res_ded", "type": "dedicated"},
                }
            ]
        },
    )
    state.on(
        "projects",
        "create_or_get_user",
        lambda _op, _p: {"id": "pho_usr_recip", "kind": "person", "platform": "imessage", "handle": "+14155550199"},
    )
    # photonhq-api 0.13.0 returns None when Photon answers 202 with no body.
    state.on("projects", "create_or_get_space", lambda _op, _p: None)

    comp = PhotonSendMessageComponent()
    comp.api_key = "pho_sk_test"
    comp.project = "pho_prj_1"
    comp.from_line = "+14155550100"
    comp.to = "+14155550199"
    comp.text_format = "plain"
    comp.text = "Hello"
    comp.idempotency_key = "msg-im-pending"

    with pytest.raises(SpacePendingError, match="msg-im-pending") as excinfo:
        await comp.photon_send_message()
    assert excinfo.value.idempotency_key == "msg-im-pending"
    assert "Do not replay the same Idempotency-Key" in str(excinfo.value)
    assert "list_spaces" in str(excinfo.value)
    assert not any(c.operation == "send_message" for c in state.calls)


@pytest.mark.asyncio
async def test_send_message_telegram_rules_and_email_options(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    state = patch_photon(monkeypatch)
    state.on("projects.platforms", "list_resources", lambda _op, _p: {"resources": [{"id": "res_tg"}]})
    state.on(
        "projects",
        "list_users",
        lambda _op, _p: {
            "items": [
                {
                    "id": "pho_usr_tg",
                    "kind": "agent",
                    "platform": "telegram",
                    "handle": "my_bot",
                    "details": {"resourceId": "res_tg"},
                }
            ]
        },
    )
    state.on(
        "projects",
        "get_space",
        lambda _op, _p: {
            "id": "pho_spc_tg",
            "platform": "telegram",
            "kind": "direct",
            "participantIds": ["pho_usr_tg", "pho_usr_human"],
        },
    )
    state.on("projects", "upload_attachment", lambda _op, _p: {"id": "pho_att_img1"})
    state.on("projects", "send_message", lambda _op, _p: {"id": "pho_msg_tg", "status": "dispatched"})

    # 1. Pure text on Telegram applies richMessage and omits sendAs.
    comp = PhotonSendMessageComponent()
    comp.api_key = "pho_sk_test"
    comp.project = "pho_prj_1"
    comp.space = "[telegram] direct (pho_spc_tg)"
    comp.text_format = "html"
    comp.text = "<b>Hi</b>"
    comp.telegram_rich_message = "false"
    comp.telegram_send_as = "file"
    comp.email_subject = "Welcome"
    comp.email_to = "Alice <alice@example.com>"
    comp.email_cc = "bob@example.com"
    comp.email_bcc = "audit@example.com"
    comp.email_reply_to = "Support <support@example.com>"
    comp.parent_message_id = "pho_msg_parent"

    await comp.photon_send_message()
    send_call = next(c for c in state.calls if c.operation == "send_message")
    assert send_call.dumped["body"]["senderId"] == "pho_usr_tg"
    assert send_call.dumped["body"]["telegram"] == {"richMessage": False}
    assert send_call.dumped["body"]["parentMessageId"] == "pho_msg_parent"
    assert send_call.dumped["body"]["email"] == {
        "subject": "Welcome",
        "to": [{"address": "alice@example.com", "name": "Alice"}],
        "cc": [{"address": "bob@example.com"}],
        "bcc": [{"address": "audit@example.com"}],
        "replyTo": [{"address": "support@example.com", "name": "Support"}],
    }

    # 2. Group (text + image) applies sendAs='file' and omits richMessage.
    state.calls.clear()
    img_path = tmp_path / "photo.png"
    img_path.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    comp.images = [Data(data={"file_path": str(img_path)})]
    comp.email_subject = ""
    comp.email_to = ""
    comp.email_cc = ""
    comp.email_bcc = ""
    comp.email_reply_to = ""
    await comp.photon_send_message()

    upload_call = next(c for c in state.calls if c.operation == "upload_attachment")
    assert isinstance(upload_call.payload.body, UploadFile)
    assert upload_call.payload.body.filename == "photo.png"
    assert upload_call.payload.body.content_type == "image/png"
    assert "Idempotency-Key" in upload_call.dumped["headers"]

    group_send = next(c for c in state.calls if c.operation == "send_message")
    assert group_send.dumped["body"]["content"]["type"] == "group"
    assert group_send.dumped["body"]["telegram"] == {"sendAs": "file"}

    # 3. Telegram From + To raises actionable error.
    state.on(
        "projects",
        "get_user",
        lambda _op, _p: {
            "id": "pho_usr_tg",
            "kind": "agent",
            "platform": "telegram",
            "handle": "my_bot",
            "details": {"resourceId": "res_tg"},
        },
    )
    comp.space = ""
    comp.from_line = "[telegram] my_bot (pho_usr_tg)"
    comp.to = "someone"
    comp.images = []
    with pytest.raises(ValueError, match="Telegram does not support creating new conversations"):
        await comp.photon_send_message()

    # 4. Whitespace-only text with no images is rejected.
    comp.space = "pho_spc_tg"
    comp.from_line = ""
    comp.to = ""
    comp.text = "   \n  "
    with pytest.raises(ValueError, match="Text is required"):
        await comp.photon_send_message()


@pytest.mark.asyncio
async def test_send_message_email_from_to_creates_new_thread_and_honors_staging_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PHOTON_API_URL", "https://api.staging.photon.codes")
    state = patch_photon(monkeypatch)
    state.on("projects.platforms", "list_resources", lambda _op, _p: {"resources": [{"id": "res_em"}]})
    state.on(
        "projects",
        "list_users",
        lambda _op, _p: {
            "items": [
                {
                    "id": "pho_usr_em_agent",
                    "kind": "agent",
                    "platform": "email",
                    "handle": "bot@example.com",
                    "details": {"resourceId": "res_em"},
                }
            ]
        },
    )
    state.on(
        "projects",
        "create_or_get_user",
        lambda _op, _p: {
            "id": "pho_usr_em_recip",
            "kind": "person",
            "platform": "email",
            "handle": "alice@example.com",
        },
    )
    space_counter = 0

    def _create_space(_op: str, _p: Any) -> dict[str, Any]:
        nonlocal space_counter
        space_counter += 1
        return {
            "id": f"pho_spc_em_{space_counter}",
            "platform": "email",
            "kind": "direct",
            "participantIds": ["pho_usr_em_agent", "pho_usr_em_recip"],
        }

    state.on("projects", "create_or_get_space", _create_space)
    state.on("projects", "send_message", lambda _op, _p: {"id": "pho_msg_em", "status": "dispatched"})

    comp = PhotonSendMessageComponent()
    comp.api_key = "pho_sk_test"
    comp.project = "pho_prj_1"
    comp.from_line = "bot@example.com"
    comp.to = "alice@example.com"
    comp.text_format = "plain"
    comp.text = "First thread"
    comp.email_subject = "Thread 1"
    comp.idempotency_key = "em-thread-1"
    await comp.photon_send_message()

    comp.text = "Second thread"
    comp.email_subject = "Thread 2"
    comp.idempotency_key = "em-thread-2"
    await comp.photon_send_message()

    space_calls = [c for c in state.calls if c.operation == "create_or_get_space"]
    assert len(space_calls) == 2
    assert space_calls[0].dumped["headers"]["Idempotency-Key"] != space_calls[1].dumped["headers"]["Idempotency-Key"]
    assert all(url == "https://api.staging.photon.codes" for url in state.base_urls)


# ---------------------------------------------------------------------------
# Photon: Send Attachment (attachment + caption/sendAs vs voice omitting both)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_attachment_regular_and_voice(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    state = patch_photon(monkeypatch)
    state.on("projects.platforms", "list_resources", lambda _op, _p: {"resources": [{"id": "res_tg"}]})
    state.on(
        "projects",
        "list_users",
        lambda _op, _p: {
            "items": [
                {
                    "id": "pho_usr_tg",
                    "kind": "agent",
                    "platform": "telegram",
                    "handle": "my_bot",
                    "details": {"resourceId": "res_tg"},
                }
            ]
        },
    )
    state.on(
        "projects",
        "get_space",
        lambda _op, _p: {
            "id": "pho_spc_tg",
            "platform": "telegram",
            "kind": "direct",
            "participantIds": ["pho_usr_tg", "pho_usr_u1"],
        },
    )
    state.on("projects", "upload_attachment", lambda _op, _p: {"id": "pho_att_doc"})
    state.on("projects", "send_message", lambda _op, _p: {"id": "pho_msg_att", "status": "dispatched"})

    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.7 test")

    comp = PhotonSendAttachmentComponent()
    comp.api_key = "pho_sk_test"
    comp.project = "pho_prj_1"
    comp.space = Message(text="pho_spc_tg")
    comp.file = str(pdf)
    comp.send_as_voice = False
    comp.caption = "Monthly report"
    comp.telegram_send_as = "file"
    comp.idempotency_key = "att-key-1"

    out = await comp.photon_send_attachment()
    assert out.data["idempotencyKey"] == "att-key-1"
    send_call = next(c for c in state.calls if c.operation == "send_message")
    assert send_call.dumped["body"]["content"] == {
        "type": "attachment",
        "attachmentId": "pho_att_doc",
        "metadata": {"caption": {"format": "plain", "text": "Monthly report"}},
    }
    assert send_call.dumped["body"]["telegram"] == {"sendAs": "file"}

    # Voice message must omit caption and telegram.sendAs and use a distinct idempotency key.
    state.calls.clear()
    audio = tmp_path / "note.ogg"
    audio.write_bytes(b"OggSfake")
    comp.file = str(audio)
    comp.send_as_voice = True
    comp.idempotency_key = "voice-key-1"
    await comp.photon_send_attachment()

    voice_call = next(c for c in state.calls if c.operation == "send_message")
    assert voice_call.dumped["headers"] == {"Idempotency-Key": "voice-key-1"}
    assert voice_call.dumped["body"]["content"] == {"type": "voice", "attachmentId": "pho_att_doc"}
    assert "telegram" not in voice_call.dumped["body"]


# ---------------------------------------------------------------------------
# Photon: Fetch Attachment (storage vs standalone temp dir, non-UUID session_id)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_attachment_storage_and_temp_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state = patch_photon(monkeypatch)
    state.on(
        "projects",
        "get_attachment",
        lambda _op, _p: {
            "id": "pho_att_1",
            "filename": "../../evil.png",
            "contentType": "image/png",
            "sizeBytes": 4,
        },
    )
    state.on("projects", "download_attachment", lambda _op, _p: b"PNG!")

    # 1. With Langflow storage service and non-UUID pho_spc_... session_id.
    storage = _DummyStorage()
    monkeypatch.setattr("lfx_photon.components.photon.fetch_attachment.get_storage_service", lambda: storage)

    comp = PhotonFetchAttachmentComponent()
    comp.api_key = "pho_sk_test"
    comp.project = "pho_prj_1"
    comp.attachment_id = "pho_att_1"
    flow_id = str(uuid4())
    comp._vertex = cast(Any, SimpleNamespace(graph=SimpleNamespace(flow_id=flow_id, session_id="pho_spc_123")))

    att_data = await comp.fetch_attachment()
    assert att_data.data["id"] == "pho_att_1"
    assert att_data.data["file_path"].endswith("/pho_att_1.png")
    assert "evil" not in att_data.data["file_path"]
    assert len(storage.saved) == 1
    assert storage.saved[0][1] == "pho_att_1.png"
    assert storage.saved[0][2] == b"PNG!"

    # Stub resolve_output to verify fetch_attachment_file reuses Attachment output and preserves session_id.
    async def _resolve_cached(name: str) -> Data:
        assert name == "attachment"
        return att_data

    monkeypatch.setattr(comp, "resolve_output", _resolve_cached)
    file_msg = await comp.fetch_attachment_file()
    assert file_msg.files == [att_data.data["file_path"]]
    assert file_msg.session_id == "pho_spc_123"

    # 2. Standalone lfx fallback writes inside settings.config_dir & strips MIME parameters.
    from lfx.services.deps import get_settings_service

    monkeypatch.setattr("lfx_photon.components.photon.fetch_attachment.get_storage_service", lambda: None)
    settings_service = get_settings_service()
    if settings_service is not None:
        monkeypatch.setattr(settings_service.settings, "config_dir", str(tmp_path))
    state.on(
        "projects",
        "get_attachment",
        lambda _op, _p: {
            "id": "pho_att_note",
            "filename": "note.txt",
            "contentType": "text/plain; charset=utf-8",
            "sizeBytes": 5,
        },
    )
    state.on("projects", "download_attachment", lambda _op, _p: b"hello")
    comp._vertex = None
    standalone_data = await comp.fetch_attachment()
    saved = Path(standalone_data.data["file_path"])
    assert saved.is_file()
    assert saved.name == "pho_att_note.txt"
    assert saved.read_bytes() == b"hello"
    if settings_service is not None:
        assert saved.resolve().is_relative_to(tmp_path.resolve())
        standalone_msg = Message(text="", files=[str(saved)])
        content_dicts = standalone_msg.get_file_content_dicts()
        assert len(content_dicts) == 1
        assert "hello" in str(content_dicts[0])
        # Repeated standalone fetches reuse and atomically overwrite the same scoped path.
        state.on("projects", "download_attachment", lambda _op, _p: b"updated")
        second_data = await comp.fetch_attachment()
        assert second_data.data["file_path"] == standalone_data.data["file_path"]
        assert saved.read_bytes() == b"updated"

    # 3. Standalone lfx with flow_id (no storage service) saves inside config_dir/<flow_scope>.
    comp._vertex = cast(Any, SimpleNamespace(graph=SimpleNamespace(flow_id=flow_id, session_id="pho_spc_123")))
    scoped_data = await comp.fetch_attachment()
    scoped_path = Path(scoped_data.data["file_path"])
    assert scoped_path.is_file()
    if settings_service is not None:
        assert scoped_path.resolve().is_relative_to(tmp_path.resolve())
        try:
            from lfx.utils.file_path_security import enforce_current_file_access, file_access_scope, flow_storage_scope

            with file_access_scope([flow_storage_scope(flow_id)]):
                assert enforce_current_file_access(scoped_path) == scoped_path.resolve()
        except ImportError:
            pass


@pytest.mark.asyncio
async def test_send_target_rejects_non_participant_from_and_reports_parent_retry_key(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state = patch_photon(monkeypatch)
    state.on("projects.platforms", "list_resources", lambda _op, _p: {"resources": [{"id": "res_a"}, {"id": "res_b"}]})
    state.on(
        "projects",
        "get_user",
        lambda _op, p: {
            "id": p.path.user_id,
            "kind": "agent",
            "platform": "imessage",
            "handle": "+14155550101" if p.path.user_id == "pho_usr_a" else "+14155550102",
            "details": {"resourceId": "res_a" if p.path.user_id == "pho_usr_a" else "res_b", "type": "dedicated"},
        },
    )
    state.on(
        "projects",
        "get_space",
        lambda _op, _p: {
            "id": "pho_spc_b",
            "platform": "imessage",
            "kind": "direct",
            "participantIds": ["pho_usr_b", "pho_usr_customer"],
        },
    )

    # 1. Explicit From not in selected Space must raise an actionable error instead of submitting an invalid senderId.
    comp = PhotonSendMessageComponent()
    comp.api_key = "pho_sk_test"
    comp.project = "pho_prj_1"
    comp.space = "pho_spc_b"
    comp.from_line = "[imessage] +14155550101 (pho_usr_a)"
    comp.text = "hi"
    with pytest.raises(ValueError, match="not a participant in space pho_spc_b"):
        await comp.photon_send_message()

    # 2. Explicit From that IS a participant in Space succeeds.
    state.on("projects", "send_message", lambda _op, _p: {"id": "pho_msg_ok", "status": "dispatched"})
    comp.from_line = "[imessage] +14155550102 (pho_usr_b)"
    ok = await comp.photon_send_message()
    assert ok.data["id"] == "pho_msg_ok"

    # 3. Subordinate create_or_get_space timeout reports the PARENT idempotencyKey so retrying reuses the exact sub-key.
    state.calls.clear()
    state.on(
        "projects",
        "create_or_get_user",
        lambda _op, _p: {"id": "pho_usr_customer", "kind": "person", "platform": "imessage", "handle": "+14155550199"},
    )
    state.on("projects", "create_or_get_space", lambda _op, _p: (_ for _ in ()).throw(make_transport_error()))
    comp.space = ""
    comp.to = "+14155550199"
    comp.idempotency_key = "parent-key-email-1"
    with pytest.raises(UnknownOutcomeError, match="parent-key-email-1") as space_exc:
        await comp.photon_send_message()
    assert space_exc.value.idempotency_key == "parent-key-email-1"
    first_space_key = next(c for c in state.calls if c.operation == "create_or_get_space").dumped["headers"][
        "Idempotency-Key"
    ]

    # Retrying with the reported parent key derives the exact same space sub-key.
    state.calls.clear()
    state.on(
        "projects",
        "create_or_get_space",
        lambda _op, _p: {
            "id": "pho_spc_b",
            "platform": "imessage",
            "kind": "direct",
            "participantIds": ["pho_usr_b", "pho_usr_customer"],
        },
    )
    comp.idempotency_key = space_exc.value.idempotency_key
    await comp.photon_send_message()
    retry_space_key = next(c for c in state.calls if c.operation == "create_or_get_space").dumped["headers"][
        "Idempotency-Key"
    ]
    assert retry_space_key == first_space_key

    # 4. Subordinate upload_attachment timeout in Send Attachment also reports the PARENT idempotencyKey.
    state.calls.clear()
    state.on("projects", "upload_attachment", lambda _op, _p: (_ for _ in ()).throw(make_transport_error()))
    doc = tmp_path / "doc.pdf"
    doc.write_bytes(b"%PDF-1.7")
    att_comp = PhotonSendAttachmentComponent()
    att_comp.api_key = "pho_sk_test"
    att_comp.project = "pho_prj_1"
    att_comp.space = "pho_spc_b"
    att_comp.from_line = "[imessage] +14155550102 (pho_usr_b)"
    att_comp.file = str(doc)
    att_comp.idempotency_key = "parent-att-key-1"
    with pytest.raises(UnknownOutcomeError, match="parent-att-key-1") as upload_exc:
        await att_comp.photon_send_attachment()
    assert upload_exc.value.idempotency_key == "parent-att-key-1"

    # 5. Malformed 2xx JSON (null or missing id) on keyed writes also preserves the parent retry key.
    state.on(
        "projects", "upload_attachment", lambda _op, _p: (_ for _ in ()).throw(make_response_validation_error("{}"))
    )
    with pytest.raises(UnknownOutcomeError, match="parent-att-key-2") as missing_id_exc:
        att_comp.idempotency_key = "parent-att-key-2"
        await att_comp.photon_send_attachment()
    assert missing_id_exc.value.idempotency_key == "parent-att-key-2"

    state.on("projects", "send_message", lambda _op, _p: (_ for _ in ()).throw(make_response_validation_error("{}")))
    comp.space = "pho_spc_b"
    comp.to = ""
    comp.idempotency_key = "send-missing-id-key"
    with pytest.raises(UnknownOutcomeError, match="send-missing-id-key") as send_missing_id_exc:
        await comp.photon_send_message()
    assert send_missing_id_exc.value.idempotency_key == "send-missing-id-key"

    state.on("projects", "send_message", lambda _op, _p: (_ for _ in ()).throw(make_response_validation_error("null")))
    with pytest.raises(UnknownOutcomeError, match="null-body-key") as null_exc:
        await call_project_operation_once(
            "pho_sk_test",
            "pho_prj_1",
            "send_message",
            SendMessageInput,
            key="null-body-key",
            body={
                "spaceId": "pho_spc_b",
                "senderId": "pho_usr_b",
                "content": {"type": "text", "format": "plain", "text": "hi"},
            },
        )
    assert null_exc.value.idempotency_key == "null-body-key"


@pytest.mark.asyncio
async def test_resolve_from_agent_validation_truncation_and_credential_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = patch_photon(monkeypatch)
    state.on("projects.platforms", "list_resources", lambda _op, _p: {"resources": [{"id": "res_active"}]})

    # 1. Direct pho_usr_ lookup rejects non-agent users and foreign/inactive agents.
    state.on(
        "projects",
        "get_user",
        lambda _op, _p: {"id": "pho_usr_person", "kind": "person", "platform": "imessage", "handle": "+14155550199"},
    )
    with pytest.raises(ValueError, match="not a project agent line"):
        await resolve_from_agent("pho_sk_test", "pho_prj_1", "pho_usr_person")

    state.on(
        "projects",
        "get_user",
        lambda _op, _p: {
            "id": "pho_usr_inactive",
            "kind": "agent",
            "platform": "imessage",
            "handle": "+14155550101",
            "details": {"resourceId": "res_retired"},
        },
    )
    with pytest.raises(ValueError, match="not an active sending line"):
        await resolve_from_agent("pho_sk_test", "pho_prj_1", "pho_usr_inactive")

    # 2. Truncated list_users scan refuses to treat a raw handle as uniquely matched.
    monkeypatch.setattr("lfx_photon._base.MAX_PAGINATION_PAGES", 2)
    page_counter = 0

    def _paginated_users(_op: str, _p: Any) -> dict[str, Any]:
        nonlocal page_counter
        page_counter += 1
        items = (
            [
                {
                    "id": "pho_usr_a",
                    "kind": "agent",
                    "platform": "imessage",
                    "handle": "+14155550101",
                    "details": {"resourceId": "res_active"},
                }
            ]
            if page_counter == 1
            else []
        )
        return {"items": items, "nextPageToken": f"tok_{page_counter}"}

    state.on("projects", "list_users", _paginated_users)
    with pytest.raises(ValueError, match="paste its pho_usr_"):
        await resolve_from_agent("pho_sk_test", "pho_prj_1", "+14155550101")

    # 3. Changing api_key clears stale From and Space options before attempting refresh.
    state.calls.clear()
    state.on("projects", "list_users", lambda _op, _p: (_ for _ in ()).throw(make_api_error(403, code="FORBIDDEN")))
    state.on("projects", "list_spaces", lambda _op, _p: (_ for _ in ()).throw(make_api_error(403, code="FORBIDDEN")))
    comp = PhotonSendMessageComponent()
    build_config: dict[str, Any] = {
        "api_key": {"value": "pho_sk_new", "load_from_db": False},
        "project": {"value": "pho_prj_old", "load_from_db": False},
        "from_line": {"value": "", "options": ["[imessage] +1 (pho_usr_old)"]},
        "space": {"value": "", "options": ["[imessage] direct (pho_spc_old)"]},
    }
    updated = await comp.update_build_config(build_config, "pho_sk_new", "api_key")
    assert updated["from_line"]["options"] == []
    assert updated["space"]["options"] == []
    assert any(c.operation == "list_users" and c.dumped["path"]["id"] == "pho_prj_old" for c in state.calls)
    assert any(c.operation == "list_spaces" and c.dumped["path"]["id"] == "pho_prj_old" for c in state.calls)
