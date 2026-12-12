"""Unit tests for ENG-6581: Photon: Message Received."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from lfx.schema.data import Data
from lfx.schema.message import Message
from lfx.utils.constants import MESSAGE_SENDER_NAME_USER, MESSAGE_SENDER_USER

from lfx_photon.components.photon.message_received import PhotonMessageReceivedComponent


class _FakeGraph:
    def __init__(self, flow_id: str | None = None, user_id: str | None = None) -> None:
        self.flow_id = flow_id or str(uuid4())
        self.user_id = user_id or str(uuid4())
        self.end_user_id: str | None = None
        self.session_id: str | None = None
        self.excluded: list[tuple[str, str | None]] = []

    def exclude_branch_conditionally(self, vertex_id: str, output_name: str | None = None) -> None:
        self.excluded.append((vertex_id, output_name))


def _make_event(
    *,
    event_type: str = "message.received",
    message_id: str = "pho_msg_in_1",
    project_id: str = "pho_prj_1",
    space_id: str = "pho_spc_1",
    platform: str = "imessage",
    status: str = "received",
    content: dict[str, Any] | None = None,
    sent_by: dict[str, Any] | None = None,
    received_by: dict[str, Any] | None = None,
    omit_received_by: bool = False,
    omit_object_project_id: bool = False,
) -> Data:
    msg: dict[str, Any] = {
        "id": message_id,
        "platform": platform,
        "status": status,
        "space": {"id": space_id, "platform": platform, "kind": "direct"},
        "content": content if content is not None else {"type": "text", "format": "plain", "text": "Hello Photon"},
        "sentBy": sent_by
        if sent_by is not None
        else {"id": "pho_usr_person", "kind": "person", "handle": "+14155550199"},
    }
    if not omit_object_project_id:
        msg["projectId"] = project_id
    if not omit_received_by:
        msg["receivedBy"] = (
            received_by
            if received_by is not None
            else {"id": "pho_usr_agent", "kind": "agent", "handle": "+14155550100"}
        )
    return Data(data={"id": "pho_evt_1", "type": event_type, "data": {"projectId": project_id, "object": msg}})


def _make_component(event: Any, graph: _FakeGraph | None = None) -> tuple[PhotonMessageReceivedComponent, _FakeGraph]:
    g = graph or _FakeGraph()
    comp = PhotonMessageReceivedComponent()
    comp.event = event
    comp._vertex = cast(Any, SimpleNamespace(id="vertex_msg_received", graph=g))
    return comp, g


class _FakeMemoryStore:
    def __init__(self) -> None:
        self.messages: list[Message] = []
        self.store_calls: int = 0
        self.get_kwargs: list[dict[str, Any]] = []
        self.store_kwargs: list[dict[str, Any]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def _aget(**kwargs: Any) -> list[Message]:
            self.get_kwargs.append(dict(kwargs))
            out = [
                m
                for m in self.messages
                if m.session_id == kwargs.get("session_id") and m.sender == kwargs.get("sender")
            ]
            return list(reversed(out))[: kwargs.get("limit") or len(out)]

        async def _astore(message: Message, **kwargs: Any) -> list[Message]:
            self.store_calls += 1
            self.store_kwargs.append(dict(kwargs))
            assert message.session_id
            assert message.sender
            assert message.sender_name
            stored = Message(**message.model_dump())
            stored.id = f"db_msg_{self.store_calls}"
            self.messages.append(stored)
            return [stored]

        monkeypatch.setattr("lfx_photon._memory.aget_messages", _aget)
        monkeypatch.setattr("lfx_photon._memory.astore_message", _astore)


def test_message_received_disables_tool_mode_and_needs_no_credentials() -> None:
    comp = PhotonMessageReceivedComponent()
    input_names = {inp.name for inp in comp.inputs}
    assert "api_key" not in input_names
    assert "project" not in input_names
    assert not any(getattr(inp, "tool_mode", False) for inp in comp.inputs)
    assert not getattr(comp, "add_tool_output", False)


@pytest.mark.asyncio
async def test_rejects_malformed_non_received_and_control_events() -> None:
    cases = [
        Data(data={"hello": "world"}),
        _make_event(event_type="message.delivered"),
        _make_event(status="dispatched"),
        _make_event(content={"type": "message.read", "messageId": "pho_msg_0"}),
        _make_event(content={"type": "space.typing.update", "typing": True}),
        _make_event(content={"type": "typing", "active": True}),
        Data(data={"type": "message.received", "data": {"object": {"id": "pho_msg_1", "status": "received"}}}),
    ]
    for payload in cases:
        comp, graph = _make_component(payload)
        out = await comp.photon_message_received()
        assert out.data == {}
        assert graph.excluded == [("vertex_msg_received", None)]
        assert graph.session_id is None


@pytest.mark.asyncio
async def test_explicit_filters_and_self_send_protection(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _FakeMemoryStore()
    store.install(monkeypatch)

    # Platform filter excludes mismatch
    comp, graph = _make_component(_make_event(platform="sms"))
    comp.platforms = ["imessage", "telegram"]
    assert (await comp.photon_message_received()).data == {}
    assert graph.excluded == [("vertex_msg_received", None)]

    # Content Types filter excludes mismatch
    comp, graph = _make_component(_make_event(content={"type": "voice", "attachmentId": "pho_att_v1"}))
    comp.content_types = ["text", "group"]
    assert (await comp.photon_message_received()).data == {}
    assert graph.excluded == [("vertex_msg_received", None)]

    # Ignore Agent Messages=True skips other agent messages
    other_agent_evt = _make_event(
        sent_by={"id": "pho_usr_other_bot", "kind": "agent", "handle": "other_bot"},
        received_by={"id": "pho_usr_my_bot", "kind": "agent", "handle": "my_bot"},
    )
    comp, graph = _make_component(other_agent_evt)
    comp.ignore_agent_messages = True
    assert (await comp.photon_message_received()).data == {}
    assert graph.excluded == [("vertex_msg_received", None)]

    # Ignore Agent Messages=False allows OTHER agents...
    comp, graph = _make_component(other_agent_evt)
    comp.ignore_agent_messages = False
    passed = await comp.photon_message_received()
    assert passed.data["id"] == "pho_msg_in_1"
    assert graph.excluded == []

    # ...but ALWAYS skips self-sent messages (sentBy.id == receivedBy.id)
    self_evt = _make_event(
        sent_by={"id": "pho_usr_my_bot", "kind": "agent", "handle": "my_bot"},
        received_by={"id": "pho_usr_my_bot", "kind": "agent", "handle": "my_bot"},
    )
    comp, graph = _make_component(self_evt)
    comp.ignore_agent_messages = False
    assert (await comp.photon_message_received()).data == {}
    assert graph.excluded == [("vertex_msg_received", None)]

    # Text Contains (case-insensitive) & Text Regex
    comp, graph = _make_component(_make_event(content={"type": "text", "format": "plain", "text": "Order #42 ready"}))
    comp.text_contains = "order #42"
    comp.text_regex = r"#\d+"
    assert (await comp.photon_message_received()).data["id"] == "pho_msg_in_1"

    comp, graph = _make_component(_make_event(content={"type": "text", "format": "plain", "text": "Order ready"}))
    comp.text_regex = r"#\d+"
    assert (await comp.photon_message_received()).data == {}
    assert graph.excluded == [("vertex_msg_received", None)]


@pytest.mark.asyncio
async def test_group_text_extraction_and_non_text_message_passthrough(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _FakeMemoryStore()
    store.install(monkeypatch)

    # Group message joins text parts
    group_evt = _make_event(
        content={
            "type": "group",
            "parts": [
                {"type": "text", "format": "plain", "text": "Look at this"},
                {"type": "attachment", "attachmentId": "pho_att_1"},
                {"type": "text", "format": "plain", "text": "Please review"},
            ],
        },
        sent_by={"id": "pho_usr_p1", "kind": "person", "handle": ""},
    )
    comp, graph = _make_component(group_evt)
    msg_out = await comp.photon_received_text()
    assert msg_out.text == "Look at this\nPlease review"
    assert msg_out.session_id == "pho_spc_1"
    assert msg_out.sender == MESSAGE_SENDER_USER
    assert msg_out.sender_name == MESSAGE_SENDER_NAME_USER
    assert graph.session_id == "pho_spc_1"

    # Pure attachment passes Message output but stops ONLY Text branch
    att_evt = _make_event(content={"type": "attachment", "attachmentId": "pho_att_img"})
    comp, graph = _make_component(att_evt)
    data_out = await comp.photon_message_received()
    assert data_out.data["content"]["attachmentId"] == "pho_att_img"
    assert graph.excluded == []

    text_out = await comp.photon_received_text()
    assert text_out.text == ""
    assert text_out.session_id == "pho_spc_1"
    assert graph.excluded == [("vertex_msg_received", "text")]

    # Missing receivedBy stops only Text branch
    no_rb_evt = _make_event(omit_received_by=True)
    comp, graph = _make_component(no_rb_evt)
    assert (await comp.photon_message_received()).data["id"] == "pho_msg_in_1"
    await comp.photon_received_text()
    assert graph.excluded == [("vertex_msg_received", "text")]


@pytest.mark.asyncio
async def test_redelivery_deduplication_preserves_stored_id_and_scopes_flow_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _FakeMemoryStore()
    store.install(monkeypatch)

    flow_id = str(uuid4())
    user_id = str(uuid4())
    graph1 = _FakeGraph(flow_id=flow_id, user_id=user_id)
    evt = _make_event(message_id="pho_msg_dup_1", space_id="pho_spc_chat_1")

    comp1, _ = _make_component(evt, graph1)
    first = await comp1.photon_received_text()
    assert store.store_calls == 1
    assert first.id == "db_msg_1"
    assert first.session_id == "pho_spc_chat_1"
    assert first.session_metadata == {"photon_message_id": "pho_msg_dup_1", "photon_role": "inbound"}
    assert store.store_kwargs[0]["flow_id"] == UUID(flow_id)
    assert store.store_kwargs[0]["user_id"] == UUID(user_id)

    # Redelivery of the exact same message: does NOT store again and returns original DB id.
    graph2 = _FakeGraph(flow_id=flow_id, user_id=user_id)
    comp2, _ = _make_component(evt, graph2)
    second = await comp2.photon_received_text()
    assert store.store_calls == 1
    assert second.id == "db_msg_1"
    assert graph2.excluded == []
    assert graph2.session_id == "pho_spc_chat_1"


@pytest.mark.asyncio
async def test_works_without_vertex_in_unit_mock(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _FakeMemoryStore()
    store.install(monkeypatch)
    comp = PhotonMessageReceivedComponent()
    comp.event = Data(data={"type": "other.event"})
    comp._vertex = None
    assert (await comp.photon_message_received()).data == {}


@pytest.mark.asyncio
async def test_accepts_webhook_payload_wrapped_in_message_text(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _FakeMemoryStore()
    store.install(monkeypatch)
    raw_event = _make_event(message_id="pho_msg_via_message", space_id="pho_spc_msg_wrap")

    # 1. Message(text=<JSON>) — Message subclasses Data in lfx, so text JSON must be checked before Data fallback.
    comp_text, graph_text = _make_component(Message(text=json.dumps(raw_event.data)))
    msg_data = await comp_text.photon_message_received()
    assert msg_data.data["id"] == "pho_msg_via_message"
    assert graph_text.excluded == []
    assert graph_text.session_id == "pho_spc_msg_wrap"

    # 2. Message carrying the event in .data with empty .text also works.
    comp_data, graph_data = _make_component(Message(text="", data=dict(raw_event.data)))
    msg_data_2 = await comp_data.photon_message_received()
    assert msg_data_2.data["id"] == "pho_msg_via_message"
    assert msg_data_2.data["projectId"] == "pho_prj_1"
    assert graph_data.excluded == []


@pytest.mark.asyncio
async def test_preserves_and_backfills_project_id_from_event_data() -> None:
    # 1. Preserves data.object.projectId from Photon 2026-07-01 contract.
    comp1, _ = _make_component(_make_event(project_id="pho_prj_direct"))
    out1 = await comp1.photon_message_received()
    assert out1.data["projectId"] == "pho_prj_direct"

    # 2. Backfills projectId from event.data.projectId when data.object.projectId is absent.
    comp2, _ = _make_component(_make_event(project_id="pho_prj_from_data", omit_object_project_id=True))
    out2 = await comp2.photon_message_received()
    assert out2.data["projectId"] == "pho_prj_from_data"
