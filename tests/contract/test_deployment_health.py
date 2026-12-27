from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import mainsequence_runtime.health
from fastapi import FastAPI
from starlette.types import ASGIApp, Message, Receive, Scope, Send

import ms_tau_sdk
from ms_tau_sdk import create_app
from ms_tau_sdk.runtime import deployment_health
from ms_tau_sdk.runtime.deployment_health import (
    DEPLOYMENT_READINESS_CHECK_STATE_ATTRIBUTE,
)

HEALTH_PATH = "/ms-health-deployment"
READY_BODY = {"status": "ready"}
NOT_READY_BODY = {"status": "not_ready"}


@asynccontextmanager
async def served(app: ASGIApp) -> AsyncIterator[None]:
    """Run the application's lifespan through ASGI messages, as a server does.

    The shared ``asgi_client(..., lifespan=True)`` enters the router's lifespan context directly,
    which no layer around the application sees. The deployment health answer observes the lifespan
    from outside the application, so these tests drive it the way a server does.
    """

    inbox: asyncio.Queue[Message] = asyncio.Queue()
    outbox: asyncio.Queue[Message] = asyncio.Queue()
    scope = {"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}
    lifespan = asyncio.create_task(app(scope, inbox.get, outbox.put))
    await inbox.put({"type": "lifespan.startup"})
    started = await outbox.get()
    assert started["type"] == "lifespan.startup.complete", started
    try:
        yield
    finally:
        await inbox.put({"type": "lifespan.shutdown"})
        stopped = await outbox.get()
        await lifespan
    assert stopped["type"] == "lifespan.shutdown.complete", stopped


class RefuseEverything:
    """A middleware an application adds after ``create_app()``, which refuses every request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        body = b'{"detail":"refused"}'
        await send(
            {
                "type": "http.response.start",
                "status": 403,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": body})


class MarkResponses:
    """A middleware added by the program that used to wrap the application."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def marked(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), (b"x-wrapped", b"1")]
            await send(message)

        await self.app(scope, receive, marked)


class WrappingProgram:
    """Stands in for the program that wrapped an application from outside before serving it.

    It reads the request identity declaration, refuses an application that declares the health
    path as a route, may add a middleware after importing the application, and answers the health
    path itself from the readiness check the SDK publishes.
    """

    def __init__(self, app: FastAPI) -> None:
        if app.state.mainsequence_request_identity.get("installed") is not True:
            raise RuntimeError("The application does not declare request identity.")
        if any(getattr(route, "path", None) == HEALTH_PATH for route in app.routes):
            raise RuntimeError(f"The application declares {HEALTH_PATH}.")
        app.add_middleware(MarkResponses)
        self.app = app
        self.started = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":

            async def observe(message: Message) -> None:
                if message["type"] == "lifespan.startup.complete":
                    self.started = True
                await send(message)

            await self.app(scope, receive, observe)
            return
        if scope["type"] == "http" and scope["path"] == HEALTH_PATH:
            check = getattr(self.app.state, DEPLOYMENT_READINESS_CHECK_STATE_ATTRIBUTE)
            ready = self.started and await check() is True
            body = json.dumps({"status": "ready" if ready else "not_ready"}).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 200 if ready else 503,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"x-answered-by", b"wrapping-program"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


async def test_ready_compatibility_alias_is_not_ready_before_lifespan_startup(
    sdk_app: FastAPI,
    asgi_client,
) -> None:
    async with asgi_client(sdk_app, lifespan=False) as client:
        response = await client.get("/ready")

    assert response.status_code == 503
    assert response.json()["ok"] is False
    assert response.json()["startup_ready"] is False


async def test_tau_registers_launcher_readiness_adapter_automatically(
    sdk_app: FastAPI,
    asgi_client,
) -> None:
    check = getattr(
        sdk_app.state,
        DEPLOYMENT_READINESS_CHECK_STATE_ATTRIBUTE,
    )

    assert await check() is False
    async with asgi_client(sdk_app, lifespan=True) as client:
        assert await check() is True
        compatibility = await client.get("/ready")

    assert compatibility.status_code == 200
    assert compatibility.json()["ok"] is True
    assert ms_tau_sdk.RUNTIME_HEALTH_ABI_VERSION == "1"


async def test_optional_hook_controls_adapter_and_ready_compatibility_alias(
    sdk_app: FastAPI,
    asgi_client,
) -> None:
    hook_state = {"ready": False}

    async def hook() -> bool:
        return hook_state["ready"]

    ms_tau_sdk.register_deployment_readiness_hook(sdk_app, hook)
    check = getattr(
        sdk_app.state,
        DEPLOYMENT_READINESS_CHECK_STATE_ATTRIBUTE,
    )

    async with asgi_client(sdk_app, lifespan=True) as client:
        assert await check() is False
        pending = await client.get("/ready")
        hook_state["ready"] = True
        assert await check() is True
        ready = await client.get("/ready")

    assert pending.status_code == 503
    assert pending.json()["ok"] is False
    assert ready.status_code == 200
    assert ready.json()["ok"] is True


async def test_hook_failure_is_sanitized_and_duplicate_registration_fails(
    sdk_app: FastAPI,
    asgi_client,
) -> None:
    async def failing_hook() -> bool:
        raise RuntimeError("secret readiness detail")

    ms_tau_sdk.register_deployment_readiness_hook(sdk_app, failing_hook)
    try:
        ms_tau_sdk.register_deployment_readiness_hook(sdk_app, lambda: True)
    except RuntimeError as exc:
        assert "already registered" in str(exc)
    else:  # pragma: no cover - assertion aid
        raise AssertionError("Expected duplicate hook registration to fail")

    async with asgi_client(sdk_app, lifespan=True) as client:
        response = await client.get("/ready")

    assert response.status_code == 503
    assert response.json()["ok"] is False
    assert "secret" not in response.text


def test_create_app_leaves_the_middleware_stack_unbuilt_and_adds_no_health_route(
    sdk_app: FastAPI,
) -> None:
    assert sdk_app.middleware_stack is None
    assert all(getattr(route, "path", None) != HEALTH_PATH for route in sdk_app.routes)
    assert HEALTH_PATH not in sdk_app.openapi()["paths"]
    # A middleware can still be added once create_app() has returned.
    sdk_app.add_middleware(MarkResponses)


async def test_deployment_health_is_not_ready_before_lifespan_startup(
    sdk_app: FastAPI,
    asgi_client,
) -> None:
    async with asgi_client(sdk_app) as client:
        response = await client.get(HEALTH_PATH)

    assert response.status_code == 503
    assert response.json() == NOT_READY_BODY
    assert response.headers["cache-control"] == "no-store"


async def test_deployment_health_is_ready_after_startup_and_not_after_shutdown(
    sdk_app: FastAPI,
    asgi_client,
) -> None:
    async with asgi_client(sdk_app) as client:
        async with served(sdk_app):
            ready = await client.get(HEALTH_PATH)
            health = await client.get("/health")
            compatibility = await client.get("/ready")
        stopped = await client.get(HEALTH_PATH)

    assert ready.status_code == 200
    assert ready.json() == READY_BODY
    assert ready.headers["cache-control"] == "no-store"
    assert health.status_code == 200
    assert health.json()["ok"] is True
    assert health.json()["runtime"] == "tau"
    assert compatibility.status_code == 200
    assert compatibility.json()["ok"] is True
    assert stopped.status_code == 503
    assert stopped.json() == NOT_READY_BODY


async def test_a_project_readiness_hook_decides_the_deployment_health_answer(
    sdk_app: FastAPI,
    asgi_client,
) -> None:
    hook_state = {"ready": False}

    def hook() -> bool:
        return hook_state["ready"]

    ms_tau_sdk.register_deployment_readiness_hook(sdk_app, hook)

    async with asgi_client(sdk_app) as client, served(sdk_app):
        pending = await client.get(HEALTH_PATH)
        hook_state["ready"] = True
        ready = await client.get(HEALTH_PATH)

    assert pending.status_code == 503
    assert pending.json() == NOT_READY_BODY
    assert ready.status_code == 200
    assert ready.json() == READY_BODY


async def test_a_project_readiness_hook_that_times_out_is_not_ready(
    sdk_app: FastAPI,
    asgi_client,
    monkeypatch,
) -> None:
    monkeypatch.setattr(deployment_health, "READINESS_HOOK_TIMEOUT_SECONDS", 0.05)

    async def slow_hook() -> bool:
        await asyncio.sleep(5)
        return True

    ms_tau_sdk.register_deployment_readiness_hook(sdk_app, slow_hook)

    async with asgi_client(sdk_app) as client, served(sdk_app):
        response = await client.get(HEALTH_PATH)

    assert response.status_code == 503
    assert response.json() == NOT_READY_BODY


async def test_a_readiness_check_past_the_runtime_timeout_is_logged_and_not_ready(
    sdk_app: FastAPI,
    asgi_client,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setattr(mainsequence_runtime.health, "READINESS_CHECK_TIMEOUT_SECONDS", 0.05)

    async def slow_hook() -> bool:
        await asyncio.sleep(5)
        return True

    ms_tau_sdk.register_deployment_readiness_hook(sdk_app, slow_hook)

    async with asgi_client(sdk_app) as client, served(sdk_app):
        response = await client.get(HEALTH_PATH)

    assert response.status_code == 503
    assert response.json() == NOT_READY_BODY
    warnings = [
        event
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("{")
        and (event := json.loads(line)).get("event") == "Deployment readiness check timed out"
    ]
    assert len(warnings) == 1
    assert warnings[0]["level"] == "warning"
    assert warnings[0]["component"] == "mainsequence_runtime.ms_tau_sdk.http"


async def test_a_middleware_added_after_create_app_does_not_hide_the_health_answer(
    sdk_app: FastAPI,
    asgi_client,
) -> None:
    sdk_app.add_middleware(RefuseEverything)

    async with asgi_client(sdk_app) as client, served(sdk_app):
        health_answer = await client.get(HEALTH_PATH)
        refused = await client.get("/health")

    assert health_answer.status_code == 200
    assert health_answer.json() == READY_BODY
    assert refused.status_code == 403


async def test_hosted_request_identity_does_not_guard_the_health_answer(
    served_platform_keys,
    tmp_path,
    runtime_identity_token_file,
    asgi_client,
) -> None:
    app = create_app(
        served_platform_keys.hosted_settings(
            tmp_path, runtime_identity_token_file=runtime_identity_token_file
        )
    )

    async with asgi_client(app) as client, served(app):
        health_answer = await client.get(HEALTH_PATH)
        compatibility = await client.get("/ready")

    assert health_answer.status_code == 200
    assert health_answer.json() == READY_BODY
    # /ready stays an application route, behind the caller assertion.
    assert compatibility.status_code == 401


async def test_a_method_other_than_get_gets_the_runtime_answer(
    sdk_app: FastAPI,
    asgi_client,
) -> None:
    async with asgi_client(sdk_app) as client, served(sdk_app):
        response = await client.post(HEALTH_PATH)

    assert response.status_code == 405
    assert response.json() == {"status": "method_not_allowed"}
    assert response.headers["allow"] == "GET"
    assert response.headers["cache-control"] == "no-store"


async def test_an_application_still_served_by_the_wrapping_program_keeps_working(
    sdk_app: FastAPI,
    asgi_client,
) -> None:
    wrapped = WrappingProgram(sdk_app)

    async with asgi_client(wrapped) as client:
        pending = await client.get(HEALTH_PATH)
        async with served(wrapped):
            ready = await client.get(HEALTH_PATH)
            health = await client.get("/health")

    assert pending.status_code == 503
    assert pending.headers["x-answered-by"] == "wrapping-program"
    assert ready.status_code == 200
    assert ready.json() == READY_BODY
    assert ready.headers["x-answered-by"] == "wrapping-program"
    assert health.status_code == 200
    assert health.json()["runtime"] == "tau"
    assert health.headers["x-wrapped"] == "1"
