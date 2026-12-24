"""Unit tests for ENG-7144: Photon: List Messages, Photon: List Spaces, and Photon: Toolkit."""

from __future__ import annotations

import json
from typing import Any, cast

import pandas as pd
import pytest

from lfx_photon._toolkit_schemas import (
    ALL_TOOLS,
    DEFAULT_READ_TOOLS,
    DEFAULT_TOOLS,
    READ_TOOLS,
    SPACE_BACKGROUND_PRESETS,
    WRITE_TOOLS,
)
from lfx_photon.components.photon.list_messages import PhotonListMessagesComponent
from lfx_photon.components.photon.list_spaces import PhotonListSpacesComponent
from lfx_photon.components.photon.toolkit import PhotonToolkitComponent
from tests.conftest import make_api_error, patch_photon


def _tool_map(tools: list[Any]) -> dict[str, Any]:
    return {t.name: t for t in tools}


# ---------------------------------------------------------------------------
# Photon: List Messages & Photon: List Spaces (canvas + single-component Tool Mode)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_messages_space_combobox_perspective_and_tool_mode(monkeypatch: pytest.MonkeyPatch) -> None:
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
    state.on("projects", "list_messages", lambda _op, _p: {"items": [{"id": "pho_msg_1"}]})

    comp = PhotonListMessagesComponent()
    comp.api_key = "pho_sk_test"
    comp.project = "pho_prj_1"
    comp.space = "[telegram] direct (pho_spc_tg)"
    comp.direction = "received"
    comp.page_size = 25

    out = await comp.photon_list_messages()
    assert out.data["items"] == [{"id": "pho_msg_1"}]
    list_call = next(c for c in state.calls if c.operation == "list_messages")
    assert list_call.dumped["query"] == {
        "spaceId": "pho_spc_tg",
        "perspectiveUserId": "pho_usr_tg",
        "direction": "received",
        "pageSize": 25,
    }
    assert not list_call.dumped.get("headers")

    # User-perspective rejects platform / time bounds / order_by='updated_at'.
    comp.platform = "telegram"
    with pytest.raises(ValueError, match="platform"):
        await comp.photon_list_messages()

    # space + resource_id ALLOWS platform, time bounds, order_by='updated_at', and exclude_content_types.
    state.calls.clear()
    comp.resource_id = "res_tg"
    comp.created_since = "2026-12-01T00:00:00Z"
    comp.order_by = "updated_at"
    comp.exclude_content_types = "message.read,space.typing.update"
    await comp.photon_list_messages()
    res_call = next(c for c in state.calls if c.operation == "list_messages")
    assert res_call.dumped["query"]["resourceId"] == "res_tg"
    assert res_call.dumped["query"]["platform"] == "telegram"
    assert res_call.dumped["query"]["orderBy"] == "updated_at"
    assert res_call.dumped["query"]["excludeContentTypes"] == "message.read,space.typing.update"

    # Single-component Tool Mode exposes query inputs but never api_key or project.
    tools = await comp.to_toolkit()
    assert len(tools) == 1
    assert "api_key" not in tools[0].args
    assert "project" not in tools[0].args
    assert "space" in tools[0].args


@pytest.mark.asyncio
async def test_list_spaces_flow_and_tool_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    state = patch_photon(monkeypatch)
    state.on("projects", "list_spaces", lambda _op, _p: {"items": [{"id": "pho_spc_1"}], "nextPageToken": "tok_next"})

    comp = PhotonListSpacesComponent()
    comp.api_key = "pho_sk_test"
    comp.project = "pho_prj_1"
    comp.platform = "imessage"
    comp.participant_handle = "+14155550199"
    comp.order = "desc"
    comp.order_by = "last_message_created_at"
    comp.page_size = 20

    out = await comp.photon_list_spaces()
    assert out.data["items"] == [{"id": "pho_spc_1"}]
    assert out.data["nextPageToken"] == "tok_next"
    call = state.calls[-1]
    assert call.dumped["query"] == {
        "platform": "imessage",
        "participantHandle": "+14155550199",
        "order": "desc",
        "orderBy": "last_message_created_at",
        "pageSize": 20,
    }
    assert not call.dumped.get("headers")

    tools = await comp.to_toolkit()
    assert len(tools) == 1
    assert "api_key" not in tools[0].args
    assert "participant_handle" in tools[0].args


