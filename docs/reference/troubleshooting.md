# Troubleshooting

## Agent runtime-update tool or endpoint is unavailable

Current platform development removes `agent.update_runtime` and the Agent `runtime-update/`
endpoint. Refresh the MCP tool catalog and remove cached instructions to call that operation.
Publish Agent changes through the repository workflow and inspect its image, prerequisite and
deployment results. For communication, follow session runtime admission and the returned notice;
a newer branch commit alone does not require updating the deployed Agent. See
[Hosted Agent deployments](./runtime-contract.md#hosted-agent-deployments).

## Workspace validation fails

Run the command from the project root or set `MAINSEQUENCE_TAU_WORKSPACE` to an existing readable
directory. Files, missing paths, and inaccessible directories are rejected before runtime startup.

## Runtime authentication fails

In managed mode, verify `MAINSEQUENCE_AUTH_MODE=runtime_credential`,
`MAINSEQUENCE_RUNTIME_CREDENTIAL_ID`, and `MAINSEQUENCE_RUNTIME_IDENTITY_TOKEN_FILE`, the file of
the projected workload identity token that proves the credential. Do not substitute a user token.
The SDK no longer reads `MAINSEQUENCE_RUNTIME_CREDENTIAL_SECRET`, so that variable cannot replace
the token file. The `runtime.auth.exchange.completed` log event names the proof that was sent in
`proof` (`workload_identity_token`), never its value. Each failure has its own message:

- `MAINSEQUENCE_RUNTIME_IDENTITY_TOKEN_FILE` is not set. Startup fails with "Missing runtime
  credential settings" and names the variable.
- The token file is missing, unreadable, or empty. The message names the file and the reason.
  Check that the deployment mounts the projected token at the path in
  `MAINSEQUENCE_RUNTIME_IDENTITY_TOKEN_FILE`.
- The exchange was rejected with HTTP 401. The platform did not accept the token, and it answers
  every failed verification with the same generic 401. The SDK does not retry it.
- The exchange failed with HTTP 429 or 503 after four attempts, or the platform asked to retry after
  more than 60 seconds. The platform throttled the exchange or could not verify the credential for
  the moment. A process that failed at startup must be started again; a running process exchanges
  again on its next request.

In local mode, verify `MAINSEQUENCE_AUTH_MODE=jwt`, and that `TAU_LOCAL_PROVIDER` and
`TAU_LOCAL_MODEL` are both set or both unset. A turn refused with "No model is selected for this
session" ran on a session that has no model: select one with `PUT /api/chat/session-model`, or set
the pair for new sessions to start on. `mainsequence_auth_source` in `/health` names
where the access token comes from: `cli`, `environment`, or `env_file`.

With no token variable set, local mode asks the Main Sequence CLI for the token. Each failure has
its own message:

- No CLI was found. Install a Main Sequence CLI that has `mainsequence auth token`, or set
  `MAINSEQUENCE_CLI` to its path, or provide the token pair.
- The CLI has no usable session. Run `mainsequence login` for the backend in
  `MAINSEQUENCE_ENDPOINT`. A running process uses the new session on its next request. A process
  that failed at startup must be started again.
- The CLI does not know `auth token`. It is too old. Upgrade it.
- The machine has no credential store. Provide the token pair in the environment.
- The CLI answered for another backend. `MAINSEQUENCE_ENDPOINT` and the CLI session must name the
  same backend.
- The CLI did not answer in 15 seconds, or its output was not the expected JSON. Run
  `mainsequence auth token --json > /dev/null; echo $?` with the same `MAINSEQUENCE_ENDPOINT` to
  see its message and exit code without printing the token.

With `MAINSEQUENCE_ACCESS_TOKEN` and `MAINSEQUENCE_REFRESH_TOKEN` both set, local mode uses that
pair and never runs the CLI. The launcher must export both before `ms-tau` starts. One without the
other is a startup error. When the backend rejects the pair, export a fresh one. When startup warns
that tokens were read from the project `.env`, run `mainsequence refresh-token` in that directory
to remove them.

The TAU SDK deliberately does not import the `mainsequence` package or read its private auth
store. Backend URL, response status, and safe error detail may be logged; credential values are
always redacted.

## A hosted runtime refuses requests or does not start

A runtime is hosted when `MAINSEQUENCE_CALLER_AUTH_MODE=assertion` or any of `APP_NAME`,
`FASTAPI_PUBLIC_BASE_URL`, `MAINSEQUENCE_CALLER_ASSERTION_ISSUER` or
`MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL` is set. It then admits a request only with the platform's
signed assertion in `X-MainSequence-Caller-Assertion`. The `request_identity.rejected` log event
names the assertion the route required (`caller` or `platform`) and the reason, never the token.

- **401 `A valid caller assertion is required.`** The request did not come through the platform, or
  its assertion is missing, expired, duplicated, for another release or Environment, or a platform
  assertion. `X-User-UID` and the other gateway headers are not accepted in its place. This includes
  `/health`, `/ready`, and `/version`; platform probes use `/ms-health-deployment`, which needs no
  assertion.
- **401 `A valid platform assertion is required.`** A request to `/internal/*` did not carry the
  platform's own assertion. Only the platform calls these routes.
- **503 `Caller authentication is unavailable.`** The runtime could not fetch the platform's key set
  from `MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL`. It retries on the next request that needs the keys.
- **403 `Only the session's owner or an Organization admin can address this session.`** The caller
  is authenticated, but the session, or the session of the Task, was created by another User and
  the caller is not an Organization admin. The workload User of the Agent that delegated to a child
  session is also admitted to it; this answer then means the session names no parent Agent, the
  caller is not that Agent's workload, or the platform's directory could not be read.
- **The application does not start.** `create_app()` names each hosting setting that is missing or
  invalid: the issuer, an HTTPS key-set URL, and `APP_NAME` and
  `MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID` as canonical lowercase UUIDs. Local mode refuses to
  start while any of these settings makes the runtime hosted; unset them for local development.
- **The platform launcher refuses the application.** The launcher reads
  `app.state.mainsequence_request_identity` from the application object it serves. Serve the
  application `create_app()` returns; an application that mounts it inside another one declares
  nothing.
- **`DeploymentHealthRouteCollisionError` when the application starts serving.** The application
  declares `/ms-health-deployment` as a route or mount. That path is reserved: `create_app()`
  already answers it ([Deployment readiness](./runtime-contract.md#deployment-readiness)). Remove
  the application's own route, and register a readiness hook instead if the project has its own
  condition.
- **`ModuleNotFoundError` or `importlib.metadata.PackageNotFoundError` when the application or an
  extension loads.** A hosted runtime installs what the repository's committed `requirements.txt`
  lists, not what `pyproject.toml` or `uv.lock` adds to it, and runs the repository's files from
  `/workspace` without installing the project. For a missing package, `ms-tau-sdk` included, run
  `mainsequence code-repository sync` and commit `requirements.txt` with `uv.lock`. For the
  project's own code, import its packages from `src/` or the repository root, and do not read the
  project's version or entry points through `importlib.metadata`. See
  [hosted Agents](../getting-started/quickstart.md#hosted-agents).

## Requester access is refused

`current_requester()` is `None` outside a hosted turn, in local mode, and when the platform names
nobody for the turn. For a Task, the platform names the person when the Task is created, continued
or dispatched. A turn that serves nobody carries no delegation: its calls are the Agent's
own, and `platform_client(delegation="required")` raises `PermissionError` with `code`
`requester_binding_invalid` before sending a request. Start from the person's own conversation; do
not supply a person UID yourself. Work another Agent sends serves a person only when the platform
records that person for it.

For a refused call, check these conditions:

| Symptom | Check and recovery |
| --- | --- |
| Agent is not enabled | Ask an Organization admin to enable `acts_for_requester`; a non-admin workflow push that would turn it on is refused with `declared_access_not_granted`; once a declaration has turned it on, later pushes of it keep it on. A bot's push, such as a GitHub Actions release job committing the next version, keeps the authority of the admin whose push it directly follows only when the workflow file is unchanged; otherwise an admin pushes the change. Until then the platform names nobody, and the Agent's calls are its own. |
| Access worked earlier | Check that the person is active, still holds a policy on the Agent and on every Agent that passed the work on, and still has access to the Environment and target resource. A finished turn or request older than 24 hours cannot reuse its delegation; start a new authorized request. |
| A Task was continued by another person | The Task no longer serves one person. Start separate work for the person whose access is needed. |
| A `runtime_lease_*` refusal | The running work no longer has valid execution ownership. Inspect its status and let normal recovery finish; do not reuse proofs or force a retry with old credentials. |
| The operation refuses the person | The person lacks the permission on that resource. A delegated call uses the person's ordinary permissions, exactly as their own request would. |
| Creating a code repository answers `400` with `github_org_uid` code `github_organization_not_connected` or `github_organization_required` | The platform creates the GitHub repository only in a GitHub organization the Organization linked through the Main Sequence GitHub App, and without `github_org_uid` it uses the only one linked. `github_organization_not_connected` means none is linked, or the one named has no GitHub App installation: ask an Organization admin with billing access to link it, then create the repository again. `github_organization_required` means several are linked: pass `github_org_uid` naming one; the person can list them with `mainsequence organization github-organizations`. Nothing was created, and the person's own request fails the same way. |
| Other non-success HTTP response | Inspect the safe status/code before consuming the response body. The client returns other responses unchanged. |

Never retry a refused delegated call as the Agent. See the
[Security and access guide](./security-model.md#acting-for-the-person-acts_for_requester) for
permissions and [availability](./security-model.md#availability) for the platform requirement.

## An application refuses the Agent's own calls

A turn that serves nobody calls a declared application with the Agent's own token. Declaring an
application grants no access. The Agent's workload needs its own policy that lets it call the
application's release, in the Agent's Environment: `viewer`, `user`, `editor` or `owner` on the
release, or a policy on its branch that passes one down, such as `reader`. The workflow's `access`
declaration gives it, or a person who manages the workload does. The application itself decides
what each call may do. When the workload loses that policy, its calls answer `403` within at most
60 seconds, also with a token it already holds, and are admitted again once the policy is back. See
[calling other applications](./security-model.md#calling-other-applications).

## A platform MCP tool call times out

Each Main Sequence MCP tool waits for the time limit the platform declares for it in the tool's
`_meta` under `mainsequence.ai/timeout-seconds/v1`; a tool that declares none waits
`MAINSEQUENCE_TAU_BACKEND_READ_TIMEOUT_SECONDS`. The platform's limit is the longest the
operation can take: no client setting extends it. A direct `a2a.send_message` waits for the
platform's limit for that call, and the platform gives the target Agent 90 seconds to answer a
direct Message. Send work that may take longer with `response_kind: "task"` and follow the Task.

Code that calls the platform client itself can pass `timeout_seconds` to
`await client.call_tool(tool_name, arguments, timeout_seconds=N)`, a finite positive number of
seconds. It sets how long this runtime waits for the answer, for response headers, JSON bodies and
SSE data, without changing the backend HTTP read setting. It never makes the platform run the
operation longer, so a value above the platform's limit has no effect. HTTP connect, write and
pool limits still apply.

An expired deadline or caller cancellation closes the local response but does not establish the
remote operation's outcome. Read back its status through the supported API before deciding what
to do next; the SDK never automatically resends a timed-out call. A standalone call has no implicit
runtime turn limit, while the actual deadline of a running turn still bounds its calls.

## An application tool times out or fails

The tool result names what happened; the `runtime.mcp_application.failed` log event carries the
same `failure`, `status` and `timeout_seconds`, with the application, tool and error type.

| The model reads | Check and recovery |
| --- | --- |
| The `<name>` tool `<tool>` did not answer within `<N>` seconds. | The tool needs longer than its limit. The application declares a longer one in the tool's `_meta`, or the Agent raises `TAU_MCP_TOOL_TIMEOUT_SECONDS` for tools that declare none; see [Application tool time limits](../guides/application-tool-time-limits.md). |
| The `<name>` application did not answer within `<N>` seconds. | Opening the session timed out twice. Check that the application is running and answers its MCP handshake within `MAINSEQUENCE_TAU_BACKEND_READ_TIMEOUT_SECONDS`. |
| The `<name>` application was starting (or was not ready) and the tool `<tool>` did not answer within `<N>` seconds. | The call was sent to an application that had scaled to zero, or that the platform was still checking after a deployment, and the wait used the tool's time limit (`failure: cold_start_timeout`, with the `runtime_access_state` answered). The call may have run: check the application before repeating it. |
| The `<name>` application did not become ready within `<N>` seconds. | The platform kept asking to be asked again, with `retry_after_ms` or as `waking`, until `TAU_MCP_APPLICATION_READY_TIMEOUT_SECONDS` expired. `runtime_access_state` names the state it last answered. Check startup health and the `runtime.application_access.waiting` logs. Increasing the tool's execution timeout does not change readiness waiting. |
| The `<name>` application or its gateway reported a timeout (`<status>`). | HTTP 408/504 indicates a server-side timeout. Check the application's logs and gateway limit. |
| The `<name>` application answered with a server error (`<status>`). | The application or its gateway failed; check the application's logs and gateway. |
| The `<name>` application refused this call (`<status>`). | The caller lacks access on the application; see [An application refuses the Agent's own calls](#an-application-refuses-the-agents-own-calls). |
| The `<name>` application could not be reached. | No connection could be made twice. Check that the release is deployed and its address resolves. |
| Main Sequence could not provide access to the `<name>` application. | The platform did not provide the application's address and token (`failure: access_unavailable`). Either it did not answer, so check platform status, or it reported the application's deployed runtime unavailable, for example because the application has no running deployment after its latest deployment failed to start. Check the application's latest deployment and redeploy it. |

## Conversation or Task access is denied

A `404` can mean that a conversation or Task is not visible to the caller; it does not prove it was
deleted. Check the selected Environment, the caller's policy on the Agent, and the
[conversation and Task permission matrix](./security-model.md#conversation-and-task-permissions).
No Agent policy opens another person's conversation. A holder of `user` sees only the Tasks they
asked for, and Tasks of requester-enabled Agents are visible only to their requesters and
Organization admins.

For a visible Task, `agent_task_cancel_forbidden` means the caller is neither a requester nor a
holder of `operator`, `editor` or `owner` on the Agent. `agent_task_continue_forbidden` means the
caller is not a requester; being an Organization admin does not override that rule. Ask the
requester to continue the Task. Runtime chat and A2A routes also apply their session-owner check,
so platform cancellation permission does not itself grant direct runtime access.

A change to the Agent that your policies do not allow, such as editing its configuration with
`operator`, answers `403` `missing_action` with the `required_action` (here `agents.update`) and
the `granting_policies` that include it: ask an owner for one of them, or ask an editor to make the
change. Giving a policy on the Agent's release answers `400` `sharing_managed_by_owner`; give it on
the Agent. An Agent's own runtime needs no policy on its own Agent to record the Tasks it is sent,
so do not give its workload one for that. See [Agent policies](./security-model.md#agent-policies).

## Local provider hydration is rejected

Check the signed-in user, selected provider/model, configured credential, and Environment:

- If the Environment is ambiguous, set `TAU_LOCAL_ORGANIZATION_ENVIRONMENT_UID` to an Environment
  you can access.
- `Configured provider name is ambiguous.` means the explicit `TAU_LOCAL_CUSTOM_ID` matches
  multiple accessible records and none of them is yours; your own record of that name is always
  selected first. For an Organization admin, every member's record in the
  Environment is accessible. Choose a uniquely named record in the intended Environment; ask
  its owner to resolve duplicate names when necessary.
- `Selected configured provider is not available in this Environment.` means that selection is
  missing or inaccessible. Check its name and Environment, and that the signed-in user holds a
  policy on it, directly or through a Team; an Organization admin needs none.
- `model_provider_credential_unavailable` means the selected credential is unusable. Check its
  status and ask someone who holds `editor` or `owner` on it, such as its person, to reconnect or
  replace it, then explicitly select an available record.
  When the error detail names an Environment, that is the Environment whose credential was
  selected. Without `TAU_LOCAL_ORGANIZATION_ENVIRONMENT_UID`, it is your active Environment,
  which can change between runs. Set that variable to pin the intended Environment, or reconnect
  the provider in the named one.
- Reconnecting or revoking a credential on which you hold only `user` answers `403`
  `missing_action` with `required_action` `model-provider-credentials.update` or
  `model-provider-credentials.revoke` and the `granting_policies` that include it. Ask an owner for
  `editor`, or ask an editor to do it.
- `409` `provider_control_selection_invalid` with `The selected model is not published for this
  provider.` or `The selected thinking level is not supported by this model.` means the selected
  credential does not offer that model or level. For `openai-codex`, the models are the ones your
  own ChatGPT plan lists for that credential, with each model's own thinking levels. The platform
  reads them when you sign in and again each time it renews the sign-in; until it has read them
  once, it offers its own published Codex list. The platform's model-provider list shows each
  Codex credential's models and when they were last read. Select a model and level it lists, or
  sign in again after OpenAI adds a model to your plan. OpenAI's `ultra` level is not offered.
- If selection is correct, check that the deployed platform supports authenticated local provider
  use and that the provider publishes the selected model.

A resumed session retains its recorded selection; changing process defaults alone does not replace
it. Change the selection on an idle session or start a new session. The SDK never falls back to an
environment provider API key or silently swaps a revoked credential for another. See
[named providers and policies](../guides/project-configuration.md#named-providers-and-policies).

## A provider is not in this runtime's Tau catalog

The platform can publish a provider that the runtime's Tau release does not know, such as Meta
(`meta`). The runtime builds such a provider from the platform's catalog from ms-tau-sdk 2.0.27.

- A runtime on ms-tau-sdk 2.0.26 or earlier refuses it with `A provider absent from Tau's built-in
  catalog requires an organization_custom credential`. Update the Agent's runtime to 2.0.27 or
  later; until then, select another provider. Providers that Tau knows are not affected.
- From 2.0.27, `Provider <name> is not in this runtime's Tau catalog, and the platform sent neither
  an organization_custom credential nor its catalog definition` means the platform the runtime
  talks to does not offer that provider yet. Select another provider there.

## A model is not in this runtime's Tau catalog

The platform, or a custom hydrate endpoint, can offer a model that the runtime's Tau release does
not list for a provider it knows, such as a Codex model newer than the pinned tau-ai release. From
ms-tau-sdk 2.0.32 the runtime runs it from the hydrated provider control, on the provider's own
transport and address, with the inputs and thinking levels the provider control projects
([ADR 0029](../adrs/0029-models-tau-does-not-list-run-from-the-provider-control.md)). The load
logs `providers.model_outside_tau_catalog` with the provider and the model.

- A runtime on 2.0.31 or earlier refuses it with `Model is not configured for provider <name>:
  <model>`. Update the Agent's runtime to 2.0.32 or later; until then, select a model the release
  lists.
- The projected thinking levels reach the provider as they are. A level the provider rejects fails
  the turn with the provider's error, not the load; the platform or the endpoint should project
  the levels the model accepts.
- The context window is what the provider discovers. The Codex transport discovers it from the
  account's own model list; the other transports run at Tau's default of 128,000 tokens.

## A hosted session fails to load over the model relay

From ms-tau-sdk 3.0.0 a hosted runtime calls models only through a relay
([ADR 0030](../adrs/0030-hosted-model-calls-go-through-a-relay.md),
[model calls of a hosted session](./runtime-contract.md#model-calls-of-a-hosted-session)). Local
mode is not affected.

| What you see | Cause and fix |
| --- | --- |
| A 2.x hosted runtime's bootstrap fails with `tau_runtime_version_unsupported` and a field error on `supported_model_relay_versions`, or its hydration with `409` `provider_control_contract_unsupported` | The platform serves the relay and refuses runtimes that do not announce it. Upgrade the Agent's runtime to 3.0.0. |
| Hydration answers `409` `model_provider_credential_unavailable` with "The model relay is not deployed" or "The model relay has no address" | The platform has no relay address, so no hosted session can call a model. Nothing in the Agent fixes it, and declaring `MODEL_RELAY_BASE_URL` in the Agent's workflow does nothing: that is a setting of the platform's backend. Report it to the platform. A current platform backend serves the relay on its own address when the setting is empty. |
| `Backend answered no relay_definition for <provider>: a hosted session calls models only through the model relay` | A 3.0.0 runtime talks to a platform that does not relay yet. Keep the runtime on 2.x until the platform serves the relay. |
| `The provider credential hydrate endpoint answered no relay_definition for <provider>` | The application's own hydrate endpoint still answers the secret. Serve `ms_tau_sdk.model_relay` and answer a pass and `relay_definition`, or keep the runtime on 2.x. |
| `... answered a relayed credential for <provider> with base_url or headers` | A relayed entry carries the provider's address or headers, which belong to the relay. Remove them from the answer. |
| `... answered a relayed openai-codex credential without account_id` | A pass is not a token, so the account id cannot be read from it. Answer `account_id` beside the pass. |
| `Model relay definition base_url targets a prohibited host` or `... invalid base_url` | The relay address is `localhost`, a metadata host, a link-local address, or not a plain `http`/`https` URL. Answer an address the runtime reaches on the network. |
| A hosted turn fails with a provider `401` "No Main Sequence caller", or the application's logs show its request identity refusing calls to its relay | A 3.0.0 runtime sends only the pass to a relay, and request identity refuses it ([#142](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/142)). Upgrade the runtime to 3.0.1, which sends the release's token as on the hydrate call. |
| `The provider credential hydrate release answered a relay_definition that is not under its own address` | The hydrate release answered a relay on another host, port, scheme or path. Serve the relay from the same release and answer its address under the release's RPC URL, for example `<rpc url>/model-relay`. |
| `The model relay is not under the provider credential hydrate release's address` | The platform now gives the release another RPC URL than the one the session loaded with. Start a new session. |
| `Credential refresh changed the model relay` | A refresh answered another relay address than the session loaded with. Answer the same address for the whole run. |
| A turn fails with a provider `403` whose `detail` names the session pass or the credential | The relay refused the call: the run no longer holds the session, the owner lost access to the credential, or the path is not one the provider's transport uses. It is not retried. Start a new turn; if it repeats, check the session owner's access to the provider. |
| `Sign-in credential names an address that is not its provider's` in local mode | A GitHub Copilot token names an address (`proxy-ep`) outside `githubcopilot.com`. Sign in again; if GitHub issued the token for another Copilot host, such as a GitHub Enterprise one, report it: that host is not supported yet. |
| A turn fails with a provider `502` | The relay could not reach the provider. Tau retries it like any `5xx`. |
| A local session fails with `... answered relay_definition for <provider> to a runtime that does not call models through the model relay` | A local hydrate endpoint answered a relayed entry. In local mode it must answer the real credential. |

## Reset or inspect local conversations

Health reports the workspace digest. Local state lives under
`~/.tau/mainsequence/<workspace-hash>/runtime.sqlite3` unless `TAU_LOCAL_STATE_ROOT` is set. Stop
all `ms-tau` processes for that workspace before moving or deleting its workspace-hash directory.
Removing local state cannot remove a platform AgentSession because local state is never attached
to one.

## A local chat keeps running after a reload or returns `session_busy`

A local `/api/chat` turn runs to its end even when the page that started it reloads or closes. Its
session shows `working: true` in `GET /api/local/v1/chat-sessions`, and its history returns the
running turn in `inProgressMessage`. While it runs, `POST /api/chat` for the same session returns
409 `session_busy`: wait for `working` to clear, or stop the turn with
`POST /api/chat/session/cancel`. A session a stopped process left mid-turn stops reporting
`working` when its lease expires.

## Inspect local operational logs

Local-mode structured events are appended to
`~/.tau/mainsequence/<workspace-hash>/logs/tau.jsonl`, beside the workspace's SQLite state. Use
`TAU_LOCAL_STATE_ROOT` to relocate the parent of both. Each line is a JSON event; rotated backups
are kept in the same `logs` directory. If the log file cannot be opened, local startup fails with
the path instead of silently discarding durable diagnostics. The file excludes raw exception
messages and known secret-bearing fields, but project extensions must also avoid logging their
own sensitive content. Do not commit or upload the local state directory.

For an OpenAI-compatible provider failure, inspect the human-readable incident in Tau Board before
the raw JSON. The incident shows the concrete HTTPX type, transport phase, attempts, total provider
duration, failure UID, and bounded traceback frames when the SDK could observe them. A diagnostic
that explicitly says the dependency did not expose its cause must not be guessed into a timeout.
`ms-tau-sdk` temporarily restores the missing Tau 0.4.2 terminal diagnostic under ADR 0016; the
patch never records credentials, headers, prompts, response bodies, or Python locals.

## Tau runtime state cannot be written

Both modes keep durable Tau runtime state — built-in extension state, provider credentials, project
trust, agent-call diagnostics — under `MAINSEQUENCE_TAU_STATE_ROOT/<workspace-hash>`, defaulting to
`$XDG_STATE_HOME/ms-tau-sdk` or `~/.local/state/ms-tau-sdk`. A container with a read-only root
filesystem or no writable home fails there. Point `MAINSEQUENCE_TAU_STATE_ROOT` at a writable
volume. Never point it inside the installed package: `ms_tau_sdk/resources/` is a read-only input
that lives in site-packages.

## Local A2A returns a capability error

Public `/api/a2a` Message and Task routes are supported in local mode. A capability error is valid
only for `/internal/a2a` backend delivery hooks, platform discovery of
the unregistered local process, push notifications, or `resume_caller`. For local Task completion,
use polling. Incoming local calls do not need managed-gateway `X-Caller-*` headers. If a public
Message or Task route returns this error, the running SDK is stale.

## A direct Message answers 504 `DEADLINE_EXCEEDED`

The Agent did not answer the Message within its time limit, and the runtime stopped the turn. The
`ErrorInfo` with reason `MESSAGE_RESPONSE_LIMIT_EXCEEDED` names the limit that expired in
`metadata.limitSeconds`: the platform gives a direct Message 90 seconds, and
`MAINSEQUENCE_TAU_TURN_TIMEOUT_SECONDS` ends it earlier when it is shorter. See the
[runtime contract](./runtime-contract.md#direct-message-time-limit).

No client or runtime setting extends the platform's limit. Send work that may take longer in Task
mode (`configuration.responseKind: "task"`, or `response_kind: "task"` with `a2a.send_message`)
and follow the Task. Do not send the same Message again to wait longer: the stopped turn's tool
calls are not rolled back, so a new Message runs the work again.

## A Task-mode send answers 500 `ACCEPTED_TASK_STATE_UNAVAILABLE`

The runtime accepted the Task but could not return its state. The Task exists and may already
run; the `ErrorInfo` names it in `metadata.taskId`. Read it with GetTask
(`GET /api/a2a/v1/tasks/{taskId}`) instead of sending the Message again. The runtime log
`a2a.task.answer_failed` gives the Task and the error type; `BackendError` means the platform
answered something the runtime could not read. See the
[runtime contract](./runtime-contract.md#task-terminalization-and-failure).

## An A2A Task remains submitted or working

Check `a2a_task_recovery` and `a2a_task_policy` in `/health`, then inspect the Task in Tau Board.
Local mode scans for recovery at startup and on the configured interval. A submitted Task is
rescheduled from its durable requester Message; repeated safe-start failures eventually produce
`failed` with `recovery_exhausted`. A working Task is not stale while its owner still holds a live
session lease. After ownership and the stale interval expire, an uncheckpointed attempt becomes
`failed` with `ambiguous_execution_outcome` so project or MCP side effects are not duplicated.

In managed mode, dispatch, lease expiry, retry, and exhausted-recovery terminalization belong to
the Main Sequence backend. `task_terminalization_unknown` means TAU observed execution failure but
could not prove that its terminal settlement was stored. Retrieve or subscribe to the Task instead
of assuming either success or failure from the disconnected request.

## Task history, result, or execution looks wrong

First identify the missing ontology. Requester/responder communication belongs to `Task.history`;
agent output belongs to `artifacts`; model/tool activity belongs to the correlated Tau turn; and
mutation/replay evidence belongs to Task events and logs. Repeated `output_updated` events normally
mean revisions of one streaming Artifact, not repeated responses.

Use `historyLength=0` to prove a client is not requesting history, or a positive bound to inspect
the latest Message tail. Omission requests 100. Public payloads must use `ROLE_USER`/`ROLE_AGENT`;
local persistence uses `ROLE_REQUESTER`/`ROLE_RESPONDER`, and the platform stores `user`/`agent`,
which the SDK translates when it reads them. A legacy `{code, message}` status object,
object-valued `extensions`, or mismatched Task/context ID is rejected by design.

In Tau Board, compare the attempt's turn UID and half-open entry interval with Execution. A pending
resolution after lease loss means Task recovery must commit or abandon the reservation before a
replacement runtime can load the Session. Do not clear SQLite lease/turn fields manually: that can
detach entries from their Task or hide an ambiguous external side effect.

## An MCP tool fails only in local mode

Main Sequence MCP remains connected with user JWT authentication, and local calls carry no session
proof or delegation. A tool that needs a real caller AgentSession, such as an A2A send, may return
a typed server-side capability/authorization failure. Other MCP tools and resources remain live and
may mutate real platform resources.

## A project extension fails

Extension diagnostics include a project-relative path, extension name, severity, safe error type,
and effective catalog counts. Reproduce in the project's locked environment. The project owns the
extension and its optional dependencies; the SDK does not install or repair them dynamically. For a
hosted runtime, every package an extension imports must be in the committed `requirements.txt`; see
[hosted Agents](../getting-started/quickstart.md#hosted-agents).

## A session fails to load with a selection error

An Agent whose declaration has `runtime_resources` fails its session load, before any model call,
when the selection does not match the branch. The error names the problem:

| Message starts with | Fix |
| --- | --- |
| `Session bootstrap runtime_resources` | Correct `runtime_resources` in the workflow file; the message names the field. |
| `Selected system prompt ... does not exist`, `is not a file`, `is not UTF-8` | Commit the prompt file at that path as UTF-8 Markdown. |
| `Selected system prompt ... must not be a symbolic link` | Replace the link, or a linked folder on its path, with the real file. |
| `Selected skills did not load` | Use the skill's folder name, and check its `SKILL.md` frontmatter loads. |
| `Selected extension ... does not exist` or `is not an extension Tau discovers` | Name an entry directly under `.tau/extensions/`: a `.py` file, or a folder with `extension.py` or a `[tool.tau]` manifest. |
| `Selected extensions did not load` or `failed to load` | Fix the extension's import error; its diagnostics are in the load logs. |

The load log `runtime.project_resources.load.completed` shows what the Agent selected. See
[several Agents from one repository](../guides/multiple-agents-one-repository.md#how-the-selection-reaches-the-session).

## Health is ready but no Main Sequence tools appear

Check `mcp_tool_count`, `mcp_resource_count`, and startup dependency settings. Disabling startup
dependencies is intended for isolated tests; normal authenticated startup connects MCP before
readiness.

## A durable turn conflicts or loses its lease

The SDK fails closed on sequence, lease, or provider-evidence conflicts. Use the session and turn
identifiers from structured logs; do not retry with stale local state or modify backend records from
the project process.

A renewal the platform cannot answer (a 5xx, a timeout or no connection) does not lose the lease.
The runtime logs `runtime.lease.renewal_failed`, keeps the lease and renews it again at the next
interval, until the lease would have expired. A refused renewal loses the lease at once. That
includes the 409 that follows a model change, which deletes the lease so the session reloads on its
new model. The runtime that lost the lease is closed before its replacement loads.
