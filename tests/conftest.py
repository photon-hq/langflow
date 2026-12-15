"""Shared test helpers and fake AsyncPhoton transport for lfx-photon unit tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from photon_api import (
    ApiError,
    ApiVersionError,
    ApiVersionRetiredError,
    HttpApiVersionErrorOrigin,
    InvalidApiVersionError,
    ResponseValidationError,
    TransportError,
)

Handler = Callable[[str, Any], Any]


@dataclass
class RecordedCall:
    namespace: str
    operation: str
    payload: Any
    dumped: dict[str, Any]


@dataclass
class FakePhotonState:
    """In-memory fake Photon client that validates inputs with real photonhq-api 0.13.0 models."""

    calls: list[RecordedCall] = field(default_factory=list)
    handlers: dict[tuple[str, str], Handler] = field(default_factory=dict)
    base_urls: list[str] = field(default_factory=list)
    auth_headers: list[dict[str, str]] = field(default_factory=list)

    def on(self, namespace: str, operation: str, handler: Handler) -> None:
        self.handlers[(namespace, operation)] = handler

    async def dispatch(self, namespace: str, operation: str, payload: Any) -> Any:
        dumped = payload.model_dump(mode="python", by_alias=True) if hasattr(payload, "model_dump") else {}
        self.calls.append(RecordedCall(namespace=namespace, operation=operation, payload=payload, dumped=dumped))
        handler = self.handlers.get((namespace, operation))
        if handler is None:
            raise AssertionError(f"Unexpected Photon call: {namespace}.{operation}({dumped})")
        result = handler(operation, payload)
        if hasattr(result, "__await__"):
            return await result
        return result


class _FakeNamespace:
    def __init__(self, state: FakePhotonState, name: str, sub: dict[str, _FakeNamespace] | None = None) -> None:
        self._state = state
        self._name = name
        for key, value in (sub or {}).items():
            setattr(self, key, value)

    def __getattr__(self, op: str) -> Callable[..., Any]:
        async def _call(payload: Any = None, **_kwargs: Any) -> Any:
            return await self._state.dispatch(self._name, op, payload)

        return _call


class FakeAsyncPhoton:
    """Drop-in replacement for photon_api.v2026_07_01.AsyncPhoton in unit tests."""

    def __init__(self, state: FakePhotonState, *, base_url: str, headers: dict[str, str]) -> None:
        self._state = state
        self._state.base_urls.append(base_url)
        self._state.auth_headers.append(dict(headers))
        self.organizations = _FakeNamespace(
            state,
            "organizations",
            {"projects": _FakeNamespace(state, "organizations.projects")},
        )
        self.projects = _FakeNamespace(
            state,
            "projects",
            {"platforms": _FakeNamespace(state, "projects.platforms")},
        )

    async def __aenter__(self) -> FakeAsyncPhoton:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None


def make_api_error(
    status: int,
    *,
    code: str | None = None,
    detail: str | None = None,
    title: str | None = None,
    issues: list[dict[str, Any]] | None = None,
    operation_id: str = "sendMessage",
    request_id: str | None = "req_123",
    headers: dict[str, str] | None = None,
) -> ApiError:
    body: dict[str, Any] = {}
    if code is not None:
        body["code"] = code
    if detail is not None:
        body["detail"] = detail
    if title is not None:
        body["title"] = title
    if issues is not None:
        body["issues"] = issues
    return ApiError(
        detail or title or f"HTTP {status}",
        status=status,
        headers=headers or {},
        body=body,
        raw_body="",
        operation_id=operation_id,
        request_id=request_id,
    )


def make_api_version_error(
    status: int,
    *,
    code: str,
    detail: str,
    requested: str = "2026-07-01",
    supported_versions: tuple[str, ...] = ("2026-07-01",),
    operation_id: str = "listSpaces",
    request_id: str | None = "req_ver",
) -> ApiVersionError:
    http_error = make_api_error(
        status,
        code=code,
        detail=detail,
        operation_id=operation_id,
        request_id=request_id,
    )
    cls: type[ApiVersionError] = ApiVersionRetiredError if code == "RETIRED_API_VERSION" else InvalidApiVersionError
    return cls(
        detail,
        requested=requested,
        supported_versions=supported_versions,
        origin=HttpApiVersionErrorOrigin(error=http_error),
    )


def make_transport_error(message: str = "timeout") -> TransportError:
    return TransportError(message, operation_id="sendMessage")


def make_response_validation_error(raw_body: str) -> ResponseValidationError:
    return ResponseValidationError(
        "validation failed",
        status=200,
        raw_body=raw_body,
        operation_id="getMessage",
        request_id="req_val",
    )


def patch_photon(monkeypatch: Any) -> FakePhotonState:
    state = FakePhotonState()

    def _factory(api_key: str) -> FakeAsyncPhoton:
        from lfx_photon._base import api_base_url

        return FakeAsyncPhoton(
            state,
            base_url=api_base_url(),
            headers={"Authorization": f"Bearer {api_key}"},
        )

    monkeypatch.setattr("lfx_photon._base.new_photon_client", _factory)
    return state