# ---------------------------------------------------------------------------
# Photon: Toolkit — zero-I/O _get_tools, Actions panel defaults, Read Only
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_toolkit_get_tools_zero_io_defaults_and_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    # Ensure no network client is ever constructed during _get_tools or _build_tools_metadata_input.
    def _forbid_network(_api_key: str) -> Any:
        raise AssertionError("_get_tools must perform zero network I/O")

    monkeypatch.setattr("lfx_photon._base.new_photon_client", _forbid_network)
    monkeypatch.delenv("PHOTON_PROJECT_ID", raising=False)

    comp = PhotonToolkitComponent()
    # Default unresolved PHOTON_PROJECT_ID variable name must report project_configured=False.
    assert comp.build_metadata().data["project_configured"] is False
    comp.project = "STAGING_PROJECT_ID"
    assert comp.build_metadata().data["project_configured"] is False
    comp.project = "pho_prj_1"
    assert comp.build_metadata().data["project_configured"] is True

    comp.api_key = ""
    comp.project = ""
    comp.read_only = False

    # Non-tool metadata output also performs zero network I/O.
    meta = comp.build_metadata()
    assert meta.data["read_only"] is False
    assert meta.data["project_configured"] is False
    assert len(meta.data["available_tools"]) == 19
    assert meta.data["default_tools"] == list(DEFAULT_TOOLS)

    # Full mode: 19 tools, every tool tagged with its name, no file/URL attachment args.
    all_tools = await comp._get_tools()
    assert [t.name for t in all_tools] == list(ALL_TOOLS)
    assert len(all_tools) == 19
    assert "edit_message" not in ALL_TOOLS
    for tool in all_tools:
        assert tool.tags == [tool.name]
        for forbidden in ("file_path", "file", "attachments", "image", "image_url", "url"):
            assert forbidden not in tool.args, f"{tool.name} must not expose {forbidden}"

    # Native Actions panel initialization via _build_tools_metadata_input(): 6 default ON, 13 OFF.
    tools_input = await cast(Any, comp)._build_tools_metadata_input()
    rows = tools_input.value
    assert len(rows) == 19
    enabled_names = [row["name"] for row in rows if row["status"]]
    disabled_names = [row["name"] for row in rows if not row["status"]]
    assert enabled_names == list(DEFAULT_TOOLS)
    assert len(disabled_names) == 13

    # Headless to_toolkit() without tools_metadata exposes only the 6 default tools.
    delattr(comp, "tools_metadata")
    headless_tools = await comp.to_toolkit()
    assert [t.name for t in headless_tools] == list(DEFAULT_TOOLS)

    # Read Only toggle via update_build_config + run_and_validate_update_outputs refreshes Actions panel.
    build_config: dict[str, Any] = {
        "api_key": {"value": "", "load_from_db": False},
        "project": {"value": "", "load_from_db": False},
        "from_line": {"value": "", "options": []},
        "read_only": {"value": False},
    }
    await comp.update_build_config(build_config, True, "read_only")
    assert comp.read_only is True

    # Simulate stale saved tools_metadata that still had write tools enabled!
    stale_metadata = pd.DataFrame(
        [{"name": name, "status": True, "tags": [name], "description": name} for name in ALL_TOOLS]
    )
    comp.tools_metadata = stale_metadata
    ro_runtime_tools = await comp.to_toolkit()
    ro_runtime_names = {t.name for t in ro_runtime_tools}
    assert ro_runtime_names == set(READ_TOOLS)
    assert ro_runtime_names.isdisjoint(WRITE_TOOLS)

    # Rebuild Actions metadata via run_and_validate_update_outputs under Read Only=True -> 11 tools, 3 default ON.
    comp.tools_metadata = rows
    frontend_node: dict[str, Any] = {
        "tool_mode": True,
        "outputs": [],
        "template": build_config,
    }
    updated_node = await cast(Any, comp).run_and_validate_update_outputs(frontend_node, "read_only", True)
    ro_rows = updated_node["template"]["tools_metadata"]["value"]
    assert len(ro_rows) == 11
    assert [r["name"] for r in ro_rows if r["status"]] == list(DEFAULT_READ_TOOLS)
    assert all(r["name"] not in WRITE_TOOLS for r in ro_rows)


