"""Offline request-boundary regressions for the five reported model endpoints."""

from __future__ import annotations

import json
import socket
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from core.admin import operator_service
from core.llm import local

from domain.llm import LocalModelClient, ModelConfigurationError

_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _dns(monkeypatch: pytest.MonkeyPatch, addresses: list[str]) -> list[tuple[str, int]]:
    calls: list[tuple[str, int]] = []

    def resolve(host: str, port: int, *_args: Any, **_kwargs: Any) -> list[Any]:
        calls.append((host, port))
        return [
            (
                socket.AF_INET6 if ":" in address else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (address, port),
            )
            for address in addresses
        ]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    return calls


def _response(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "data": [{"id": "fixture-model"}],
            "message": {"content": "OK"},
            "choices": [{"message": {"content": "OK"}}],
        },
    )


def _operator_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []

    def client(**kwargs: Any) -> httpx.AsyncClient:
        options.append(kwargs)
        return _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(operator_service.httpx, "AsyncClient", client)
    return options


@pytest.mark.parametrize("operation", ["models", "check"])
@pytest.mark.parametrize(
    ("base", "address", "authority", "sni"),
    [
        (
            "http://model.example:11434/prefix/v1",
            "10.24.0.8",
            "model.example:11434",
            "model.example",
        ),
        ("https://model.example:8443/prefix", "fd12::8", "model.example:8443", "model.example"),
        ("http://[::1]:11434/prefix", "::1", "[::1]:11434", "::1"),
    ],
)
async def test_local_helpers_pin_validated_destination(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    base: str,
    address: str,
    authority: str,
    sni: str,
) -> None:
    dns_calls = _dns(monkeypatch, [address])
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _response(request)

    async with _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(respond)) as client:
        if operation == "models":
            assert await local.list_local_models(base, client=client) == ["fixture-model"]
        else:
            assert (await local.check_local_model(base, "fixture-model", client=client))[0]
    assert len(seen) == 1
    assert seen[0].url.host == address
    assert seen[0].headers["host"] == authority
    assert seen[0].extensions["sni_hostname"] == sni
    assert seen[0].url.path == (
        "/prefix/v1/models" if operation == "models" else "/prefix/api/chat"
    )
    assert len(dns_calls) <= 1


@pytest.mark.parametrize("operation", ["models", "check"])
async def test_local_helpers_refuse_redirects_on_supplied_client(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    _dns(monkeypatch, ["127.0.0.1"])
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/redirected":
            return _response(request)
        return httpx.Response(307, headers={"location": "/redirected"})

    async with _REAL_ASYNC_CLIENT(
        transport=httpx.MockTransport(respond),
        follow_redirects=True,
    ) as client:
        if operation == "models":
            with pytest.raises(local.LocalModelError, match="HTTP 307"):
                await local.list_local_models("http://model.example:11434", client=client)
        else:
            ok, message = await local.check_local_model(
                "http://model.example:11434",
                "fixture-model",
                client=client,
            )
            assert not ok
            assert "307" in message
    assert len(seen) == 1


@pytest.mark.parametrize("operation", ["models", "check"])
@pytest.mark.parametrize("addresses", [[], ["10.24.0.8", "169.254.1.2"], ["not-an-address"]])
async def test_local_helpers_reject_invalid_resolution_without_request(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    addresses: list[str],
) -> None:
    _dns(monkeypatch, addresses)
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _response(request)

    async with _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(respond)) as client:
        if operation == "models":
            with pytest.raises(local.LocalModelError):
                await local.list_local_models("http://model.example:11434", client=client)
        else:
            assert not (
                await local.check_local_model(
                    "http://model.example:11434",
                    "fixture-model",
                    client=client,
                )
            )[0]
    assert seen == []


@pytest.mark.parametrize(
    "base",
    [
        "http://model.example:bad",
        "http://model.example:0",
        "http://[broken",
        "http://@model.example",
        "http://model.example/prefix?setting=1",
        "http://model.example/prefix#setting",
        "http://model. example",
    ],
)
async def test_invalid_local_settings_fail_cleanly(
    monkeypatch: pytest.MonkeyPatch,
    base: str,
) -> None:
    calls = _dns(monkeypatch, ["127.0.0.1"])
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _response(request)

    async with _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(respond)) as client:
        ok, _message = await local.check_local_model(base, "fixture-model", client=client)
    assert not ok
    assert calls == []
    assert seen == []


@pytest.mark.parametrize(
    ("provider", "base", "address", "path"),
    [
        ("local", "http://model.example:11434/prefix/v1", "10.24.0.8", "/prefix/api/chat"),
        (
            "openai_compatible",
            "https://provider.example:8443/api/v1",
            "93.184.216.34",
            "/api/v1/chat/completions",
        ),
    ],
)
async def test_operator_model_requests_pin_destination_and_preserve_contract(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    base: str,
    address: str,
    path: str,
) -> None:
    _dns(monkeypatch, [address])
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _response(request)

    options = _operator_transport(monkeypatch, respond)
    result = await operator_service._default_operator_model_caller(
        provider,
        base,
        "fixture-model",
        "fixture-operator-key",
        "Say OK",
    )
    assert result[0] is True
    assert len(seen) == 1
    request = seen[0]
    assert request.url.host == address
    assert request.url.path == path
    assert request.headers["host"] == httpx.URL(base).netloc.decode()
    assert request.extensions["sni_hostname"] == httpx.URL(base).host
    assert options[0]["trust_env"] is False
    assert options[0]["follow_redirects"] is False
    assert json.loads(request.content)["model"] == "fixture-model"
    if provider == "local":
        assert "authorization" not in request.headers
    else:
        assert request.headers["authorization"] == "Bearer fixture-operator-key"


