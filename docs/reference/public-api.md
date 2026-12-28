# Public Python API

The intentionally small public surface is exported from `ms_tau_sdk`:

```python
from ms_tau_sdk import TauSDKSettings, __version__, create_app
from ms_tau_sdk import current_requester, platform_client
from ms_tau_sdk import RUNTIME_HEALTH_ABI_VERSION, register_deployment_readiness_hook
```

HTTP routes and wire behavior are in the [runtime contract](./runtime-contract.md).

## `create_app`

```python
create_app(settings: TauSDKSettings | None = None) -> FastAPI
```

Builds the complete FastAPI application without starting network dependencies. When no settings
object is supplied, settings are loaded once from environment variables and `.env`.

The application lifespan owns startup and shutdown of authentication, the backend client, provider
construction, MCP, durable sessions, leases, background tasks, and the local A2A Task reconciler.
Consumers should run the ASGI lifespan rather than manually starting private services.

`create_app` also installs request identity. It declares it to the platform launcher in
`app.state.mainsequence_request_identity` as `{"installed": True, "mode": ..., "public_ingress": ()}`,
with `mode` `assertion` when the platform hosts the runtime and `local` otherwise. In hosted mode
it admits a request only with the platform's signed assertion, and handlers read the verified
caller from `request.state.user` (`uid`, `is_organization_admin`, and
`await in_teams(team_uids, *, max_age_seconds=None)`) and `request.state.user_uid`. The launcher reads the declaration from the application object it serves:
serve the application `create_app` returns rather than mounting it inside another one, and do not
install a second request-identity integration on it. See the
[runtime contract](./runtime-contract.md#request-identity). `in_teams()` answers Team membership,
reusing answers as [Team membership](./runtime-contract.md#team-membership) describes; it does not
state who manages the Team. See
[Teams and membership](./security-model.md#teams-and-membership). The caller carries no team list.
Beside the verified caller, a request's W3C `traceparent` and `baggage` are OpenTelemetry's current
context, which Agent code reads with `opentelemetry.baggage`; the SDK adds no name of its own for it.
See [caller context](./runtime-contract.md#caller-context).

## `TauSDKSettings`

A Pydantic settings model for process, workspace, transport, persistence, and logging controls. A
consumer may construct it explicitly for embedding or tests:

```python
from pathlib import Path

from ms_tau_sdk import TauSDKSettings, create_app

settings = TauSDKSettings(workspace=Path.cwd())
app = create_app(settings)
```

The backend client, routers, provider adapters, session storage, and runtime manager are internal
implementation boundaries. Importing them does not create a compatibility promise.

## `current_requester` and `platform_client`

An Agent that an Organization admin enabled for it can call the platform and other platform
applications with the ordinary permissions of the person whose request a turn is serving: the
requester. The platform keeps that authority. The runtime only proves which of its own sessions it
is working on, and the platform finds the person in its own records. No call names a person. Enable
it with the [administrator setup](./security-model.md#only-an-organization-admin-can-turn-it-on), and
check [what each call may do](./security-model.md#what-each-call-may-do) before using it.

### `current_requester`

`current_requester()` returns the person the current turn serves, an immutable object with `uid`
(a User UID) and `await in_teams(team_uids, *, max_age_seconds=None)`, or `None`. `in_teams()`
answers while the person is the verified caller of the request the turn runs in, and raises
`TauSDKError` otherwise. The requester carries no team list.

When a hosted chat (`POST /api/chat`) or A2A Message turn starts, or a turn that resumes a caller
delivery, the platform's answer names the person the Agent may act for, or nobody, whoever called.
A Task attempt serves the person the platform names for running the Task: in its answer when the
request creates or continues the Task, or in the dispatch when the platform asks the runtime to run
it. An Agent that delegates work for a person gets that person for the work it sends, when the
platform records them. Local mode, a
runtime that is not hosted, and code outside a turn, such as Tau Board's tool workbench, have
`None`.

When a hosted chat or A2A Message turn starts, the runtime presents its request's verified caller
assertion with the transition that marks the turn active. When a hosted request creates or
continues a Task, it presents the assertion with that call. Either way the platform records who
asked. The assertion is not available to tools, and it is never logged, persisted, or placed in
model context, tool results, the UI stream or history.

`current_requester()` is valid only while the turn runs. When the turn ends it returns `None`,
also in a task that the tool started and left running.

### `platform_client`

`platform_client(*, delegation="auto")` returns a client for calls to the platform and its
applications. `delegation` decides, when each call is made, whether the call carries the
delegation of the person the turn serves:

| `delegation` | The call carries the delegation |
| --- | --- |
| `"auto"` (default) | When the turn serves a person; otherwise the call is the Agent's own. |
| `"none"` | Never: the call is the Agent's own. |
| `"required"` | Always. When the turn serves nobody, the call raises a `PermissionError` whose `code` is `requester_binding_invalid` before anything is sent. |

Outside a turn no call carries a delegation. Any other `delegation` raises `ValueError`.

```python
import json

from tau_agent.messages import TextContent
from tau_agent.tools import AgentToolResult

from ms_tau_sdk import platform_client

ANALYST_DATA_RELEASE_UID = "..."  # the release of the application to ask


async def revenue_by_region(tool_call_id, arguments, signal=None, on_update=None):
    # This tool answers each person with their own data, so it needs a person.
    client = platform_client(delegation="required")
    try:
        answer = await client.call_release(
            ANALYST_DATA_RELEASE_UID,
            "POST",
            "/query",
            json={"question": "revenue by region"},
        )
    except PermissionError:
        return AgentToolResult(content=[TextContent(text="Ask me from your own chat.")])
    return AgentToolResult(content=[TextContent(text=json.dumps(answer.json()["rows"]))])
```

- `await client.request(method, path, *, params=None, json=None, content=None, data=None,
  files=None, headers=None)` calls a platform API path, relative to the platform base URL
  (`MAINSEQUENCE_ENDPOINT`), with the runtime's own credential. A delegated call also sends the
  turn's session and lease proof: `X-MainSequence-Acting-For-Session`,
  `X-MainSequence-Lease-Holder` and `X-MainSequence-Lease-Token`. These headers never go to any
  other origin.
- `await client.call_release(release_uid, method, path, *, ...)` calls another platform
  application. The client obtains access with
  `POST /api/v1/resource-releases/<release_uid>/resolve-runtime-access/`, sent with the same three
  headers for a delegated call and without them otherwise, then calls the application's RPC URL
  plus `path` with `Authorization: Bearer <token>` and, inside a turn,
  `X-MainSequence-Agent-Session-UID` naming the turn's session. The application answers as the
  person for a delegated call, and as the Agent otherwise. The platform gives access only to a caller whose
  policy on the application's release includes calling it, and checks that again on every call; see
  [calling other applications](./security-model.md#calling-other-applications). The client keeps
  the token for the turn while it is valid, replaces it shortly before it expires, and replaces it
  once when the application answers 401.
- While the platform asks to be asked again, `call_release` waits, as an application tool call
  does: an answer without access that carries `retry_after_ms` is asked again after it, whatever
  its state, and `waking` without one after two seconds, within
  `TAU_MCP_APPLICATION_READY_TIMEOUT_SECONDS` (see [settings](./settings.md)). The turn's deadline
  and cancelling the call end the wait, and a delegated wait whose turn ends raises the
  `PermissionError` below. An expired wait raises
  `ms_tau_sdk.errors.ApplicationReadinessTimeoutError`, a `BackendError`, with `timeout_seconds`
  and `runtime_access_state`, the state the platform last answered. Any other answer without
  access raises `BackendError` at once. The application is called only after the wait, so its
  time limits do not include it.
- Both return an `httpx.Response` with the answer's status, headers and body. Its `request`
  carries no header, so neither the credential, the lease proof nor the application token travels
  with it. Redirects are not followed.
- `path` is a path only. A URL, a path that starts with `//`, `release_uid` that is not a canonical
  UUID, or a header that sets `Authorization` or any `X-MainSequence-*` header raises `ValueError`
  before anything is sent.
- A 403 whose JSON `code` is `requester_binding_invalid` or starts with `runtime_lease_` raises a
  `PermissionError` with that `code`: the delegation ended because the turn is over, the person's
  access was removed, more than 24 hours passed since the request, or the Agent is not enabled to
  act for its requester; see [troubleshooting](./troubleshooting.md#requester-access-is-refused).
  The call is never retried without the delegation. Every other answer is returned as it is: check
  the status before using the body.
- A delegated call uses the person's ordinary permissions, including administrative ones; any other
  call uses the Agent's own. Each operation decides what it needs.
- After the turn ends the client carries no delegation: `"auto"` calls go on as the Agent's own, and
  `"required"` calls raise the same `PermissionError` without being sent.

Return only business results to the model: never the response object, its headers, a token, or
a proof. People who use such an Agent are told:

> **This Agent works with your identity.** It can read, create, change, run,
> share or delete only what your permissions allow through supported operations,
> only while serving your request, and for at most 24 hours after you ask. It
> uses your ordinary permissions, including administrative permissions, and
> access is checked on every call. Your Organization's administrator approved it
> to work this way.

This statement applies to delegated calls. It does not remove the Agent's own grants or sandbox
project code. Prompt injection can cause unintended writes within the person's permissions;
completed changes can persist after access ends. Only administrators enable this authority. The
[Security and access guide](./security-model.md#why-only-an-admin) explains why, with an example. See
[ADR 0019](../adrs/0019-verified-request-identity-and-session-ownership.md),
[ADR 0021](../adrs/0021-mcp-connections-on-the-persons-identity.md) and the
[runtime contract](./runtime-contract.md#the-turns-requester).

## `register_deployment_readiness_hook`

```python
register_deployment_readiness_hook(
    app: FastAPI,
    hook: Callable[[], bool | Awaitable[bool]],
) -> None
```

Register one optional, side-effect-free predicate on the application returned by `create_app()`.
The hook takes no arguments and may be synchronous or asynchronous. It is evaluated after the
runtime is otherwise ready; only the boolean `True` means ready. An exception, a result other than
`True`, or exceeding the three-second evaluation timeout produces a sanitized not-ready response.
Keep the hook fast and bounded; a timeout does not forcibly terminate synchronous work.

A non-callable hook raises `TypeError`; registering a second hook raises `RuntimeError`.
Registration adds no route. The platform deployment probe and SDK `/ready` use the same readiness
result, with the access rules described in the
[deployment readiness contract](./runtime-contract.md#deployment-readiness).

## `RUNTIME_HEALTH_ABI_VERSION`

The exported version identifier for the SDK's readiness integration with the platform's
deployment health answer, which `create_app()` installs from `mainsequence-runtime` (ADR 0033).
`create_app()` publishes it automatically. Consumers may inspect it for compatibility diagnostics;
leave its value and the reserved `/ms-health-deployment` path to the SDK/platform integration.

## `ms_tau_sdk.model_relay`

From 3.0.0. The model relay an application serves when its own hydrate endpoint
([ADR 0027](../adrs/0027-custom-provider-credential-hydrate-endpoints.md)) answers hosted
sessions: it answers them a session pass and this relay's address, and the relay holds the
secrets ([ADR 0030](../adrs/0030-hosted-model-calls-go-through-a-relay.md)).

```python
from fastapi import FastAPI
from mainsequence.client.models_user import User
from pydantic import SecretStr

from ms_tau_sdk.model_relay import RelayRefused, RelayUpstream, create_model_relay_router

app = FastAPI()  # the hydrate release's app, behind its request identity


async def resolve_pass(session_pass: str) -> Session:
    # Request identity admitted the call by the runtime's token for this release.
    if not is_our_agent(User.get_logged_user()):
        raise RelayRefused("The caller is not this application's Agent.")
    session = await sessions.running_session_for_pass(session_pass)
    if session is None:
        raise RelayRefused("The session pass is not valid for a running session.")
    return session


async def resolve_upstream(session: Session) -> RelayUpstream:
    credential = await credentials.for_session(session)
    return RelayUpstream(
        api=credential.api,  # the session's wire protocol, for example "openai-responses"
        base_url=credential.provider_base_url,
        secret=SecretStr(credential.secret),
        account_id=credential.account_id,  # openai-codex only
    )


app.include_router(
    create_model_relay_router(resolve_pass=resolve_pass, resolve_upstream=resolve_upstream),
    prefix="/model-relay",
)
```

The hydrate endpoint then answers `relay_definition: {"base_url": "<rpc url>/model-relay"}`
beside a credential that carries the pass, as the
[runtime contract](./runtime-contract.md#model-calls-of-a-hosted-session) shows. The relay must
be on the same release as the hydrate endpoint, under the RPC URL the platform gives the runtime
for it: the runtime sends the release's token with every model call, as it does with the hydrate
call, and only there. It needs no public route.

- `create_model_relay_router(*, resolve_pass, resolve_upstream, http=None)` returns a FastAPI
  router with one route for every path below it. `resolve_pass` answers the session a pass names
  and `resolve_upstream` the provider call for that session; either raises `RelayRefused` to
  refuse. `http` replaces the `httpx.AsyncClient` the relay calls providers with; it must not
  follow redirects, and its owner closes it.
- `RelayUpstream(api, base_url, secret=None, headers={}, account_id=None)`: `api` is a key of
  `RELAY_PATHS`; `secret` goes where the pass arrived; `headers` are added to every call;
  `account_id` is sent as `chatgpt-account-id` for `openai-codex-responses`. Its `repr()` holds
  neither the secret nor the headers.
  For a GitHub Copilot sign-in, `base_url` is the address the real Copilot token names, which
  `tau_coding.oauth_github_copilot.github_copilot_base_url(token)` returns; the runtime cannot
  derive it from a pass. Accept only GitHub's own Copilot hosts there: a token a person saved
  must not choose where the relay sends a conversation.
- `RelayRefused(detail)` answers `403` `{"detail": detail}`. Never put a pass or a secret in it.
- `RELAY_PATHS` maps each wire protocol to the methods and paths the relay forwards.
- `RELAY_PASS_HEADER` (`X-Model-Relay-Pass`) and `RELAY_PASS_PLACE_HEADER`
  (`X-Model-Relay-Pass-Place`) are where a runtime sends the pass to a release's relay, and the
  place its transport put it: `bearer`, `x-api-key` or `query`. From 3.0.1.

What the router does is fixed: it reads the pass from `X-Model-Relay-Pass`, or without it where
the runtime's transport put it (an `Authorization` bearer token, `x-api-key`, or the `key` query
parameter), and puts the secret back in that place; `resolve_pass` and `resolve_upstream` run
inside the request, after request identity admitted it, so `User.get_logged_user()` is the
verified caller; it never forwards `Authorization` or the pass headers; it takes the provider's address only from `resolve_upstream`; it forwards the method, the
path, the query without `key`, the body, and the request headers without hop-by-hop headers,
`Cookie`, `Forwarded`, `X-Real-IP` and `X-Forwarded-*`; it streams the provider's status, headers
and body back, returns a redirect without following it, and answers `502` when the provider
cannot be reached. It reads bodies whole and sets no size limit, and it logs no pass, secret or
URL. The [Security and access guide](./security-model.md#running-your-own-relay) lists what the
application still owns.

`ms_tau_sdk.model_relay.contract.RELAY_CONTRACT_CASES` is the relay contract as data: for each wire
protocol, the call a runtime makes, the provider's answer and what a relay must do. The SDK's
router runs every case in its tests, and any other relay can run the same cases.

## `__version__`

The installed distribution version. Runtime health/version reporting reads the same package
metadata, so a project can correlate Python composition with the serving process.

## Command

`ms-tau` resolves `TauSDKSettings`, builds the same application with `create_app`, and runs Uvicorn.