# ---------------------------------------------------------------------------
# Photon: Toolkit — list_messages, get_space, set_chat_background, idempotency, errors
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_toolkit_list_messages_control_filter_and_perspective_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    state = patch_photon(monkeypatch)
    state.on("projects.platforms", "list_resources", lambda _op, _p: {"resources": [{"id": "res_im"}]})
    state.on(
        "projects",
        "list_users",
        lambda _op, _p: {
            "items": [
                {
                    "id": "pho_usr_im",
                    "kind": "agent",
                    "platform": "imessage",
                    "handle": "+14155550100",
                    "details": {"resourceId": "res_im", "type": "dedicated"},
                }
            ]
        },
    )
    state.on(
        "projects",
        "get_space",
        lambda _op, _p: {
            "id": "pho_spc_1",
            "platform": "imessage",
            "kind": "direct",
            "participantIds": ["pho_usr_im", "pho_usr_p1"],
        },
    )
    state.on(
        "projects",
        "list_messages",
        lambda _op, _p: {
            "items": [
                {"id": "pho_msg_text", "content": {"type": "text", "text": "hi"}},
                {"id": "pho_msg_read", "content": {"type": "message.read"}},
                {"id": "pho_msg_typing", "content": {"type": "typing", "active": True}},
                {"id": "pho_msg_typing_legacy", "content": {"type": "space.typing.update"}},
            ]
        },
    )

    comp = PhotonToolkitComponent()
    comp.api_key = "pho_sk_test"
    comp.project = "pho_prj_1"
    tools = _tool_map(await comp._get_tools())

    # Default filters out message.read, typing, and legacy space.typing.update, and auto-resolves perspectiveUserId.
    raw = await tools["list_messages"].ainvoke({"space_id": "pho_spc_1"})
    parsed = json.loads(raw)
    assert [m["id"] for m in parsed["items"]] == ["pho_msg_text"]
    list_call = next(c for c in state.calls if c.operation == "list_messages")
    assert list_call.dumped["query"]["perspectiveUserId"] == "pho_usr_im"

    # include_control_messages=True preserves control records.
    raw_all = await tools["list_messages"].ainvoke({"space_id": "pho_spc_1", "include_control_messages": True})
    assert len(json.loads(raw_all)["items"]) == 4

    # User-perspective rejects platform, all 4 time bounds, and order_by='updated_at'.
    for bad_arg in (
        {"platform": "imessage"},
        {"created_since": "2026-12-01T00:00:00Z"},
        {"created_before": "2026-12-02T00:00:00Z"},
        {"updated_since": "2026-12-01T00:00:00Z"},
        {"updated_before": "2026-12-02T00:00:00Z"},
        {"order_by": "updated_at"},
    ):
        err_resp = json.loads(await tools["list_messages"].ainvoke({"space_id": "pho_spc_1", **bad_arg}))
        assert "error" in err_resp

    # space_id + resource_id allows platform, time bounds, and order_by='updated_at'.
    ok_resp = json.loads(
        await tools["list_messages"].ainvoke(
            {
                "space_id": "pho_spc_1",
                "resource_id": "res_im",
                "platform": "imessage",
                "updated_since": "2026-12-01T00:00:00Z",
                "order_by": "updated_at",
            }
        )
    )
    assert "error" not in ok_resp
    assert len(ok_resp["items"]) == 1


@pytest.mark.asyncio
async def test_toolkit_get_space_non_fanout_and_50_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    state = patch_photon(monkeypatch)
    participant_ids = [f"pho_usr_{i}" for i in range(60)]
    state.on(
        "projects",
        "get_space",
        lambda _op, _p: {
            "id": "pho_spc_big",
            "platform": "imessage",
            "kind": "group",
            "participantIds": participant_ids,
        },
    )
    state.on("projects", "get_user", lambda _op, p: {"id": p.path.user_id, "handle": f"user_{p.path.user_id}"})

    comp = PhotonToolkitComponent()
    comp.api_key = "pho_sk_test"
    comp.project = "pho_prj_1"
    tools = _tool_map(await comp._get_tools())

    # Default include_participants=False performs zero get_user fanout.
    resp_default = json.loads(await tools["get_space"].ainvoke({"space_id": "pho_spc_big"}))
    assert "participants" not in resp_default
    assert not any(c.operation == "get_user" for c in state.calls)

    # include_participants=True caps at 50 and flags participantsTruncated.
    resp_full = json.loads(await tools["get_space"].ainvoke({"space_id": "pho_spc_big", "include_participants": True}))
    assert len(resp_full["participants"]) == 50
    assert resp_full["participantsTruncated"] is True
    assert sum(1 for c in state.calls if c.operation == "get_user") == 50

    # A single participant 404 does not fail the entire get_space response.
    state.on(
        "projects",
        "get_space",
        lambda _op, _p: {
            "id": "pho_spc_partial",
            "platform": "imessage",
            "kind": "group",
            "participantIds": ["pho_usr_ok", "pho_usr_gone"],
        },
    )

    def _get_user_partial(_op: str, p: Any) -> dict[str, Any]:
        if p.path.user_id == "pho_usr_gone":
            raise make_api_error(404, code="USER_NOT_FOUND", detail="User missing")
        return {"id": p.path.user_id, "handle": "+14155550199"}

    state.on("projects", "get_user", _get_user_partial)
    resp_partial = json.loads(
        await tools["get_space"].ainvoke({"space_id": "pho_spc_partial", "include_participants": True})
    )
    assert len(resp_partial["participants"]) == 2
    assert resp_partial["participants"][0]["id"] == "pho_usr_ok"
    assert "error" in resp_partial["participants"][1]


