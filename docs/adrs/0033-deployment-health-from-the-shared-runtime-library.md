# ADR 0033: The deployment health answer comes from the shared runtime library

Date: 2026-12-27

Status: Accepted on 2026-12-27, by the owner's instruction to implement it. Implemented in the SDK
for 3.0.11.

Amends:

- [ADR 0019: Verified request identity and session ownership](./0019-verified-request-identity-and-session-ownership.md),
  section 4, whose sentence on who answers `/ms-health-deployment` changes.

Related:

- [ADR 0002: Runtime and protocol contracts](./0002-runtime-and-protocol-contracts.md).
- [ADR 0031: The Agent's hops in a platform trace](./0031-the-agents-hops-in-a-platform-trace.md),
  whose amendment describes the launcher as the outermost ASGI layer.
- `mainsequence-runtime`
  [ADR 0001: One runtime library under both SDKs](https://github.com/mainsequence-sdk/mainsequence-runtime/blob/development/docs/adr/0001-one-runtime-library-under-both-sdks.md).
- [Runtime contract: Deployment readiness](../reference/runtime-contract.md#deployment-readiness).

## Context

The platform asks `GET /ms-health-deployment` whether a deployment is ready. Until now the
platform launcher, a program that wrapped every hosted application from the outside before
serving it, was the only thing that answered that path. `ms-tau-sdk` only published the yes-or-no
answer on `app.state.mainsequence_deployment_readiness_check`, and served its own `/health` and
`/ready`. An application served without the launcher had no deployment health answer at all.

The launcher is being removed. The platform will start an Agent application with an ordinary
server command, and nothing outside the application will answer the path any more.

The launcher's rules for code that runs inside a platform container now live in a public library,
`mainsequence-runtime`, which both Main Sequence SDKs depend on. Its installer,
`install_runtime_layers(app, ...)`, is called while the application is being built. It replaces the
application's `build_middleware_stack`, so its layers wrap the finished stack when Starlette builds
it, on the first request or at lifespan startup. They therefore stay outside every middleware of
the application, Starlette's own error and exception layers included, however many are added after
the call. The health answer is always installed; the caller may leave out the library's request
log, CORS and WebSocket check.

## Decision

### 1. `create_app()` installs the library's health answer, and only it

`create_app()` calls

```python
install_runtime_layers(
    app,
    component="ms_tau_sdk.http",
    runtime_kind="coding_agent",
    request_log=False,
    cors=False,
    websocket_check=False,
)
```

right after it publishes the readiness check, before it adds any middleware or route. With `cors`
and `websocket_check` false the library reads none of its CORS or WebSocket settings, so the call
cannot fail because of them and returns `None`. `component` and `runtime_kind` are the values this
SDK already writes on its HTTP lines; the health layer writes its readiness warnings under the
`mainsequence_runtime` logger namespace.

### 2. The answer uses this SDK's readiness predicate

The library's health layer reads a readiness check from
`app.state.mainsequence_deployment_readiness_check`, the attribute this SDK has published since
the launcher read it. The check is `evaluate_tau_deployment_readiness(app)`: the runtime manager is
ready and not draining, and an optional project readiness hook returns `True`. The library adds its
own conditions: the ASGI lifespan startup has completed and has not failed or shut down, and the
check answers `True` within three seconds. Both write `"1"` to
`app.state.mainsequence_runtime_health_abi_version`.

The answers are the launcher's: `200 {"status":"ready"}`, `503 {"status":"not_ready"}`, and `405`
with `Allow: GET` for other methods, each with `Cache-Control: no-store`. The answer is not a
route and is not in the OpenAPI document. An application that declares the path as a route or
mount is refused when the stack is built.

### 3. What stays this SDK's own, for now

- The request log (`RequestContextMiddleware`), its probe lines and its fields.
- CORS from `trusted_origins`, with the exposed chat headers.
- Request identity, its declaration in `app.state.mainsequence_request_identity`, and the
  assertion verifier.
- Sign-in of the runtime to the platform.
- `/health`, `/ready` and `/version`, and `register_deployment_readiness_hook()`.

None of them changes. Moving any of them to the library is a later decision.

### 4. The SDK still does not depend on `mainsequence`

`mainsequence-runtime` depends only on Starlette and structlog. `ms-tau-sdk` adds it as a run-time
dependency and still neither depends on nor imports the `mainsequence` package.

### 5. Applications the launcher still serves keep working

The launcher imports the application object, reads its request identity declaration, may add
middlewares with `app.add_middleware`, refuses an application that declares the health path as a
route, and answers the path itself, before the application. None of that changes: `create_app()`
leaves the middleware stack unbuilt, so a middleware can still be added, and the health answer is
not a route. Under the launcher, the launcher's answer is the one the platform sees; the library's
layer is never reached for that path.

### 6. No new setting

No environment variable, setting or export is added. `RUNTIME_HEALTH_ABI_VERSION` keeps its value.

## Consequences

- An Agent application started by an ordinary server command answers the platform's deployment
  health path, from the same predicate as `/ready`.
- No middleware an application adds, request identity included, can block or change the answer.
- Health probes do not reach the SDK's request log, as they did not under the launcher.
- `/__mainsequence/healthz`, the launcher's second probe path, is not answered without the
  launcher.

## Documentation

- `docs/reference/runtime-contract.md`: "Deployment readiness" and the request identity rules.
- `docs/reference/public-api.md`, `docs/reference/compatibility.md` and
  `docs/reference/troubleshooting.md`: who answers the path.
- `CHANGELOG.md`.

## Implementation

- `pyproject.toml` requires `mainsequence-runtime>=0.1.0`, the library's first final release;
  both locks carry it.
- `src/ms_tau_sdk/app.py` makes the call in section 1.
- `tests/contract/test_deployment_health.py` drives the lifespan through ASGI, as a server does,
  and checks the answers, a hook that says no or times out, a middleware added after
  `create_app()`, hosted request identity, other methods, and a stand-in for the launcher.
  `tests/unit/test_deployment_health.py` checks that the attribute names match the library's and
  that the health layer is the outermost one.
