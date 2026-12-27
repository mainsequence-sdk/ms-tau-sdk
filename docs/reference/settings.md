# Settings and Credentials

Settings are case-sensitive. SDK-specific names generally use `MAINSEQUENCE_TAU_*`; the tool
composition settings and MCP tool/readiness time limits use `TAU_*` so managed workflow environment
validation accepts them.
Established Main Sequence connection and credential names remain unprefixed by the SDK product name.

## Managed authenticated startup

| Environment variable | Meaning |
| --- | --- |
| `MAINSEQUENCE_RUNTIME_CREDENTIAL_ID` | Runtime credential identifier. |
| `MAINSEQUENCE_RUNTIME_IDENTITY_TOKEN_FILE` | Required. Path of the file that holds the runtime's projected workload identity token, the only proof of the runtime credential. An empty value is the same as unset. |

Managed mode uses `MAINSEQUENCE_AUTH_MODE=runtime_credential` and remains the default.
`MAINSEQUENCE_ENDPOINT` defaults to `https://api.main-sequence.app`.

The SDK exchanges the runtime credential for short-lived access tokens at
`POST /api/v1/runtime-credentials/token/`. Every exchange sends exactly two fields:
`credential_id`, and `workload_identity_token` with the content of the file that
`MAINSEQUENCE_RUNTIME_IDENTITY_TOKEN_FILE` names. The exchange reads the file again every time,
because the token in it is rotated. Startup fails when the setting is absent, and a missing,
unreadable, or empty file is a configuration error that names the file. There is no other proof and
no fallback. Main Sequence deploys a runtime with
`MAINSEQUENCE_RUNTIME_IDENTITY_TOKEN_FILE=/var/run/secrets/mainsequence.io/runtime-identity/token`.

The SDK no longer reads `MAINSEQUENCE_RUNTIME_CREDENTIAL_SECRET`, the bootstrap secret that earlier
versions could send as `credential_secret` instead of the token. A runtime configured with that
variable and no token file fails at startup.

The token stays inside the exchange. The settings hold only the path of its file. The SDK does not
copy the token into the environment, a file, a log, an error message, or anything it hands to
project code.

The settings never show a credential. `repr()` and `str()` of `TauSDKSettings`, and every log
event that carries it, mask the local token pair. A settings validation error names the variable
and the problem, and never repeats a configured value.

The exchange is sent again, up to three times, when the platform answers HTTP 429 (throttled) or
503 (verification temporarily unavailable). The SDK waits as long as `Retry-After` asks, up to 60
seconds, and 1, 2, then 4 seconds when the answer has no usable `Retry-After`. A `Retry-After`
longer than 60 seconds ends the exchange with an error instead of a wait. HTTP 401 means the
platform did not accept the token: the exchange fails at once, without a retry.

## Hosted caller authentication

The platform sets these variables when it hosts the runtime. Their names are the platform's.

| Environment variable | Meaning |
| --- | --- |
| `MAINSEQUENCE_CALLER_AUTH_MODE` | `assertion` makes the runtime hosted. `local` or an empty value leaves the decision to the variables below. Any other value is a settings error. |
| `APP_NAME` | The release UID, a canonical lowercase UUID. Setting it makes the runtime hosted. |
| `FASTAPI_PUBLIC_BASE_URL` | The release's public URL. Setting it makes the runtime hosted. |
| `MAINSEQUENCE_CALLER_ASSERTION_ISSUER` | The issuer every assertion names in `iss`. Setting it makes the runtime hosted. |
| `MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL` | The HTTPS URL of the platform's public key set. Setting it makes the runtime hosted. |
| `MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID` | The Organization Environment UID, a canonical lowercase UUID. |