@pytest.mark.asyncio
async def test_toolkit_create_or_get_space_does_not_inject_second_agent_on_same_platform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = patch_photon(monkeypatch)
    state.on(
        "projects.platforms",
        "list_resources",
        lambda _op, _p: {"resources": [{"id": "res_wa_1"}, {"id": "res_wa_2"}]},
    )
    state.on(
        "projects",
        "list_users",
        lambda _op, _p: {
            "items": [
                {
                    "id": "pho_usr_wa_1",
                    "kind": "agent",
                    "platform": "whatsapp",
                    "handle": "+14155550101",
                    "details": {"resourceId": "res_wa_1"},
                },
                {
                    "id": "pho_usr_wa_2",
                    "kind": "agent",
                    "platform": "whatsapp",
                    "handle": "+14155550102",
                    "details": {"resourceId": "res_wa_2"},
                },
            ]
        },
    )
    state.on(
        "projects",
        "create_or_get_space",
        lambda _op, p: {"id": "pho_spc_wa", "participantIds": p.body.participantIds},
    )

    comp = PhotonToolkitComponent()
    comp.api_key = "pho_sk_test"
    comp.project = "pho_prj_1"
    comp.from_line = "[whatsapp] +14155550101 (pho_usr_wa_1)"
    tools = _tool_map(await comp._get_tools())

    # participant_ids already includes pho_usr_wa_2 -> must NOT inject pho_usr_wa_1.
    out = json.loads(
        await tools["create_or_get_space"].ainvoke(
            {"platform": "whatsapp", "participant_ids": ["pho_usr_wa_2", "pho_usr_customer"]}
        )
    )
    assert out["participantIds"] == ["pho_usr_wa_2", "pho_usr_customer"]
    assert state.calls[-1].dumped["body"]["participantIds"] == ["pho_usr_wa_2", "pho_usr_customer"]

    # When agent is omitted, Default From (pho_usr_wa_1) is auto-included.
    out_auto = json.loads(
        await tools["create_or_get_space"].ainvoke({"platform": "whatsapp", "participant_ids": ["pho_usr_customer"]})
    )
    assert out_auto["participantIds"] == ["pho_usr_wa_1", "pho_usr_customer"]

    # Explicit sender_id conflicting with an agent already in participant_ids is rejected.
    conflict = json.loads(
        await tools["create_or_get_space"].ainvoke(
            {
                "platform": "whatsapp",
                "participant_ids": ["pho_usr_wa_2", "pho_usr_customer"],
                "sender_id": "pho_usr_wa_1",
            }
        )
    )
    assert "conflicts with agent" in conflict["error"]

    # Explicit sender_id matching the included agent succeeds cleanly.
    matched = json.loads(
        await tools["create_or_get_space"].ainvoke(
            {
                "platform": "whatsapp",
                "participant_ids": ["pho_usr_wa_2", "pho_usr_customer"],
                "sender_id": "pho_usr_wa_2",
            }
        )
    )
    assert matched["participantIds"] == ["pho_usr_wa_2", "pho_usr_customer"]

    # Truncated list_users scan still inspects supplied participant_ids via get_user so agent B is preserved.
    monkeypatch.setattr("lfx_photon._base.MAX_USER_PAGES", 1)
    state.on(
        "projects",
        "list_users",
        lambda _op, _p: {
            "items": [
                {
                    "id": "pho_usr_wa_1",
                    "kind": "agent",
                    "platform": "whatsapp",
                    "handle": "+14155550101",
                    "details": {"resourceId": "res_wa_1"},
                }
            ],
            "nextPageToken": "tok_more",
        },
    )

    def _get_user_trunc(_op: str, p: Any) -> dict[str, Any]:
        if p.path.user_id == "pho_usr_wa_2":
            return {
                "id": "pho_usr_wa_2",
                "kind": "agent",
                "platform": "whatsapp",
                "handle": "+14155550102",
                "details": {"resourceId": "res_wa_2"},
            }
        return {"id": p.path.user_id, "kind": "person", "platform": "whatsapp", "handle": "+14155550199"}

    state.on("projects", "get_user", _get_user_trunc)
    out_trunc = json.loads(
        await tools["create_or_get_space"].ainvoke(
            {"platform": "whatsapp", "participant_ids": ["pho_usr_wa_2", "pho_usr_customer"]}
        )
    )
    assert out_trunc["participantIds"] == ["pho_usr_wa_2", "pho_usr_customer"]

    # Truncated platform scan keeps Default From handle resolution platform-scoped (no cross-platform collision).
    def _list_users_by_platform(_op: str, p: Any) -> dict[str, Any]:
        plat = getattr(p.query, "platform", None) if p.query is not None else None
        tok = getattr(p.query, "page_token", None) if p.query is not None else None
        if plat == "whatsapp":
            if not tok:
                return {
                    "items": [
                        {
                            "id": "pho_usr_wa_1",
                            "kind": "agent",
                            "platform": "whatsapp",
                            "handle": "+14155550101",
                            "details": {"resourceId": "res_wa_1"},
                        }
                    ],
                    "nextPageToken": "p2",
                }
            return {
                "items": [
                    {
                        "id": "pho_usr_wa_2",
                        "kind": "agent",
                        "platform": "whatsapp",
                        "handle": "+14155550102",
                        "details": {"resourceId": "res_wa_2"},
                    }
                ]
            }
        # Unfiltered scan would return an SMS line with the same handle and collide.
        return {
            "items": [
                {
                    "id": "pho_usr_wa_2",
                    "kind": "agent",
                    "platform": "whatsapp",
                    "handle": "+14155550102",
                    "details": {"resourceId": "res_wa_2"},
                },
                {
                    "id": "pho_usr_sms_2",
                    "kind": "agent",
                    "platform": "sms",
                    "handle": "+14155550102",
                    "details": {"resourceId": "res_wa_2"},
                },
            ]
        }

    state.on("projects", "list_users", _list_users_by_platform)
    comp.from_line = "+14155550102"
    out_scoped = json.loads(
        await tools["create_or_get_space"].ainvoke({"platform": "whatsapp", "participant_ids": ["pho_usr_customer"]})
    )
    assert out_scoped["participantIds"] == ["pho_usr_wa_2", "pho_usr_customer"]


