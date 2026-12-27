# ADR 0019: Verified Request Identity and Session Ownership

Amended 2026-12-27 by
[ADR 0033: The deployment health answer comes from the shared runtime library](./0033-deployment-health-from-the-shared-runtime-library.md):
the application `create_app()` returns answers `/ms-health-deployment` itself, from a layer outside
request identity, instead of relying on the launcher (section 4).

Amended 2026-10-21 for [issue #114](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/114): a
Task attempt serves the person the platform names for running the Task, in its answer to the
runtime's own creation or continuation of the Task or in the dispatch, instead of the person its
turn start names, which is always nobody (section 9 and
[ADR 0021](./0021-mcp-connections-on-the-persons-identity.md) section 3).

Amended 2026-10-15 for [issue #103](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/103),
second change: the platform signs no team list any more, so the runtime drops it. The verified
caller and the turn's requester have no `team_uids`, and the verifier refuses a caller assertion
that lists teams (sections 3, 5, 9 and 10).

Amended 2026-10-15 for [issue #103](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/103):
the platform is replacing the caller assertion's team list, which grows with the Organization, with
a membership check. The verifier accepts a caller assertion with or without `team_uids`, which is
deprecated; `in_teams()` on the verified caller and on the turn's requester asks the platform which
of the given teams the person belongs to; and `TAU_TEAM_MEMBERSHIP_CACHE_SECONDS` sets how long an
answer may be reused (sections 3, 5 and 9, and section 10).

Amended 2026-10-07 for [issue #78](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/78):
section 9 follows the one delegation envelope of
[ADR 0021](./0021-mcp-connections-on-the-persons-identity.md). The platform's answer to every turn
start is the only source of the person a turn serves, whoever called; `platform_client()`
replaces `requester_client()`; a delegated call uses the person's ordinary permissions; and the
statement people are shown changes.

Amended 2026-10-07 for [issue #74](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/74):
align section 9 and the user-facing statement with the accepted requester read/write policy in
[ADR 0021](./0021-mcp-connections-on-the-persons-identity.md). This documentation correction
changes no runtime behavior; platform opt-in and rollout requirements still determine availability.

Status: Accepted — implemented

Date: 2026-10-05

Issues: [#59](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/59) and
[#60](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/60)

Amended 2026-10-06: a hosted chat or A2A Message turn presents the verified caller assertion of
the request that started it when it marks the turn active, and a hosted request that creates or
continues a Task presents it with that call, so that the platform can record who asked. Extension
tools read the verified requester of a turn or Task attempt with `current_requester()` and read
with that person's access through `requester_client()` (section 9,
[issue #66](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/66)).

Amended 2026-10-06: a turn that a caller delivery resumes names the delivery when it marks the
turn active, and serves the requester the platform records for it: the person who asked for the
turn that delegated the work (section 9).

Amended 2026-10-06: the Agent that delegated to a child session may address it. When Agent A
delegates to Agent B, the platform creates B's child session for the person who owns A's session,
and A addresses it with its own credential, so the caller assertion names A's workload User. The
runtime admits that caller when the session names A as its parent session's Agent and the
platform's directory shows the caller to be A's workload User. Such a caller is never a requester
(section 6, [issue #67](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/67)).

Amends:

- [ADR 0002: Runtime and protocol contracts](./0002-runtime-and-protocol-contracts.md) by
  authenticating every inbound request of a hosted runtime and authorizing access to sessions; and
- [ADR 0005: Authenticated local development mode](./0005-authenticated-local-development-mode.md)
  by refusing local mode in a process that carries the platform's hosting settings.

## Context

When the platform hosts an Agent, its launcher serves the application only after the application
declares installed request identity in `app.state.mainsequence_request_identity`. `create_app()`
declared none, so an Agent built on the SDK did not start on such a launcher.

The runtime also took its caller from gateway headers it cannot verify. A user caller was whatever
`X-User-UID` said. The two routes for the platform's own background calls,
`/internal/a2a/task-dispatch` and `/internal/a2a/task-caller-delivery`, checked no credential. A
request that named a session UID could act on that session, whoever had created it. The platform
returns the creator of every session as `created_by_user_uid`, and the SDK never read it.

The platform signs a short-lived assertion for each request it forwards to a hosted runtime: a
caller assertion when a person or a workload calls, and a platform assertion for its own background
calls. The SDK does not depend on the `mainsequence` package and does not import it, so it verifies
the assertions itself.

## Decision

### 1. Hosted mode is the launcher's rule

The runtime is hosted when `MAINSEQUENCE_CALLER_AUTH_MODE=assertion`, or when any of `APP_NAME`,
`FASTAPI_PUBLIC_BASE_URL`, `MAINSEQUENCE_CALLER_ASSERTION_ISSUER` or
`MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL` is set to a non-empty value. That is the launcher's own
rule, and `TauSDKSettings.request_identity_mode` applies it: `assertion` when hosted, `local`
otherwise. Any other value of `MAINSEQUENCE_CALLER_AUTH_MODE` is a settings error, and
`MAINSEQUENCE_CALLER_AUTH_MODE=local` does not turn hosting off.

The platform sets these variables only when it hosts the runtime. Local mode (`TAU_LOCAL_MODE`)
refuses to start when the rule says hosted, because a local process has no gateway that could
forward an assertion.

### 2. `create_app()` declares request identity in both modes

`create_app()` sets `app.state.mainsequence_request_identity` to
`{"installed": True, "mode": <mode>, "public_ingress": ()}`. `public_ingress` is always an empty
tuple: an Agent has no route that the platform admits without a caller. The launcher reads the
declaration from the application object that it serves, so a project serves the application that
`create_app()` returns and does not mount it inside another application.

In hosted mode `create_app()` also installs `RequestIdentityMiddleware` as its innermost middleware,
so request logging and CORS still wrap what it rejects. It builds the verifier from the trust
settings and fails with a `ConfigurationError` that names each missing or invalid one:
`MAINSEQUENCE_CALLER_ASSERTION_ISSUER`, `MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL` (an HTTPS URL),
`APP_NAME` (the release UID) and `MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID`, both canonical
lowercase UUIDs.

### 3. The assertion contract

Both assertions arrive in the `X-MainSequence-Caller-Assertion` header as a JWS signed with
`EdDSA` (Ed25519). The protected header is exactly `alg`, `kid` and `typ`. `kid` is the RFC 7638
thumbprint of the signing key.

| | Caller assertion | Platform assertion |
| --- | --- | --- |
| `typ` | `mainsequence-caller-assertion+jwt` | `mainsequence-platform-assertion+jwt` |
| Claims, exactly | `iss`, `aud`, `sub`, `resource_release_uid`, `organization_environment_uid`, `is_organization_admin`, `iat`, `nbf`, `exp` | `iss`, `aud`, `resource_release_uid`, `organization_environment_uid`, `iat`, `nbf`, `exp` |

In both:

- `iss` equals `MAINSEQUENCE_CALLER_ASSERTION_ISSUER`;
- `aud` is the single string `urn:mainsequence:fapi:<APP_NAME>`;
- `resource_release_uid` equals `APP_NAME`;
- `organization_environment_uid` equals `MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID`;
- `iat`, `nbf` and `exp` are integers with `nbf <= iat < exp <= iat + 300`, and the current time
  lies between `nbf` and `exp`. There is no clock leeway.

In a caller assertion, `sub` is a canonical lowercase User UID: a person, or the runtime principal
of a calling workload, and `is_organization_admin` is a boolean. An assertion that lists
`team_uids` is refused: the platform signs no team list (section 10).

The verifier fetches the key set from `MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL` when it first needs
it, without following redirects, with the backend connect, read, write and pool timeouts and the
backend response size limit. It uses only Ed25519 signing keys whose `kid` is their thumbprint. The
set stays fresh for the `max-age` of the response; a response without one is kept until a token
names a key the set does not hold. A token that names an unknown `kid` refreshes the set once. A
key set that cannot be fetched, is not JSON, holds no usable key, or is too large is unavailable,
and the verifier never uses a set that is no longer fresh in its place. A failed refresh keeps the
fresh keys it already holds.

### 4. Routes require one assertion kind

In hosted mode:

- `/internal/*` accepts only a platform assertion, and every other route only a caller assertion.
  The route is the path Starlette's router matches.
- A missing, invalid, expired, duplicated or wrong-kind assertion gets 401 with
  `{"detail": "A valid caller assertion is required."}` or the platform variant. An unavailable
  key set gets 503 with `{"detail": "Caller authentication is unavailable."}`. Both carry
  `Cache-Control: no-store`.
- There is no fallback to `X-User-UID` or any other header.
- `OPTIONS` passes without an assertion.
- A WebSocket handshake follows the same rule and is closed with code 1008, or 1013 when the key
  set is unavailable. The SDK serves no WebSocket route.

`/ms-health-deployment` is answered outside request identity, by the layer `create_app()`
installs from `mainsequence-runtime` (ADR 0033, amended 2026-12-27), so the platform's probe needs
no assertion. Under the launcher, the launcher answers it, and `/__mainsequence/healthz`, before
the application. `/health`, `/ready` and `/version` are application
routes and need a caller assertion like any other.

### 5. Handlers receive the verified caller

For an admitted request the middleware sets `request.state.user` to the verified caller (`uid`,
`is_organization_admin`, and `in_teams()` of section 10),
`request.state.user_uid`, `request.state.auth_outcome`
(`authenticated`), `request.state.resource_release_uid` and
`request.state.organization_environment_uid`. A platform assertion has no caller, so `user` and
`user_uid` are `None`. Rejected requests carry `auth_outcome` `rejected` or `unavailable`, and
`OPTIONS` carries `not_applicable`. The request log states the verified user, or none, instead of
the `X-User-UID` header.

Turn provenance takes a `user` caller from the verified `sub` and never reads `X-User-UID`.
Agent-caller provenance still comes from the gateway's `X-Caller-*` headers, and `X-Caller-Kind`
stays required on the chat and A2A message routes.

### 6. Only the owner, an Organization admin, or the delegating Agent addresses a session

In hosted mode, a request that addresses an existing session must come from the session's owner,
from an Organization admin, or, for a delegated child session, from the workload User of the Agent
that delegated to it. The owner is the session's `created_by_user_uid`, compared with the verified
`sub`. An Organization admin is a caller whose assertion says `is_organization_admin`; the runtime
does not read the session for an admin. Anyone else gets 403 with
`{"detail": "Only the session's owner or an Organization admin can address this session."}`
before the runtime acts. A JSON-RPC call gets the same HTTP 403.

Amended 2026-10-06. When Agent A delegates to Agent B, the platform creates B's child session for
the person who owns A's session, and A sends the request with its own credential, so the verified
`sub` is A's workload User, neither the owner nor an admin. The runtime admits that caller only
when all of these hold:

- the session names its parent session's Agent in `parent_session_agent_uid`, which the runtime
  reads on its own session with its runtime credential;
- the platform's directory, `GET /api/v1/users/<sub>/` read with the runtime credential, shows the
  `sub` as a workload User (`identity_type` `workload`); and
- that workload's `agent_uid`, the Agent its release serves, equals `parent_session_agent_uid`.

The `X-Caller-*` headers never take part: they describe a caller and never admit one. A session
without a parent, the workload of another Agent, and a person who is not the owner still get 403.
A lookup that fails refuses the request. One request looks a User up at most once; nothing is kept
after the request. The admitted Agent is never a requester (section 9): its assertion names a
workload, not a person, so its turns and the Tasks it creates have none, whatever the platform
answers.

The check covers:

- `POST /api/chat`, `GET /api/chat/session-model` and `POST /api/chat/session/cancel`;
- `POST /api/a2a/v1/message:send` and `message:stream`, for the session in `message.contextId`,
  before any file part is stored, and for the session of a continued or existing Task;
- `GET /api/a2a/v1/tasks/{task_id}`, `POST .../{task_id}:cancel` and `GET .../{task_id}:subscribe`,
  for the Task's session;
- `GET /api/a2a/v1/tasks?contextId=...` and `GET /api/a2a/v1/extendedAgentCard`; and
- the same operations through `POST /api/a2a/rpc`.

A Task list without `contextId` keeps only the Tasks of sessions the caller may address.
`PUT /api/chat/session-model`, `GET /api/chat/model-providers` and the `/api/local/v1/*` routes
answer 409 outside local mode before they touch a session.

The runtime never creates a session in managed mode. Chat and A2A require an existing session, and
the platform records `created_by_user_uid` when it creates one for the User who asked. The
platform's own calls to `/internal/*` carry a platform assertion with no caller. They address the
sessions the platform names and create none, so the ownership check does not apply to them.

### 7. Nothing changes outside hosted mode

Outside hosted mode no middleware is installed and every route behaves as before. Local mode keeps
its own owner scope (ADR 0017 and ADR 0018). A managed runtime that is not hosted still reads its
caller from the gateway headers.

### 8. Dependencies

The SDK depends directly on PyJWT with the `crypto` extra and on `cryptography`. Both were already
installed through `mcp`. It still neither depends on nor imports `mainsequence`.

### 9. The turn's requester and the calls made for the work

Amended 2026-10-06 and 2026-10-07.

An Agent that an Organization admin enabled for it may call the platform and other platform
applications with the ordinary permissions of the person whose request a turn is serving: the
requester. The platform keeps that authority. The runtime proves only which of its own sessions it is working on,
and the platform finds the person in its own records. No call the runtime makes names a person.

**Recording who asked.** When a hosted runtime marks a chat or A2A Message turn active, with
`PATCH /api/v1/agent-sessions/<uid>/tau-runtime-activity/`, `runtime_activity` `working` and the
new `active_turn_uid`, it sends the verified caller assertion of the request that started the turn
in `X-MainSequence-Caller-Assertion`, beside its own credential. The platform verifies it and
answers with the usual runtime state plus `requester_user_uid`: the person it recorded as the
turn's requester, or null. It records nobody for an Agent caller, for a person who does not own
the session, or when no assertion is sent.

- The middleware keeps the verified raw assertion in the request's own scope, not in
  `request.state` and not in a context variable. Only the chat route and the A2A Message routes
  (`message:send` and JSON-RPC `SendMessage` answered with a Message, including a strict JSON
  repair turn of the same request) read it, and they hand it to the turn they start.
- The turn presents it only with the transition that marks it active, and only while the assertion
  is valid; an expired assertion is not sent. A turn start repeated after a stale lease presents it
  again.
- A Task attempt never presents one when it starts its turn: the Task's creation or continuation
  already did. Local mode and a runtime that is not hosted never present one.
- It is never logged, persisted, or placed in model context, a tool result, the UI stream or
  history, and it is dropped with its request.

**Recording who asked for a Task.** When a hosted request creates a Task
(`POST /api/v1/agent-tasks/`, from `message:send` answered with a Task, `message:stream` and
JSON-RPC `SendStreamingMessage`) or continues one (`POST /api/v1/agent-tasks/<uid>/continue/`),
the runtime sends the request's verified caller assertion in the same header beside its own
credential, under the same rules: only while it is valid, never in local mode or outside hosting,
never on the platform's own calls, and never in the Task's body. The platform records the person
as the Task's requester and names them in the answer's `requester_user_uid` and
`requester_identity_type`, and its later dispatches of the Task name the same facts. The answers
to the runtime's own creation and continuation and the dispatch name only an active person the
executing Agent may act for, and nobody otherwise; a Task attempt serves that person. An ordinary
read of the Task records who asked without that check, so the runtime does not take the person
from it.

**A turn that resumes a caller delivery.** When the platform's
`POST /internal/a2a/task-caller-delivery` resumes a hosted session for delegated work, the turn it
starts has no request of its own and presents no assertion. The transition that marks it active
names the delivery in `caller_delivery_uid` instead. The platform answers with `requester_user_uid`:
the person who asked for the turn that delegated the work with `resume_caller`, while they still
own the session, or null. Local mode and a runtime that is not hosted name no delivery.

**The turn's requester.** `current_requester()` returns, inside a turn, an immutable object with
`uid` and `in_teams()`, or None. The platform's answer to the transition that marks the turn active
names that person in `requester_user_uid`, or null, for a chat or A2A Message turn and a turn that
resumes a caller delivery. A Task attempt serves the person the platform names for running the Task:
in its answer to the runtime's own creation or continuation of the Task when the request runs the
attempt itself, and in the dispatch when the platform asks the runtime to run it. The answer to a
Task attempt's turn start names nobody and is not used. The runtime never takes a person from an
assertion claim. `in_teams()` answers while the person is the
verified caller of the request the turn runs in, and raises otherwise (section 10). Local mode, a runtime that is not hosted, and code outside a turn have None.

The turn binds its requester for its own duration and ends the binding when it ends. Detached SDK
work never inherits it, and a task a tool leaves running sees no requester after the turn.

**Calls for the work.** `platform_client()` returns a client for project code. Its `delegation`
argument decides, when each call is made, whether the call carries the delegation of the person the
turn serves: `"auto"` (the default) when the turn serves a person, `"none"` never, and `"required"`
always, refusing the call before it is sent with a `PermissionError` whose `code` is
`requester_binding_invalid` when the turn serves nobody. Outside a turn no call carries a
delegation.

- `request(method, path, ...)` calls a platform API path relative to the platform base URL with the
  runtime's credential and, when the call carries the delegation, `X-MainSequence-Acting-For-Session`
  (the turn's session), `X-MainSequence-Lease-Holder` and `X-MainSequence-Lease-Token` (the
  runtime's current lease on it). They are the values of the runtime's private caller-session
  proof.
- `call_release(release_uid, method, path, ...)` obtains access with
  `POST /api/v1/resource-releases/<release_uid>/resolve-runtime-access/`, sent with the same headers
  when the call carries the delegation and without them otherwise. The answer's `access` is
  `{"mode": "token", "token": <bearer>, "rpc_url": <base URL>}`. The client calls `rpc_url` plus
  `path` with only `Authorization: Bearer <token>`, keeps the token for the turn while it is valid,
  replaces it shortly before it expires, and replaces it once after a 401. The application answers
  as the person when the token carries the delegation, and as the Agent otherwise.
- The binding headers and the runtime credential go only to the platform base URL. A tool passes a
  path, never a URL, and cannot set `Authorization` or any `X-MainSequence-*` header. Redirects are
  not followed. The answer is returned on a request copy that carries no header.
- A 403 whose JSON `code` is `requester_binding_invalid` or starts with `runtime_lease_` raises a
  `PermissionError` carrying that code: the turn is over, the requester's access was removed, more
  than 24 hours passed since the request, or the Agent is not enabled to act for its requester. A
  refused delegated call is never retried without the delegation. Every other answer is returned
  to the tool as it is.
- A delegated call uses the person's ordinary permissions, including administrative ones; any other
  call uses the Agent's own. Each operation decides what it needs: nothing restricts delegated calls
  specifically.

**What people are told.** Every SDK document and skill that describes this access uses this
statement:

> **This Agent works with your identity.** It can read, create, change, run,
> share or delete only what your permissions allow through supported operations,
> only while serving your request, and for at most 24 hours after you ask. It
> uses your ordinary permissions, including administrative permissions, and
> access is checked on every call. Your Organization's administrator approved it
> to work this way.

The statement describes operations done for the person, not the Agent's separate workload grants or
local human credentials. Prompt injection can steer the Agent into unintended reads or writes
within the person's rights. Changes, sharing, or deletion can persist after the binding ends;
only administrators enable this authority. See the
[Security and access guide](../reference/security-model.md#availability) for rollout status.

### 10. Team membership on demand

The platform is replacing the caller assertion's team list with a membership check: a list naming
every team of the caller grows with the Organization, and an Organization admin is a member of every
team. `GET /api/v1/users/<uid>/team-memberships/?team_uid__in=<team uid>,...` answers which of at
most 100 given teams a person is an active member of, as `{"user_uid": "<uid>", "team_uids": [...]}`.
The runtime calls it with its own credential and the request's caller assertion, only about that
assertion's caller, and only when application code calls `in_teams()`.

- `await in_teams(team_uids, *, max_age_seconds=None)` on the verified caller
  (`request.state.user`, `current_caller()`) returns the subset of `team_uids` the person belongs
  to, as a `frozenset` of canonical team UIDs; an empty set means none. Teams the platform does not
  count, such as unknown or inactive ones, are left out. The turn's requester has the same method
  while it is the verified caller of the request the turn runs in; for any other requester it
  raises `TauSDKError`.
- Reuse has three levels, and the application chooses among them:
  - **Within one request,** the same question about the same person and team is asked once.
  - **Across requests,** an answer is reused while it is younger than
    `TAU_TEAM_MEMBERSHIP_CACHE_SECONDS` (`TauSDKSettings.team_membership_cache_seconds`), or than
    `max_age_seconds` when the call gives one. The default, `0`, reuses nothing across requests.
  - **A fresh check,** `max_age_seconds=0`, always asks the platform, skips both kinds of reuse,
    and stores the new answer. An application asks for one before acting on a membership that must
    be current, for example before a write.
- **Isolation:** an answer is keyed by the release and Organization Environment the runtime's
  verifier reads from its deployment configuration, never from a request, then by the person and
  the team.
- The process keeps at most 10,000 answers and drops the oldest first. A longer list is asked in
  calls of at most 100 teams.
- A call the platform refuses or cannot answer raises `BackendError`; `in_teams()` never answers
  "not a member" because a call failed. Outside a hosted request with a verified caller, and after
  that request ended, also in a task that copied its context, `in_teams()` raises `TauSDKError`.
  Once the request's assertion has expired, a question that kept answers do not answer raises
  `TauSDKError`.
- `in_teams()` asks only the platform or the answers it keeps, never the assertion.
- The verified caller and the requester have no `team_uids`. Earlier releases read a deprecated
  list from the assertion; the platform no longer signs one.

## Consequences

- A hosted runtime answers only requests that carry the platform's assertion. Anything that called
  a hosted runtime directly, including `/health` or `/ready` probes, must go through the platform
  or use the launcher's own endpoints.
- A request that addresses a session costs one read of that session from the platform, unless the
  caller is an Organization admin. A Task list without `contextId` reads each listed session once.
- An application on an earlier SDK declares no request identity and does not start on a launcher
  that requires it.
- An assertion issued while the runtime's clock is behind the platform's can be refused as not yet
  valid. The platform issues `iat` and `nbf` as the current second, so the margin is the delivery
  time.
- Every token with an unknown `kid` costs one fetch of the key set. There is no limit on how often
  that happens.
- A caller that is neither the owner nor an admin of a delegated child session costs one directory
  lookup per request.
- A turn start, a Task creation and a Task continuation carry one more header. A platform that
  does not record requesters answers without `requester_user_uid`, and the turn or Task attempt
  then has no requester.
- While it serves a requester, an enabled Agent's code can read and change what that person can,
  with that person's ordinary permissions.
- `in_teams()` costs one platform call per 100 teams that kept answers do not answer. An answer
  reused across requests is the membership when it was asked, for at most the lifetime the
  application chose; a fresh check asks again.
- A runtime on this release refuses every caller of a platform that still signs team lists.

## Verification

`tests/unit/test_caller_assertions.py` covers the verifier: both assertion kinds; another `typ`,
algorithm or header; an extra or missing claim; expiry, a lifetime over 300 seconds, and
non-integer or unordered times; another issuer, audience, release or Environment; an invalid
caller; a signature by another key; one refresh for an unknown `kid`; caching for `max-age`; an
unavailable, invalid or oversized key set; and the configuration errors.

`tests/unit/test_request_identity.py` covers the middleware and the declaration in hosted, managed
and local mode; internal against other routes and the wrong kind on each; `OPTIONS`; WebSocket;
the request log; the verified caller in handlers and in turn provenance; and session ownership for
the owner, an Organization admin and another user on every route in section 6, including JSON-RPC
and the filtered Task list. With the platform's real delegation combination, a person-owned child
session whose parent is Agent A's and a caller assertion naming A's workload User, it covers A's
admission to Message send and stream, JSON-RPC, and Task continuation, read, list and cancel; the
refusal of another Agent's workload, a person who is not the owner, a session without a parent and
a failed lookup; and one lookup per request.

`tests/unit/test_requester_identity.py` covers section 9: the assertion on the turn-start
transition of hosted chat, A2A Message, JSON-RPC and strict JSON repair turns, for person and
Agent callers; none on Task attempts, after expiry, in local mode or outside hosting; the person
the platform names for each kind of turn, whoever called, and nobody; the caller's teams only
when it is that person; the assertion on Task creation and continuation, the verified caller an
attempt keeps, and the person the creation, continuation or dispatch names for a Task attempt, and
nobody for a workload or no one, never the turn start's person; the delegation ending with the
turn; `platform_client()` with each delegation mode, inside and outside a turn; the three headers
only on delegated calls and only to the platform origin; the release access flow, its cache, its
renewal near expiry and after a 401; the refusal codes; and a hosted turn end to end, with a
project tool on a real Tau session, whose housekeeping carries no delegation and whose logs,
persisted entries, stream, tool result and model context contain no assertion, lease token,
runtime credential or application token. `tests/contract/test_session_persistence_client.py` freezes the header and the
`requester_user_uid` answer of the transition, and `tests/contract/test_backend_client.py` the
header and the requester answer of Task creation and continuation.

`tests/unit/test_team_memberships.py` covers section 10 with real signed assertions through the
middleware: the answer for the caller with and without a team list in its assertion; reuse within a
request, within the lifetime and within `max_age_seconds`; fresh checks; isolation by person,
release and Environment; 1,000 and 10,000 teams asked for the caller and for a requester who is the
caller, in calls of at most 100; the 10,000-answer bound; the refusal of a requester who is not the
caller; failed calls raising; the end of a request, also in a task that copied it; an expired
assertion; the argument and setting checks; the deprecated lists; and the platform call's path,
query, credential, assertion and refusals. `tests/unit/test_caller_assertions.py` refuses a caller
assertion that lists teams, empty or `null` lists included, and the hosted turn end to end in
`tests/unit/test_requester_identity.py` asks for its requester's teams with `in_teams()` from a
project tool.
