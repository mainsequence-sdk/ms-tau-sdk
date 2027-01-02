# Changelog

## 3.0.13 — 2027-01-02

- **The Agent's log lines have a versioned contract.** Every `agent.*` lifecycle line now carries
  `event_schema_version`, which is `1`. The new
  [Agent telemetry contract](docs/reference/agent-telemetry.md) defines each event and field, how
  the lines relate, what the times and token counts measure and leave out, which fields are safe
  for monitoring, and which changes need a new version. It has example events for a direct chat, a
  dispatched Task, several model calls, a model retry, a failed tool, handoffs and a cancellation,
  and the test suite holds real turns to it
  ([#165](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/165)).
- **Work sent to another Agent is logged as a handoff.** Each `a2a.send_message` call now writes
  `agent.handoff.started` and then `agent.handoff.completed` or `.failed`, beside its tool call's
  lines, and a turn's `handoffs` counts them. It was always 0. The lines name both Agents and both
  sessions, and the Task if there is one, and an id that is not known is null. A send the platform
  refuses is a failed handoff with the platform's `error_code`. One whose answer was lost says
  `handoff_outcome: "unknown"`, because the work may have arrived. The handoff's span is a child of
  the tool call's, and the send's request to the platform now names it as its parent
  ([#166](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/166)).
- **Corrected: Tau works out some token counts.** The 3.0.12 documentation said that no count is
  worked out from the others. The SDK works none out, but Tau subtracts cache reads and writes from
  the input for some providers and adds up the total for some. The numbers did not change.

## 3.0.12 — 2026-12-31

- **Tickets are assigned, and their attached records open through the ticket.** The platform's
  ticket tools gain `mainsequence__ticket_assign`, `mainsequence__ticket_attachment_get_record`
  and `mainsequence__ticket_attachment_get_logs`; `mainsequence__ticket_list` filters by
  `opened_by_me`, `assigned_to_me`, `unassigned`, `side`, `organization_uid` and `search`; and a
  ticket result says who it is assigned to and who resolved or closed it. An Organization's admins
  choose who handles its tickets with the Ticket handler policy on the Organization, which an
  Agent's workload can hold. [Tickets from an Agent](docs/guides/tickets.md#who-handles-a-ticket)
  and the Security and access guide say what a handler can do and see.

  **Not changed:** no runtime code changed; the tools and fields come from the platform's catalog.
- **Two calls to the same tool are no longer reported as attempts of one call.** `agent.tool.*` lines
  lose `tool_attempt`, which counted calls by tool name: a call that followed another call's failure
  was numbered as its retry. Tau's events carry nothing that says a call repeats an earlier one, so
  the lines no longer claim it. `tool_call_uid` tells calls apart, and `retryable` is unchanged
  ([#164](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/164)).
- **A tool call that Tau reports as failed is logged as failed.** Tau marks a failed call only with
  `isError`, which the lifecycle log did not read, so a tool that raised was logged as
  `agent.tool.completed` with `outcome: "success"`. It is now `agent.tool.failed` with
  `tool_error_type: "ToolError"`, so failure counts and alerts built on these lines will rise. An
  MCP tool that answers with an error result is still logged as completed: Tau does not mark that
  call as failed ([#161](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/161)).
- **Each model call reports its own time to first output.** `model_first_token_ms` repeated the turn's
  first call on every later call. It is now measured for each call, from Tau's own timing of the
  request when the reply carries it, and counts thinking and tool calls as output as well as text.
  It is also on `agent.model.failed`, and is null for a call that produced no output. The turn's
  `first_token_ms` is unchanged
  ([#162](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/162)).
- **A turn's token usage is the sum of its model calls.** `agent.turn.*` and `agent.run.*` lines
  carried the last call's counts, so a turn that used a tool was undercounted. Cache reads
  (`cached_input_tokens`), reasoning tokens and the provider's `total_tokens`, which were dropped
  from Tau's replies, are now on every line that carries usage, with the new `cache_write_tokens`,
  and `agent.model.failed` carries what a failed call reported. Usage and cost worked out from the
  turn lines will rise to the real number
  ([#163](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/163)).

## 3.0.11 — 2026-12-27

- **The application answers the platform's deployment health path itself.** Until now only the
  platform launcher, which wrapped a hosted application from outside, answered
  `GET /ms-health-deployment`. The launcher is going away, so `create_app()` now installs that
  answer from the new `mainsequence-runtime` library, a run-time dependency from
  `0.1.0` ([ADR 0033](docs/adrs/0033-deployment-health-from-the-shared-runtime-library.md)).
  It answers `200 {"status":"ready"}` once the lifespan startup has completed and the Tau readiness
  predicate, the one `/ready` uses, is true within three seconds, `503 {"status":"not_ready"}`
  otherwise, and `405` with `Allow: GET` to other methods, with `Cache-Control: no-store`. The
  answer sits outside every middleware of the application, request identity and middlewares added
  after `create_app()` returns included, and is not a route. An application that declares the
  path itself is refused when it starts serving.

  **Not changed:** the request log, CORS, request identity and its declaration, sign-in, `/health`,
  `/ready`, `/version` and `register_deployment_readiness_hook()`. The SDK still neither depends on
  nor imports the `mainsequence` package. An application the launcher still serves keeps working:
  the launcher answers the path before the application, and can still add its middlewares.

  Tested through `create_app()` with the lifespan run as a server runs it, and with a stand-in for
  the launcher.
- **Documents name the platform backend by its role.** Decision records, the settings reference,
  code comments, docstrings and test names say "the platform backend" instead of an internal
  name. No setting, message or behaviour changed.

## 3.0.10 — 2026-12-22

- **Ticket results name their authors.** A ticket, its comments, attached records and files carry
  `created_by_user_name` and `created_by_agent_name` (`attached_by_…`, `uploaded_by_…`) next to the
  UIDs. People are named to everyone who can read the ticket; an Agent only to readers who may see
  it. [Tickets from an Agent](docs/guides/tickets.md#who-wrote-what) and the Security and access
  guide say who sees which name.

  **Not changed:** no runtime code changed; the fields come from the platform's ticket tools.

## 3.0.9 — 2026-12-18

- **Agents can open tickets.** The platform's ticket tools reach a hosted Agent like every other
  platform tool, as `mainsequence__ticket_create`, `mainsequence__ticket_get`,
  `mainsequence__ticket_comment_create`, `mainsequence__ticket_attachment_create` and the rest. A
  ticket is a problem written down in the Agent's Environment, for the Organization or for Main
  Sequence support. The new guide [Tickets from an Agent](docs/guides/tickets.md) says who owns a
  ticket the Agent opens, when its session is attached, what support sees and how files are
  uploaded, and the Security and access guide says the same in short.

  **Not changed:** no runtime code changed; the tools come from the platform's catalog.

## 3.0.8 — 2026-12-01

- **Local mode starts without `TAU_LOCAL_PROVIDER` and `TAU_LOCAL_MODEL`.** Since a session's model
  can be selected with `PUT /api/chat/session-model`, the pair only names the model a new session
  starts on, but startup still refused to run without it. An application that selects the model
  of every session had to configure one it never used. The pair is now optional (ADR 0005, amended
  2026-12-01):
  - Without it, readiness hydrates nothing and `/health` reports `provider_control_ready: null`.
    `GET /api/chat/session-model` for a new session reports a `null` provider and model. A turn on
    a session with no model selected fails with "No model is selected for this session": a chat
    stream ends with that error, and a direct A2A Message is answered `409 backend_conflict`.
    Selecting a model makes the session run.
  - Half a pair still stops startup, and so do `TAU_LOCAL_THINKING` and `TAU_LOCAL_CUSTOM_ID`
    without the pair, since they qualify the model it names.
  - A session's credential refresh no longer reads the configured model, which it never used.
  - Tau Board shows "No model selected" instead of `null / null`.

  **Not changed:** with the pair set, nothing changes. Hosted Agents are unaffected.

  Tested with chat and A2A turns against a stand-in platform and provider.

## 3.0.7 — 2026-11-27

- **An application call right after a redeploy waits instead of failing.** For a few seconds
  after a deployment that creates a new revision, the platform answers an access request with
  `unavailable` and `retry_after_ms`, while it records which revision it would start. Tau waited
  only while the answer was `waking`, so a declared application's tool call, or the provider
  credential hydrate release, failed at once with `failure: access_unavailable`, although asking
  again two seconds later would have succeeded. Now any answer without access that carries
  `retry_after_ms` is asked again after that delay, whatever its state, within
  `TAU_MCP_APPLICATION_READY_TIMEOUT_SECONDS`, the turn deadline and cancellation. `waking`
  without a hint is still asked again after two seconds; any other answer without one still fails
  at once. This is the platform's rule, which mainsequence-sdk 9.0.46 also follows
  ([#152](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/152)).

  The `runtime.application_access.waiting` log and the `readiness_timeout`, `not_ready` and
  `cold_start_timeout` details name the state the platform answered instead of a fixed `waking`.
  For a state other than `waking`, the model reads that the application was not ready rather
  than starting.

  **Not changed:** a platform ask that fails is not made again.

  Tested with stand-ins for the platform's answers.
- **`platform_client().call_release` waits for an application that is starting.** It asked the
  platform for access once and raised `ApplicationWakingError` when the answer asked to be asked
  again. So a project tool's call to an application that had scaled to zero failed while the
  application started, and so did a call right after a redeploy, while an application tool call
  waited. Now `call_release` waits the same way: it asks again after `retry_after_ms`, whatever
  the state, or after two seconds for `waking` without one, within
  `TAU_MCP_APPLICATION_READY_TIMEOUT_SECONDS` and the turn deadline. Cancelling the call ends the
  wait.
  - An expired wait raises `ApplicationReadinessTimeoutError`, a `BackendError`, with
    `timeout_seconds` and the `runtime_access_state` last answered. An answer with neither access
    nor a hint still raises `BackendError` at once.
  - A delegated call asks with the delegation it started with. When its turn ends, the wait ends
    with the same `PermissionError` as a refused delegation, and never goes on as the Agent's own.
  - The new token after a `401` is obtained the same way, still once.
  - The wait logs `runtime.release_call.waiting` and `runtime.release_call.ready`.

  This is what mainsequence-sdk's `ResourceRelease.request` does (its ADR 0041). Tested with
  stand-ins for the platform's answers, and through a hosted turn whose project tool calls an
  application that answers `waking` twice before it is ready.
- **A local Agent can use the project's own API, the way a hosted Agent uses the deployed one.**
  Local mode resolves no declared application, so a local Agent had no way to reach a local API's
  MCP tools and published skills. With `TAU_EXCLUDE_BASE_TOOLS` and `TAU_EXCLUDE_MAINSEQUENCE_MCP`
  set, it had no tools for the project's work at all. Now `TAU_LOCAL_MCP_APPLICATIONS` names
  applications of the developer's own at loopback origins, as a JSON object such as
  `{"alpaca": "http://127.0.0.1:8000"}`
  ([#102](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/102),
  [ADR 0032](docs/adrs/0032-local-applications-in-local-mode.md)):
  - each gets the four tools a declared application gets, under the same names, with the same
    protocol negotiation, skill digest checks, time limits and failure words, and neither
    exclusion removes them;
  - names follow the hosted rules, origins must be loopback, and the setting outside local mode
    fails startup;
  - a call carries the developer's own Main Sequence access token from local mode's sign-in,
    renewed once on `401`, and no `X-MainSequence-*` header, delegation or lease;
  - nothing asks the platform for a local application, no deployed release is called in its
    place, and an application that is not running reports that it could not be reached;
  - startup logs `local.mcp_applications.token_sent`, naming each application and its origin,
    because any program listening there receives the token, and `/health` lists the names in
    `local_mcp_applications`.

  The `tau_local_development` skill tells a coding agent that sets the variable to tell the user
  where their token goes. See [local applications](docs/reference/settings.md#local-applications).

  Tested against a real MCP 2.x server on `127.0.0.1` that admits only a Bearer token, as
  mainsequence-sdk's local request identity does. Not tried against a consuming project's API.

## 3.0.6 — 2026-11-27

- **A session whose model changed runs the new model.** Tau resumes a session on the model its
  history last recorded, and nothing recorded a change made since. So after a model change, a
  session with history asked its new provider for the old model:
  - across providers the turn failed, for example with `meta request failed with status 404 for
    model gpt-5.6-luna`;
  - within a provider it kept running the old model while the session reported the new one.

  This held for a hosted session changed through the platform and for a local one changed with
  `PUT /api/chat/session-model`. Now every load names the session's selected model to Tau, which
  records the change in the session's history before the first turn. The loaded session's
  thinking level is likewise the selected one, not the history's, so
  `GET /api/chat/session-model` no longer reports the old level; model calls were already built at
  the selected level ([#149](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/149)).
- **A runtime that lost its lease is closed before it is replaced.** A model change deletes the
  session's lease. When the lease renewal found it gone, the next turn loaded a new runtime
  without closing the old one's Tau session and model provider. Now the old runtime is evicted
  first, as it already was when a turn's start found the lease gone.

  Tested with local turns on real providers through the development platform, `openai-codex`
  then `meta`, and with stand-in providers that record the model they are asked for. Not tried in
  a hosted Agent, which needs this release.
- **A platform that cannot answer for a moment no longer costs a session its lease.** A lease
  renewal that failed with a 5xx, a timeout or no connection marked the lease lost, and cancelled
  any running turn, although the platform still held the lease for this runtime. The next load
  was then refused with 409 until that lease expired: on 2026-11-27 a platform restart turned
  three failed renewals into a minute of refused turns. Now the runtime logs
  `runtime.lease.renewal_failed`, keeps the lease and renews it again at the next interval, until
  it would have expired. A refused renewal, such as the 409 after a model change, still loses it
  at once. See [troubleshooting](docs/reference/troubleshooting.md#a-durable-turn-conflicts-or-loses-its-lease).

  Tested with stand-ins for the platform's renewal answers.
- **Only a model's reply is logged as a model call.** Tau announces the prompt, steering messages
  and tool results with the same events as a reply, and the runtime counted each one as a model
  call. So every turn had an `agent.model.started` and `.completed` pair of a fraction of a
  millisecond for its prompt, one more for each tool result, and `model_calls` counted them all
  ([#150](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/150)).

  **Not changed:** a model stream that ends before its terminal event, such as `response.completed`,
  is still recorded as a normal `stop`, with the text that arrived and zero usage. Tau's providers
  report it that way ([huggingface/tau#818](https://github.com/huggingface/tau/issues/818)).

  Tested with stand-ins for Tau's events.

## 3.0.5 — 2026-11-27

- **A hosted request is one hop in its trace, not two.** The platform's launcher, which serves a
  hosted Agent, writes its own `http.request.*` line for each request. In 3.0.4 the runtime's
  request span took the same parent as the launcher's, so the trace showed an empty launcher span
  beside the runtime's. Now the runtime's request span is the launcher's child, in its trace, when
  the launcher records its span for the application. The runtime keeps its own span and line.
  Under any other ASGI server, in local mode included, nothing changes. Request headers other than
  `traceparent` never name a parent.
- **Each `dependency.call.*` line names what the span called.** The lines gain `dependency_type`
  and `dependency_name`:
  - platform calls: `api` / `mainsequence_backend`;
  - application calls through `platform_client()`, and a hydrate release: `release` / the
    release's uid;
  - a local hydrate address: `api` / `local_provider_credential_hydrate_address`.

  The other fields are unchanged. Hydrate endpoint calls and Tau's provider-failure line now also
  get their own span id, so they no longer carry the id of the span they are logged in. No line is
  added and none removed ([ADR 0031](docs/adrs/0031-the-agents-hops-in-a-platform-trace.md),
  amendment of 2026-11-27).
- **Corrected:** the 3.0.4 notes and docs said provider credential hydration carries no
  `traceparent` or `baggage`. That is true of a custom hydrate endpoint (ADR 0027). Hydration by
  the platform itself is a platform call and carries both, as it did before 3.0.4.

  Tested with a stand-in for the launcher in front of the runtime; not tried behind the
  platform's launcher or against the platform's trace view.

## 3.0.4 — 2026-11-26

- **The Agent's hops are spans of the caller's trace.** A trace is the set of runtime log lines
  that share one W3C trace id, and each lifecycle's terminal line is its span
  ([ADR 0031](docs/adrs/0031-the-agents-hops-in-a-platform-trace.md)). The runtime used to forward
  the caller's `traceparent` unchanged and give a run, its turn and its model and tool calls the
  request's `span_id`, so a trace showed the Agent as one hop. Now:
  - **The request's span is the current span.** The calls made for a request name the runtime's
    own request span as their parent, and the request's `traceparent` is only that span's recorded
    `parent_span_id`. A request without a `traceparent` starts a trace that is sent on with the
    sampled flag `01`, and its `http.request.*` line says `trace_sampled: true`.
  - **Each lifecycle is its own span.** The run, the turn, each model call attempt, each tool call,
    each handoff and each platform or application call attempt gets its own `span_id`, with the
    enclosing span as its `parent_span_id`. A tool's Main Sequence MCP calls, A2A sends included,
    name the tool call's span, and each platform call names its own. A Task attempt and other
    detached work stay in the span that started them, since they write no terminal line of their
    own: a dispatched Task's run is a child of the dispatch request.
  - `agent.model.completed` and `.failed` also carry `duration_ms`, equal to `model_duration_ms`.
  - **Nothing else changes.** No log line is added, every uid and everything persisted is
    unchanged, and there is still no exporter, `TracerProvider` or setting. Model providers, the
    model relay, provider credential hydration and lease renewals are still sent no `traceparent`
    or `baggage`.
  - **The `logging.googleapis.com/trace` fields are gone.** They were written only when
    `GOOGLE_CLOUD_PROJECT` was set and a line held an `otelTraceID`, which nothing set.

  See [Distributed tracing](docs/reference/runtime-contract.md#distributed-tracing). Tested with the
  runtime's own requests, turns and calls; not tried against the platform's trace view.

## 3.0.3 — 2026-11-20

- **Where the platform's model relay is.** The runtime contract, Security and access and
  troubleshooting pages, and the `tau_security_and_access` and `tau_local_development` skills, now
  say who chooses a hosted session's relay address. The platform answers its API's own address
  plus `/model-relay`, unless its operators name a relay workload with the backend setting
  `MODEL_RELAY_BASE_URL`, with a made-up example. Declaring that setting in an Agent's workflow or
  an application's environment does nothing; an application with its own hydrate endpoint names its
  own relay. Documentation only.

## 3.0.2 — 2026-11-16

- **A hosted Agent can name its hydrate release.** The setting that names the FastAPI release
  serving provider credential hydration (ADR 0027) was read only from
  `MAINSEQUENCE_TAU_PROVIDER_CREDENTIAL_HYDRATE_RELEASE_UID`. The platform reserves every
  `MAINSEQUENCE_` and `MAIN_SEQUENCE_` name for values it issues, and refuses a whole workflow file
  that declares one in `spec.env_vars`, so a hosted `harness_agent` could not be given the setting
  ([#144](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/144)). It is now
  `TAU_PROVIDER_CREDENTIAL_HYDRATE_RELEASE_UID`, beside `TAU_LOCAL_PROVIDER_CREDENTIAL_HYDRATE_URL`.
  The earlier name is still read when the new one is unset, so a local `.env` keeps working; the
  new name wins when both are set. Not tried against the platform's workflow validation.

## 3.0.1 — 2026-11-14

- **An application's own model relay can be reached from a hosted session.** In 3.0.0 a model
  call to the relay an application with its own hydrate endpoint serves carried only the session
  pass. The application's request identity refuses a call with no Main Sequence caller before any
  route runs, so the relay never ran and no hosted session of such an application could call a
  model ([#142](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/142)). Now the runtime calls
  that relay as it calls the hydrate endpoint: with the token the platform mints for the hydrate
  release in `Authorization`, renewed once on a `401`, after waking a release that may have scaled
  to zero. The pass moves to `X-Model-Relay-Pass`, with `X-Model-Relay-Pass-Place` naming where
  the transport put it, and `create_model_relay_router` reads it from there. `resolve_pass` runs
  after request identity, so it can check that `User.get_logged_user()` is the application's own
  Agent. The relay stays an ordinary route behind request identity, with no public route.
  - **The token goes only to the hydrate release.** A hosted hydrate answer whose
    `relay_definition.base_url` is not the release's RPC URL or below it is refused, and a model
    call to any other address is refused before it is sent. An application that answered a relay
    on another host must move it onto the hydrate release.
  - **The platform's relay is unchanged.**

  Tested against the SDK's relay component behind a stand-in for request identity, on the Responses,
  Anthropic, Google and Codex transports; nothing was tried against a deployed application. See
  the amendment to [ADR 0030](docs/adrs/0030-hosted-model-calls-go-through-a-relay.md), section 7.

## 3.0.0 — 2026-11-13

Breaking: 3.0.0 is a hard cut with no transition and no setting to turn it off. Read the upgrade
order below before raising a `<3` range.

- **A hosted session never receives a model-provider secret.** A hosted runtime used to receive
  the session owner's API key, or a sign-in's access token, and call the provider itself, so any
  code in the Agent's process could copy the secret and use it anywhere until it was rotated. Now
  it receives a session pass where the secret was, and the relay's address in a new
  `relay_definition.base_url` beside the credential. Every model call, on all six Tau transports,
  goes to the relay with the pass; the relay checks the pass, puts the real secret in and forwards
  the provider's own protocol, so streaming, tool calls, thinking, images, model discovery, retries,
  error handling, Organization custom providers and models Tau does not list work as before. The
  pass works only at that relay and only while the run holds the session
  ([ADR 0030](docs/adrs/0030-hosted-model-calls-go-through-a-relay.md)).
  - **The requests announce the relay.** A hosted runtime sends `supported_model_relay_versions:
    [1]` in its bootstrap and hydrate requests, and the platform refuses one that does not.
  - **A hosted answer without a relay is refused.** An entry without `relay_definition`, a relayed
    entry that carries `base_url` or `headers`, a relayed `openai-codex` entry without
    `account_id` (a pass is not a token, so it is never decoded), a relay address the
    custom-provider address checks refuse, and a refresh that moves the relay each fail the load
    with a configuration error that names the field and never a value. The runtime never falls
    back to calling the provider with what it received.
  - **Local mode is unchanged.** It announces nothing, runs on the real credential, and refuses a
    relayed answer.
  - **Applications with their own hydrate endpoint serve a relay.** A custom hydrate endpoint
    (ADR 0027) must answer hosted runtimes a pass and its own relay address too. The new
    `ms_tau_sdk.model_relay` is that relay as a FastAPI router: the application says who a pass
    belongs to and the provider, address and secret for that session, and the router does the
    rest exactly as the platform's relay does. `ms_tau_sdk.model_relay.contract` publishes the
    relay contract as cases that the SDK's router passes and any other relay can run. See the
    [public API](docs/reference/public-api.md#ms_tau_sdkmodel_relay).
  - **A `key` in a logged URL is redacted.** Google's transport sends its key, and now the pass, as
    a query parameter, and httpx's request line put it in the runtime's logs. The log sanitizer
    now replaces a `key` query value with `[REDACTED]`, for every logger.

- **Anthropic-protocol providers are called under `/v1`.** For `anthropic`, `minimax`,
  `minimax-cn`, `fireworks`, `vercel-ai-gateway` and GitHub Copilot's Claude models the runtime
  called `<address>/messages`, for example `https://api.anthropic.com/messages`, which no provider
  serves: Tau's catalog addresses for this protocol carry no `/v1`, Tau's own configuration
  appends it, and the SDK did not. Now the SDK appends `/v1` unless the address already ends in
  it, in local mode and through the relay, where the call is `<relay>/v1/messages`. Found by
  capturing the request; nothing was called against a provider.

- **Anthropic and GitHub Copilot sign-ins are sent as Tau sends them.** The SDK sent every
  sign-in other than `openai-codex` as if its token were an API key. Now, in local mode and
  through the relay:
  - an Anthropic sign-in goes as `Authorization: Bearer`, never `x-api-key`, with Tau's sign-in
    headers (`anthropic-beta: claude-code-20250219,oauth-2025-04-20`, `user-agent`, `x-app`) and
    the first system block Anthropic requires of a sign-in. An Anthropic API key is sent as
    before;
  - a GitHub Copilot sign-in carries Tau's Copilot headers on every call, and its Claude models
    go as a bearer token. In local mode the address is the one the Copilot token names
    (`proxy-ep`), and only a host under `githubcopilot.com` is accepted, because a saved sign-in
    can be shared and its token must not choose where a conversation goes; in a hosted session it is the relay's,
    nothing is read out of the pass, and the relay derives the account's address from the real
    token;
  - a refreshed sign-in is used from the next request, with its new token and address.

  Tau's one-hour prompt-cache retention for sign-ins is not carried over; requests keep the
  default retention. Checked against captured requests only: no call was made to Anthropic or
  GitHub, and no such sign-in is configured on the development platform.

  Upgrade order: the platform's relay first, then each application with its own hydrate endpoint
  ships its relay, then hosted runtimes upgrade to 3.0.0. A 2.x hosted runtime cannot start a
  session on a platform that relays, and a 3.0.0 hosted runtime cannot start one on a platform or
  endpoint that does not. Nothing here was tried against a deployed relay.

## 2.0.34 — 2026-11-13

- **A hydrated credential no longer moves a provider Tau knows.** For a provider in Tau's
  catalog, the runtime took the address from the hydrated credential's `base_url` and added its
  `headers` to every request, on all three transports, without the checks a custom provider's
  address passes. The hydrate contract (ADR 0027) gives an `api_key` or `oauth` credential no
  address or headers, so whatever a hydrate answer carried there decided where a session's model
  calls went, with the key and the conversation. Now those fields are ignored, not refused, so a
  credential that repeats the provider's default address still loads; the address and headers
  come from Tau's catalog. An `organization_custom` credential still sets its own, and its
  address now passes the custom-provider checks for a provider Tau knows too. Found by reading
  the code; no deployed hydrate source is known to rely on the override
  ([#138](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/138)).

## 2.0.33 — 2026-11-10

- **A call to an application that scaled to zero no longer spends its time limit on the start.**
  Tau kept an application's token for the turn and used it without asking the platform, so a
  call to an application that had since scaled to zero was held while it started and failed as a
  tool timeout. Now the kept token is used only while the application is known warm: it answered,
  or the platform reported it ready, within its idle window (60 seconds until the platform
  states the application's own in `scaling.idle_timeout_seconds`, or always when
  `scaling.min_instances` is at least 1). Otherwise Tau asks the platform again, which wakes the
  application, and waits under the readiness limit before MCP opens. The provider credential
  hydrate release follows the same rule and the same wait.
  - **The readiness limit follows the platform's expectation.** When
    `TAU_MCP_APPLICATION_READY_TIMEOUT_SECONDS` is not set, the limit is twice
    `scaling.expected_cold_start_seconds`, at least 30 seconds, and `300` seconds when the
    platform states none. The default was `120`. Set, the variable is the limit as before.
  - **A timeout during a start says so.** After a sent tool call times out, Tau asks the platform
    once; when the application is `waking` the result carries `failure: cold_start_timeout`,
    `phase: request` and `runtime_access_state: waking`, and the message says the call may or may
    not have run. It is never sent again.
  - **The time left travels with the call.** A tool call sends
    `Mainsequence-Request-Timeout-Ms`, and `message:send` reads it from its caller: the shorter
    of it and the platform's Message limit bounds the request.

  The contract is mainsequence-sdk's ADR 0041; see the amendment to
  [ADR 0022](docs/adrs/0022-mcp-application-tool-call-limits-and-failures.md). The platform does
  not return `scaling` yet as far as this SDK can tell, and nothing was tried against a deployed
  application.

## 2.0.32 — 2026-11-10

- **A model Tau does not list runs from the provider control.** A session on a model that the
  runtime's pinned tau-ai release does not list, of a provider it knows, used to fail its load
  with `Model is not configured for provider <provider>: <model>` after its credential and
  provider control had been hydrated, so every model a provider released waited for a tau-ai
  release and a pin bump; tau-ai 0.4.10 still lists no `gpt-6` Codex model. Now such a model runs
  on the provider's own Tau transport and address from the hydrated provider control, as a
  provider Tau does not know already does: with the projected inputs, within text and image, and
  the projected thinking levels, mapped at provider level. A projected transport other than the
  provider's, inputs outside text and image, or thinking levels on a non-reasoning model are still
  refused, and so is an image for a model whose projection lacks image input. A listed model is
  validated exactly as before, with Tau's metadata. The load logs
  `providers.model_outside_tau_catalog` once, without credential values. See
  [ADR 0029](docs/adrs/0029-models-tau-does-not-list-run-from-the-provider-control.md).

## 2.0.31 — 2026-11-10

- **A local session changes model without hydrating the model it leaves.** Selecting a model for a
  session that is not loaded (`PUT /api/chat/session-model`) used to load it on its previous
  selection first, which for a new session is `TAU_LOCAL_PROVIDER`'s, and hydrate that. A custom
  hydrate endpoint that had recorded the session on the new model refused it, so the change
  failed. Now an unloaded session is created or switched on the requested selection and loaded
  once, so only that selection is hydrated, with or without a custom endpoint. A refused
  selection restores the previous one without hydrating it, deletes a session created for the
  change, and answers the refusal. A loaded session still switches only while idle.

## 2.0.30 — 2026-11-10

- **Provider credentials can come from an application's own hydrate endpoint.** An application
  that serves people the platform does not know, and keeps their model credentials itself, can
  serve the platform backend's hydrate contract, and the runtime then hydrates every session's
  credential from it and none from the platform.
  `MAINSEQUENCE_TAU_PROVIDER_CREDENTIAL_HYDRATE_RELEASE_UID` names a FastAPI release, in hosted and
  in local mode: the runtime obtains a short-lived token for it through `resolve-runtime-access`,
  with its own credential and no delegation, and posts the platform backend's body to
  `{rpc_url}/api/v1/model-provider-credentials/hydrate/` with that token alone. In local mode,
  `TAU_LOCAL_PROVIDER_CREDENTIAL_HYDRATE_URL` may instead name the developer's own service on a
  loopback origin, which receives no credential of any kind. In local mode with either, every
  hydration names its session in `agent_session_uid`, readiness hydrates nothing, and a session
  hydrates from the endpoint when it loads or its model is selected, before its first turn. A
  hosted session still bootstraps from the platform, whose credential is dropped unread. The
  runtime checks the answer's shape, its provider control against the session's and that its
  credential `uid` stays the same across refreshes; a `409` reports its `error_code` and truncated
  `error_detail`. `/health` reports `provider_credential_source`. Unset, every request is
  unchanged. See
  [custom hydrate endpoints](docs/reference/settings.md#custom-provider-credential-hydrate-endpoints)
  and [ADR 0027](docs/adrs/0027-custom-provider-credential-hydrate-endpoints.md).

- **Sessions may name the person they serve, and applications learn which session a tool call
  serves.** A session the platform returns may carry `subowner: {issuer_uid, subject}`, the person
  its owning application named when it created the session (platform ADR-042). The runtime keeps
  it, stamps `subownerIssuerUid` and `subownerSubject` into each turn's provenance entry, binds
  them to the turn's log context, and names the turn's session to every declared application in
  `X-MainSequence-Agent-Session-UID`, over MCP and through `call_release()`, so the application can
  resolve the person from its own record of that session; project code cannot set the header.
  The new `TAU_SUBOWNER_BAGGAGE_KEYS` setting names the two caller-context keys an application
  uses for its people; set, a request to a session with a subowner whose baggage names another
  person is refused with `403 subowner_mismatch`. Unset, nothing changes and baggage keeps no
  meaning. The subowner is never a requester and grants nothing on the platform. See
  [session subowners](docs/reference/runtime-contract.md#session-subowners) and
  [ADR 0028](docs/adrs/0028-session-subowners-in-the-runtime.md).

- **Several Agents from one repository each load their own prompt, skills and tools.** An Agent's
  workflow declaration can select, in `harness_agent.spec.runtime_resources`, the system prompt
  file, the skills and the extensions its sessions load from `.tau/`. The platform returns the
  selection at session bootstrap, and the runtime applies it on load and reload. An omitted field
  loads every resource of its kind, an empty list loads none, and `.tau/APPEND_SYSTEM.md`,
  `.tau/AGENTS.md` and `.tau/prompts/` stay shared. The runtime validates the selection strictly
  and fails the session load, before any model call, when a selected file, skill or extension is
  missing, is a symbolic link or does not load; selected extensions count as project extensions
  in every catalog check. The bootstrap request now lists
  `supported_runtime_resources_schema_versions: [1]`, and the load log and inspection payload
  report the selection. A selection limits what the model is given, not what an Agent may do:
  each Agent's grants still decide that. Without a selection nothing changes. It needs the
  matching platform change. See
  [several Agents from one repository](docs/guides/multiple-agents-one-repository.md) and
  [ADR 0026](docs/adrs/0026-per-agent-runtime-resources-from-the-workflow-declaration.md).

- **The Security and access guide sets no rule on what caller context holds.** It no longer says
  to refer to a person by an opaque id: what the keys and values mean, including whether one
  refers to a person, is up to whoever designs the application. Caller context stays public, so
  nothing secret or used as proof goes in it, and the
  [trust rule](docs/reference/security-model.md#caller-context) is unchanged. SDK behavior is
  unchanged.

## 2.0.29 — 2026-11-07

- **Agents receive and pass on caller context (W3C `baggage` and `traceparent`).** A service user,
  such as an application outside Main Sequence that serves its own users, can say in the W3C
  `baggage` header which of its users a call is for. In hosted mode the runtime makes a verified
  request's `traceparent` and `baggage` OpenTelemetry's current context, next to the verified
  caller, and a Task's dispatch signal now carries the Task's context as the same two headers,
  which become the context of that Task's execution. Agent code reads it with OpenTelemetry's
  standard API (`opentelemetry.baggage`); the SDK adds no accessor and defines no keys. The
  runtime's platform calls, Main Sequence MCP tools (A2A sends included), application tools and
  `platform_client()` calls carry the current context on, and log lines record its
  `mainsequence.` keys as a `baggage` field. The context is the caller's claim, never Main
  Sequence identity: the [Security and access guide](docs/reference/security-model.md#caller-context)
  says when to believe it, and missing context means no external user. `opentelemetry-api`, which
  the runtime already installed through `mcp`, is now a direct dependency. An Agent on an earlier
  release keeps working and carries no context. See the
  [runtime contract](docs/reference/runtime-contract.md#caller-context).

- **Troubleshooting covers code repository creation without a linked GitHub organization.** The
  platform creates a code repository's GitHub repository only in a GitHub organization the
  Organization linked. When an Agent creates one for its requester, the call answers `400` with
  `github_organization_not_connected` (none linked, or the named one has no GitHub App
  installation) or `github_organization_required` (several linked, none named). The
  [troubleshooting guide](docs/reference/troubleshooting.md#requester-access-is-refused) says how
  to recover. SDK behavior is unchanged.

## 2.0.28 — 2026-10-30

- **Models that read images receive them on OpenAI-compatible, Google and Mistral providers
  ([#121](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/121)).** The runtime built these
  providers without telling Tau which models read images, and `tau-ai==0.4.2` then assumes that
  none does: every image in a user message or a tool result, such as the image content of an MCP
  tool result or Tau's `read` of an image file, was replaced by a note telling the model that the
  image was unavailable. A model whose platform projection lists `image` in its input now receives
  the image: an `image_url` part on Chat Completions (`openai-completions`), an `input_image` part
  on Responses (`openai-responses`), and the image parts of the Google and Mistral APIs.
  Organization custom providers and providers built from the platform's catalog definition, such
  as Meta, follow the same rule. A text-only model still receives the note in place of the image.
  The `tau-ai` pin and the ADR 0016 provider patch are unchanged.

- **Models that read images receive them on Anthropic Messages and OpenAI Codex providers
  ([#123](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/123)).** These two transports had
  the same gap: every image reached the model as the note saying it was unavailable. A model whose
  platform projection lists `image` in its input now receives an `image` block on Anthropic
  Messages, which serves Anthropic's Claude models and the other catalog models Tau routes to it,
  such as GitHub Copilot's Claude models, and an `input_image` part on OpenAI Codex. A text-only
  model still receives the note.

## 2.0.27 — 2026-10-28

- **Platform providers that this Tau release does not know run from the platform's catalog.**
  Beside each built-in provider credential, the platform now sends `catalog_definition`: the
  address and Tau compatibility settings its provider catalog publishes for the selected model.
  When the pinned `tau-ai==0.4.2` does not know the provider, the runtime builds it from that
  definition through Tau's OpenAI-compatible constructor, `openai-completions` or
  `openai-responses` only, and never from an address or headers saved with the credential. The
  address must pass the checks a custom endpoint's address passes. Providers Tau knows ignore the
  definition and keep Tau's address and settings. Meta (`meta`, one Meta Model API key per
  person) is the first such provider; earlier runtimes refuse it. Errors about a provider outside
  Tau's catalog now say "not in this runtime's Tau catalog" instead of "custom provider". The
  `tau-ai` pin and the ADR 0016 provider patch are unchanged.

## 2.0.26 — 2026-10-24

- **The deployed Agent reads its resources only from `.tau/` by default (ADR 0025).** Tau, a
  coding-agent harness, also read the repository's development instructions as the Agent's: the
  root `AGENTS.md` and every `AGENTS.md` above the workspace were injected as project
  instructions, and since 2.0.15 every skill under `.agents/skills`, among them the `ms_tau_sdk`,
  `mainsequence` and repository development bundles, was listed as one of the Agent's skills,
  expandable from chat with `/skill:<name>` and served by the skill-scoped `read`. The runtime now
  reads skills from `.tau/skills`, prompt templates from `.tau/prompts` and project instructions
  from `.tau/AGENTS.md`; `.agents/skills`, `.agents/prompts` and every `AGENTS.md` outside `.tau`
  are not read. The new `TAU_INCLUDE_DEVELOPMENT_RESOURCES` setting (default `false`) restores
  Tau's whole-repository reading for an Agent that is a coding agent over its own repository; like
  the two exclusion settings it is process-wide and applies to managed and local sessions. The
  interception of Tau's `AGENTS.md` discovery is locked to `tau-ai==0.4.2`, like the provider
  patch of ADR 0016, and another version fails session construction. The selected system prompt
  files, context files and skills, and Tau's resource diagnostics, such as a skill overriding
  another or an `AGENTS.md` left out, are logged as `runtime.project_resources.*` and shown in
  agent inspection under `resources`. **Migration:** a repository whose Agent used skills under
  `.agents/skills` at runtime moves them directly into `.tau/skills` and, when it publishes them
  with the mainsequence SDK's `skills_extension`, points the publisher at `.tau/skills`; the
  publisher's folder rules then apply to the whole folder, and a skill folder cannot share its
  name with a group folder. Instructions for the Agent that lived in the root `AGENTS.md` move to
  `.tau/AGENTS.md`. `ms-tau skills sync` and the development workflow are unchanged.
- Move the advisory `design-agent-icons-and-motion` skill and its worked MetaTables visual
  example into the SDK-owned skill bundle. `ms-tau skills sync` installs both under
  `.agents/skills/ms_tau_sdk/`; project artwork remains in its owning repository. No runtime
  behavior or rendering changes.

## 2.0.25 — 2026-10-22

- Require certifi 2026.10.19 or newer so downstream installs receive the corrected
  CA bundle; refresh the matching lock pins.
- Use Python 3.13.17 and patched pip/uv bootstrapping in CI. This release changes
  dependency security requirements without changing application APIs.

## 2.0.24 — 2026-10-22

- **Agent deployment and recovery guidance uses the repository workflow.** The runtime
  contract, Security and access guide and troubleshooting guide retire the manual
  `agent.update_runtime` operation and runtime-update REST endpoint. Discovery no longer
  supplies manual-update remediation; A2A uses the active deployed image. No SDK runtime
  behavior changes.

- **The quickstart, the README, troubleshooting and the Tau repository skills say what a hosted
  runtime installs and runs.** When Main Sequence hosts the runtime, it now installs the packages
  that the committed `requirements.txt` at the repository root lists (without that file, the
  dependencies the root `pyproject.toml` declares), reuses them for every later commit until the
  file changes, and runs the repository's files from `/workspace`, with `/workspace/src` and
  `/workspace` on `PYTHONPATH`, without installing the project. The quickstart said that the
  lockfile records the versions that will execute, and the README and `tau_repository_integration`
  only said to add the SDK through the project's dependency manager. The new
  [hosted Agents](docs/getting-started/quickstart.md#hosted-agents) section, the README and
  `tau_repository_integration` now say to run `mainsequence code-repository sync` and commit
  `requirements.txt` with `uv.lock` after adding or upgrading the SDK or a package that project
  code or an extension imports, because a package that `pyproject.toml` declares but the file does
  not list fails its import in the hosted runtime; to pin the SDK from the package index or a Git
  commit, not a local path; and that project code must not rely on `importlib.metadata` for the
  project's own package, its own console scripts or extensions compiled from its sources.
  `tau_project_customization` says what an extension must list and import there, and
  troubleshooting covers the import failures. No SDK behavior changes.

## 2.0.23 — 2026-10-21

- **A hosted Task's answer reaches the platform in a few writes, and none of it is lost
  ([#116](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/116)).** While a Task attempt
  checked for cancellation or wrote its answer, it stopped reading the model. With platform calls
  slower than the 200-millisecond write interval, every small piece of text became its own write,
  each preceded by another read of the Task, so an answer took minutes to reach the platform. The
  check and the writes now run in the background, one of each at a time, while the turn keeps
  reading the model; text that arrives meanwhile joins the next write. In a test with 60-millisecond
  platform calls, a 40-piece answer takes 4 writes and 9 reads instead of 41 and 86. Cancellation,
  the lease check on each write, the order of the text and settlement are unchanged, and nothing the
  writer started keeps running once the attempt ends.
  - When an answer was written in more than one batch, the text still waiting at the end was
    dropped: the output was finalized without writing it. It is now written first.
  - The poll interval now runs from when the previous cancellation check ended, not when it
    started.

## 2.0.22 — 2026-10-21

- **A hosted Task's answer reaches the caller of GetTask
  ([#113](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/113)).** GetTask answered a
  completed hosted Task with no Artifacts, although the platform had stored its answer. The SDK
  found the Task in the platform's Task list and answered with that list's entry, which carries
  only the counts of a Task's outputs. It now reads the Task in full after the list finds it, so
  GetTask, JSON-RPC `GetTask` and the stream of an existing Task answer with its Artifacts, an
  error answer included. A2A ListTasks still answers each Task without its Artifacts.

- **A Task acts for the person who asked for it
  ([#114](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/114), ADR 0019, ADR 0021).** A
  Task attempt took the person it serves from the platform's answer to its turn start, which names
  nobody for a Task, so a Task's application calls went out as the Agent alone and the application
  refused them. A Task attempt now serves the person the platform names for running the Task: in
  its answer when the request creates or continues the Task, or in the dispatch when the platform
  asks the runtime to run it. The platform names only an active person whom the executing Agent may
  act for, and checks them again on every call made for them. Chat, A2A Message and
  caller-delivery turns still take the person from the turn start.

## 2.0.21 — 2026-10-21

- **Hosted Tasks can be sent, read and listed with their Messages
  ([#111](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/111), ADR 0002).** On the platform,
  a Task-mode `message:send` and GetTask answered HTTP 500 whenever the answer included the Task's
  Messages. The platform stores a Task Message with the role `user` or `agent` and snake-case
  fields such as `message_id`, and the SDK read it as one of its own binding Messages. The
  platform client now translates every Task Message it reads, in a Task's `latest_message` and
  `history` and in the Message tail, into a binding Message. The Task and context IDs come from
  the Task the Message belongs to, and fields only the platform keeps, such as the request hash and
  the requester, are left out. A2A callers get `ROLE_USER` and `ROLE_AGENT` as before.
  - The platform's wake-up for a submitted hosted Task runs it again; the runtime had refused it
    with HTTP 409 because it could not read the Task's requester Message.
  - On the platform, `historyLength` returns the latest Messages instead of the first ones.
  - `list_task_messages()` takes the Task and a `history_length` instead of a Task UID, `limit`
    and `offset`.

- **A Task-mode `message:send` that fails after its Task was accepted names the Task
  ([#111](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/111), ADR 0002).** It answered a
  bare HTTP 500 that looked as if nothing had happened, although the Task existed and could
  already run. It now answers HTTP 500 `INTERNAL` with an `ErrorInfo` whose reason is
  `ACCEPTED_TASK_STATE_UNAVAILABLE` and whose metadata gives the `taskId` and `contextId`, and
  JSON-RPC answers `-32603` with the same `ErrorInfo`. The caller reads the Task with GetTask
  instead of sending the Message again. See the
  [runtime contract](docs/reference/runtime-contract.md#task-terminalization-and-failure).

## 2.0.20 — 2026-10-19

- **ADR 0024 records the requirements for file attachments in chat.** The proposed
  [ADR](docs/adrs/0024-chat-attachments-and-authorized-content-delivery.md) says that in its first
  version a person attaches a file that an application stores, and the chat message carries a
  reference to one version of that document. Tau reads the content from the application for the
  person the turn serves and keeps no uploaded file. A PDF reaches the model as text from the
  application, because the pinned tau-ai takes only text and images. The implementation will ship
  a skill that explains how agents and applications handle attachments. Nothing is implemented
  yet. No SDK behavior changes.

## 2.0.19 — 2026-10-19

- **The Security and access guide, the provider guide and the Tau skills describe access only by
  policies.** The platform decides access to every shareable object by the policies on it. The
  [guide](docs/reference/security-model.md#secrets) and the provider guide no longer say how earlier
  shares became policies or that no membership or policy is protected, and
  `tau_security_and_access` no longer says that a delegated call reaches what the person can view
  and what others shared with them. The skill now says that the call reaches what the person's
  policies allow, held directly or through a team; that whoever holds `editor` or `owner` on a
  Secret sets its value; and that people other than Organization admins give a workload access
  only when they manage it or can see its Job or release. The guide says that `editor` or `owner`
  on a workload's repository, branch or Job lets an Agent change what that workload runs, and so
  reach its Secrets. The provider guide's section is now
  [Named providers and policies](docs/guides/project-configuration.md#named-providers-and-policies).
  No SDK behavior changes.

## 2.0.18 — 2026-10-18

- **The Security and access guide and the Tau security skill describe Agent policies.** The
  platform now decides Agents, and the releases they run on, by the policies on them. The
  [guide](docs/reference/security-model.md#agent-policies) said that sharing an Agent lets another
  person use it, that everyone who can view an Agent reads all its Tasks, that an Agent editor stops
  conversations and cancels Tasks, and that calling another application needs view of it. It now
  says that `user` talks to the Agent and gives it Tasks, seeing only the Tasks they asked for,
  `viewer` also sees every Task, `operator` also stops other people's work, `editor` also
  configures it, moves it to a new runtime build, deletes it and manages its workload, and `owner`
  also decides who has access; that no policy opens another person's conversation; that whoever
  creates an Agent holds `owner`, Organization admins hold every action, and owners give policies
  through `/api/v1/agents/<uid>/access/`; that the Agent's release follows the Agent and takes no
  policy of its own; that a workload sends an Agent work with its own policy, declared under
  `access.agents`, and a delegation reaches only Agents the person holds a policy on; and that
  `call_release()` needs a policy on the application's release that includes
  `resource-releases.invoke`. `tau_security_and_access` gains an Agents section, the public API
  reference links `call_release()` to that rule, and troubleshooting and the quickstart no longer
  speak of sharing an Agent. Existing shares are kept. No SDK code changes.
- **The Security and access guide and the provider guide show workflow API `3.0.0`.** The
  platform's workflow API `3.0.0` replaces `2.3.0`: an `access` entry names the policy its workload
  gets (`policy:`) instead of `level: view` or `level: edit`, and a workflow file of any other
  version is refused before anything of it is applied, so a project switches its
  `.mainsequence/workflows` files to `3.0.0` before its next push. The
  [Security and access guide](docs/reference/security-model.md#secrets) and
  [Named providers and sharing](docs/guides/project-configuration.md#named-providers-and-sharing)
  said that `access.secrets` and `access.model_providers` give a policy for a level. They now say
  that the entry names the policy, such as `policy: value_reader` for a Secret's current value or
  `policy: user` for a provider, and requester access is declared in a `3.0.0` file. No SDK code
  changes.
- **The provider guide, the Security and access guide and the Tau security skill describe
  model-provider policies.** The platform now decides model-provider credentials and custom
  endpoints by the policies on them.
  [Named providers and sharing](docs/guides/project-configuration.md#named-providers-and-sharing)
  said that people share a configured provider and that Organization admins need no share. It now
  says that on a credential `user` selects and receives it, including in local Tau, `editor` also
  refreshes, reconnects and revokes it and sees who has access, and `owner` also decides who has
  access; that on a custom endpoint `user` sends requests through it and `editor` also changes and
  deletes it; that the credential's person and an endpoint's creator hold `owner`; that a session
  counts its owner's policies, never the Agent's workload's; that owners give policies in Command
  Center or through the record's `access/` routes, and `access.model_providers` gives a workload
  `user` for `level: view` and `editor` for `level: edit`; and that a refused change answers `403`
  `missing_action`. The disclosure now goes with giving `user`: the holder can copy the credential,
  and removing the policy does not recall copies. The
  [Security and access guide](docs/reference/security-model.md#model-providers) and
  `tau_security_and_access` gain a Model providers section, and the settings and troubleshooting
  pages no longer speak of shares. Selection rules and existing shares are kept. No SDK code
  changes.
- **The Security and access guide and the Tau security skill describe Secret policies.** The
  platform now decides Secrets by the policies on them. The
  [guide](docs/reference/security-model.md#secrets) and `tau_security_and_access` said that a
  Secret value follows view access, that its creator cannot be removed, and that `can-view/` and
  `can-edit/` list who has access. They now say that `reader` sees a Secret without its value,
  `value_reader` reads the current value, `editor` also reads earlier values, sets a new value,
  deletes it and sees who has access, and `owner` also decides who has access; that the creator
  becomes its owner and no policy is protected; that `access.secrets` gives a workload
  `value_reader` for `level: view` and `editor` for `level: edit`; and that
  `GET /api/v1/secrets/<uid>/access/` and `access/me/` replace `can-view/` and `can-edit/`.
  Existing shares are kept. No SDK code changes.
- **The Tau security skill describes team policies.** The platform now decides who can see and
  manage a team by the policies on it. `tau_security_and_access` said that Organization admins are
  protected writer members of every team and the only people who manage membership. It now says
  that any person creates a team and becomes its owner and first member, that the `viewer`,
  `membership_manager`, `editor` and `owner` policies decide who can see and manage it, and that
  Organization admins manage every team from their role, with no membership protected. Membership
  still decides who receives what is shared with a team and what `in_teams()` answers, and a team
  the person only manages is not in that answer. `in_teams()` is unchanged; the
  [Security and access guide](docs/reference/security-model.md#teams-and-membership) says the same.

## 2.0.17 — 2026-10-15

- **`team_uids` is removed; the verifier refuses caller assertions that list teams
  ([#103](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/103), ADR 0019).** The platform no
  longer signs a team list in the caller assertion, so the runtime drops it. `in_teams()` is the
  only membership check, and it is unchanged.
  - `VerifiedCaller` and `Requester` have no `team_uids` and no `signed_team_uids`.
    `VerifiedCaller(uid, is_organization_admin=False)` and `Requester(uid)` are their constructors.
  - A caller assertion that carries `team_uids`, an empty or `null` list included, is refused with
    401.
  - A runtime on this release refuses every caller of a platform that still signs team lists.

## 2.0.16 — 2026-10-15

- **The Tau skills say when and how a tool checks the person's teams
  ([#103](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/103)).** `tau_security_and_access`
  has a section "Checking the person's teams". A delegated call already reaches what the person's
  teams share, so a tool rarely checks teams itself; a tool whose own policy names teams asks with
  `in_teams()`. That answers only while the person is the request's verified caller, and an error
  is never a membership answer. `tau_project_customization` points to the section.

## 2.0.15 — 2026-10-15

- **Team membership on demand; the caller assertion's team list is deprecated
  ([#103](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/103), ADR 0019).** A caller
  assertion named every team of its caller, so it grew with the Organization, and an Organization
  admin is a member of every team. The platform is replacing that list with a membership check,
  and the runtime now asks it instead of reading the list:
  - the verifier accepts a caller assertion with or without `team_uids`. A list that is present is
    still checked, and `null` or any other claim is refused;
  - `await in_teams(team_uids, *, max_age_seconds=None)` on the verified caller
    (`request.state.user`, `current_caller()`) returns which of the given teams the person belongs
    to, as a `frozenset`. It asks the platform with the runtime's credential and the request's
    assertion, in calls of at most 100 teams. A turn's requester has the same method while it is
    the verified caller of the request, and raises otherwise;
  - `TAU_TEAM_MEMBERSHIP_CACHE_SECONDS` (`TauSDKSettings.team_membership_cache_seconds`, default
    `0`) sets how long an answer is reused across requests. Within a request the same question is
    asked once, and `max_age_seconds=0` always asks and stores the new answer. Answers are keyed by
    release, Organization Environment, person and team, at most 10,000 per process. A failed call
    raises; it never answers "not a member";
  - `team_uids` on the verified caller and on the requester is deprecated and warns when read. It
    raises when the assertion carried no list. `signed_team_uids` holds the list, or `None`, and is
    the name `dataclasses.asdict()` and the repr show.

- **Tau reads skills nested in folders
  ([#99](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/99)).** Tau read only the skill
  folders directly in `.tau/skills` and `.agents/skills`, so a skill one folder deeper, such as
  `.agents/skills/mcp_tools/<skill>/SKILL.md`, the folder an application publishes with the
  mainsequence SDK's skills publisher, was skipped without a diagnostic. A folder there without a
  `SKILL.md` now groups skills, at any depth, and its skills are read, listed in the system prompt,
  reloaded and opened by the skill-scoped `read` like the others. This includes the managed
  development skills in `.agents/skills/ms_tau_sdk` and `.agents/skills/mainsequence`. A skill
  name found twice in the same folder keeps the first in path order, with Tau's duplicate diagnostic; a folder inside
  a skill is not a skill, and a linked group folder is not followed.

## 2.0.14 — 2026-10-13

- **An Agent reads the skills and resources its declared applications publish
  ([#98](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/98), ADR 0023).** An application
  that published skills through the MCP Skills extension, as the mainsequence SDK's skills
  publisher does, reached its Agent only through `<name>__list_tools` and `<name>__call_tool`: the
  Agent could not discover or read the skills. Each declared application now also gets
  `<name>__list_resources`, which lists its skills, each with its files, and its other resources,
  and `<name>__read_resource`, which reads one of them by URI. `<name>__list_tools` says when the
  application publishes them. An application's session first asks MCP's `server/discover` on
  protocol `2026-07-28`, where the extension is declared, and opens an application that does not
  answer it with `initialize`, as before; the platform's own MCP is unchanged. Only what the
  application lists is read, and a skill file is returned only when its bytes match the size and
  SHA-256 digest of the skill's list. Every read names the application. Published skills never
  become the project's skills and grant nothing; with the coding tools, a model that follows one
  can run commands, which the [Security and access guide](docs/reference/security-model.md#calling-other-applications)
  now states.

## 2.0.13 — 2026-10-12

- **ms-tau-sdk installs the MCP Python SDK 2.x.** The `mcp` dependency moves from `mcp>=1.27,<2`
  to `mcp>=2.3,<3`, which brings `httpx2`, the HTTP client MCP 2.x uses. A repository that runs a
  Harness Agent and also serves an application MCP with `mainsequence[mcp]`, which requires MCP 2.x
  for the MCP Skills extension, could not lock both packages; it now can. Agent behaviour does not
  change: platform and application MCP calls keep their time limits, cancellation, the one token
  renewal on 401, and the same failure texts and details, including the refused, server-error and
  timeout statuses that MCP 2.x no longer reports by itself. A project that pins `mcp<2` itself,
  or uses the MCP 1.x API in its own code (`FastMCP`, `McpError`, camelCase fields), must move to
  MCP 2.x. The time-limits guide shows `MCPServer`, MCP 2.x's name for `FastMCP`.

## 2.0.12 — 2026-10-11

- **A direct Message that runs out of time gets a typed answer
  ([#94](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/94)).** A `message:send` answered
  with a Message, or JSON-RPC `message/send`, whose turn reached
  `MAINSEQUENCE_TAU_TURN_TIMEOUT_SECONDS` got a plain-text HTTP 500 "Internal Server Error". It now
  gets HTTP 504 `application/a2a+json` with status `DEADLINE_EXCEEDED` and an `ErrorInfo` with
  reason `MESSAGE_RESPONSE_LIMIT_EXCEEDED`, domain `mainsequence.ai` and `metadata.limitSeconds`,
  the limit that expired. JSON-RPC returns the same `ErrorInfo` in a JSON-RPC error (`-32000`).
  The turn is stopped as before; its work is neither rolled back nor replayed. Use Task mode for
  longer work.
- **A direct Message has the platform's 90-second limit.** The platform gives a direct A2A
  Message one strict limit, 90 seconds, and passes it to the runtime it hosts in
  `MAINSEQUENCE_A2A_MESSAGE_LIMIT_SECONDS`, a platform-set variable that users do not set. The
  runtime enforces it for every caller, from when it receives the request and over the whole
  request, including output-contract repair turns: the turn is stopped and the request gets the
  504 above with the platform's limit. A shorter `MAINSEQUENCE_TAU_TURN_TIMEOUT_SECONDS` still ends
  the turn first; no setting extends the platform's limit. A Task-mode `message:send` with
  `returnImmediately: false` waits at most until the same limit and returns the Task, which keeps
  running. Streams, chat, caller delivery, Task dispatch and Task turns are unchanged. Without the
  variable, as in local mode (which refuses it), a direct Message has only the turn limit.
- **Platform MCP tools wait for the limit the platform declares
  ([#93](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/93), ADR 0022 amendment).** Every
  Main Sequence MCP tool call waited `MAINSEQUENCE_TAU_BACKEND_READ_TIMEOUT_SECONDS` (60 seconds by
  default), so an `a2a.send_message` in Message mode whose target answered after 60 seconds was
  abandoned by the calling Agent while the platform still waited and completed the send. A
  platform tool whose `_meta` declares its limit under `mainsequence.ai/timeout-seconds/v1`, the
  key application tools use, is now waited for that long. A tool that declares nothing, or an
  invalid value, keeps the session default; an invalid value is logged as
  `runtime.mcp.invalid_timeout`. `MAINSEQUENCE_TAU_BACKEND_READ_TIMEOUT_SECONDS` now covers only
  ordinary backend reads and platform tools without a declared limit: it has no effect on a Message
  or any platform limit and can only shorten a wait.

## 2.0.11 — 2026-10-11

- **Every MCP connection honors per-call response deadlines
  ([#90](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/90), ADR 0022 amendment).**
  `call_tool(..., timeout_seconds=N)` can wait for delayed headers, JSON bodies and SSE data
  beyond the backend HTTP read limit. The finite, positive override replaces the session's
  default response wait without changing shared HTTP settings or another call's deadline.
  Expiration and caller cancellation close that call's local response, keep the connection
  usable, and never replay its remote operation; cancelled queued calls are skipped.
  Initialization/catalog/resource read limits and HTTP connect/write/pool limits remain bounded.
  A standalone platform call has no implicit runtime turn limit. Real HTTP regression tests
  cover these behaviors for platform and generic MCP connections.

## 2.0.10 — 2026-10-09

- **Declared applications wait while waking ([#87](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/87)).**
  An access response with `state: waking` and no grant no longer fails immediately as
  `access_unavailable`. Tau follows the platform's retry guidance until access is ready, for up
  to `TAU_MCP_APPLICATION_READY_TIMEOUT_SECONDS` (default `120`) or the remaining turn time.
  Cancellation and ended delegation stop the wait, refusals remain terminal, and a call is sent
  only once access is ready. An exhausted wait reports `readiness_timeout`, distinct from the
  tool's execution timeout. The same readiness handling applies when renewing an application token.
- **Application access timeouts no longer become `access_unavailable`.** Platform transport
  timeouts retain their classification and time limit when application access is obtained or
  renewed. The tool reports `failure: timeout` with `phase: access`; HTTP 408/504 responses
  also report a timeout with their status, without claiming the tool's configured limit elapsed.
  Other access failures retain their classification. Tool calls are never replayed after failure.

## 2.0.9 — 2026-10-09

- **Turn logs name the session's Agent
  ([#85](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/85)).** Every log line of a turn
  carried `agent_uid` `"ms-tau-sdk"`, so no hosted Agent's turns appeared in its logs on the
  platform. A turn now carries the Agent the session belongs to: the one the platform names when
  the session loads, or, before the session has loaded, the one its Agent card names (one extra
  request, only then). Local turns carry the workspace's local Agent,
  `local-agent-<workspace digest>`.
- **Application tool calls get their own time limits, and failures say what happened
  ([#84](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/84), ADR 0022).**
  - A call that met an error status from the application or its gateway, such as 403, 502 or 503,
    waited until the turn's 15-minute limit. It now ends at once with that status. The Main
    Sequence MCP connection had the same defect and is fixed too.
  - Each application tool declares how long it may run in its MCP `_meta` under
    `mainsequence.ai/timeout-seconds/v1`, for example
    `@mcp.tool(meta={"mainsequence.ai/timeout-seconds/v1": 300})`. A tool that declares nothing
    gets the new `TAU_MCP_TOOL_TIMEOUT_SECONDS` (default `60`).
    `MAINSEQUENCE_TAU_BACKEND_READ_TIMEOUT_SECONDS` no longer limits the call itself. To find the
    limit, `<name>__call_tool` now reads the application's tool list before each call.
  - The model reads what failed, for example "The orders tool rebuild_report did not answer
    within 300 seconds." or "The orders application answered with a server error (502).", instead
    of "could not be reached" for every failure. Details and the
    `runtime.mcp_application.failed` log event carry `failure`, `status` and `timeout_seconds`.
  - Opening the application's session is tried once more when it fails on the connection, a
    time-out or a server error. A call that was sent is never sent again.
  - See [Application tool time limits](docs/guides/application-tool-time-limits.md).

## 2.0.8 — 2026-10-08

- **A thinking level the model cannot run no longer stops the turn
  ([#82](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/82)).** The platform can offer
  levels this Tau release cannot run, such as `max` for the GPT-5.6 Codex models; every turn of
  those models failed with "thinking levels exceed Tau execution support". Tau now uses only the
  levels both support. A selected level outside them runs at the provider's default (`medium` for
  Codex), else Tau's default, else the first shared level, and logs
  `providers.thinking_level_unavailable`. `GET` and `PUT /api/chat/session-model` report the level
  a loaded session runs at, and Tau Board's picker follows it.
- **A new local chat reports and accepts its model before the first message
  ([#50](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/50)).** In local mode,
  `GET /api/chat/session-model` for a session that has not had a turn returns the model it would
  start on (`TAU_LOCAL_PROVIDER`, `TAU_LOCAL_MODEL`, `TAU_LOCAL_THINKING`) instead of
  `session_not_found`. A model selected with `PUT /api/chat/session-model` before the first turn
  is used by that turn; that already worked and is now tested. Managed mode is unchanged.

## 2.0.7 — 2026-10-08

- **Breaking: one delegation envelope on every call made for the work
  ([#78](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/78), ADR 0021 amendment).** This
  release works only with the matching platform change, deployed in the same cutover; there is no
  deprecation period, and earlier releases, including 2.0.6, stop acting for people once that
  platform is deployed.
  - Every hosted Main Sequence MCP call names the turn's session, and carries the person's
    delegation (`mainsequence.ai/delegation/v1`) while the turn serves a person. The platform's
    per-tool labels (`mainsequence.ai/requires-requester/v1`,
    `mainsequence.ai/requires-caller-session-proof/v1`) are no longer read, and a turn that serves
    nobody keeps its MCP tools: its calls are the Agent's own.
  - Declared application tools run in every turn, with a token for the person the turn serves or
    the Agent's own token when it serves nobody. A refused delegated call is reported and never
    retried as the Agent.
  - The person a turn serves comes only from the platform's answer to the turn start, whoever
    called; dispatch, delivery and Task answers are no longer read for it. Delegated work serves
    the person the platform records for it.
  - `platform_client()` replaces `requester_client()`, with no alias. By default a call carries the
    delegation while the turn serves a person; `delegation="none"` never carries it and
    `delegation="required"` refuses the call before sending when the turn serves nobody. Outside a
    turn no call carries a delegation, and in local mode calls use the signed-in person's own
    credential.
  - Delegated calls use the person's ordinary permissions, including administrative ones; the
    statement people are shown changes accordingly.
  - The SDK no longer hides the withdrawn private Secret entry operations, and the local health
    field `mcp_session_proof_limited_tool_count` is removed.

- A new packaged skill, `tau_security_and_access`, teaches building project tools that act for the
  person a turn serves: which delegation each tool should use, a worked example of tools that use
  a person's own Secret without exposing it to the model, and how sharing decides what a delegated
  call can reach. `ms-tau skills sync` now installs five skills.

- Documentation now distinguishes requester-bound reads and supported writes from workload grants,
  states the write risk and platform rollout requirements, and includes conversation/Task
  permissions and denial recovery. The Security and access guide keeps its `security-model.md`
  path. Provider selection settings and troubleshooting, the public readiness-hook reference, and
  the exported API compatibility list are complete. This changes documentation only.

## 2.0.6 — 2026-10-07

- The documentation no longer describes the platform's internal implementation. It no longer names
  the backend framework, its repositories, ADRs, classes or commits, and calls the backend "the
  platform". The archived Astro documents (`docs/history/astro`) and the ADR 56 migration workspace
  (`docs/migration/adr-56`) are removed. Provider-control validation errors now begin with
  "Platform provider-control" instead of naming the backend framework.
- A new [agent security model](./docs/reference/security-model.md) page explains who an Agent acts
  as, who can address its sessions, how its grants are capped, why only an Organization admin can
  let it act for the person it serves, how Secrets are handled, what reaches the model, what code in
  its process can reach, and what local mode changes. The README links to it.
- Main Sequence MCP is the first connection of a general MCP connection primitive
  ([ADR 0021](./docs/adrs/0021-mcp-connections-on-the-persons-identity.md), step 1). One client
  and one adapter serve a remote MCP server over Streamable HTTP, each connection with its own tool
  prefix, tool filter, session and catalog. The platform connection offers the same tools, names,
  schemas and results as before.
- A Main Sequence MCP tool that the platform marks with `mainsequence.ai/requires-requester/v1`
  runs for the turn's requester (ADR 0021, step 2). The SDK sends the turn's private session proof
  with it, and refuses it before sending in a hosted turn that serves nobody. Local mode runs it as
  the signed-in person. Tools without the mark are unchanged.
- An application an Agent declares in its workflow file has its MCP endpoint registered (ADR 0021,
  step 3). The platform returns each declared application in the startup data as an
  `mcp_applications` entry with `name` and `resource_release_uid`, and the runtime offers
  `<name>__list_tools` and `<name>__call_tool` for it. Both call the application's `/mcp` endpoint
  for the turn's requester, with a session opened for the call and a token issued for that person,
  and are refused in a turn that serves nobody. No UID or URL is configured in the project.

## 2.0.5 — 2026-10-07

- Tau never offers `secret.list`, `secret_entry.start`, `secret_entry.status` or
  `secret_entry.cancel` to the model. A platform that has not yet deployed the removal of private
  Secret entry still lists them, and 2.0.4 offered them like any other Main Sequence MCP tool. They
  are now left out of the session's tool list, as `agent_session.resolve_runtime_access` is.

## 2.0.4 — 2026-10-07

- Private Secret entry is removed, and ADR 0020 with it. Tau no longer gives the Main Sequence MCP
  tools `secret_entry.start`, `secret_entry.status` and `secret_entry.cancel` special handling,
  no longer saves `mainsequence.secret_entry` session entries, and no longer checks pending entry
  requests before each turn. That check stopped the turn whenever it could not verify a request,
  so a request that could never be checked again blocked every later turn of its conversation. A
  person adds a Secret in Command Center or with the `mainsequence` CLI, and a workload receives
  access through the access it declares or is granted; hosted Agents still never read or write
  Secret values. Entries that 2.0.3 saved stay in session history, outside the model context, and
  are ignored. Until the platform stops listing the entry tools, Tau offers them like any other
  Main Sequence MCP tool.

## 2.0.3 — 2026-10-07

- A turn that a caller delivery resumes serves the person who asked for the delegated work. When
  `POST /internal/a2a/task-caller-delivery` resumes a hosted session, the turn presents no
  assertion. It names the delivery in `caller_delivery_uid` on the
  `PATCH /api/v1/agent-sessions/<uid>/tau-runtime-activity/` transition that marks it active, and
  the platform answers with the requester it recorded for the turn: the person who asked for the
  turn that delegated with `resume_caller`. `current_requester()` returns that person, with empty
  `team_uids`, and `requester_client()` reads for them, only when the delivery signal names the
  same User with `requester_identity_type` `human`. Local mode and a runtime that is not hosted
  name no delivery.
- Main Sequence MCP no longer offers `agent_session.resolve_runtime_access` to the model. Its
  result carries a short-lived runtime token for direct-runtime clients, and Tau's generic MCP
  projection copied that token into model-visible tool content and into tool details, which reach
  stream events and session history. Tau never needs the token: agent-to-agent turns use
  `a2a.send_message`. The operation is left out of the session's tool list, so
  `mainsequence__agent_session_resolve_runtime_access` is no longer a tool; every other MCP tool
  and its result are unchanged. Direct-runtime clients that call the operation themselves are
  unaffected. See the 2026-10-06 amendment of ADR 0002
  ([issue #65](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/65)).
- Extension tools can read with the access of the person a turn serves, its requester, when an
  Organization admin enabled the Agent for it. When a hosted runtime starts a chat or A2A Message
  turn, it sends the verified caller assertion of the request in `X-MainSequence-Caller-Assertion`
  with the `PATCH /api/v1/agent-sessions/<uid>/tau-runtime-activity/` transition that marks the
  turn active. The platform answers with `requester_user_uid`, the person it recorded as the turn's
  requester, or null. A hosted request that creates a Task (`POST /api/v1/agent-tasks/`) or
  continues one (`POST /api/v1/agent-tasks/<uid>/continue/`) sends the same header with that call,
  so that the platform records the Task's requester. A Task attempt that the request runs itself
  serves the request's verified caller when the platform's Task answer names that User as
  `requester_user_uid` with `requester_identity_type` `human`; a Task attempt started by the
  platform's dispatch takes its requester from the dispatch's same two facts. Two new public
  functions:
  - `current_requester()` returns that person inside the turn (`uid`, `team_uids`), or `None` for
    Agent callers, the platform's other calls, local mode, a runtime that is not hosted, and code
    outside a turn;
  - `requester_client()` returns a client bound to the turn. `request(method, path, ...)` calls a
    platform API path with the runtime's credential and `X-MainSequence-Acting-For-Session`,
    `X-MainSequence-Lease-Holder` and `X-MainSequence-Lease-Token`, sent only to the platform base
    URL. `call_release(release_uid, method, path, ...)` obtains access through
    `resolve-runtime-access` and calls the application with only its bearer token, kept for the
    turn while it is valid. A 403 whose `code` is `requester_binding_invalid` or starts with
    `runtime_lease_` raises a `PermissionError` with that code, and without a requester
    `requester_client()` raises one at once.

  The assertion stays in its request's scope and goes only to the turn start, Task creation or Task
  continuation of that request. It is not sent once expired, never by the turn start of a Task
  attempt, never on the platform's own calls, and never in local mode. The assertion, the lease
  proof, the runtime credential and application tokens never reach a log line, a persisted entry,
  model context, a tool result, the UI stream or history, and the binding ends with the turn. The
  `tau-project-customization` skill teaches tools to use both functions, to return only business
  results, and states what people are told about this access. Upgrade note: nothing changes for
  an Agent that does not use them. Requester-bound calls need a platform that records turn and Task
  requesters; until it does, `current_requester()` returns `None`. See the 2026-10-06 amendment of
  ADR 0019 ([issue #66](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/66)).
- `MainSequenceClient.list_model_providers(organization_environment_uid=...)` reads the
  model-provider catalog of that Organization Environment. It raised `TypeError` instead, so
  local-mode chat could not list the providers of a configured Environment through
  `GET /api/chat/model-providers`. The Environment is now sent as the `organization_environment_uid`
  query parameter, as the other list calls send theirs; the call without an Environment is
  unchanged ([issue #68](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/68)).
- A hosted runtime admits the Agent that delegated to a child session. When Agent A delegates to
  Agent B through `a2a.send_message`, the platform creates B's child session for the person who
  owns A's session, and A addresses it with its own credential, so the caller assertion names A's
  workload User. B's runtime refused every such request with 403. It now also admits that caller
  when the session's `parent_session_agent_uid` names an Agent and the platform's directory
  (`GET /api/v1/users/<uid>/`, read with the runtime credential) shows the caller as a workload
  User whose `agent_uid` is that Agent: Message send and stream, JSON-RPC, and Task continuation,
  reads, list and cancel. The `X-Caller-*` headers never admit a caller. A session without a
  parent, another Agent's workload, and a person who is not the owner still get 403, and a lookup
  that fails refuses the request. One request looks a User up at most once, and nothing is kept
  after it. The admitted Agent is never a requester: `current_requester()` stays `None` in its
  turns and in the Task attempts its requests run. See the 2026-10-06 amendment of ADR 0019
  ([issue #67](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/67)).

## 2.0.2 — 2026-10-06

- Runtime credentials require the projected workload identity token file. The runtime credential
  exchange proves the credential only with the token in the file that
  `MAINSEQUENCE_RUNTIME_IDENTITY_TOKEN_FILE` names, read again for every exchange, and every
  exchange request carries exactly `credential_id` and `workload_identity_token`. The bootstrap
  secret mode is removed: the SDK no longer reads `MAINSEQUENCE_RUNTIME_CREDENTIAL_SECRET` and never
  sends `credential_secret`, and `TauSDKSettings` no longer has a `runtime_credential_secret` field.
  Managed startup without `MAINSEQUENCE_RUNTIME_IDENTITY_TOKEN_FILE` fails with
  `Missing runtime credential settings: MAINSEQUENCE_RUNTIME_IDENTITY_TOKEN_FILE`, and a missing,
  unreadable, or empty token file fails the exchange with an error that names the file. There is no
  fallback. Retries after HTTP 429 and 503, the immediate failure on HTTP 401, and the rule that
  the token never leaves the exchange are unchanged; the `proof` field of the
  `runtime.auth.exchange.*` log events is always `workload_identity_token`. Tau Board no longer
  reports whether `MAINSEQUENCE_RUNTIME_CREDENTIAL_SECRET` is set. Upgrade note: a runtime
  configured with `MAINSEQUENCE_RUNTIME_CREDENTIAL_SECRET` and no token file no longer starts; set
  `MAINSEQUENCE_RUNTIME_IDENTITY_TOKEN_FILE` to the path of the projected token. See the 2026-10-06
  amendment of ADR 0002.

## 2.0.1 — 2026-10-05

Published as 2.0.1: the number 2.0.0 belongs to a release that was yanked on 2026-09-19, and PyPI never reuses a version.

- `create_app()` installs request identity, so a hosted Agent starts on a platform launcher that
  requires it. The application declares it in `app.state.mainsequence_request_identity`:
  `{"installed": True, "mode": "assertion", "public_ingress": ()}` when Main Sequence hosts the
  runtime and `"mode": "local"` otherwise. Hosted means `MAINSEQUENCE_CALLER_AUTH_MODE=assertion`
  or any of `APP_NAME`, `FASTAPI_PUBLIC_BASE_URL`, `MAINSEQUENCE_CALLER_ASSERTION_ISSUER` or
  `MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL` set, the launcher's own rule. A hosted runtime admits a
  request only with the platform's signed assertion in `X-MainSequence-Caller-Assertion`: a
  platform assertion on `/internal/*`, a caller assertion on every other route, `/health`,
  `/ready` and `/version` included. It verifies the Ed25519 signature against the key set at
  `MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL`, refreshed once for an unknown `kid`, plus the exact
  type, the exact claim set, the issuer, the release in `APP_NAME`, the Environment in
  `MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID`, and a lifetime of at most 300 seconds. A missing,
  invalid, duplicated or wrong-kind assertion gets 401, and a key set that cannot be fetched gets
  503. The runtime no longer takes a caller from `X-User-UID` in hosted mode: a user turn is
  stamped with the verified `sub`, while Agent-caller provenance still comes from the gateway's
  `X-Caller-*` headers. Handlers read the verified caller from `request.state.user`. A hosted
  configuration that lacks a setting fails at `create_app()` and names it, and local mode refuses
  to start with the hosting settings. Outside hosting nothing changes. The SDK now depends directly
  on PyJWT (`crypto`) and `cryptography`, and still not on `mainsequence`. Upgrade note: callers of
  a hosted runtime must go through the platform, which forwards the assertion, and platform probes
  use the launcher's own endpoints. See ADR 0019
  ([#59](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/59)).
- A hosted runtime lets only a session's owner or an Organization admin address that session. The
  owner is the User the platform recorded as the session's `created_by_user_uid`, compared with the
  verified caller; an Organization admin is a caller whose assertion says `is_organization_admin`.
  Anyone else gets 403 before the runtime acts, on chat, the session model, session cancellation,
  A2A Message send and stream, Task get, cancel, subscribe and list, and the extended Agent Card,
  over REST and JSON-RPC alike. A Task list without `contextId` returns only Tasks of sessions the
  caller may address. The platform's own `/internal/*` calls are not subject to the check, and
  local mode keeps its own owner scope. See ADR 0019
  ([#60](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/60)).

## 1.4.0 — 2026-10-05

- A managed runtime can prove its runtime credential with a projected workload identity token
  instead of the bootstrap secret. With the new `MAINSEQUENCE_RUNTIME_IDENTITY_TOKEN_FILE` setting,
  the runtime credential exchange reads that file for every exchange, because the token in it is
  rotated, and sends `credential_id` with `workload_identity_token`. In this mode the SDK never
  reads or sends `MAINSEQUENCE_RUNTIME_CREDENTIAL_SECRET`, and the configuration check no longer
  requires it. A missing, unreadable, or empty token file is a configuration error that names the
  file, and the exchange never falls back to the secret. The token stays inside the exchange: it is
  not kept in the settings, the environment, or a file, and never appears in a log or an error
  message. Without the setting, the exchange sends the secret as before. In both modes, an
  exchange answered with HTTP 429 or 503 is sent again up to three times, after waiting as long as
  `Retry-After` asks (at most 60 seconds) or 1, 2, then 4 seconds without it; a longer
  `Retry-After` fails at once. HTTP 401 fails at once, without a retry or another proof. The
  `runtime.auth.exchange.completed` log event names the proof in `proof` and now also reports
  failed exchanges. See the 2026-10-05 amendment of ADR 0002
  ([#56](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/56)).
- Printing or logging the settings no longer shows the runtime credential secret. `repr()` and
  `str()` of `TauSDKSettings` showed `MAINSEQUENCE_RUNTIME_CREDENTIAL_SECRET` in plain text, and so
  did every log event that carried the settings object. Three other objects showed a credential
  the same way, and now leave it out of `repr()` and `str()`:
  - `AccessToken`: the Main Sequence access token;
  - `ProviderCredential`: the key that an `organization_custom` credential carries in `headers`;
  - `TauRuntimeBootstrap`: the hydrated provider credentials in `provider_credentials`.

  A settings validation error no longer repeats the configured values. When the secret or a
  local token was the last value configured, the error printed its last characters. The error
  still names the variable and the problem. The SDK reads and sends every value as before, and
  `runtime_credential_secret` is still a `str`
  ([#57](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/57)).

## 1.3.0 — 2026-10-05

- Project skills stay available with `TAU_EXCLUDE_BASE_TOOLS=true`. Tau lists skills in the system
  prompt only when a tool named `read` exists, so excluding the four coding tools also removed
  every skill in `.tau/skills/`. The SDK now registers a `read` tool in their place that opens only
  the files of the skills Tau discovered for the session: a skill's `SKILL.md` and the files in its
  directory, such as `references/*.md`. It rejects every other path, including other workspace
  files, system paths, `..` escapes, and symlinks that resolve outside the skill, so the process
  environment and its credentials stay out of reach. It keeps Tau's `offset`, `limit`, and output
  limits. With both exclusions set, the catalog is project tools, this `read`, and the two Task
  controls. In this mode a project extension that registers `read` fails on session load and on
  reload. With base tools included nothing changes. See the 2026-10-05 amendment of ADR 0011
  ([#54](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/54)).

## 1.2.14 — 2026-10-01

- The repository structure reference now shows Tau Board: the tree lists `packages/tau-board/` and
  `tests/e2e/`, and the wheel is described as containing both the `ms_tau_sdk` and `ms_tau_board`
  import packages, Tau Board's static assets, and the `ms-tau` and `tau-board` commands.
  Documentation only; the package is unchanged from 1.2.13.

## 1.2.13 — 2026-09-30

- Local mode no longer needs a token in the environment or in the project `.env`. With neither
  `MAINSEQUENCE_ACCESS_TOKEN` nor `MAINSEQUENCE_REFRESH_TOKEN` set, it asks a Main Sequence CLI
  for the access token with `mainsequence auth token --json`: log in once with
  `mainsequence login`. The SDK looks for the CLI in the new `MAINSEQUENCE_CLI` setting, then
  beside the Python interpreter, then on `PATH`. It keeps the token in memory, reuses it until 60
  seconds before it expires, and asks again after a rejected request. It refuses an answer for
  another backend. A missing CLI, a CLI too old for the command, a missing or expired session, a
  machine without a credential store, a time-out, and malformed output each have their own error.
  The SDK still does not depend on or import the `mainsequence` package and does not read the
  CLI's credential store. The token pair stays supported in the process environment, for
  launchers and CI, and with both tokens set the CLI is never run. A pair read from the project
  `.env` file still works but is deprecated: startup logs one warning that names the file and the
  two variables, and `mainsequence refresh-token` run in that directory removes them. `/health`
  and `/ready` report the source in `mainsequence_auth_source` (`cli`, `environment`, or
  `env_file`; `null` in managed mode), and Tau Board shows it in Connect. The owner scope of local
  chat sessions and direct A2A conversations is derived from the subject of the CLI token, so a
  user keeps the same local sessions with either source. See the 2026-09-30 amendments of ADR 0005
  and ADR 0017.
- Tau Board again reads the local state the SDK writes. 1.2.12 raised the local SQLite schema
  version to 6 without raising the version Tau Board accepts, so the board refused every store
  that 1.2.12 had created or opened: the State, session, Task, and Task-log views returned
  "Unknown Tau local SQLite schema version". Schema 6 only adds the `local_chat_sessions` table,
  and the board's queries are unchanged. The board still accepts exactly one schema version, so a
  store last opened by 1.2.11 or earlier is refused until Tau starts once and migrates it. A Board
  test now reads a store written by the SDK's local backend, so a schema change the board has not
  followed fails the Board suite.

## 1.2.12 — 2026-09-27

- Local `/api/chat` sessions now survive a UI reload and a Tau restart. Local mode records each chat
  session and adds `GET /api/local/v1/chat-sessions` to list them and
  `GET /api/local/v1/chat-sessions/{sessionUid}/history` to read one back. The history uses the
  shape of the platform's `GET /api/v1/agent-sessions/{uid}/history/`: user and assistant text,
  reasoning, and tool calls with their arguments, results, and `isError`, projected from the Tau
  transcript by the platform's rules. A turn still running is returned in `inProgressMessage`.
  `GET /api/local/v1/agent` returns the Agent's name and description from the workspace's
  `.agents/agent_card.json`. A local chat turn now runs to its durable end when its client
  disconnects or reloads, and only `POST /api/chat/session/cancel` stops it. A second turn for a
  session that is still running returns 409 `session_busy`. After a Stop, the next turn in a local
  session used to fail with "Runtime cancellation was requested" until the idle runtime was
  evicted; the session's next turn now runs on a fresh runtime. Managed chat behavior is unchanged.
  With `MAINSEQUENCE_TAU_TRUSTED_ORIGINS` set, CORS also exposes `X-Agent-Session-Uid` and
  `x-vercel-ai-ui-message-stream`. See ADR 0018. Fixes #47.
- Added `MAINSEQUENCE_TAU_PROVIDER_TIMEOUT_SECONDS`, the HTTP timeout for model-provider calls.
  It was fixed at 60 seconds for every provider hydrated from the platform, with no setting
  or environment variable to change it. A self-hosted OpenAI-compatible provider such as an
  Ollama gateway sends no bytes until its first token, so a cold model load plus a long
  prompt exhausted all three attempts, and Tau reported only an empty transport failure. The
  default stays 60 seconds, and an explicit `timeout_seconds` passed to `ProviderFactory.build`
  still takes precedence.

## 1.2.11 — 2026-09-27

- Added authenticated-process-scoped discovery and bounded hydration for direct local A2A Message
  conversations. The SDK now persists exact public requester/responder Messages independently from
  Tau execution entries, returns stable context and Message identities across restart, supports
  cursor pagination and exact completed-request replay, and exposes
  `GET /api/local/v1/conversations` plus its bounded Message-history route. Existing internal
  sessions are not heuristically reconstructed. Fixes #45.
- Added a version-locked `tau-ai==0.4.2` compatibility patch for OpenAI-compatible transport
  failures that exhausted retries with an empty terminal message. The SDK now preserves the
  concrete HTTPX error type, transport phase, retry evidence, total provider duration, one failure
  UID, and privacy-filtered traceback locations without changing the imported Tau package. Tau
  Board groups the propagated lifecycle records and renders a human-readable failure incident
  before the raw event JSON. The patch is tracked upstream in
  [huggingface/tau discussion 745](https://github.com/huggingface/tau/discussions/745) and must be
  removed, not retargeted, when Tau publishes a conforming fix.

## 1.2.10 — 2026-09-26

- Restored the managed A2A Task creation and continuation adapter removed before the 1.2.9
  release. It sends the platform's required snake_case `message_id` and `reference_task_ids` fields
  and omits empty `extensions`, which the backend defaults. Local Task messages retain the
  complete A2A binding shape. A nonempty extension URI list on a managed Task returns HTTP 400
  until the backend can persist it. A clean-wheel check now guards this contract. Fixes #42.

## 1.2.9 — 2026-09-26

- Added bounded A2A Task Message history with hard-cut A2A v1 role projection, canonical durable
  status Messages, exact idempotent settlement replay, and reference-only status events.
- Correlated every Task attempt with one immutable Tau turn and exact entry boundaries, including
  local Task-owned lease fencing, committed/abandoned resolution, and late-write rejection.
- Rebuilt Tau Board Task detail around Overview, Conversation, Result, Execution, and Technical
  evidence, with byte-exact streamed Artifact reconstruction and bounded secret-redacted execution
  entries.
- Guaranteed A2A failure observability: standard terminal failed status events, conformant safe
  status Messages, explicit terminalization-unknown transport errors, and bounded request waiting.
- Added SDK-owned local Task reconciliation. Unclaimed submitted Tasks resume after restart;
  exhausted starts fail terminally, while stale working attempts with uncertain side effects fail
  as ambiguous instead of being blindly executed twice. Health, structured logs, and Tau Board now
  expose recovery and failure evidence.
- Added Tau Board's Agent view for readable effective Agent Card inspection, source-grouped tool
  catalog inspection, project extension diagnostics, and bounded registered-entry source viewing.
- Added an explicit local project-tool workbench with schema-generated inputs, authoritative
  validation, short-lived single-use confirmation, exact loaded-tool execution, streamed bounded
  results, timeout and cancellation. It does not call the model or write conversation/Task history;
  project code still has its normal real side effects.
- Added creation and completion/status timing to the A2A Task view. Completion uses the standard
  A2A `task.status.timestamp`; creation is joined from Tau's existing local SQLite Task state, so
  the wire contract remains standard.

## 1.2.8 — 2026-09-24

- Added independent `TAU_EXCLUDE_BASE_TOOLS` and `TAU_EXCLUDE_MAINSEQUENCE_MCP` process settings.
  Deployments can expose only project extension tools plus the two required A2A Task controls.
  The runtime skips MCP connection and resource guidance when excluded, rejects project overrides
  of the Task controls, and checks the effective catalog on load and after extension reload.
- Documented the settings for managed workflow `env_vars` and local runtimes in ADR 0011, the
  reference guides, and the version-matched `tau-project-customization` skill.

## 1.2.7 — 2026-09-21

- Bundle the local Tau Board command, Python package, and UI assets in the `ms-tau-sdk` wheel.
  `ms-tau-sdk[tau-board]` now selects Board's tested dependency bounds without requiring a
  second PyPI project. The Board remains a separate local process. SDK releases no longer wait
  for an unpublished `ms-tau-board` distribution.
- A merge to `main` is the release. The release workflow runs on the merge instead of on a
  hand-pushed tag: it publishes the version `pyproject.toml` declares, creates the tag `vX.Y.Z` and
  the GitHub release after the upload, and brings the release merge and the next patch number to
  `development` in one push, so no `X.Y.Z.devN` can follow the final `X.Y.Z`. A merge that still
  declares a released version, or whose tag already names another commit, publishes nothing.
- Stopped discarding the only diagnostic a message-less provider failure carries. When Tau ends a
  turn with `stopReason: "error"` and no `errorMessage`, the status code from the `provider_error`
  diagnostic is composed into the message the user sees (`Provider error (HTTP 402)`) instead of
  the bare `Provider error` constant, `agent.model.failed` now emits `status_code`, and the
  assistant-ui `error` frame carries `status` and `error_code`. An unpaid account and a
  misconfigured credential are distinguishable again, in the stream and in the logs. The
  message/body split is unchanged: the provider's message is still forwarded verbatim and its raw
  response body still never leaves the process.

## 1.2.6 — 2026-09-21

- Made `pyproject.toml` the only source of the version. `development` declares the release being
  worked toward, development releases are that number with `.devN`, and the final release is the
  same number as a tag on `main`. The repository used to say `1.2.5` while it published
  `1.2.6.devN`, and tagging `v1.2.6` then failed against `pyproject.toml`. PyPI is now read only as
  a guard that refuses a development build of an already released version, and the release
  workflow raises the patch number on `development` after it publishes.
- Stopped sending `execution_context` in local-mode provider hydration. The backend never declared
  the field on `POST /api/v1/model-provider-credentials/hydrate/` and dropped it silently;
  authentication already distinguishes local development from runtime execution, so the request
  carries no execution-context discriminator.
- Moved durable Tau runtime state out of the installed package. Built-in extension state, provider
  credentials, project trust, and agent-call diagnostics now live under
  `MAINSEQUENCE_TAU_STATE_ROOT/<workspace-hash>`, defaulting to an XDG-style user state directory,
  instead of `ms_tau_sdk/resources/`. An installed wheel no longer writes to its own site-packages
  directory, so a read-only install works, and a test run no longer leaves runtime files in `src`
  for the next build to package. Managed-mode and local-mode behavior is otherwise unchanged.
- Made the release gate reject runtime residue. `scripts/verify_distribution.py` now holds an
  explicit allowlist of the entries and file types the package ships, and refuses any `state/`
  directory, so this class of leak fails the gate instead of shipping.
- Adopted one branch and release standard. A final release is a `vX.Y.Z` tag on `main`, and the
  publish workflow refuses a tag whose commit `main` does not contain. Every push to `development`
  publishes one `X.Y.Z.devN` release automatically, after the same quality gate as `quality.yml`
  and only when it passes. `pip` and `uv` ignore development releases unless one is pinned exactly.
- Made `pyproject.toml` the only file that declares the version. The consumer fixture resolves the
  SDK from the checkout instead of naming a version, and the contract tests read the declared
  version rather than repeating it.

## 1.2.5 — 2026-09-19

- Persist local-mode operational events as workspace-scoped, rotated, private JSON Lines while
  retaining console sinks and leaving managed-mode logging unchanged.
- Preserve exception types and traceback locations without persisting raw exception messages.

## 1.2.4 — 2026-09-19

- Retired Agent-targeted one-shot responses, the deployment execution snapshot setting, and
  Agent-UID-only provider hydration. Chat, local and durable A2A, and session snapshots remain.
- Aligned managed AgentTask execution with the platform's canonical Task actions for dispatch claim,
  attempt start and settlement, and output create, append, and finalize. Removed the nonexistent
  attempt-Message and caller-delivery backend routes; signed caller delivery now persists its
  idempotent platform event before the runtime acknowledges the platform's push.

## 1.2.3 — 2026-09-18

- Hard-cut the managed runtime contract to the canonical Tau 0.4.2 handshake: lease acquire and
  renew requests no longer send the retired `lease_purpose` field, and `tau_runtime_version`
  identifies the installed `tau-ai` distribution instead of the SDK package version.
- Added the Tau 0.4.2 `custom_message` discriminator to typed durable-entry responses.

## 1.2.2 — 2026-09-18

- Replaced the retired AgentSession `checkpoint-lease/*` client routes with the canonical
  harness-neutral `runtime-lease/*` acquire, renew, and release routes.
- Aligned internal A2A task-dispatch and caller-delivery signals with the platform's current contract.

## 1.2.1 — 2026-09-17

- Added durable local-mode A2A Message and Task execution across REST, JSON-RPC, and SSE, backed by
  the workspace SQLite store without creating platform Agent or AgentSession records.
- Narrowed `local_mode_capability_unsupported` to agent-targeted responses and internal/platform
  routing features that genuinely require registered identity or callback delivery.
- Expanded the packaged local-development skill and public documentation with the exact local A2A
  persistence, identity, restart, polling, and unsupported-routing boundaries.

## 1.2.0 — 2026-09-17

- Unified managed and local backend selection on the established `MAINSEQUENCE_ENDPOINT`
  environment variable.
- Added explicit `ms-tau skills sync`, `list`, and `path` commands with an atomically managed
  `.agents/skills/ms_tau_sdk/` namespace and version provenance.
- Moved TAU repository integration, local development, project customization, and A2A host-adapter
  guidance into skills packaged with the SDK.
- Defined the hard ownership boundary that leaves platform ontology and canonical A2A semantics in
  the platform while keeping SDK-versioned implementation mechanics in this distribution.

## 1.1.1 — 2026-09-17

- Fixed local-mode provider hydration to preserve the canonical credential envelope consumed by
  the shared Tau runtime parser, so a hydrated credential reaches provider execution.
- Added focused parser coverage and an end-to-end local chat regression through the real Tau
  session runtime.

## 1.1.0 — 2026-09-17

- Added authenticated local development mode: workspace-scoped SQLite Tau state, lazy local chat
  sessions, explicit provider/model selection, dependency-free user-JWT refresh, real Main
  Sequence provider hydration and MCP, and typed rejection of registered-agent orchestration.
- Added a release guard that forbids a `mainsequence` distribution dependency or package import;
  the local authentication boundary is environment variables plus the public HTTP refresh API.

## 1.0.0 — 2026-09-16

- Established Main Sequence TAU SDK as the `ms-tau-sdk` Python distribution, `ms_tau_sdk`
  namespace, and `ms-tau` process command.
- Made every process project-workspace-bound and exposed `create_app` plus `TauSDKSettings` as the
  public construction surface.
- Preserved the existing Main Sequence transports, runtime-credential client, provider hydration,
  durable and sessionless Tau execution, persistence, streaming, A2A, MCP, and lifecycle behavior.
- Adopted Tau-native project `.tau` configuration and project-owned extensions with no parallel SDK
  prompt configuration or deployment enable flag.
- Removed container, Compose, Kubernetes, image, overlay, wheelhouse, and optional web/search/video
  tool ownership from this project.
- Added allowlisted wheel/sdist verification, isolated installed-process checks, release checksums,
  dependency/provenance metadata, build attestation, and PyPI trusted-publishing automation.
- Declared the reviewed Python API, command, settings, project-configuration, and tested wire
  contracts as the first stable compatibility surface.
- Removed residual provider-specific image-build and push material from the historical archive.