@pytest.mark.asyncio
async def test_toolkit_write_idempotency_background_and_error_hints(monkeypatch: pytest.MonkeyPatch) -> None:
    state = patch_photon(monkeypatch)
    state.on("projects.platforms", "list_resources", lambda _op, _p: {"resources": [{"id": "res_im"}]})
    state.on(
        "projects",
        "list_users",
        lambda _op, _p: {
            "items": [
                {
                    "id": "pho_usr_im",
                    "kind": "agent",
                    "platform": "imessage",
                    "handle": "+14155550100",
                    "details": {"resourceId": "res_im", "type": "dedicated"},
                }
            ]
        },
    )
    state.on(
        "projects",
        "get_user",
        lambda _op, _p: {
            "id": "pho_usr_im",
            "kind": "agent",
            "platform": "imessage",
            "handle": "+14155550100",
            "details": {"resourceId": "res_im", "type": "dedicated"},
        },
    )
    state.on(
        "projects",
        "get_space",
        lambda _op, _p: {
            "id": "pho_spc_1",
            "platform": "imessage",
            "kind": "direct",
            "participantIds": ["pho_usr_im", "pho_usr_p1"],
        },
    )
    state.on("projects", "send_message", lambda _op, _p: {"id": "pho_msg_w1", "status": "dispatched"})
    state.on("projects", "create_or_get_user", lambda _op, _p: {"id": "pho_usr_p1", "platform": "imessage"})
    state.on("projects", "create_or_get_space", lambda _op, _p: {"id": "pho_spc_new", "platform": "imessage"})
    state.on("projects", "mark_space_read", lambda _op, _p: None)
    state.on("projects", "update_space", lambda _op, _p: None)
    state.on("projects", "get_attachment", lambda _op, _p: {"id": "pho_att_1", "filename": "a.png", "sizeBytes": 10})

    comp = PhotonToolkitComponent()
    comp.api_key = "pho_sk_test"
    comp.project = "pho_prj_1"
    comp.from_line = "[imessage] +14155550100 (pho_usr_im)"
    tools = _tool_map(await comp._get_tools())

    # Keyed writes MUST send Idempotency-Key and forward explicit retry keys.
    send_res = json.loads(
        await tools["send_message"].ainvoke(
            {"space_id": "pho_spc_1", "text": "hello", "idempotency_key": "retry-send-1"}
        )
    )
    assert send_res["id"] == "pho_msg_w1"
    assert state.calls[-1].operation == "send_message"
    assert state.calls[-1].dumped["headers"] == {"Idempotency-Key": "retry-send-1"}

    space_res = json.loads(
        await tools["create_or_get_space"].ainvoke(
            {"platform": "imessage", "participant_ids": ["pho_usr_p1"], "idempotency_key": "retry-space-1"}
        )
    )
    assert space_res["id"] == "pho_spc_new"
    assert state.calls[-1].operation == "create_or_get_space"
    assert state.calls[-1].dumped["headers"] == {"Idempotency-Key": "retry-space-1"}
    assert state.calls[-1].dumped["body"]["participantIds"] == ["pho_usr_im", "pho_usr_p1"]
    # Photon ignores participant order, so the chosen line is passed as actorId.
    assert state.calls[-1].dumped["query"] == {"actorId": "pho_usr_im"}

    del_res = json.loads(
        await tools["delete_message"].ainvoke(
            {
                "space_id": "pho_spc_1",
                "parent_message_id": "pho_msg_1",
                "scope": "everyone",
                "idempotency_key": "retry-del-1",
            }
        )
    )
    assert del_res["id"] == "pho_msg_w1"
    assert state.calls[-1].operation == "send_message"
    assert state.calls[-1].dumped["headers"] == {"Idempotency-Key": "retry-del-1"}
    assert state.calls[-1].dumped["body"]["content"]["type"] == "message.delete"

    # mark_message_read marks the Space read for the line that received the message.
    def _received(platform: str, space_id: str, line_id: str) -> Any:
        return lambda _op, p: {
            "id": p.path.message_id,
            "platform": platform,
            "status": "received",
            "space": {"id": space_id},
            "receivedBy": {"id": line_id},
            "content": {"type": "text", "text": "hi"},
        }

    state.on("projects", "get_message", _received("imessage", "pho_spc_1", "pho_usr_im"))
    before_read = len(state.calls)
    read_res = json.loads(
        await tools["mark_message_read"].ainvoke({"message_id": "pho_msg_1", "idempotency_key": "retry-read-1"})
    )
    assert read_res == {
        "messageId": "pho_msg_1",
        "spaceId": "pho_spc_1",
        "read": True,
        "idempotencyKey": "retry-read-1",
    }
    assert [c.operation for c in state.calls[before_read:]] == ["get_message", "mark_space_read"]
    assert state.calls[-1].dumped["path"]["spaceId"] == "pho_spc_1"
    assert state.calls[-1].dumped["query"] == {"actorId": "pho_usr_im"}
    assert state.calls[-1].dumped["headers"] == {"Idempotency-Key": "retry-read-1"}

    # WhatsApp takes the same Space read, not a message.read Message.
    state.on("projects", "get_message", _received("whatsapp", "pho_spc_wa", "pho_usr_wa"))
    before_read = len(state.calls)
    wa_read = json.loads(await tools["mark_message_read"].ainvoke({"message_id": "pho_msg_2"}))
    assert (wa_read["messageId"], wa_read["spaceId"], wa_read["read"]) == ("pho_msg_2", "pho_spc_wa", True)
    assert [c.operation for c in state.calls[before_read:]] == ["get_message", "mark_space_read"]
    assert state.calls[-1].dumped["path"]["spaceId"] == "pho_spc_wa"
    assert state.calls[-1].dumped["query"] == {"actorId": "pho_usr_wa"}
    assert state.calls[-1].dumped["headers"]["Idempotency-Key"] == wa_read["idempotencyKey"]

    # set_chat_background accepts preset or clear/none only and updates the Space, with Idempotency-Key.
    assert len(SPACE_BACKGROUND_PRESETS) == 24
    bg_res = json.loads(
        await tools["set_chat_background"].ainvoke(
            {"space_id": "pho_spc_1", "preset": "skyDusk", "idempotency_key": "retry-bg-1"}
        )
    )
    assert bg_res == {
        "spaceId": "pho_spc_1",
        "background": {"type": "preset", "preset": "skyDusk"},
        "accepted": True,
        "idempotencyKey": "retry-bg-1",
    }
    assert state.calls[-1].operation == "update_space"
    assert state.calls[-1].dumped["headers"] == {"Idempotency-Key": "retry-bg-1"}
    assert state.calls[-1].dumped["path"]["spaceId"] == "pho_spc_1"
    assert state.calls[-1].dumped["query"] == {"actorId": "pho_usr_im"}
    assert state.calls[-1].dumped["body"] == {"background": {"type": "preset", "preset": "skyDusk"}}
    await tools["set_chat_background"].ainvoke({"space_id": "pho_spc_1", "clear": True})
    assert state.calls[-1].dumped["body"] == {"background": None}

    # Non-keyed writes MUST omit Idempotency-Key and record their own request.
    before_user = len(state.calls)
    user_res = json.loads(await tools["create_or_get_user"].ainvoke({"platform": "imessage", "handle": "+14155550199"}))
    assert "error" not in user_res
    assert len(state.calls) == before_user + 1
    assert state.calls[-1].operation == "create_or_get_user"
    assert not state.calls[-1].dumped.get("headers")

    # Typing indicators and profile shares are Messages with typing / profile content.
    typing_res = json.loads(await tools["set_space_typing"].ainvoke({"space_id": "pho_spc_1", "typing": False}))
    assert typing_res["id"] == "pho_msg_w1"
    assert state.calls[-1].operation == "send_message"
    assert state.calls[-1].dumped["body"]["senderId"] == "pho_usr_im"
    assert state.calls[-1].dumped["body"]["content"] == {"type": "typing", "active": False}

    share_res = json.loads(await tools["share_contact_profile"].ainvoke({"space_id": "pho_spc_1"}))
    assert share_res["id"] == "pho_msg_w1"
    assert state.calls[-1].operation == "send_message"
    assert state.calls[-1].dumped["body"]["content"] == {"type": "profile"}

    # Creation schemas do not advertise Telegram as a creatable platform.
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        await tools["create_or_get_user"].ainvoke({"platform": "telegram", "handle": "some_user"})
    with pytest.raises(ValidationError):
        await tools["create_or_get_space"].ainvoke({"platform": "telegram", "participant_ids": ["pho_usr_p1"]})

    # get_attachment only returns metadata, never downloads.
    att_res = json.loads(await tools["get_attachment"].ainvoke({"attachment_id": "pho_att_1"}))
    assert att_res["filename"] == "a.png"
    assert not any(c.operation == "download_attachment" for c in state.calls)

    # Non-retryable Photon error codes surface actionable guidance to the model.
    def _raise_code(err_code: str) -> Any:
        def _handler(_op: str, _p: Any) -> Any:
            raise make_api_error(422, code=err_code, detail="blocked")

        return _handler

    for code in (
        "SHARED_LINE_INBOUND_REQUIRED",
        "OPERATION_UNAVAILABLE",
        "UNSUPPORTED_CONTENT",
        "SPACE_REQUIRES_OWNED_AGENT",
        "SMS_CAMPAIGN_NOT_ELIGIBLE",
    ):
        state.on("projects", "send_message", _raise_code(code))
        err = json.loads(await tools["send_message"].ainvoke({"space_id": "pho_spc_1", "text": "test"}))
        assert err["code"] == code
        assert "Do not retry" in err["hint"]