@pytest.mark.parametrize("provider", ["local", "openai_compatible"])
@pytest.mark.parametrize("addresses", [[], ["10.24.0.8", "169.254.1.2"], ["not-an-address"]])
async def test_operator_refuses_invalid_resolution_before_sending(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    addresses: list[str],
) -> None:
    _dns(monkeypatch, addresses)
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _response(request)

    _operator_transport(monkeypatch, respond)
    result = await operator_service._default_operator_model_caller(
        provider,
        "http://model.example:11434",
        "fixture-model",
        "fixture-key",
        "Say OK",
    )
    assert result[0] is False
    assert seen == []


async def test_remote_operator_endpoint_refuses_private_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _dns(monkeypatch, ["10.24.0.8"])
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _response(request)

    _operator_transport(monkeypatch, respond)
    result = await operator_service._default_operator_model_caller(
        "openai_compatible",
        "https://provider.example/v1",
        "fixture-model",
        "fixture-key",
        "Say OK",
    )
    assert result[0] is False
    assert seen == []


@pytest.mark.parametrize("provider", ["local", "openai_compatible"])
async def test_operator_redirect_is_failure(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    _dns(monkeypatch, ["93.184.216.34"])
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(307, headers={"location": "/redirected"}, json={})

    _operator_transport(monkeypatch, respond)
    result = await operator_service._default_operator_model_caller(
        provider,
        "https://provider.example/v1",
        "fixture-model",
        "fixture-key",
        "Say OK",
    )
    assert result[0] is False
    assert len(seen) == 1


async def test_domain_local_client_rejects_unknown_operation_before_request() -> None:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _response(request)

    client = LocalModelClient(
        "http://model.example:11434",
        transport=httpx.MockTransport(respond),
        resolver=lambda _host, _port: ["127.0.0.1"],
    )
    with pytest.raises(ModelConfigurationError):
        await client._request("GET", "/health")
    assert seen == []


@pytest.mark.parametrize("operation", ["models", "check", "operator"])
@pytest.mark.parametrize("failure", [None, httpx.ConnectError, httpx.ConnectTimeout])
async def test_dualstack_localhost_prefers_ipv4_then_tries_ipv6_on_connect_failure(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    failure: type[httpx.TransportError] | None,
) -> None:
    calls = _dns(monkeypatch, ["::1", "127.0.0.1", "127.0.0.1"])
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if failure and request.url.host == "127.0.0.1":
            raise failure("listener unavailable", request=request)
        return _response(request)

    base = "http://localhost:11434/v1/"
    if operation == "operator":
        _operator_transport(monkeypatch, respond)
        assert (
            await operator_service._default_operator_model_caller(
                "local",
                base,
                "fixture-model",
                None,
                "Say OK",
            )
        )[0]
    else:
        async with _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(respond)) as client:
            if operation == "models":
                assert await local.list_local_models(base, client=client) == ["fixture-model"]
            else:
                assert (
                    await local.check_local_model(
                        base,
                        "fixture-model",
                        client=client,
                    )
                )[0]
    assert calls == [("localhost", 11434)]
    expected = ["127.0.0.1", "::1"] if failure else ["127.0.0.1"]
    assert [request.url.host for request in seen] == expected
    for request in seen:
        assert request.headers["host"] == "localhost:11434"
        assert request.extensions["sni_hostname"] == "localhost"
        assert request.url.path == ("/v1/models" if operation == "models" else "/api/chat")


@pytest.mark.parametrize("failure", [httpx.ReadTimeout, httpx.WriteError])
async def test_connected_chat_is_never_replayed(
    monkeypatch: pytest.MonkeyPatch,
    failure: type[httpx.TransportError],
) -> None:
    _dns(monkeypatch, ["127.0.0.1", "::1"])
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        raise failure("listener disconnected", request=request)

    async with _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(respond)) as client:
        ok, _ = await local.check_local_model("http://localhost:11434", "fixture", client=client)
    assert not ok
    assert len(seen) == 1


@pytest.mark.parametrize("operation", ["models", "check", "operator"])
async def test_destination_is_revalidated_for_each_call(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    addresses = ["10.24.0.8"]
    calls = _dns(monkeypatch, addresses)
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _response(request)

    base = "http://model.example:11434"
    if operation == "operator":
        _operator_transport(monkeypatch, respond)
        assert (
            await operator_service._default_operator_model_caller(
                "local",
                base,
                "fixture-model",
                None,
                "Say OK",
            )
        )[0]
        addresses[:] = ["169.254.1.2"]
        assert not (
            await operator_service._default_operator_model_caller(
                "local",
                base,
                "fixture-model",
                None,
                "Say OK",
            )
        )[0]
    else:
        async with _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(respond)) as client:
            if operation == "models":
                await local.list_local_models(base, client=client)
                addresses[:] = ["169.254.1.2"]
                with pytest.raises(local.BlockedAddressError):
                    await local.list_local_models(base, client=client)
            else:
                assert (
                    await local.check_local_model(
                        base,
                        "fixture-model",
                        client=client,
                    )
                )[0]
                addresses[:] = ["169.254.1.2"]
                assert not (
                    await local.check_local_model(
                        base,
                        "fixture-model",
                        client=client,
                    )
                )[0]
    assert len(calls) == 2
    assert len(seen) == 1


async def test_operator_private_address_respects_deployment_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HIREEX_MULTI_USER_BLOCK_LOCAL_MODELS", "1")
    _dns(monkeypatch, ["10.24.0.8"])
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _response(request)

    _operator_transport(monkeypatch, respond)
    assert not (
        await operator_service._default_operator_model_caller(
            "local",
            "http://model.example:11434",
            "fixture-model",
            None,
            "Say OK",
        )
    )[0]
    assert seen == []
