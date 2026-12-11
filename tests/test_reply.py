"""Unit tests for ENG-6582: Photon: Reply."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from lfx.schema.data import Data
from lfx.schema.message import Message
from lfx.utils.constants import MESSAGE_SENDER_AI, MESSAGE_SENDER_NAME_AI

from lfx_photon._base import PhotonAPIError
from lfx_photon.components.photon.reply import PhotonReplyComponent
from tests.conftest import make_api_error, patch_photon


class _FakeGraph:
    def __init__(self, flow_id: str | None = None, user_id: str | None = None) -> None:
        self.flow_id = flow_id or str(uuid4())
        self.user_id = user_id or str(uuid4())
        self.end_user_id: str | None = None
        self.session_id: str | None = None
        self.excluded: list[tuple[str, str | None]] = []

    def exclude_branch_conditionally(self, vertex_id: str, output_name: str | None = None) -> None:
        self.excluded.append((vertex_id, output_name))


class _FakeMemoryStore:
    def __init__(self) -> None:
        self.messages: list[Message] = []
        self.store_calls = 0
        self.store_kwargs: list[dict[str, Any]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def _aget(**kwargs: Any) -> list[Message]:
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
            assert message.sender == MESSAGE_SENDER_AI
            assert message.sender_name == MESSAGE_SENDER_NAME_AI
            stored = Message(**message.model_dump())
            stored.id = f"db_ai_{self.store_calls}"
            self.messages.append(stored)
            return [stored]

        monkeypatch.setattr("lfx_photon._memory.aget_messages", _aget)
        monkeypatch.setattr("lfx_photon._memory.astore_message", _astore)


def _received_data(
    *,
    message_id: str = "pho_msg_in_1",
    project_id: str | None = "pho_prj_1",
    space_id: str = "pho_spc_1",
    received_by_id: str = "pho_usr_agent_1",
) -> Data:
    payload: dict[str, Any] = {
        "id": message_id,
        "platform": "imessage",
        "status": "received",
        "space": {"id": space_id, "platform": "imessage", "kind": "direct"},
        "sentBy": {"id": "pho_usr_person_1", "kind": "person", "handle": "+14155550199"},
        "receivedBy": {"id": received_by_id, "kind": "agent", "handle": "+14155550100"},
        "content": {"type": "text", "format": "plain", "text": "Hi"},
    }
    if project_id is not None:
        payload["projectId"] = project_id
    return Data(data=payload)


def test_reply_disables_tool_mode_and_omits_project_input() -> None:
    comp = PhotonReplyComponent()
    input_names = {inp.name for inp in comp.inputs}
    assert input_names == {"api_key", "received_message", "text_format", "text"}
    assert "project" not in input_names
    api_key_inp = next(inp for inp in comp.inputs if inp.name == "api_key")
    assert api_key_inp.real_time_refresh is False
    assert not any(getattr(inp, "tool_mode", False) for inp in comp.inputs)
    assert not getattr(comp, "add_tool_output", False)


@pytest.mark.asyncio
async def test_reply_normal_202_and_per_space_memory_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PHOTON_PROJECT_ID", raising=False)
    state = patch_photon(monkeypatch)
    store = _FakeMemoryStore()
    store.install(monkeypatch)

    state.on(
        "projects",
        "send_message",
        lambda _op, _p: {"id": "pho_msg_sent_1", "space": {"id": "pho_spc_a"}, "status": "dispatched"},
    )

    flow_id = str(uuid4())
    user_id = str(uuid4())
    graph = _FakeGraph(flow_id=flow_id, user_id=user_id)

    comp = PhotonReplyComponent()
    comp.api_key = "pho_sk_test"
    comp.received_message = _received_data(message_id="pho_msg_in_1", project_id="pho_prj_a", space_id="pho_spc_a")
    comp.text_format = "markdown"
    comp.text = Message(text="Hello back!")
    comp._vertex = cast(Any, SimpleNamespace(id="vertex_reply", graph=graph))

    out = await comp.photon_reply()
    assert out.data["id"] == "pho_msg_sent_1"
    assert out.data["idempotencyKey"] == "pho_msg_in_1.reply"

    send_call = state.calls[-1]
    assert send_call.dumped["path"]["id"] == "pho_prj_a"
    assert send_call.dumped["headers"] == {"Idempotency-Key": "pho_msg_in_1.reply"}
    assert send_call.dumped["body"] == {
        "spaceId": "pho_spc_a",
        "senderId": "pho_usr_agent_1",
        "content": {"type": "text", "format": "markdown", "text": "Hello back!"},
    }

    assert store.store_calls == 1
    stored_msg = store.messages[0]
    assert stored_msg.session_id == "pho_spc_a"
    assert stored_msg.sender == MESSAGE_SENDER_AI
    assert stored_msg.sender_name == MESSAGE_SENDER_NAME_AI
    assert stored_msg.session_metadata == {
        "photon_reply_to_message_id": "pho_msg_in_1",
        "photon_message_id": "pho_msg_sent_1",
        "photon_role": "reply",
    }
    assert store.store_kwargs[0]["flow_id"] == UUID(flow_id)
    assert store.store_kwargs[0]["user_id"] == UUID(user_id)

    # A reply in a different project and space routes to that message's projectId and session_id.
    state.on(
        "projects",
        "send_message",
        lambda _op, _p: {"id": "pho_msg_sent_2", "space": {"id": "pho_spc_b"}, "status": "dispatched"},
    )
    comp.received_message = _received_data(message_id="pho_msg_in_2", project_id="pho_prj_b", space_id="pho_spc_b")
    comp.text = "Hello space B!"
    await comp.photon_reply()
    assert state.calls[-1].dumped["path"]["id"] == "pho_prj_b"
    assert store.store_calls == 2
    assert {m.session_id for m in store.messages} == {"pho_spc_a", "pho_spc_b"}


@pytest.mark.asyncio
async def test_reply_empty_text_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    state = patch_photon(monkeypatch)
    store = _FakeMemoryStore()
    store.install(monkeypatch)
    graph = _FakeGraph()

    comp = PhotonReplyComponent()
    comp.api_key = "pho_sk_test"
    comp.received_message = _received_data()
    comp.text_format = "plain"
    comp.text = "   "
    comp._vertex = cast(Any, SimpleNamespace(id="vertex_reply", graph=graph))

    out = await comp.photon_reply()
    assert out.data == {}
    assert state.calls == []
    assert store.store_calls == 0
    assert graph.excluded == [("vertex_reply", None)]


@pytest.mark.asyncio
async def test_reply_422_idempotency_key_reused_skips_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    state = patch_photon(monkeypatch)
    store = _FakeMemoryStore()
    store.install(monkeypatch)
    graph = _FakeGraph()

    state.on(
        "projects",
        "send_message",
        lambda _op, _p: (_ for _ in ()).throw(
            make_api_error(422, code="IDEMPOTENCY_KEY_REUSED", detail="Different body for key")
        ),
    )

    comp = PhotonReplyComponent()
    comp.api_key = "pho_sk_test"
    comp.received_message = _received_data(message_id="pho_msg_dup")
    comp.text_format = "plain"
    comp.text = "Different agent reply"
    comp._vertex = cast(Any, SimpleNamespace(id="vertex_reply", graph=graph))

    out = await comp.photon_reply()
    assert out.data == {}
    assert comp.status == "Skipped: this message was already replied to."
    assert store.store_calls == 0
    assert graph.excluded == [("vertex_reply", None)]


@pytest.mark.asyncio
async def test_reply_replayed_202_dedups_and_recovers_missing_db_write(monkeypatch: pytest.MonkeyPatch) -> None:
    state = patch_photon(monkeypatch)
    store = _FakeMemoryStore()
    store.install(monkeypatch)
    graph = _FakeGraph()

    # Replayed 202 response (same sent message ID, identical text redelivery).
    state.on(
        "projects",
        "send_message",
        lambda _op, _p: {"id": "pho_msg_replayed", "space": {"id": "pho_spc_1"}, "status": "dispatched"},
    )

    comp = PhotonReplyComponent()
    comp.api_key = "pho_sk_test"
    comp.received_message = _received_data(message_id="pho_msg_in_replay", space_id="pho_spc_1")
    comp.text_format = "plain"
    comp.text = "Same text"
    comp._vertex = cast(Any, SimpleNamespace(id="vertex_reply", graph=graph))

    # Recovery case: first attempt succeeded at Photon (now replayed) but DB had no prior record -> stores once.
    await comp.photon_reply()
    assert store.store_calls == 1

    # Subsequent identical-text redelivery -> does NOT duplicate DB entry.
    await comp.photon_reply()
    assert store.store_calls == 1


@pytest.mark.asyncio
async def test_reply_409_in_progress_surfaces_retryable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    state = patch_photon(monkeypatch)
    store = _FakeMemoryStore()
    store.install(monkeypatch)
    graph = _FakeGraph()

    state.on(
        "projects",
        "send_message",
        lambda _op, _p: (_ for _ in ()).throw(
            make_api_error(409, code="IDEMPOTENCY_REQUEST_IN_PROGRESS", detail="Request still running")
        ),
    )

    comp = PhotonReplyComponent()
    comp.api_key = "pho_sk_test"
    comp.received_message = _received_data(message_id="pho_msg_409")
    comp.text_format = "plain"
    comp.text = "Reply text"
    comp._vertex = cast(Any, SimpleNamespace(id="vertex_reply", graph=graph))

    with pytest.raises(PhotonAPIError, match="IDEMPOTENCY_REQUEST_IN_PROGRESS"):
        await comp.photon_reply()
    assert store.store_calls == 0


@pytest.mark.asyncio
async def test_reply_project_id_fallback_and_missing_error(monkeypatch: pytest.MonkeyPatch) -> None:
    state = patch_photon(monkeypatch)
    store = _FakeMemoryStore()
    store.install(monkeypatch)
    state.on(
        "projects",
        "send_message",
        lambda _op, _p: {"id": "pho_msg_fallback", "space": {"id": "pho_spc_1"}, "status": "dispatched"},
    )

    comp = PhotonReplyComponent()
    comp.api_key = "pho_sk_test"
    comp.received_message = _received_data(message_id="pho_msg_no_prj", project_id=None)
    comp.text_format = "plain"
    comp.text = "Fallback reply"
    comp._vertex = cast(Any, SimpleNamespace(id="vertex_reply", graph=_FakeGraph()))

    # Synthetic payload without projectId falls back to PHOTON_PROJECT_ID.
    monkeypatch.setenv("PHOTON_PROJECT_ID", "pho_prj_env_fallback")
    out = await comp.photon_reply()
    assert out.data["id"] == "pho_msg_fallback"
    assert state.calls[-1].dumped["path"]["id"] == "pho_prj_env_fallback"

    # Missing both Received Message.projectId and PHOTON_PROJECT_ID raises cleanly.
    monkeypatch.delenv("PHOTON_PROJECT_ID", raising=False)
    with pytest.raises(ValueError, match="missing projectId"):
        await comp.photon_reply()