@pytest.mark.asyncio
async def test_toolkit_create_or_get_space_reports_pending_creation(monkeypatch: pytest.MonkeyPatch) -> None:
    state = patch_photon(monkeypatch)
    state.on("projects.platforms", "list_resources", lambda _op, _p: {"resources": [{"id": "res_im"}]})
    state.on(
        "projects",
        "list_users",
        lambda _op, _p: {
            "items": [
                {
                    "id": "pho_usr_im",
                    "kind": "agent",
                    "platform": "imessage",
                    "handle": "+14155550100",
                    "details": {"resourceId": "res_im", "type": "dedicated"},
                }
            ]
        },
    )
    # photonhq-api 0.13.0 returns None when Photon answers 202 with no body.
    state.on("projects", "create_or_get_space", lambda _op, _p: None)

    comp = PhotonToolkitComponent()
    comp.api_key = "pho_sk_test"
    comp.project = "pho_prj_1"
    tools = _tool_map(await comp._get_tools())
    args = {"platform": "imessage", "participant_ids": ["pho_usr_p1"]}

    pending = json.loads(await tools["create_or_get_space"].ainvoke({**args, "idempotency_key": "space-key-1"}))
    assert pending["status"] == 202
    assert pending["code"] == "SPACE_CREATION_PENDING"
    assert pending["idempotencyKey"] == "space-key-1"
    assert "Do not replay the same idempotency_key" in pending["hint"]
    assert "list_spaces" in pending["hint"]

    # Without a key, the generated key is reported for correlation.
    pending_auto = json.loads(await tools["create_or_get_space"].ainvoke(args))
    assert pending_auto["idempotencyKey"] == state.calls[-1].dumped["headers"]["Idempotency-Key"]

    # Once Photon finishes creating the Space, list_spaces returns it (do not replay the 202 key).
    state.on("projects", "list_spaces", lambda _op, _p: {"items": [{"id": "pho_spc_new", "platform": "imessage"}]})
    found = json.loads(await tools["list_spaces"].ainvoke({"platform": "imessage", "participant_id": "pho_usr_p1"}))
    assert found == {"items": [{"id": "pho_spc_new", "platform": "imessage"}]}


