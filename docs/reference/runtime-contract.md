# Runtime and HTTP Contract

`ms-tau` and `create_app` expose the same FastAPI application. Managed durable requests require an
existing backend session identifier. Local mode instead creates a workspace-scoped local session
lazily and never registers an Agent or AgentSession.

## Execution paths

Durable execution:

```text
request with session uid
  -> authenticated bootstrap, lease, provider evidence, history/snapshot
  -> provider built on the model relay's address and the session pass
  -> workspace-bound Tau CodingSession
  -> Tau events translated to the selected HTTP/SSE/A2A transport
  -> atomic entry batches and turn settlement
```

Local development execution:

```text
chat or public A2A request with a local context
  -> user-JWT-authenticated provider evidence and credential hydration
  -> workspace-bound Tau CodingSession with configured tool sources
  -> SQLite entries, leases, snapshots, and A2A Task/message/artifact/event state
  -> no Agent/AgentSession or platform task-persistence calls
```

Local state defaults to `~/.tau/mainsequence/<workspace-hash>/runtime.sqlite3`. It is never
uploaded when local mode is disabled. Main Sequence authentication, provider hydration, and model
inference remain remote. When MCP is enabled, its side effects are real platform side effects.

## Model calls of a hosted session

A hosted runtime calls models only through a model relay
([ADR 0030](../adrs/0030-hosted-model-calls-go-through-a-relay.md)). Its bootstrap and hydrate
requests send `supported_model_relay_versions: [1]` beside
`supported_provider_control_schema_versions`, and the platform refuses a hosted runtime that does
not: the bootstrap with `tau_runtime_version_unsupported` and a field error on
`supported_model_relay_versions`, a hydration with `409` `provider_control_contract_unsupported`.
The platform answers its relay's address. By default that is the platform API's own address plus
`/model-relay`, at the address the runtime called it on. The platform's operators can name a relay
workload of its own with the backend setting `MODEL_RELAY_BASE_URL`, for example
`https://model-relay.platform.example.com` (an example host), and every hosted runtime then
receives `https://model-relay.platform.example.com/model-relay`. It is not a runtime setting: an
Agent or application that declares `MODEL_RELAY_BASE_URL` changes nothing. A platform whose
relay has no address answers a hydration `409` `model_provider_credential_unavailable`.

Each credential entry the runtime receives is then relayed:

```json
{
  "uid": "<credential id>",
  "credential_kind": "api_key",
  "credential": {"type": "api_key", "key": "<session pass>"},
  "relay_definition": {"base_url": "https://<relay host>/model-relay"}
}
```

| `credential_kind` | `credential` |
| --- | --- |
| `api_key` | `{"type": "api_key", "key": "<pass>"}` |
| `oauth` | `{"type": "oauth", "access": "<pass>", "account_id": "<id>"}`, with no `expires` or `refresh`. `account_id` is required for `openai-codex`. |
| `organization_custom` | `{"type": "organization_custom", "api": "<api>", "api_key": "<pass>"}`, with no `base_url` or `headers`. |

The pass is opaque to the runtime. Every Tau transport is built on `relay_definition.base_url`,
after the same address checks as a custom provider's address, with the pass where the secret
goes and only Tau's catalog headers; each transport appends its own path, and an
Anthropic-protocol call is `<relay>/v1/messages`. `provider_control`,
`uid`, `organization_environment_uid`, the refresh rule and `catalog_definition`'s `compat` are
unchanged; `catalog_definition.base_url` is not used.

A sign-in is sent as Tau sends it, with the pass in the token's place: `openai-codex` as a bearer
token with `chatgpt-account-id`; an Anthropic sign-in as a bearer token with `anthropic-beta`,
`user-agent` and `x-app`; a GitHub Copilot sign-in as a bearer token with Copilot's editor
headers, to `/chat/completions`, `/responses` or, for its Claude models, `/v1/messages`. The relay
of a GitHub Copilot sign-in takes the upstream address from the real token.

A relay that a hydrate release serves (`TAU_PROVIDER_CREDENTIAL_HYDRATE_RELEASE_UID`)
is called as that release's hydrate endpoint is, from 3.0.1: every model call carries the
release's token in `Authorization`, and the pass moves to `X-Model-Relay-Pass`, with
`X-Model-Relay-Pass-Place` naming where the transport put it (`bearer`, `x-api-key` or `query`).
Its `relay_definition.base_url` must be the release's RPC URL or below it; the runtime refuses any
other, and never sends the token elsewhere. A call to the platform's relay is unchanged.

The runtime refuses, with a configuration error that names the field and never a value, an entry
without `relay_definition`, a relayed entry that carries `base_url` or `headers`, a relayed
`openai-codex` entry without `account_id`, and a refresh that answers a different relay. The same
rules apply to a custom hydrate endpoint's answer. A refusal by the relay itself is `403` with a
`detail`; Tau reports it as a provider failure and does not retry it.

Local mode sends no `supported_model_relay_versions`, receives the real credential, and refuses an
entry that carries `relay_definition`.