This is the platform launcher's own rule: the runtime is hosted when
`MAINSEQUENCE_CALLER_AUTH_MODE=assertion` or when any of `APP_NAME`, `FASTAPI_PUBLIC_BASE_URL`,
`MAINSEQUENCE_CALLER_ASSERTION_ISSUER` or `MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL` is set.
`TauSDKSettings.request_identity_mode` reports `assertion` for a hosted runtime and `local`
otherwise. A hosted runtime verifies the platform's signed assertion on every request; see the
[runtime contract](./runtime-contract.md#request-identity).

A hosted runtime needs the issuer, an HTTPS key-set URL, and both UIDs. `create_app()` fails with
a configuration error that names each one that is missing or invalid. The key set is fetched from
the platform with the `MAINSEQUENCE_TAU_BACKEND_*_TIMEOUT_SECONDS` timeouts and the
`MAINSEQUENCE_TAU_BACKEND_MAX_RESPONSE_BYTES` limit. Like every setting, these variables are also
read from the project `.env`; the platform's values in the environment take precedence.

Do not set them for local development. Local mode refuses to start when they make the runtime
hosted.

`TAU_TEAM_MEMBERSHIP_CACHE_SECONDS` is the application's own setting: how long, in seconds, a
hosted runtime may reuse an answer of `in_teams()` across requests. It is finite and not negative.
The default, `0`, reuses an answer only within its request. Set it in
`harness_agent.spec.env_vars`, or in `TauSDKSettings.team_membership_cache_seconds`. See
[Team membership](./runtime-contract.md#team-membership).

`TAU_SUBOWNER_BAGGAGE_KEYS` is the application's own setting too: the two caller-context keys the
application uses to name the person a call is for, the issuer's then the subject's, separated by a
comma (for example `mainsequence.portal.gateway,mainsequence.portal.user`). Set, a hosted request
that addresses a session with a subowner is refused with `403 subowner_mismatch` unless its
`baggage` names that same pair. Unset, the default, the runtime gives baggage no meaning. One key,
two equal keys or more than two is a configuration error. See
[session subowners](./runtime-contract.md#session-subowners).

## Platform Message limit

The platform also sets this variable when it hosts the runtime. It is a characteristic of the
platform, not a user setting, and no other setting extends it.

| Environment variable | Meaning |
| --- | --- |
| `MAINSEQUENCE_A2A_MESSAGE_LIMIT_SECONDS` | The platform's limit, in seconds, for a direct A2A Message, a `message:send` answered with a Message. The platform gives a direct Message 90 seconds. An empty value is the same as unset; any other value must be a finite number greater than zero. |

The limit runs from when the runtime receives the request. It covers the whole request, including
output-contract repair turns. When it expires, the runtime stops the turn and answers HTTP 504
`DEADLINE_EXCEEDED`; work that needs longer uses Task mode. The same limit ends the wait of a
Task-mode `message:send` with `returnImmediately: false`, and the Task keeps running. It does not
apply to `message:stream`, `/api/chat`, caller delivery, Task dispatch or Task turns. See the
[runtime contract](./runtime-contract.md#direct-message-time-limit).

Without it, as in local mode, a direct Message has no platform limit and ends only at
`MAINSEQUENCE_TAU_TURN_TIMEOUT_SECONDS`. Local mode refuses to start when it is set.

## Authenticated local development

| Environment variable | Meaning |
| --- | --- |
| `TAU_LOCAL_MODE` | Set to `true` to keep Tau runtime state local. |
| `MAINSEQUENCE_AUTH_MODE` | Must be `jwt` in local mode. |
| `MAINSEQUENCE_CLI` | Optional path to the Main Sequence CLI that local mode asks for an access token. |
| `MAINSEQUENCE_ACCESS_TOKEN` | User access JWT handed to the process by a launcher or CI. Alternative to the CLI session. |
| `MAINSEQUENCE_REFRESH_TOKEN` | User refresh JWT of that pair, used through the public refresh endpoint. |
| `TAU_LOCAL_PROVIDER` | Optional exact provider a new session starts on; contains no secret. Set it with `TAU_LOCAL_MODEL` or not at all. Unset, a session runs only once a model is selected for it with `PUT /api/chat/session-model`. |
| `TAU_LOCAL_MODEL` | Optional exact model a new session starts on; contains no secret. Set it with `TAU_LOCAL_PROVIDER` or not at all. |
| `TAU_LOCAL_THINKING` | Optional Tau thinking level of that model. Needs `TAU_LOCAL_PROVIDER` and `TAU_LOCAL_MODEL`. |
| `TAU_LOCAL_CUSTOM_ID` | Optional configured credential name for that model's built-in provider; default unset. Needs `TAU_LOCAL_PROVIDER` and `TAU_LOCAL_MODEL`. It must identify one accessible record in the selected Environment. Custom endpoints use their provider identifier instead. |
| `TAU_LOCAL_ORGANIZATION_ENVIRONMENT_UID` | Optional Environment UID for local provider selection; default unset. Set it when the platform cannot select an accessible active or sole Environment. |
| `TAU_LOCAL_STATE_ROOT` | Local state root; defaults to `~/.tau/mainsequence`. |
| `TAU_LOCAL_MCP_APPLICATIONS` | Optional. The developer's own applications whose MCP the Agent uses, by name, at loopback origins. See [local applications](#local-applications). |
| `TAU_LOCAL_A2A_TASK_RECONCILE_INTERVAL_SECONDS` | Local Task recovery scan interval; default `5`. |
| `TAU_LOCAL_A2A_TASK_STALE_AFTER_SECONDS` | Age after which an unowned working attempt is stale; default `120`. |
| `TAU_LOCAL_A2A_TASK_PENDING_TIMEOUT_SECONDS` | Maximum age for a Task that cannot be started; default `300`. |
| `TAU_LOCAL_A2A_TASK_MAX_RECOVERY_ATTEMPTS` | Deferred local start attempts before terminal failure; default `3`. |

The user's JWT authenticates Main Sequence provider hydration and MCP, and the calls to the
[local applications](#local-applications) the process names. It is never sent to the selected model
provider. Provider credentials are hydrated remotely and kept out of the
environment and local database. The SDK does not depend on, import, or dynamically load the
`mainsequence` Python package, and it does not read the Main Sequence CLI's credential store.

Named provider selection is described in [project configuration](../guides/project-configuration.md#named-providers-and-policies).
When no credential name is supplied for a new session, selection prefers the user's original owned
record, then the oldest record the user holds a policy on; for an Organization admin, the first
record anyone added in that Environment. Existing sessions keep their selected credential and
Environment when resumed or refreshed; a revoked selection does not silently switch to another
record. See [provider troubleshooting](./troubleshooting.md#local-provider-hydration-is-rejected).

### Local credential source

Local mode takes the user's access token from one of two sources. The token variables decide
which one.

| Token variables | Source | `mainsequence_auth_source` in `/health` |
| --- | --- | --- |
| Neither is set | The Main Sequence CLI session | `cli` |
| Both are set in the process environment | The token pair | `environment` |
| Both are set and read from the project `.env` | The token pair; deprecated | `env_file` |
| Exactly one is set | None. Startup fails and names the missing variable. | |

**Main Sequence CLI session.** Log in once with `mainsequence login`. No token is exported and
none is written to `.env`. The SDK runs `mainsequence auth token --json` as a separate process and
keeps the returned access token in memory. It reuses the token until 60 seconds before it expires
and runs the command again after a rejected request. The command has 15 seconds to answer. The CLI
is the first of these that exists:

1. the file named by `MAINSEQUENCE_CLI`. A path that is not an existing file is a startup error;
2. `mainsequence` in the directory of the Python interpreter that runs `ms-tau`;
3. `mainsequence` on `PATH`.

The SDK passes its own `MAINSEQUENCE_ENDPOINT` to the command, so the CLI answers for the backend
that Tau uses, and it refuses an answer for another backend.

| The CLI reports | Meaning and remedy |
| --- | --- |
| Exit code 1 | No usable session for that backend. Run `mainsequence login`. |
| Exit code 2 | The CLI is too old to know `auth token`. Upgrade it, or provide the token pair. |
| Exit code 3 | The machine has no credential store. Provide the token pair in the environment. |
| No answer in 15 seconds | The command is stopped and the request fails. |
| Output that is not the JSON answer | The CLI and the SDK do not match. Upgrade the CLI. |

**Token pair.** Launchers and CI export `MAINSEQUENCE_ACCESS_TOKEN` and
`MAINSEQUENCE_REFRESH_TOKEN`. With both set, the SDK sends the access token, refreshes it through
the public refresh endpoint, and never runs the CLI. A pair read from the project `.env` file
still works and is deprecated: startup logs one warning that names the file and the two variables.
Run `mainsequence refresh-token` in that directory to remove the token lines.

Local mode and managed authentication are mutually exclusive. Local startup fails if the provider
or the model setting is absent, if only one token is set, or if no token is set and no Main
Sequence CLI is found. Managed startup fails if `MAINSEQUENCE_RUNTIME_CREDENTIAL_ID` or
`MAINSEQUENCE_RUNTIME_IDENTITY_TOKEN_FILE` is absent.

## Custom provider credential hydrate endpoints

By default the Main Sequence platform backend hydrates every provider credential. An application
that keeps its own people's model credentials can serve the same hydrate contract itself, and the
process then hydrates every session's credential from it, and none from the platform
([ADR 0027](../adrs/0027-custom-provider-credential-hydrate-endpoints.md)).

| Environment variable | Meaning |
| --- | --- |
| `TAU_PROVIDER_CREDENTIAL_HYDRATE_RELEASE_UID` | The UID of the FastAPI release that serves hydrate, in hosted and in local mode. Unset or empty means the platform backend. A value that is not a UID fails startup and names the variable. A hosted Agent declares it in its workflow file's `spec.env_vars`; the platform refuses a workflow that declares a `MAINSEQUENCE_` name. Before 3.0.2 it was `MAINSEQUENCE_TAU_PROVIDER_CREDENTIAL_HYDRATE_RELEASE_UID`, which is still read when the `TAU_` name is unset. |
| `TAU_LOCAL_PROVIDER_CREDENTIAL_HYDRATE_URL` | Local mode only. The origin of the developer's own hydrate service, on `127.0.0.1`, `::1` or `localhost`, for example `http://127.0.0.1:8611`. Unset or empty means the platform backend. |

Set at most one of them. Both set, the local address without `TAU_LOCAL_MODE=true`, or a local
address that is not an `http` or `https` origin on a loopback host (with an optional port, and no
path, query, fragment or user name) fails startup. The error names the variable and never repeats
its value.

- **A release.** The runtime asks the platform for a short-lived token for the release with
  `resolve-runtime-access`, with its own Main Sequence credential and no delegation (in local mode,
  the developer's), and posts to `{rpc_url}/api/v1/model-provider-credentials/hydrate/` with that
  token alone. The runtime's workload, or the developer, needs `resource-releases.invoke` on the
  release. It keeps the token in memory until it nears expiry, gets a new one once on `401`, and
  waits up to `TAU_MCP_APPLICATION_READY_TIMEOUT_SECONDS` while the platform asks to be asked
  again: an answer with `retry_after_ms`, whatever its state, or `waking`.
- **A local address.** The runtime posts to `{origin}/api/v1/model-provider-credentials/hydrate/`
  with no `Authorization` header and no Main Sequence credential, caller assertion, lease token,
  caller context or `X-MainSequence-*` header. Nothing leaves the machine.

The body is the one the platform backend receives in the same mode. In local mode it also names
`agent_session_uid`, the local session's canonical uid, which `GET /api/chat/session-model` reports
as `sessionUid`, so that the endpoint answers the credential of the person that session serves.
With a custom endpoint, local readiness hydrates nothing: each session hydrates when it loads or
its model is selected, before its first turn. A hosted session still bootstraps from the platform,
whose credential is dropped unread. The answer is the platform backend's: one credential for the
selected provider with a stable `uid`, and the provider control of the selected model. A `409`
reports its `error_code` and its `error_detail` truncated to 500 characters; a `403`, another error
status or a malformed answer fails the load or the turn without a value. The backend timeouts and
`MAINSEQUENCE_TAU_BACKEND_MAX_RESPONSE_BYTES` apply. `/health` reports where credentials come from
in `provider_credential_source`: `mainsequence`, `release` or `local_address`.

From 3.0.0 a hosted runtime's hydrate body also sends `supported_model_relay_versions: [1]`, and a
release must answer it a session pass and its own relay address in `relay_definition`, never the
person's secret; an answer without `relay_definition` fails the load. Serve the relay with
`ms_tau_sdk.model_relay` before the runtime upgrades. In local mode, with a release or a local
address, the body announces no relay and the endpoint answers the real credential
([ADR 0030](../adrs/0030-hosted-model-calls-go-through-a-relay.md),
[model calls of a hosted session](./runtime-contract.md#model-calls-of-a-hosted-session)).

No setting turns the relay off: a hosted runtime always calls models through it, and local mode
never does.

## Local applications

In local mode an Agent can use the MCP tools and published skills of the developer's own
applications, such as the project's FastAPI API running on the same machine, the way a hosted
Agent uses a deployed application's
([ADR 0032](../adrs/0032-local-applications-in-local-mode.md)).

| Environment variable | Meaning |
| --- | --- |
| `TAU_LOCAL_MCP_APPLICATIONS` | Local mode only. A JSON object from application name to the loopback origin of its API, for example `{"alpaca": "http://127.0.0.1:8000"}`. Unset, empty or `{}` means none. |

- **Names** follow the rules for a hosted application: a lowercase letter, then up to 39 lowercase
  letters, digits or underscores, and not `mainsequence`. Use the name the platform gives the
  deployed application, so the Agent's prompt and skills name the same tools locally and hosted. A
  name given twice is refused.
- **Origins** are `http` or `https` on `127.0.0.1`, `::1` or `localhost`, with an optional port and
  no path, query, fragment or user name. `localhost` must resolve only to loopback addresses. The
  MCP endpoint is `{origin}/mcp`.
- **Errors** fail startup, as does the setting without `TAU_LOCAL_MODE=true`. An error names the
  setting and the application and never repeats the origin.

Each application gets `<name>__list_tools`, `<name>__call_tool`, `<name>__list_resources` and
`<name>__read_resource`, with the same rules as for a declared application: discovery on the newer
MCP revision, skill files checked against their listed size and SHA-256 digest, the tool's own time
limit or `TAU_MCP_TOOL_TIMEOUT_SECONDS`, and one more attempt only while the session opens. Neither
`TAU_EXCLUDE_BASE_TOOLS` nor `TAU_EXCLUDE_MAINSEQUENCE_MCP` removes them.

A call carries your own Main Sequence access token, from local mode's sign-in, and nothing else:
no `X-MainSequence-*` header, no delegation and no lease. A `401` gets a new token once; a second
`401` is reported as refused. The application checks the token as mainsequence-sdk's request
identity does locally, against `GET {MAINSEQUENCE_ENDPOINT}/api/v1/users/me/`, so it must point at
the same platform as the Agent. Its local admission asks the platform on every request unless it
sets `install_request_identity(app, local_caller_cache_seconds=60)`, which keeps each call fast.

Nothing is sent to an application at startup, and readiness does not depend on one. A call to an
application that is not running reports that it could not be reached; no deployed release is ever
called in its place. `/health` lists the names in `local_mcp_applications`, never the origins.

Startup logs the warning `local.mcp_applications.token_sent`, naming each application and its
origin: any program listening on those ports receives your token and can act as you on Main
Sequence until it expires. Run only your own API there, bound to `127.0.0.1`, and do not use this
on a machine that other accounts share.

## Process and workspace

| Environment variable | Default |
| --- | --- |
| `MAINSEQUENCE_TAU_WORKSPACE` | Current directory |
| `MAINSEQUENCE_TAU_HOST` | `0.0.0.0` managed; `127.0.0.1` local unless explicitly set |
| `MAINSEQUENCE_TAU_PORT` | `8787` |
| `MAINSEQUENCE_TAU_TRUSTED_ORIGINS` | Empty; comma-separated CORS origins, which can also read the `X-Agent-Session-Uid` and `x-vercel-ai-ui-message-stream` chat headers |
| `MAINSEQUENCE_TAU_STARTUP_DEPENDENCIES_ENABLED` | `true` |
| `TAU_EXCLUDE_BASE_TOOLS` | `false`; when `true`, replace `read`, `write`, `edit`, and `bash` with a `read` that serves only skill files |
| `TAU_EXCLUDE_MAINSEQUENCE_MCP` | `false`; skip Main Sequence MCP connection, tools, resources, and resource prompt when `true` |
| `TAU_INCLUDE_DEVELOPMENT_RESOURCES` | `false`; when `true`, the Agent also reads the repository's development resources: the root `AGENTS.md` and every `AGENTS.md` above the workspace, `.agents/AGENTS.md`, `.agents/skills` and `.agents/prompts`. Off, it reads `.tau/` alone ([ADR 0025](../adrs/0025-runtime-resources-only-from-tau.md)) |
| `MAINSEQUENCE_TAU_STATE_ROOT` | `$XDG_STATE_HOME/ms-tau-sdk`, else `~/.local/state/ms-tau-sdk` |

The workspace must already exist, be a directory, and be readable. There is no no-workspace mode or
runtime-role selector.

The two exclusion settings are independent, process-wide, and apply to managed and local sessions.
With both `true`, the model sees only project `.tau/extensions` tools and the always-present
`task_request_input` and `task_request_authorization` tools for its own A2A Task. With either or
both `false`, the corresponding coding tools or Main Sequence MCP tools remain available. Project
tools compose in every mode. In a managed workflow, set the variables in
`harness_agent.spec.env_vars`; local `ms-tau` reads them from its process environment. Explicit
`TauSDKSettings` values can configure Python applications. Agent Card skills and system prompts do
not remove executable tools. Excluding the coding tools does not sandbox project extension code.

Both modes keep durable Tau runtime state — built-in extension state, provider credentials, project
trust, agent-call diagnostics — under `MAINSEQUENCE_TAU_STATE_ROOT/<workspace-hash>`. It is never
written into the installed package: `ms_tau_sdk/resources/` lives in site-packages, which is
read-only on a hardened install and must not mutate itself at runtime. Point
`MAINSEQUENCE_TAU_STATE_ROOT` at a writable volume when the home directory is not one. This root is
independent of `TAU_LOCAL_STATE_ROOT`, which only holds the local-mode database and log.

## Limits and lifecycle

| Environment variable | Default |
| --- | --- |
| `MAINSEQUENCE_TAU_BACKEND_CONNECT_TIMEOUT_SECONDS` | `10` |
| `MAINSEQUENCE_TAU_BACKEND_READ_TIMEOUT_SECONDS` | `60`; finite and positive. How long the runtime waits to read the answer to its ordinary backend requests: platform API calls, MCP initialization, catalog and resource reads, and a platform MCP tool that declares no time limit of its own. It is not the limit of a Message or of any platform operation and has no effect on them: a lower value only makes the runtime stop waiting sooner, and a higher one never extends a platform limit. A platform tool that declares its limit, such as `a2a.send_message`, waits for that limit instead |
| `MAINSEQUENCE_TAU_BACKEND_WRITE_TIMEOUT_SECONDS` | `60` |
| `MAINSEQUENCE_TAU_BACKEND_POOL_TIMEOUT_SECONDS` | `10` |
| `MAINSEQUENCE_TAU_PROVIDER_TIMEOUT_SECONDS` | `60`; HTTP timeout for model-provider calls, which bounds time-to-first-token on providers that send nothing before it |
| `MAINSEQUENCE_TAU_BACKEND_MAX_RESPONSE_BYTES` | `10485760` |
| `MAINSEQUENCE_TAU_MCP_READ_CONCURRENCY` | `8` |
| `TAU_MCP_TOOL_TIMEOUT_SECONDS` | `60`; how long a declared application's tool may run when the tool declares no limit of its own; see [Application tool time limits](../guides/application-tool-time-limits.md) |
| `TAU_MCP_APPLICATION_READY_TIMEOUT_SECONDS` | Unset: twice the start time the platform expects, at least 30 seconds, or `300` when it states none. Set: that value. A finite positive limit for obtaining application access, for an application tool call or `platform_client().call_release()`, while the platform asks to be asked again (an answer with `retry_after_ms`, whatever its state, or `waking`), separately from tool execution; cancellation and the remaining turn deadline still apply |
| `MAINSEQUENCE_TAU_SESSION_ENTRY_BATCH_MAX_ENTRIES` | `100` |
| `MAINSEQUENCE_TAU_SESSION_ENTRY_BATCH_MAX_BYTES` | `8388608` |
| `MAINSEQUENCE_TAU_SESSION_LEASE_TTL_SECONDS` | `90` |
| `MAINSEQUENCE_TAU_SESSION_LEASE_RENEW_SECONDS` | `30` |
| `MAINSEQUENCE_TAU_SESSION_IDLE_TTL_SECONDS` | `900` |
| `MAINSEQUENCE_TAU_SESSION_EVICTION_INTERVAL_SECONDS` | `30` |
| `MAINSEQUENCE_TAU_TURN_TIMEOUT_SECONDS` | `900`; how long one turn may run. It bounds Task, stream and chat turns. On a runtime the platform hosts, a direct Message is bounded by the platform's Message limit, 90 seconds, and by this setting only when it is shorter; a longer value does not extend the platform's limit |
| `MAINSEQUENCE_TAU_SHUTDOWN_GRACE_SECONDS` | `30` |
| `MAINSEQUENCE_TAU_MAX_TURN_OUTPUT_BYTES` | `4194304` |

The lease-renew interval must be lower than the lease TTL.

Every SDK MCP connection accepts `call_tool(..., timeout_seconds=N)` with a finite, positive
response deadline. It starts when the queued call reaches the MCP session. A longer override
allows delayed headers, JSON bodies and SSE responses without also raising the backend HTTP read
setting; HTTP connect, write and pool limits still apply. Omitted overrides use the session's
default response deadline. The tools the model calls pass the limit their tool declares in `_meta`
under `mainsequence.ai/timeout-seconds/v1`: the platform declares one for each of its own tools,
and an application for its tools. A deadline only sets how long the runtime waits for the answer;
it never extends the platform's own limit for the operation. Expiration and caller cancellation
release the call's local HTTP response and never automatically replay the remote operation. The
runtime's actual turn deadline still bounds a call made within that turn; a standalone platform
MCP call has no implicit turn.

## A2A assets and streaming

| Environment variable | Default |
| --- | --- |
| `MAINSEQUENCE_TAU_A2A_ASSET_ROOT` | `/tmp/ms-tau-a2a-assets` |
| `MAINSEQUENCE_TAU_A2A_MAX_INLINE_FILE_BYTES` | `20971520` |
| `MAINSEQUENCE_TAU_A2A_MAX_AGGREGATE_FILE_BYTES` | `41943040` |
| `MAINSEQUENCE_TAU_A2A_MAX_INLINE_FILE_COUNT` | `8` |
| `MAINSEQUENCE_TAU_A2A_TASK_OUTPUT_FLUSH_INTERVAL_MS` | `200` |
| `MAINSEQUENCE_TAU_A2A_TASK_OUTPUT_FLUSH_BYTES` | `8192` |
| `MAINSEQUENCE_TAU_A2A_TASK_EVENT_POLL_SECONDS` | `0.5` |
| `MAINSEQUENCE_TAU_A2A_TASK_WAIT_TIMEOUT_SECONDS` | `30`; bounds the wait of a Task-mode `message:send` with `returnImmediately: false`, never past the platform's Message limit; ending the wait does not cancel the Task |

A Task attempt writes its text answer to the platform in batches. A batch is written once it
reaches `MAINSEQUENCE_TAU_A2A_TASK_OUTPUT_FLUSH_BYTES`, or once
`MAINSEQUENCE_TAU_A2A_TASK_OUTPUT_FLUSH_INTERVAL_MS` has passed since the previous write ended.
The writes and the attempt's cancellation check, made every
`MAINSEQUENCE_TAU_A2A_TASK_EVENT_POLL_SECONDS`, run in the background, one of each at a time, so
the turn keeps reading the model while the platform answers and the text that arrives meanwhile
joins the next batch. A batch that reaches the byte size waits for the write before it. The output
is finalized after its last text is written.

The local reconciler is the recovery owner for SQLite-backed Tasks. It safely schedules unclaimed
`submitted` work, expires stale attempts after their session lease is no longer active, and marks
uncertain external effects failed/ambiguous instead of replaying them. Lowering these values makes
development failure detection faster but can exhaust recovery during a temporary provider or
workspace outage.

## Logging

| Environment variable | Default |
| --- | --- |
| `MAINSEQUENCE_TAU_LOG_LEVEL` | `INFO` |
| `MAINSEQUENCE_TAU_LOG_MACHINE_SINK` | `true` |
| `MAINSEQUENCE_TAU_LOG_HUMAN_SINK` | `false` |
| `MAINSEQUENCE_TAU_LOG_PAYLOADS` | `false` |

At least one logging sink must be enabled. Payload content and secrets remain redacted regardless of
the payload setting.

Local mode additionally writes structured JSON Lines to
`~/.tau/mainsequence/<workspace-hash>/logs/tau.jsonl`, under `TAU_LOCAL_STATE_ROOT` when set. The
file sink is mandatory and independent of the console sink settings. It rotates at 10 MiB with
five backups. Managed mode does not create this file.