@pytest.mark.asyncio
async def test_toolkit_remaining_read_and_count_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    state = patch_photon(monkeypatch)
    state.on("projects", "get_message", lambda _op, _p: {"id": "pho_msg_1", "status": "delivered"})
    state.on("projects", "list_spaces", lambda _op, _p: {"items": [{"id": "pho_spc_1"}]})
    state.on("projects", "list_users", lambda _op, _p: {"items": [{"id": "pho_usr_1"}]})
    state.on("projects", "get_user", lambda _op, _p: {"id": "pho_usr_1", "handle": "+14155550199"})
    state.on("projects", "list_attachments", lambda _op, _p: {"items": [{"id": "pho_att_1"}]})
    state.on(
        "projects",
        "count_messages",
        lambda _op, _p: {
            "count": 12,
            "groups": [{"status": "delivered", "count": 12}],
            "buckets": [
                {"date": "2026-12-08", "count": 12, "groups": [{"status": "delivered", "count": 12}]},
            ],
            "interval": "day",
            "timeZone": "America/Los_Angeles",
        },
    )
    state.on("projects", "count_spaces", lambda _op, _p: {"count": 4})
    state.on("projects", "count_users", lambda _op, _p: {"count": 9})

    comp = PhotonToolkitComponent()
    comp.api_key = "pho_sk_test"
    comp.project = "pho_prj_1"
    tools = _tool_map(await comp._get_tools())

    assert json.loads(await tools["get_message"].ainvoke({"message_id": "pho_msg_1"}))["status"] == "delivered"
    assert json.loads(await tools["list_spaces"].ainvoke({"platform": "imessage"}))["items"] == [{"id": "pho_spc_1"}]
    assert json.loads(await tools["list_users"].ainvoke({"platform": "imessage"}))["items"] == [{"id": "pho_usr_1"}]
    assert json.loads(await tools["get_user"].ainvoke({"user_id": "pho_usr_1"}))["handle"] == "+14155550199"
    assert json.loads(await tools["list_attachments"].ainvoke({"page_size": 10}))["items"] == [{"id": "pho_att_1"}]

    cm = json.loads(await tools["count_messages"].ainvoke({"interval": "day", "time_zone": "America/Los_Angeles"}))
    assert cm["count"] == 12
    assert cm["interval"] == "day"
    assert cm["timeZone"] == "America/Los_Angeles"
    assert cm["buckets"][0]["date"] == "2026-12-08"
    assert cm["groups"] == [{"status": "delivered", "count": 12}]
    assert json.loads(await tools["count_spaces"].ainvoke({"platform": "imessage"}))["count"] == 4
    assert json.loads(await tools["count_users"].ainvoke({"platform": "imessage"}))["count"] == 9

    # filter_control_messages tolerates non-string content.type (e.g. dict/list) without raising TypeError.
    from lfx_photon._queries import filter_control_messages

    page = filter_control_messages(
        {
            "items": [
                {"id": "m1", "content": {"type": ["unhashable"]}},
                {"id": "m2", "content": {"type": "message.read"}},
                {"id": "m3", "content": {"type": "text", "text": "ok"}},
            ],
            "nextPageToken": "tok_next",
        }
    )
    assert [item["id"] for item in page["items"]] == ["m1", "m3"]
    assert page["nextPageToken"] == "tok_next"