`ms_tau_sdk.model_relay` is the relay an application with its own hydrate endpoint serves; see
the [public API](./public-api.md#ms_tau_sdkmodel_relay).

## Hosted Agent deployments

Current platform development retires the `agent.update_runtime` MCP tool and the Agent
`runtime-update/` REST endpoint. Agent discovery no longer returns a `runtime_update` remediation.
All hosted Agent image builds and deployments follow the repository workflow and its promotion
rules and prerequisites. This is a platform contract change; upgrading the SDK alone does not
change the platform's tool catalog.

Communication uses the already deployed active image and the session's runtime-admission result.
A newer branch commit awaiting promotion is not a reason to redeploy before sending a Message or
Task. If the runtime is waking, follow its bounded retry hint; if deployment failed, inspect and
correct the repository workflow. See the [Security and access guide](./security-model.md#agent-policies).

## Operations

The executable operation contract covers:

- `/health`, `/ready`, and `/version`;
- `/api/chat`, mock chat, session model, the model-provider catalog, and cancellation;
- local chat session discovery, platform-shaped chat history, and the local Agent identity;
- local direct A2A conversation discovery and bounded Message hydration;
- Tau Board's local Agent inspection and project-tool workbench;
- A2A message send/stream, task list/get/cancel/subscribe, push-notification compatibility routes,
  and JSON-RPC; and
- controlled internal dispatch and caller-delivery availability routes.

The exact methods and paths are frozen in `tests/contract/test_http_surface.py`. Wire examples and
schema behavior are tested rather than duplicated manually here.

### Request identity

`create_app()` declares request identity for the platform launcher in
`app.state.mainsequence_request_identity`: `{"installed": True, "mode": "assertion",
"public_ingress": ()}` when the runtime is hosted, and the same with `"mode": "local"` otherwise.
The launcher serves an application only with this declaration, read from the application object it
serves. The runtime is hosted when `MAINSEQUENCE_CALLER_AUTH_MODE=assertion` or when any of
`APP_NAME`, `FASTAPI_PUBLIC_BASE_URL`, `MAINSEQUENCE_CALLER_ASSERTION_ISSUER` or
`MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL` is set; see
[Settings and credentials](./settings.md#hosted-caller-authentication).

In hosted mode every request carries one platform-signed assertion in
`X-MainSequence-Caller-Assertion` (ADR 0019):

| Route | Accepted assertion |
| --- | --- |
| `/internal/*` (internal dispatch and caller delivery) | Platform assertion, `typ` `mainsequence-platform-assertion+jwt`, with no caller |
| Every other route, including `/health`, `/ready`, and `/version` | Caller assertion, `typ` `mainsequence-caller-assertion+jwt`, naming the caller in `sub` |

- A missing, invalid, expired, duplicated, or wrong-kind assertion gets 401. A key set that cannot
  be fetched gets 503. Both answers carry `{"detail": ...}` and `Cache-Control: no-store`.
- The runtime never falls back to `X-User-UID` or any other header.
- `OPTIONS` passes without an assertion. `/ms-health-deployment` is answered outside request
  identity and needs no assertion (see [Deployment readiness](#deployment-readiness)).
- Handlers read the verified caller from `request.state.user` (`uid`, `is_organization_admin`,
  and `in_teams()`, see [Team membership](#team-membership)) and `request.state.user_uid`. On a
  platform assertion both are `None`.
- A user turn is stamped with the verified `sub`. An Agent turn keeps its provenance from the
  gateway's `X-Caller-*` headers, and `X-Caller-Kind` stays required on chat and A2A messages.

Outside hosted mode nothing is verified and every route behaves as before.

### Session subowners

A session the platform returns may carry `subowner: {issuer_uid, subject} | null`: the person the
session's owner named when it created the session, an opaque pair the platform indexes and never
interprets (platform ADR-042, runtime ADR 0028). The runtime treats it as follows.

- **Admission is unchanged.** The owner rule above decides who may address the session. With
  `TAU_SUBOWNER_BAGGAGE_KEYS` set, a request to a session with a subowner must also name the same
  pair under those keys in its `baggage`, or it is refused with `403` and the JSON code
  `subowner_mismatch`; an Organization admin is checked too, and the session is read for it. A
  session without a subowner is never checked. Unset, nothing is read from baggage.
- **Provenance names it.** The turn's stamp gains `subownerIssuerUid` and `subownerSubject`. The
  platform's history projection copies only the keys it knows; local chat history keeps them.
- **Applications are told the session.** Every call to a declared application made inside a turn,
  over MCP or through `platform_client().call_release()`, carries
  `X-MainSequence-Agent-Session-UID: <session uid>`. Project code cannot set it. It is the
  runtime's statement on a channel the platform authenticated as the Agent's workload; an
  application that trusts its own Agent's runtime may resolve the person from the session it
  names, through its own record of that session or the platform's. It is never a delegation.
- **Nothing else changes.** A turn for a subowner serves nobody on the platform: the requester is
  `None`, delegated calls are refused, and application tokens are the Agent's own. The subowner is
  bound to the turn's log context as `subowner_issuer_uid` and `subowner_subject`.

### Caller context

In hosted mode, the W3C `traceparent` and `baggage` headers of a request whose assertion verified
become OpenTelemetry's current context while the request is handled, next to the verified caller.
Agent code reads it with OpenTelemetry's standard API; the SDK adds no accessor and gives no key a
meaning:

```python
from opentelemetry import baggage

person = baggage.get_baggage("mainsequence.advisor.person")  # None when the call carries none
```

- Every key is carried as it arrives. W3C properties, after a member's `;`, are dropped. The
  parser's limits apply: a header over 8192 bytes is ignored whole, a member over 4096 bytes is
  skipped, and at most 180 members are read. A malformed member is skipped and never fails the
  request. The platform carries only keys of the form `mainsequence.<application>.<name>` into the
  work a call creates, such as a Task.
- A rejected request, an `OPTIONS` request, and every request outside hosted mode carry no
  baggage.
- The calls the runtime makes for the work carry the current `baggage`, and a `traceparent` that
  names the runtime's own span as their parent: its own platform calls, the Main Sequence MCP
  tools (A2A sends included), application tools, and `platform_client()` calls. The request's own
  `traceparent` is recorded as the parent of the request's span and is not sent on; see
  [Distributed tracing](#distributed-tracing). A header that project code sets on a
  `platform_client()` call wins. The runtime adds nothing to requests to model providers or to
  calls that project code makes with its own HTTP client.
- Log lines written in the context carry its `mainsequence.` keys as a `baggage` field, the
  request's `http.request.completed` line included. Other keys and the raw header are not logged.

A Task's context arrives with its dispatch; see
[managed AgentTask execution](#managed-agenttask-execution). The context is the caller's claim,
never identity: read the [Security and access guide](./security-model.md#caller-context) before
making a rule from it.

### Distributed tracing

A trace is the set of runtime log lines that share one W3C trace id. Each span is the terminal
log line of one lifecycle, with `trace_id` (32 lowercase hex digits), `span_id` (16 lowercase hex
digits), `parent_span_id` and `duration_ms`; the lifecycle's other lines, such as its `.started`
line and what is logged while it runs, carry the same `span_id`. The runtime writes no other line
for tracing and exports nothing: it has no OpenTelemetry exporter or `TracerProvider`, reads no
`OTEL_*` variable, and its spans are the log lines it writes to stdout. Main Sequence reads a trace
from the runtime logs by its trace id.

| Span | Terminal line | Parent |
| --- | --- | --- |
| Request | `http.request.completed`, `.failed` or `.cancelled` | The launcher's span for the request when the platform runs the Agent; otherwise the request's `traceparent`, or none |
| Run (`agent_run_uid`) | `agent.run.completed`, `.failed` or `.cancelled` | The request's span |
| Turn (`turn_uid`) | `agent.turn.completed`, `.failed` or `.cancelled` | The run |
| Model call, one span per attempt (`model_call_uid`) | `agent.model.completed` or `.failed` | The turn |
| Tool call (`tool_call_uid`) | `agent.tool.completed` or `.failed` | The turn |
| Handoff (`handoff_uid`) | `agent.handoff.completed` or `.failed` | The turn |
| Platform, application or hydrate endpoint call, one span per attempt | `dependency.call.completed` or `.failed` | The span it is made in |

- **Under the platform's launcher.** A hosted Agent is served by the platform's launcher, which
  writes its own `http.request.*` line for each request and tells the application, in-process,
  the span it recorded. The runtime's request span is then that span's child, in its trace, and
  keeps its own `span_id` and line. A launcher span in another trace than the request's
  `traceparent`, or ids that are not W3C ids, are ignored. Request headers other than
  `traceparent` never name a parent. Under any other ASGI server nothing changes.
- **A request without a `traceparent`** starts a trace, unless the launcher already started one. Its `trace_id` is sent on with the sampled
  flag `01`, and its line says `trace_sampled: true`. A caller's sampled flag, and its
  `tracestate`, are sent on as they arrived.
- **Calls name the span they are made in.** A platform or application call names its own span. A
  call a tool makes through the Main Sequence MCP tools, A2A sends included, names the tool call's
  span. Model providers, the model relay, a custom provider credential hydrate endpoint
  ([ADR 0027](../adrs/0027-custom-provider-credential-hydrate-endpoints.md)) and lease renewals
  are sent no `traceparent` and no `baggage`, so their spans are recorded only by their own lines.
  Hydration by the platform itself is a platform call like any other.
- **What a call called.** Each `dependency.call.*` line names its dependency with
  `dependency_type` and `dependency_name`, beside `dependency_operation` (the method and the path,
  with ids replaced by `{id}`), `target_system`, `status_code`, `duration_ms` and `outcome`:

  | Call | `dependency_type` | `dependency_name` |
  | --- | --- | --- |
  | The platform, provider credential hydration by the platform included | `api` | `mainsequence_backend` |
  | An application, through `platform_client()` | `release` | The release's uid |
  | A hydrate release ([ADR 0027](../adrs/0027-custom-provider-credential-hydrate-endpoints.md)) | `release` | The release's uid |
  | A local hydrate address, in local mode | `api` | `local_provider_credential_hydrate_address` |

  A model provider's HTTP failure that Tau reports is also a `dependency.call.failed` line, its
  own span under the turn, with `dependency_name` `tau-ai`, the library that reports it.
- **Time to first output** is measured twice. `model_first_token_ms`, on `agent.model.completed`
  and `.failed`, is one model call's own: to its first text, thinking or tool call, from Tau's
  measurement, which starts when the request is made. It can therefore be longer than the line's
  `duration_ms`, which starts when the provider answers. A reply without Tau's measurement is
  timed from that same later moment. It is null for a call that produced no output.
  `first_token_ms`, on the `agent.turn.*` and `agent.run.*` lines, is from the start of the turn to
  its first text, with the tool calls and model calls before it included.
- **Token usage** on `agent.model.completed` and `.failed` is that one model call's:
  `input_tokens`, `output_tokens`, `cached_input_tokens` (read from the cache),
  `cache_write_tokens`, `reasoning_tokens` and `total_tokens`. The counts are the provider's as Tau
  reports them, `total_tokens` included, and none is worked out from the others. The
  `agent.turn.*` and `agent.run.*` lines both carry the sum over the turn's model calls, failed ones
  included, so add up one kind of line only. Tau reports a count the provider did not give as 0,
  except `reasoning_tokens`, which is then left out.
- **Tool calls carry no attempt number.** Each `agent.tool.*` line belongs to one `tool_call_uid`.
  Tau does not retry a tool: a second call to the same tool is a new call the model chose to make,
  and Tau's events name no earlier call it repeats, so whether it is a retry is unknown and is not
  guessed from the tool's name or its arguments. `retryable` says only that the failure is of a
  kind that may be tried again.
- **A failed tool call** is an `agent.tool.failed` line. Tau reports a failure as a flag without a
  category, for a tool that raised, a call that was blocked or aborted, and an unknown tool alike;
  its line says `tool_error_type: "ToolError"` and `retryable: false`. The error's text is not
  logged. An MCP tool that answers with an error result is not marked by Tau, so its line is
  `agent.tool.completed`.
- **A Task attempt and other detached work** write no terminal line of their own, so they are no
  span of their own: the spans inside them are children of the span that started them. A
  dispatched Task's attempt runs in the span of the dispatch request, whose parent is the
  `traceparent` stored with the Task. Work the runtime starts on its own, such as a lease renewal
  or a recovery scan, is in no trace.
- **The uids stay what they are.** A span id is a separate value; nothing persisted changes.
- **Instrumentation wins.** When project code installs OpenTelemetry instrumentation that records
  a span for the request, that span stays current and the runtime's calls name it instead.
- Log lines carry no cloud provider's trace field.

### Team membership

`await request.state.user.in_teams(team_uids, *, max_age_seconds=None)` returns which of
`team_uids` the verified caller is an active member of, as a `frozenset` of canonical team UIDs. A
turn's requester has the same method while it is the verified caller of the request the turn runs
in. The runtime asks the platform with its own credential and the request's caller assertion, in
calls of at most 100 teams, and only when application code calls it.

- Within one request, the same question is asked once.
- Across requests, an answer is reused while it is younger than `TAU_TEAM_MEMBERSHIP_CACHE_SECONDS`
  (default `0`: no reuse), or than `max_age_seconds` when the call gives one.
- `max_age_seconds=0` always asks the platform and stores the new answer. Use it before acting on a
  membership that must be current, for example before a write.
- Answers are kept per release and Organization Environment, then person and team, at most 10,000
  per process.
- A call that fails raises `BackendError`; it never answers "not a member". Outside a hosted
  request with a verified caller, after that request ended, or once its assertion expired before a
  call it needs, `in_teams()` raises `TauSDKError`.

The verified caller and the requester carry no team list, and a caller assertion that lists teams
is refused: the platform signs none. Use `in_teams()`.

### Session ownership

In hosted mode, a request that addresses an existing session must come from the session's owner,
the User the platform recorded as `created_by_user_uid`, from an Organization admin
(`is_organization_admin` in the caller assertion), or, for a delegated child session, from the
workload User of the Agent that delegated to it. That last caller is admitted only when the
session's `parent_session_agent_uid` names an Agent, and the platform's directory
(`GET /api/v1/users/<sub>/`) shows the caller as a workload User whose `agent_uid` is that Agent.
The `X-Caller-*` headers never admit a caller, a failed lookup refuses the request, and the
admitted Agent is never a requester. Anyone else gets 403 before the runtime acts, on REST and
JSON-RPC alike. The check covers chat, the session model read, session cancellation,
A2A Message send and stream (the `contextId` session, and the session of a continued or existing
Task), Task get, cancel, subscribe, and list by `contextId`, and the extended Agent Card. A Task
list without `contextId` returns only Tasks of sessions the caller may address.

The runtime never creates a session in managed mode: the platform creates it and records its
owner. The platform's own `/internal/*` calls carry no caller and are not subject to the check.
These runtime admission rules differ from the platform's conversation and Task permissions; see
[the permission matrix](./security-model.md#conversation-and-task-permissions).

### The turn's requester

An Agent that an Organization admin enabled for it can act with the ordinary permissions of the
person whose request a turn is serving. The runtime never names that person; it proves which of its
own sessions it is working on, and the platform finds the person in its own records (ADR 0019,
section 9, and ADR 0021).

- **Turn start.** When a hosted runtime marks a turn active
  (`PATCH /api/v1/agent-sessions/<uid>/tau-runtime-activity/` with `runtime_activity` `working` and
  the new `active_turn_uid`), the answer is the usual runtime state plus `requester_user_uid`: the
  person the turn serves, or `null`. It is the source of the person for a chat or A2A Message turn
  and a turn that resumes a caller delivery, whoever called. For a Task attempt it is always
  `null`, and the attempt takes its person from the Task as below. A chat or A2A Message turn
  sends the verified caller assertion of the request that started it in
  `X-MainSequence-Caller-Assertion`, beside its own credential: only on
  that transition, only while it is valid, and never in local mode or outside hosting. A turn that
  resumes a caller delivery names the delivery in `caller_delivery_uid` instead. A Task attempt
  sends neither.
- **Task creation and continuation.** When a hosted request creates a Task
  (`POST /api/v1/agent-tasks/`) or continues one (`POST /api/v1/agent-tasks/<uid>/continue/`), the
  runtime sends the request's verified caller assertion in the same header, under the same rules.
  The answer's `requester_user_uid` and `requester_identity_type` name an active person only while
  the executing Agent may act for them, and the attempt the request runs serves that person. The
  request's verified caller supplies the person's teams when it is that person.
- **Task dispatch and caller delivery.** `POST /internal/a2a/task-dispatch` and
  `POST /internal/a2a/task-caller-delivery` may carry `requester_user_uid` and
  `requester_identity_type`. A dispatched attempt serves the person the dispatch names, on the same
  terms. A caller delivery's facts are not used: the turn it resumes takes its person from the turn
  start. An ordinary Task read records who asked without saying whether the Agent may act for
  them, and is never a source. The platform checks the person again on every call made for them.
- **Calls for the work.** While the turn serves a person, every call made for the work carries the
  person's delegation: a Main Sequence MCP call carries the turn's session proof under
  `mainsequence.ai/delegation/v1` in its private metadata, and a REST call through
  `platform_client()` sends the runtime's credential with `X-MainSequence-Acting-For-Session` (the
  turn's session), `X-MainSequence-Lease-Holder` and `X-MainSequence-Lease-Token` (the runtime's
  lease on it), to the platform base URL only. A hosted Main Sequence MCP call also names its
  session under `mainsequence.ai/caller-session-proof/v1`, whether or not it carries a delegation.
  A call to another application first sends
  `POST /api/v1/resource-releases/<release_uid>/resolve-runtime-access/`, with the delegation
  headers when the call carries the delegation and without them otherwise, then calls the returned
  `access.rpc_url` with `Authorization: Bearer <access.token>` and, inside a turn,
  `X-MainSequence-Agent-Session-UID` (see [Session subowners](#session-subowners)).
- **Housekeeping.** The runtime's own calls (the lease, turn activity, entries, snapshots and Task
  status) never carry a delegation.
- **Refusal.** A 403 whose JSON `code` is `requester_binding_invalid` or starts with
  `runtime_lease_` ends the delegation for the call, which raises a `PermissionError` with that
  code. It is never retried without the delegation.

The assertion, the lease token, the runtime credential and application tokens never appear in a
log line, a persisted entry, model context, a tool result, the UI stream or history.

### MCP per-call response deadlines

Every SDK MCP connection, including `MainSequenceMCPClient`, accepts
`call_tool(..., timeout_seconds=N)` with a finite, positive response deadline. It replaces the
session's default wait when the queued call reaches that session. The HTTP response read follows
that call's lifetime, so delayed headers, JSON bodies and SSE data can arrive past the backend
read limit. Connect, write and pool limits, and initialization/catalog/resource read limits still
apply. Concurrent calls keep their own response deadlines without changing shared HTTP settings
or private metadata.

Expiration and caller cancellation release the local HTTP response, leave other calls running,
and never replay the operation. They do not imply remote cancellation or prove its outcome.
Cancelled queued calls are skipped. A standalone call has no implicit runtime turn limit; a call
inside a turn still ends when the turn ends. See ADR 0022's per-call deadline amendment.

The platform declares the time limit of each of its MCP tools in the tool's `_meta` under
`mainsequence.ai/timeout-seconds/v1`, the key an application tool uses. A Main Sequence MCP tool
the model calls waits that long for its answer; a tool that declares nothing, or a value that is
not a finite number greater than zero, waits the session default,
`MAINSEQUENCE_TAU_BACKEND_READ_TIMEOUT_SECONDS`. A direct `a2a.send_message` therefore waits as
long as the platform does for the target Agent's answer. A deadline only sets how long the runtime
waits; it never extends the platform's own limit for the operation.

### Declared application MCP endpoints

Declaring an application in the Agent's workflow file registers its MCP endpoint; it grants no
access. The platform resolves each declared application in the Agent's Environment and returns it
in the startup data as an `mcp_applications` entry with `name` and `resource_release_uid`; no UID
or URL is configured in the project. For each entry the runtime offers four tools:

- `<name>__list_tools` returns the application's tools: name, description, input schema and
  whether it only reads. It also says when the application publishes skills or resources;
- `<name>__call_tool` takes `tool` and `arguments` and calls that tool;
- `<name>__list_resources` returns the skills the application publishes, each with the URI of its
  `SKILL.md`, its name, its description and its files with their sizes, and the other resources it
  advertises; and
- `<name>__read_resource` takes the `uri` of one of them and returns its content.

For each call the runtime obtains the application's RPC URL and a token through
`resolve-runtime-access`: for the person the turn serves, or the Agent's own when it serves nobody.
It opens an MCP session to `<rpc_url>/mcp` with that token, renews the token once on `401`, and
closes the session when the call ends. Without a person, the Agent's workload needs its own grants
on the application. A name must match `^[a-z][a-z0-9_]{0,39}$` and must not be `mainsequence`; an
invalid or repeated name fails the session load.

Local mode resolves no declared application from the platform. Instead the developer may name
applications of their own in `TAU_LOCAL_MCP_APPLICATIONS`, a JSON object from name to loopback
origin, such as `{"alpaca": "http://127.0.0.1:8000"}` (ADR 0032). Each gets the same four tools,
with the same name rules, checked at startup. A local application's session opens `<origin>/mcp`
with the developer's own access token from local mode's sign-in, sent as
`Authorization: Bearer <token>`, renewed once on `401`. No other credential goes: no
`X-MainSequence-*` header, no `X-User-UID`, no delegation and no lease. Nothing asks the platform
for a local application, and no deployed release is called in its place: when it is not running,
the call reports that it could not be reached. A local tool that times out reports `timeout`; only
a release can be starting. Every result and `runtime.mcp_application.failed` event of a local
application carries `target: "local"`, and a sign-in that gives no token reports
`failure: access_unavailable` with `phase: access`. See
[local applications](./settings.md#local-applications).

The session first asks `server/discover` on MCP protocol revision `2026-07-28`, where an
application declares the MCP Skills extension (`io.modelcontextprotocol/skills`). An application
that answers that question with an error or an HTTP client error status, or does not answer it
within ten seconds, is opened with `initialize`, as before. Skills are listed with `skills/list`
only when the application declares the extension; without it, skill files are ordinary resources.
`<name>__read_resource` reads only what the application lists. A file of a listed skill must be
named in the skill's file list, and its bytes must have the listed size and SHA-256 digest;
otherwise none of its content is returned and the result's `failure` is `unverified`. A skill the
application generates (`"dynamic"`) lists no files: only its `SKILL.md` is read, unchecked. Any
other URI must be in the application's resource list. Each read names the application, and the
skill for a skill file; binary content is not shown, only its type. A published skill is never
added to the project's skills and none of its frontmatter, such as `allowed-tools`, is applied
(ADR 0023).

Each tool may declare how long it runs, in seconds, in its `_meta` under
`mainsequence.ai/timeout-seconds/v1`. `<name>__call_tool` reads the application's tool list in the
session it opens, then waits for the call that long, or `TAU_MCP_TOOL_TIMEOUT_SECONDS`
(default `60`) when the tool declares nothing; the turn's own limit still applies. Opening the
session waits `MAINSEQUENCE_TAU_BACKEND_READ_TIMEOUT_SECONDS` for each request. A failure reaches
the model in plain words that name the time-out, status or refusal, never the error's own text.
When opening the session fails on the connection, a time-out or a server error, it is opened once
more; a call that was sent is never sent again. See
[Application tool time limits](../guides/application-tool-time-limits.md).

A delegated call uses the person's ordinary permissions, including administrative ones; any other
call uses the Agent's own, and each operation decides what it needs. For configuration, write
risk, revocation, and the distinction between requester and workload authority, see the
[Security and access guide](./security-model.md#acting-for-the-person-acts_for_requester). Both
need the matching platform change; see [availability](./security-model.md#availability).

### Per-Agent runtime resources

The session bootstrap request lists `supported_runtime_resources_schema_versions: [1]`. The
bootstrap response may carry `runtime_resources`, which the platform resolves from the Agent's
`harness_agent.spec.runtime_resources`:

| Field | Type | Meaning |
| --- | --- | --- |
| `system_prompt` | string | A workspace-relative `.md` file under `.tau/`, outside `.tau/skills/`, `.tau/prompts/` and `.tau/extensions/`. Its content replaces `.tau/SYSTEM.md` and the packaged prompt. |
| `skills` | list of strings | Skill folder names. Only these skills load. |
| `extensions` | list of strings | Entries directly under `.tau/extensions/`. Only these extensions load. |

An absent or `null` object or field selects every resource of its kind. An empty list selects
none. The runtime validates the object strictly: an unknown field, a wrong type, a repeated name, a
name with a path separator or an extension entry starting with `_` or `.` fails the session load.
It reads the prompt file and resolves the extensions before Tau runs any project code, and the
load fails when the prompt is missing, is not a regular UTF-8 file, or is or passes through a
symbolic link. After Tau composes the session, and again after every reload and before every turn,
the loaded skills and project extensions must equal the selection, and no selected extension may
report a load error. A failed load releases the lease with reason `runtime_load_failed` before any
model call.

Tau marks selected extensions `explicit`. The runtime counts them as project extensions in the
tool-only catalog check, the extension source view, diagnostics and counts. The load log
`runtime.project_resources.load.completed` and the inspection payload's `resources.selection`
report the selection with workspace-relative paths, or `null` without one. Local mode has no
platform bootstrap and never has a selection. See
[several Agents from one repository](../guides/multiple-agents-one-repository.md) and
[ADR 0026](../adrs/0026-per-agent-runtime-resources-from-the-workflow-declaration.md).

### Chat turns and client disconnects

A managed `/api/chat` turn is bound to the request that streams it: a client disconnect before the
terminal frame cancels the turn. A local turn outlives its request (ADR 0018). A disconnect only
detaches the stream; the turn runs to its durable end and stays visible through the local chat
history. Only `POST /api/chat/session/cancel` stops it. A local session runs one turn at a time,
and `POST /api/chat` for a session with a running turn returns 409 `session_busy`.

### Local chat sessions

Local mode records every `POST /api/chat` session and serves it back after a UI reload or a Tau
restart:

```text
GET /api/local/v1/chat-sessions?limit=50&cursor=<opaque>
GET /api/local/v1/chat-sessions/{sessionUid}/history
GET /api/local/v1/agent
```

The list returns the authenticated local process user's sessions, newest activity first, each with
its canonical `sessionUid` (the value of `X-Agent-Session-Uid`), title, message count, latest-text
preview, creation and activity times, and whether a turn is `working`. The history returns the
envelope of the platform's `GET /api/v1/agent-sessions/{uid}/history/`: `version`, `session`,
`messages`, and `inProgressMessage`. Messages carry user text, assistant text, reasoning, and tool
calls with their arguments, results, and `isError`. A turn still running is returned in
`inProgressMessage` with session status `running`. Continue a session by sending its `sessionUid`
to `POST /api/chat`.

`GET /api/local/v1/agent` returns `{name, displayName, description}` from the workspace's
`.agents/agent_card.json`, or nulls without a readable card. All three routes return 409 in managed
mode, where the platform owns sessions and history.

### Local direct A2A conversations

Local mode exposes an SDK-owned extension for direct `message:send` conversations:

```text
GET /api/local/v1/conversations?limit=50&cursor=<opaque>
GET /api/local/v1/conversations/{contextId}/messages?limit=100&beforeSequence=<n>
```

The first route lists the authenticated local process user's workspace conversations with stable
canonical context IDs, deterministic titles, message counts, latest-text previews, activity times,
and bounded cursor pagination. The second returns persisted public requester/responder Messages
oldest-to-newest within the selected tail. Reuse the listed `contextId` in
`POST /api/a2a/v1/message:send` to continue after a UI or Tau restart.

This extension is not an A2A v1 method and is unavailable in managed mode. Its Messages are not
derived from Tau entries and never include system instructions, reasoning, tool activity, events,
or logs. A2A Task conversations remain under `Task.history`.

### Direct Message time limit

A direct Message, `message:send` answered with a Message and JSON-RPC `message/send` in Message
mode, runs its turn while the request waits. The platform gives a direct Message 90 seconds, and
it passes that limit to the runtime it hosts in `MAINSEQUENCE_A2A_MESSAGE_LIMIT_SECONDS`. The
limit runs from when the runtime receives the request and covers the whole request, including
output-contract repair turns. A turn also ends at `MAINSEQUENCE_TAU_TURN_TIMEOUT_SECONDS` when
that comes first. No client or runtime setting extends the platform's limit. Without the
variable, as in local mode, a direct Message ends only at the turn limit.

When either limit expires, the runtime stops the turn, the way it stops any turn that reaches its
time limit, and answers HTTP 504 with media type `application/a2a+json`. A request that has used
the whole platform limit before its turn could start starts no turn and gets the same answer:

```json
{
  "error": {
    "code": 504,
    "status": "DEADLINE_EXCEEDED",
    "message": "The Agent did not answer the Message within 90 seconds. Use Task mode for longer work.",
    "details": [
      {
        "@type": "type.googleapis.com/google.rpc.ErrorInfo",
        "reason": "MESSAGE_RESPONSE_LIMIT_EXCEEDED",
        "domain": "mainsequence.ai",
        "metadata": {"limitSeconds": "90"}
      }
    ]
  }
}
```

`limitSeconds` is the limit that expired, as a string. JSON-RPC `message/send` answers a JSON-RPC
error with code `-32000`, the same message, and the same `ErrorInfo` list in `data`. Work the turn
already did, such as tool calls, is not rolled back and is never replayed. Work that may take
longer uses Task mode (`configuration.responseKind: "task"`).

The platform's limit also ends the server wait of a Task-mode `message:send` with
`returnImmediately: false`: it waits for at most `MAINSEQUENCE_TAU_A2A_TASK_WAIT_TIMEOUT_SECONDS`
and never past the platform's limit, then returns the Task as it stands while the Task keeps
running. `message:stream`, which is always a Task, `/api/chat`, caller delivery, Task dispatch and
Task turns have no platform Message limit; `MAINSEQUENCE_TAU_TURN_TIMEOUT_SECONDS` bounds their
turns.

### Managed AgentTask execution

The platform owns the durable AgentTask state machine and route contract. A managed runtime lists the
Task's dispatches when needed, claims the selected dispatch through `dispatches/claim`, explicitly
starts the returned attempt through `attempts/start`, writes artifacts through
`outputs/create`, `outputs/append`, and `outputs/finalize`, then settles the attempt through
`attempts/settle`. Settlement returns an attempt record; the runtime reads the Task afterward for
the resulting protocol state. The SDK does not post attempt Messages or use combined mutation or
route aliases that the platform does not expose.

A Task keeps the [caller context](#caller-context) of the request that created it. When it has
one, the platform's dispatch signal (`POST /internal/a2a/task-dispatch`) carries it as W3C
`traceparent` and `baggage` headers, and the runtime makes it OpenTelemetry's current context for
that Task's execution: the turn, its tools, the calls it makes and its log lines carry it, and
Agent code reads it with `opentelemetry.baggage`. A dispatch without the headers leaves the Task
with no context. A Task the runtime starts at once, for the request that created or continued it,
runs in that request's context. The dispatch is the platform's own call and names no caller, so
the Task's context is worth as much as your trust in the Task's creator; see the
[Security and access guide](./security-model.md#caller-context).

Local Task creation and continuation persist one complete Main Sequence binding Message with
`ROLE_REQUESTER` and ordered URI-array `extensions`. Managed Task creation and continuation
translate the A2A Message into the platform's snake_case `message_id`, `parts`, `metadata`, and
`reference_task_ids` fields. An empty `extensions` array is omitted so the backend supplies its
default; a nonempty array returns HTTP 400 before a managed Task mutation until the backend can
persist extension URIs. Object-valued extensions and other non-A2A-v1 shapes also return HTTP 400.

Task Messages read back from the platform, in a Task's `latest_message` and `history` and in the
`messages/` tail, carry the platform's stored role `user` or `agent` and the same snake-case
fields. The platform client translates each into a binding Message before any other code uses it:
`user` becomes `ROLE_REQUESTER`, `agent` becomes `ROLE_RESPONDER`, `message_id` becomes
`messageId`, and `reference_task_ids` becomes `referenceTaskIds`. Parts, metadata and extension
order are unchanged, and the Task and context IDs come from the Task the Message belongs to.
Fields only the platform keeps, such as the request hash and the requester, are left out, and any
other role is a backend error. The tail is read with the platform's `history_length` mode, so it
holds the latest Messages. A Task's `status_message` is already a binding Message.

A Task named by its protocol ID is found in the platform's Task list, which answers only the counts
of its outputs, and then read in full from the Task's detail. GetTask and the stream of an existing
Task therefore answer with the Task's persisted Artifacts. A2A ListTasks answers each Task as the
list gives it, without its Artifacts.

Caller delivery flows in the other direction. The platform sends the signed internal delivery signal,
including the canonical caller AgentSession UID as a selector. The runtime persists the platform
event idempotently by delivery UID and flushes session storage before returning success, then
schedules the caller continuation. A busy caller session returns conflict so the platform retains and
retries the delivery. The SDK does not read, claim, or settle caller-delivery records through
the platform.

### Deployment readiness

The platform asks `GET /ms-health-deployment` whether a deployment is ready. The application
`create_app()` returns answers it itself, through the `mainsequence-runtime` library
([ADR 0033](../adrs/0033-deployment-health-from-the-shared-runtime-library.md)). The answer comes
from a layer outside every middleware of the application, including those added after
`create_app()` returns, so no middleware, request identity included, can block or change it. It
is not a route and is not in the OpenAPI document. Projects do not create or scaffold that path;
an application that declares it as a route or mount is refused when it starts serving.

| Request | Answer |
| --- | --- |
| `GET`, deployment ready | `200` `{"status":"ready"}` |
| `GET`, not ready | `503` `{"status":"not_ready"}` |
| Any other method | `405` `{"status":"method_not_allowed"}` with `Allow: GET` |

Every answer carries `Cache-Control: no-store`. A deployment is ready when the ASGI lifespan
startup has completed and has not failed or shut down, and the Tau readiness predicate that
`ms-tau-sdk` publishes is true within three seconds: the runtime manager must be ready and not
draining, and an optional project readiness hook must return true. A check that fails or times out
answers not ready and writes a warning without the error's text.

An application that the platform launcher still serves keeps working: the launcher answers the
path itself, before the application, from the same predicate.

Applications may register that optional, side-effect-free predicate once with
`register_deployment_readiness_hook(app, hook)`. Hook failures and timeouts are
reported only as sanitized not-ready responses. The existing `/ready` route is
a compatibility alias over the same Tau predicate; the reserved platform route
remains outside the SDK's public FastAPI operation surface. In hosted mode
`/ready` is an application route like any other and needs a caller assertion;
platform probes use `/ms-health-deployment`.

### Local-mode route boundary

| Surface | Local behavior |
| --- | --- |
| Health, readiness, version | Supported; reports local mode and dependency readiness. |
| Chat stream | Supported; `sessionUid` may be omitted. The turn is recorded as a chat session and runs to its durable end if the client disconnects. |
| Session model and cancellation | Supported. Before a session's first turn, the session model read reports the configured `TAU_LOCAL_PROVIDER`, `TAU_LOCAL_MODEL`, and `TAU_LOCAL_THINKING`, or `null` provider and model when they are unset, and a model selected then is used by the first turn. A session with no model fails its turns with "No model is selected for this session" until one is selected. |
| Mock chat | Supported. |
| Chat session list/history | Supported through `/api/local/v1/chat-sessions`; history uses the platform's projected-history shape, with text, reasoning, tool calls, and the running turn in `inProgressMessage`, for the authenticated process principal's sessions only. |
| Local Agent identity | Supported through `/api/local/v1/agent`, from the workspace's `.agents/agent_card.json`. |
| Agent inspection and project-tool workbench | Local mode only, under `/api/local/v1/sessions/{sessionUid}/`; managed mode returns 409. |
| A2A Message send | Supported with a workspace-local context identity. |
| Direct Message conversation list/history | Supported through `/api/local/v1/conversations`; returns only the authenticated process principal's public requester/responder projection. |
| A2A Task send/stream/list/get/cancel/subscribe/continue | Supported through local SQLite. |
| Local Agent Card | Supported; advertises Message, Task, and streaming without platform registration. |
| Outbound A2A through MCP | Available when MCP is enabled; Message and polled Task flows use authenticated-user semantics. |
| Application MCP | Only the local applications in `TAU_LOCAL_MCP_APPLICATIONS`, at loopback origins, with the developer's own token. No declared application is resolved from the platform. |
| Internal backend dispatch/caller delivery | `local_mode_capability_unsupported`. |
| Platform discovery, push notifications, `resume_caller` | Unsupported without explicit platform registration/callback support. |

An A2A protocol Task does not require a platform AgentSession. Only the remaining unsupported
surfaces require registered platform routing or callback identity, and local mode does not create
hidden records to satisfy them. Incoming local Message and Task calls do not require managed
gateway `X-Caller-*` headers: the runtime records workspace-local provenance, canonicalizes each
caller-supplied `contextId` into the workspace session namespace, and preserves the caller's public
`taskId`. Local Task rows, messages, artifacts, attempts, and event sequences survive process
restart. The SDK reconciles unclaimed `submitted` Tasks at startup and periodically. It expires a
stale `working` attempt only after its local session lease is no longer live. Because project tools
may already have produced external effects, an uncheckpointed stale attempt becomes a terminal
`failed` Task with an ambiguous-outcome classification instead of being executed twice. Outbound
MCP Task workflows use `poll`; `resume_caller` is rejected in local mode.

### Task terminalization and failure

The Task state is the only terminality authority. `completed`, `failed`, `canceled`, and `rejected`
are terminal; `input_required` and `auth_required` are interrupted and resumable. There is no
parallel terminal-status flag.

An ordinary execution failure is persisted as `failed` with a complete responder Message in
`Task.status.message`. Safe machine-readable failure evidence is under the Main Sequence
task-failure metadata extension and includes code, category, retryability, attempt number, and
correlation ID. Raw exception strings, prompts, tool arguments/results, credentials, and paths are
not failure payloads.

After persistence succeeds, streaming emits the authoritative terminal failed status update with
`final=true`. If persistence itself fails, the stream reports `task_terminalization_unknown`
instead of fabricating a failed Task; the durable recovery owner resolves it. Managed recovery
belongs to the backend dispatch system and must expire stale attempts, bound redispatch, handle
ambiguous outcomes, and terminalize exhausted recovery. The SDK does not run a competing managed
dispatcher.

`configuration.returnImmediately=false` uses a bounded server wait:
`MAINSEQUENCE_TAU_A2A_TASK_WAIT_TIMEOUT_SECONDS`, never past the platform's Message limit when the
platform sets one. Reaching that bound returns the latest non-terminal Task handle and leaves
execution running. Caller disconnect and transport timeout never imply Task cancellation.

A Task-mode `message:send` that fails after its Task was accepted, for example while it waits for
the Task or reads its Messages, names the Task. The Task exists and may already run, so the
runtime answers HTTP 500 with media type `application/a2a+json`: the google.rpc error envelope
with status `INTERNAL` and one `ErrorInfo` with reason `ACCEPTED_TASK_STATE_UNAVAILABLE`, domain
`mainsequence.ai`, and the Task's `taskId` and `contextId` in `metadata`. JSON-RPC `message/send`
answers a JSON-RPC error with code `-32603` and the same `ErrorInfo` list in `data`. The caller
reads the Task with GetTask instead of sending the Message again. The runtime logs
`a2a.task.answer_failed` with the Task and the error type.

### Task conversation, result, and execution correlation

A Task has four separate durable projections: ordered Message history, current/final Artifacts,
Tau execution entries, and technical Task events/logs. Public `Task.history` contains only complete
A2A Messages. A completed Artifact is not duplicated as a responder Message, and streaming
Artifact revisions are not additional Messages. Artifacts, Tau entries, Task events, logs,
prompts, and tool traffic are not history.

`configuration.historyLength` applies to REST/JSON-RPC Message send and stream operations;
`historyLength` applies to Task get and list. Omission requests the SDK's bounded default tail of
100 Messages, zero performs no history-tail read and omits `history`, and a positive integer returns
at most that many latest Messages ordered oldest-to-newest. Values above 100 are capped; booleans,
negative values, and non-integers are rejected.

The Main Sequence storage binding persists requester/responder direction and maps it to public A2A
v1 `ROLE_USER`/`ROLE_AGENT` only at the protocol boundary, without changing Message identity,
Parts, metadata, extension URI order, or Task references. Status Messages have stable identities,
non-empty Parts, matching Task/context IDs, and URI-array extensions whose payload is stored under
Message metadata. A status event references that durable Message; stream projection reloads the
coherent Task instead of trusting an embedded event copy. Status settlement accepts only a
complete responder Message or no Message; the pre-cutover `{code, message}` status object is not
supported.

Before an attempt starts, Tau allocates its immutable turn UID. Attempt start reserves that turn
on the Session and captures `entry_start_sequence`; every accepted entry carries the same UID.
Commit or abandonment captures the exclusive `entry_end_sequence` and immutable resolution. Task
settlement that reports completion or a resumable interruption requires the matching commit;
failure, rejection, or cancellation may abandon a pending turn atomically. Later writes to an
abandoned turn are rejected.

Runtime state distinguishes an ordinary direct Tau turn from a Task-owned reservation with the
attempt owner UID. Lease expiry never clears a Task reservation. A replacement lease receives a
recovery-pending conflict until Task recovery commits or abandons that exact turn; ordinary turns
retain normal lease behavior. An identical settlement retry returns the stored attempt without
another mutation, while any changed normalized settlement conflicts.

The SDK models and sends the same fields in managed mode. A managed control plane must implement
the bounded Message endpoint, Task-list history projection, turn ownership/boundaries, per-entry
turn UID, and settlement fingerprint contract before the managed feature is available; the SDK
does not infer missing history or correlation from events, timestamps, or text.

## Effective composition diagnostics

Health reports safe process state: tool exclusion settings and source counts, session counts,
readiness, MCP catalog counts, snapshot counts, project-extension counts and errors, the effective
tool-catalog digest, Task recovery policy, and local pending/working/recovery counters. It never
reports credential values or prompt content. The resource load log reports an Agent's selection of
`.tau` resources by path and name, never the prompt's content.

In local mode `local_mcp_applications` lists the names of the local applications, in order, never
their origins; it is `null` in managed mode.

In local mode `mainsequence_auth_source` names where the process takes its Main Sequence
credentials from: `cli` for the Main Sequence CLI session, `environment` for a token pair handed
to the process, or `env_file` for a pair read from the project `.env`. It is a name, never a
value, and it is `null` in managed mode.

`provider_credential_source` names where provider credentials are hydrated from: `mainsequence`
for the platform, `release` for a custom hydrate release, or `local_address` for a local hydrate
address ([custom hydrate endpoints](./settings.md#custom-provider-credential-hydrate-endpoints)).
With a custom endpoint, local readiness hydrates nothing and `provider_control_ready` is `null`;
each session hydrates from the endpoint before its first turn. The same holds without
`TAU_LOCAL_PROVIDER` and `TAU_LOCAL_MODEL`: there is no model to prove, and each session hydrates
the model selected for it.

## Failures

SDK errors use a stable JSON envelope with `ok=false`, an error code, message, and safe detail.
Backend status, lease conflicts, busy sessions, missing sessions, cancellation, output limits, and
invalid strict-JSON results retain distinct behavior covered by contract tests.