@pytest.mark.asyncio
async def test_tool_mode_schemas_have_non_empty_enums_and_valid_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Strict tool-calling models (e.g. Gemini) reject empty strings in JSON Schema enums,
    and sentinel options ('all' / 'default') let UI users clear filters cleanly."""
    from lfx_photon.components.photon.send_attachment import PhotonSendAttachmentComponent
    from lfx_photon.components.photon.send_message import PhotonSendMessageComponent

    def _assert_clean_schema(tool_name: str, schema: dict[str, Any]) -> None:
        for prop_name, prop in (schema.get("properties") or {}).items():
            enum_vals = prop.get("enum")
            if isinstance(enum_vals, list):
                assert "" not in enum_vals, f"{tool_name}.{prop_name} enum contains empty string"
                if "default" in prop and prop["default"] is not None:
                    assert prop["default"] in enum_vals, (
                        f"{tool_name}.{prop_name} default {prop['default']!r} not in enum"
                    )
            for branch in prop.get("anyOf") or ():
                b_enum = branch.get("enum")
                if isinstance(b_enum, list):
                    assert "" not in b_enum, f"{tool_name}.{prop_name} anyOf enum contains empty string"

    for comp_cls in (
        PhotonSendMessageComponent,
        PhotonSendAttachmentComponent,
        PhotonListMessagesComponent,
        PhotonListSpacesComponent,
    ):
        comp = comp_cls()
        comp.tool_mode = True
        for tool in await comp.to_toolkit():
            args_schema = getattr(tool, "args_schema", None)
            if args_schema is not None:
                schema = args_schema.model_json_schema()
                assert "project" not in (schema.get("properties") or {}), f"{tool.name} leaked project into tool schema"
                assert "api_key" not in (schema.get("properties") or {}), f"{tool.name} leaked api_key into tool schema"
                _assert_clean_schema(tool.name, schema)

    tk = PhotonToolkitComponent()
    for tool in await tk._get_tools():
        args_schema = getattr(tool, "args_schema", None)
        if args_schema is not None:
            _assert_clean_schema(tool.name, args_schema.model_json_schema())

    # Verify 'all' and 'default' sentinels map to unfiltered queries in both list components.
    state = patch_photon(monkeypatch)
    captured: list[dict[str, Any]] = []

    def _record(_op: str, payload: Any) -> dict[str, Any]:
        captured.append(payload.query.model_dump(exclude_none=True, by_alias=True))
        return {"items": []}

    state.on("projects", "list_messages", _record)
    state.on("projects", "list_spaces", _record)

    lm = PhotonListMessagesComponent()
    lm.api_key = "pho_sk_test"
    lm.project = "pho_prj_1"
    lm.platform = "all"
    lm.direction = "all"
    lm.order = "default"
    lm.order_by = "default"
    await lm.photon_list_messages()

    ls = PhotonListSpacesComponent()
    ls.api_key = "pho_sk_test"
    ls.project = "pho_prj_1"
    ls.platform = "all"
    ls.message_direction = "all"
    ls.order = "default"
    ls.order_by = "default"
    await ls.photon_list_spaces()

    assert captured == [{"pageSize": 50}, {"pageSize": 50}]
