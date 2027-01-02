# Agent telemetry contract

**Schema version: 1**

This is the reference for the Agent lifecycle log lines, the `agent.*` events a runtime writes for
each run, turn, model call, tool call and handoff. Use it to build monitoring, usage reports or
analytics on them. It defines each field, what the numbers measure, how the lines relate, and what
may change.

Every lifecycle line carries `event_schema_version`. It is an integer, and it is on no other line.
A lifecycle line without it was written by a release before 3.0.13, which this contract does not
cover.

The lines are JSON objects, one per line, on the runtime's standard output. This contract adds no
transport. The rest of the runtime's log lines, such as `http.request.*` and `dependency.call.*`,
are described in the [runtime contract](./runtime-contract.md#distributed-tracing) and are not
versioned here.

## Events

| Event | Written when | Terminal |
| --- | --- | --- |
| `agent.run.accepted` | A prompt for a session is accepted, before the session loads | No |
| `agent.run.started` | The session is loaded and the run starts | No |
| `agent.run.completed` | The run ended normally | Yes |
| `agent.run.failed` | The run failed or reached its time limit | Yes |
| `agent.run.cancelled` | The run was stopped | Yes |
| `agent.turn.started` | The run's turn starts | No |
| `agent.turn.completed` | The turn ended normally, and it is saved | Yes |
| `agent.turn.failed` | The turn failed or reached its time limit | Yes |
| `agent.turn.cancelled` | The turn was stopped | Yes |
| `agent.model.started` | A model call's reply opens, once the provider answers | No |
| `agent.model.completed` | The model's reply ended normally | Yes |
| `agent.model.failed` | The model call failed, or was stopped | Yes |
| `agent.tool.started` | A tool call starts | No |
| `agent.tool.completed` | A tool call ended, and Tau does not mark it as failed | Yes |
| `agent.tool.failed` | A tool call ended, and Tau marks it as failed | Yes |
| `agent.handoff.started` | The Agent sends work to another Agent; see [Handoffs](#handoffs) | No |
| `agent.handoff.completed` | The send was answered or accepted | Yes |
| `agent.handoff.failed` | The send failed, or its answer was lost | Yes |

A run has one turn. Their terminal lines are two records of the same work and carry the same
measurements.

**A started line can be the last one.** Do not wait for a terminal line without a limit:

- When a turn reaches its time limit, or its client disconnects, a model call, tool call or handoff
  that is open then writes no terminal line. The turn and the run do. Whether the work of such a
  handoff arrived is unknown.
- When the process is killed, no terminal line is written at all.
- When a session fails to load, `agent.run.accepted` is the only line.

## How to read the tables

- **On** says which of the section's events carry the field. `all` is every event of the section,
  `terminal` its `completed`, `failed` and `cancelled` events. A field that is `optional` can be
  absent; any other is always there.
- **Type** says `or null` when the field can be there without a value. Null and absent both mean
  the runtime does not know. Neither means zero.
- **Use** says what monitoring may do with the field; see [Safe use](#safe-use).

### Every lifecycle line

| Field | Type | On | Use | Meaning |
| --- | --- | --- | --- | --- |
| `event` | string | all | safe | The event's name |
| `event_schema_version` | integer | all | safe | The version of this contract the line follows |
| `event_id` | string | all | safe | A UUID, unique to the line. Use it to drop duplicates |
| `timestamp` | string | all | safe | When the line was written: ISO 8601, UTC |
| `message` | string | all | safe | Fixed text for people. Do not match on it |
| `level` | string | all | safe | `info`, `warning` or `error` |
| `severity` | string | all | safe | `level` in capitals |
| `logger` | string | all | safe | The logger's name. Not stable |
| `component` | string | all | safe | The part of the runtime that serves the work. Not stable |
| `sdk_version` | string | all | safe | `ms-tau-sdk/<version>` |
| `runtime_instance_uid` | string | all | safe | The runtime process, new each time it starts |
| `request_id` | string or null | all | identifier | The HTTP request the work runs in; null in detached work |
| `session_uid` | string | all | identifier | The same as `agent_session_uid` |
| `agent_session_uid` | string | all | identifier | The session |
| `agent_uid` | string | all | identifier | The Agent the session belongs to |
| `agent_run_uid` | string | all | identifier | The run, new for each prompt |
| `turn_uid` | string | all | identifier | The turn. The platform stores the turn under it |
| `trace_id` | string | all, optional | identifier | The W3C trace. Absent, with the next three, when the work is in no trace |
| `span_id` | string | all, optional | identifier | The span of the run, turn, call or handoff the line is about |
| `parent_span_id` | string | all, optional | identifier | The span it is in |
| `trace_sampled` | boolean | all, optional | safe | The trace's sampled flag |

### Runs and turns

| Field | Type | On | Use | Meaning |
| --- | --- | --- | --- | --- |
| `agent_type` | string | all | safe | `tau_coding` |
| `is_streaming` | boolean | run.accepted, run.started, turn.started | safe | Always true |
| `input_size_bytes` | integer | run.accepted | safe | The prompt's size in UTF-8 |
| `provider` | string | run.started, turn.started, terminal | safe | The provider the session is configured with |
| `model` | string | run.started, turn.started, terminal | safe | The model the session is configured with |
| `terminal_status` | string | terminal | safe | `completed`, `failed`, `cancelled` or `timed_out` |
| `outcome` | string | terminal | safe | `success`, `failed` or `cancelled`. A turn that timed out is `failed` |
| `error_type` | string or null | terminal | safe | The kind of failure, an open set: an exception's class name, or `ProviderError`, `AssistantError` or `AssistantAborted`. Null on success |
| `duration_ms` | number | terminal | safe | From the run's start to its end, with saving the turn included and loading the session left out |
| `execution_duration_ms` | number | terminal | safe | The same span of time by a second clock. Use `duration_ms` |
| `first_token_ms` | number or null | terminal | safe | From the run's start to the turn's first text, with the calls before it included. Null when the turn wrote no text |
| `model_calls` | integer | terminal | safe | How many model calls started |
| `tool_calls` | integer | terminal | safe | How many tool calls started |
| `handoffs` | integer | terminal | safe | How many sends to another Agent started, failed ones included; see [Handoffs](#handoffs) |
| `input_tokens` | integer | terminal, optional | safe | The turn's total; see [Token usage](#token-usage) |
| `output_tokens` | integer | terminal, optional | safe | The turn's total |
| `cached_input_tokens` | integer | terminal, optional | safe | The turn's total |
| `cache_write_tokens` | integer | terminal, optional | safe | The turn's total |
| `reasoning_tokens` | integer | terminal, optional | safe | The turn's total, over the calls that reported it |
| `total_tokens` | integer | terminal, optional | safe | The turn's total |
| `provider_error_type` | string or null | terminal, optional | safe | This field and the seven after it are there when the turn ended on a failed model call, and repeat that call's; see [Model calls](#model-calls) |
| `transport_phase` | string or null | terminal, optional | safe | As on the model call |
| `provider_attempts` | integer or null | terminal, optional | safe | As on the model call |
| `retry_exhausted` | boolean or null | terminal, optional | safe | As on the model call |
| `provider_duration_ms` | number or null | terminal, optional | safe | How long the provider call took, by the provider client's clock |
| `diagnostic_source` | string or null | terminal, optional | safe | As on the model call |
| `failure_uid` | string or null | terminal, optional | identifier | As on the model call |
| `provider_failure_summary` | string or null | terminal, optional | safe | As on the model call |

### Model calls

| Field | Type | On | Use | Meaning |
| --- | --- | --- | --- | --- |
| `model_call_uid` | string | all | identifier | The call, the same on its started and terminal lines |
| `model_provider` | string | all | safe | The provider the session is configured with, not one the reply names |
| `model_name` | string | all | safe | The model the session is configured with, not one the reply names |
| `model_operation` | string | all | safe | `response` |
| `model_attempt` | integer | all | safe | 1, or one more than the failed call just before it in the turn when that failure was `retryable`; see [Model retries](#model-retries) |
| `duration_ms` | number | terminal | safe | From when the reply opens to its end, without the wait for the provider to answer. On a failure, the provider client's own measurement when it gives one |
| `model_duration_ms` | number | terminal | safe | The same as `duration_ms` |
| `model_first_token_ms` | number or null | terminal | safe | From the request to the call's first text, thinking or tool call, so it can be longer than `duration_ms`. By Tau's clock; without Tau's measurement, from when the reply opens. Null when the call produced none |
| `outcome` | string | terminal | safe | `success`, `failed` or `rate_limited`. A call that was stopped is `failed`, with `model_error_type` `AssistantAborted` |
| `rate_limited` | boolean | terminal | safe | Whether the provider refused the call for its rate |
| `provider_request_id` | string or null | terminal | identifier | Always null with Tau 0.4.2 |
| `finish_reason` | string or null | completed | safe | Always null with Tau 0.4.2 |
| `model_error_type` | string | failed | safe | The kind of failure, an open set |
| `status_code` | integer or null | failed | safe | The provider's HTTP status |
| `retryable` | boolean | failed | safe | Whether the failure is of a kind that may be tried again. It does not say that it was |
| `retry_exhausted` | boolean or null | failed | safe | Whether the provider client used up its own retries |
| `provider_attempts` | integer or null | failed | safe | How many requests the provider client made inside this one call |
| `transport_phase` | string or null | failed | safe | Where a transport failure happened, an open set |
| `diagnostic_source` | string or null | failed | safe | What reported the failure, an open set |
| `failure_uid` | string or null | failed | identifier | Names the failure on the other lines about it |
| `provider_failure_summary` | string or null | failed | safe | Text the runtime composes from the fields above. Never the provider's own |
| `input_tokens` | integer | terminal, optional | safe | Input that was neither read from nor written to the cache |
| `output_tokens` | integer | terminal, optional | safe | Output, reasoning included |
| `cached_input_tokens` | integer | terminal, optional | safe | Input read from the cache |
| `cache_write_tokens` | integer | terminal, optional | safe | Input written to the cache |
| `reasoning_tokens` | integer | terminal, optional | safe | The part of `output_tokens` spent on reasoning. Absent when the provider does not say |
| `total_tokens` | integer | terminal, optional | safe | The call's total |

### Tool calls

| Field | Type | On | Use | Meaning |
| --- | --- | --- | --- | --- |
| `tool_call_uid` | string | all | identifier | The call's id, chosen by the model provider. Unique in its turn; use it with `turn_uid` |
| `tool_name` | string | all | safe | The tool's name, as the model calls it |
| `tool_category` | string | all | safe | `other`: Tau does not say |
| `target_system` | string or null | all | safe | Null: Tau does not say |
| `side_effect_class` | string | all | safe | `unknown`: Tau does not say |
| `approval_required` | boolean | all | safe | False: Tau does not say |
| `approval_outcome` | string | all | safe | `not_required`: Tau does not say |
| `duration_ms` | number | terminal | safe | From the call's start to its end |
| `outcome` | string | terminal | safe | `success` or `failed` |
| `tool_outcome` | string | terminal | safe | The same as `outcome` |
| `tool_error_type` | string or null | terminal | safe | `ToolError` on a failure, null otherwise. An open set |
| `retryable` | boolean | terminal | safe | Whether the failure is of a kind that may be tried again. Always false for `ToolError` |
| `result_size_bytes` | integer or null | terminal | safe | The result's size as JSON |

### Handoffs

A handoff is work an Agent sends to another with the platform's `a2a.send_message` tool, which the
model calls as `mainsequence__a2a_send_message`. Each send has the two lines of its tool call and
two of its own, with the same `tool_call_uid`.

| Field | Type | On | Use | Meaning |
| --- | --- | --- | --- | --- |
| `handoff_uid` | string | all | identifier | The handoff, the same on its two lines |
| `tool_call_uid` | string | all | identifier | The tool call that sends; see [Tool calls](#tool-calls) |
| `source_agent_uid` | string or null | all | identifier | The Agent that hands over, which is the line's `agent_uid` |
| `target_agent_uid` | string or null | all | identifier | The Agent that receives |
| `parent_agent_session_uid` | string or null | all | identifier | The session that hands over, which is the line's `agent_session_uid` |
| `child_agent_session_uid` | string or null | all | identifier | The session that receives |
| `child_task_uid` | string or null | all | identifier | The Task the work was sent as. Null on a completed handoff that was a Message |
| `handoff_reason_code` | string | all | safe | `delegation`. An open set |
| `handoff_outcome` | string | terminal | safe | What became of the send: `completed`, `failed` or `unknown` |
| `outcome` | string | terminal | safe | `success` or `failed`. An `unknown` handoff is `failed` |
| `error_code` | string or null | terminal | safe | The platform's code for the failure, an open set. Null on success, and when it gave none |
| `duration_ms` | number | terminal | safe | From the send's start to its answer. For a Message that includes the other Agent's turn |

**The receiver can be known only at the end.** An id that is not known is null, never a
placeholder. A send to a handle names the Agent and learns the session from the answer. A send to
an existing Task names only the Task. Read the receiver from the terminal line.

**What the outcome proves** is about the send, and not about the work:

- `completed`: the other Agent answered the Message, or accepted the Task. An accepted Task is not a
  finished one. Follow the Task, or the other Agent's own lines, for how the work ended.
- `failed`: the send did not succeed. It does not prove that the other Agent did nothing: with
  `a2a_message_limit_exceeded`, for example, it took the Message and did not answer in time.
- `unknown`: the answer was lost, and the work may have arrived. Either the platform says so, with
  `a2a_transport_outcome_ambiguous`, or the runtime's own call to the platform raised after it was
  passed on, for example at its time limit. Look before sending the work again.

**The tool call's line says something else.** A send that the platform refuses is
`agent.handoff.failed` and also `agent.tool.completed`, because Tau does not mark an error result
as a failure; see [Failures](#failures). Count failed sends from the handoff lines.

**Follow the work by these ids, and not by the trace.** Whether the other Agent's lines share the
send's `trace_id` is up to the platform.

**What is not a handoff.** Reading, waiting for or cancelling a Task, and the calls that project
code makes itself.

### Context of the request or Task

A line also carries the context of the work it was written in, so these fields depend on how the
turn was started and where the runtime is hosted. All are optional.

| Field | Type | On | Use | Meaning |
| --- | --- | --- | --- | --- |
| `task_uid` | string | all, optional | identifier | The platform's Task the turn works on |
| `a2a_task_id` | string | all, optional | identifier | The Task's A2A id |
| `a2a_context_id` | string | all, optional | identifier | The A2A context, which is the session |
| `a2a_message_id` | string | all, optional | identifier | The A2A message, an id its sender chose |
| `a2a_request_id` | string | all, optional | identifier | The A2A request, an id its sender chose |
| `a2a_method` | string | all, optional | safe | The A2A method |
| `a2a_streaming` | boolean | all, optional | safe | Whether the A2A caller asked for a stream |
| `operation_uid` | string | all, optional | identifier | The detached work the turn runs in: the Task's uid for a Task |
| `origin_request_id` | string | all, optional | identifier | In detached work, the `request_id` of the request that started it |
| `causation_event_id` | string | all, optional | identifier | The event that caused detached work |
| `user_uid` | string | all, optional | identifier | The person who made the request |
| `principal_type` | string | all, optional | safe | `user` or `anonymous` |
| `auth_outcome` | string | all, optional | safe | Whether the request was authenticated |
| `caller_kind` | string | all, optional | safe | What the platform says called: a person or an Agent |
| `caller_agent_uid` | string | all, optional | identifier | The Agent that called |
| `subowner_issuer_uid` | string | all, optional | identifier | The application that names the session's subowner |
| `subowner_subject` | string | all, optional | identifier | The session's subowner, a person as the application names them |
| `baggage` | object | all, optional | exclude | What the caller claims about the work. Never identity |
| `is_streaming` | boolean | all, optional | safe | Whether the request's answer is a stream |
| `input_size_bytes` | integer | all, optional | safe | The size of the request's prompt in UTF-8 |
| `message_count` | integer | all, optional | safe | How many messages the request held |
| `http_method` | string | all, optional | safe | The request's method |
| `protocol` | string | all, optional | safe | The request's HTTP version |
| `content_type` | string | all, optional | safe | The answer's media type |
| `request_size_bytes` | integer | all, optional | safe | The request's size |
| `active_requests_at_start` | integer | all, optional | safe | Requests the process was serving when this one arrived |
| `cold_start` | boolean | all, optional | safe | Whether this is the process's first request |
| `process_uptime_ms` | number | all, optional | safe | The process's age when the request arrived |
| `runtime_kind` | string | all, optional | safe | `coding_agent` |
| `organization_uid` | string | all, optional | identifier | Where the runtime is hosted |
| `organization_environment_uid` | string | all, optional | identifier | Where the runtime is hosted |
| `code_repository_uid` | string | all, optional | identifier | The project the Agent is built from |
| `coding_agent_service_uid` | string | all, optional | identifier | The Agent's service |
| `deployment_run_uid` | string | all, optional | identifier | The deployment |
| `runtime_revision` | string | all, optional | safe | The deployment's revision |
| `code_revision` | string | all, optional | safe | The project's commit |
| `image_uid` | string | all, optional | identifier | The image |
| `image_digest` | string | all, optional | safe | The image's digest |
| `agent_config_revision` | string | all, optional | safe | The Agent configuration's revision |
| `toolset_revision` | string | all, optional | safe | The tool set's revision |
| `model_config_revision` | string | all, optional | safe | The model configuration's revision |

## How the lines relate

| From | To | Link |
| --- | --- | --- |
| A request | Its run | `request_id`. In detached work, such as a dispatched Task, it is null and `origin_request_id` names the request that started the work |
| A session | Its runs | `agent_session_uid` |
| A run | Its turn | `agent_run_uid` and `turn_uid`, both on every line of the two |
| A turn | Its model calls, tool calls and handoffs | `turn_uid` |
| A tool call | Its handoff, if it sends | `tool_call_uid`. The handoff's span is the tool call's child |
| A handoff | The other Agent's work | `child_agent_session_uid` is the `agent_session_uid` of the other Agent's lines, and `child_task_uid` their `task_uid` |
| A Task | Its turns | `task_uid` |
| A Task attempt | Its turn | Not on the lines. The platform's record of the attempt holds the `turn_uid` |
| A span | The span it is in | `parent_span_id`; see [Distributed tracing](./runtime-contract.md#distributed-tracing) |

Three relationships are not recorded, and are not to be guessed:

- Which model call asked for a tool call. Both name the turn.
- Whether a tool call repeats an earlier one. Tau does not retry tools, and a second call to the
  same tool is a new call the model chose to make.
- Which model call an earlier failed one was retried as, beyond their order in the turn.

### Model retries

A model call can be tried again at two levels, and the lines show them differently:

- **Inside one call.** The provider client repeats a request that failed. This is one model call,
  with one started and one terminal line. Only a call that fails in the end says how many requests
  were made, in `provider_attempts`. A call that succeeds after a retry looks like any other.
- **As a new call.** Tau starts another model call in the same turn. The failed call has its own
  terminal line, and the new one has its own `model_call_uid`. `model_attempt` counts up only when
  the failure was `retryable`. When the context was too long, Tau compacts the history and tries
  again, and both calls say `model_attempt: 1`, because that failure is not of a retryable kind.

So a turn can hold an `agent.model.failed` line and still end as `agent.turn.completed`. Count
failed turns from the turn lines.

## Failures

- **A failed tool call** is one Tau marks as failed: the tool raised, or the call was blocked,
  aborted or for an unknown tool. `tool_error_type` is `ToolError` for all of them. A tool call that
  was cancelled is not told apart from one that failed.
- **A failure Tau does not mark is logged as `agent.tool.completed`.** An MCP tool that answers with
  an error result is one: this covers the Main Sequence platform's tools and the tools of declared
  applications. The failure rate from these lines is a lower limit. Only an A2A send is read
  further: its [handoff](#handoffs) line says that it failed.
- **Cancellation.** A turn the user stops is `agent.turn.cancelled`, with `error_type`
  `AssistantAborted`. A turn whose client disconnected has `CancelledError`.
- **Error text is never on these lines.** Failures are named by kind.

## Token usage

The counts are what Tau reports for each reply. The SDK adds a turn's calls up and works out nothing
else. With Tau 0.4.2:

- `input_tokens`, `cached_input_tokens` and `cache_write_tokens` do not overlap. The whole input is
  the sum of the three.
- `reasoning_tokens` is part of `output_tokens`. Do not add the two.
- `total_tokens` is input, both cache counts and output together. For providers on the Responses
  API it is the provider's own number, and for the others Tau adds it up.
- A count is 0 when the provider reported 0 and also when it reported nothing. Only
  `reasoning_tokens` tells the two apart: it is absent when the provider did not say.
- All counts are absent when no reply carried usage.

**Add up one kind of line only.** `agent.model.*` lines carry one call's usage. `agent.turn.*` and
`agent.run.*` lines both carry the turn's total, over completed and failed calls. Adding the turn
and run lines counts everything twice, and adding the model lines too counts it three times.

**What the totals leave out.** Tau makes requests of its own that are not part of a reply, to
compact a long history and to name a session. They write no `agent.model.*` line, and their usage is
in no total. The provider's bill can therefore be higher than the sum of these lines. The lines
carry no cost.

### Worked example: usage per turn

[`multiple-model-calls.jsonl`](./agent-telemetry/v1/multiple-model-calls.jsonl) is one turn with
three model calls:

| Line | `input_tokens` | `cached_input_tokens` | `cache_write_tokens` | `output_tokens` | `total_tokens` |
| --- | --- | --- | --- | --- | --- |
| `agent.model.completed` | 1200 | 0 | 800 | 60 | 2060 |
| `agent.model.completed` | 150 | 2000 | 0 | 40 | 2190 |
| `agent.model.completed` | 90 | 2150 | 0 | 220 | 2460 |
| `agent.turn.completed` | 1440 | 4150 | 800 | 320 | 6710 |
| `agent.run.completed` | 1440 | 4150 | 800 | 320 | 6710 |

The turn used 6,710 tokens. To get that number, do one of these:

- Take `total_tokens` from the one terminal `agent.turn.*` line of each `turn_uid`.
- Or add up `total_tokens` over the terminal `agent.model.*` lines with the same `turn_uid`:
  2,060 + 2,190 + 2,460 = 6,710. Do this for usage per model call, or for a turn whose terminal line
  is missing.

Adding every line that has `total_tokens` gives 20,130, three times the usage. Drop duplicate lines
by `event_id` first in either case.

## Safe use

The lines never hold prompt or reply text, tool arguments or results, credentials, or the text of
an error. The fields they do hold are of three kinds:

- `safe`: monitoring may store it, group by it and show it. Tool names and models are chosen by
  projects, so expect many different values.
- `identifier`: use it to join lines. It names a person, a session, a Task or another resource, so
  before you show it to someone, or follow it to the thing it names, check that they have access to
  that thing. Holding the id is not access.
- `exclude`: do not copy it into monitoring. `baggage` holds whatever the caller of the request
  put there, which can describe people, and it is a claim that nothing verified.

A field that is not in this reference is not part of the contract. Treat it as `exclude`.

## What can change

A line follows one version of this contract. Within a version, the runtime may:

- add an event, an optional field, or a value to a set this page calls open;
- write a value where it wrote null, when the meaning here already allows it.

So ignore events and fields you do not know, and read an unknown value of an open set as "other".

These need a new version:

- removing or renaming an event or a field, or making a field optional that was always there;
- changing a field's type, unit or meaning, or the clock it is measured by;
- adding a value to a set this page lists in full, such as `outcome` or `terminal_status`.

A field that is going to be removed is first marked as deprecated here and in the
[changelog](../../CHANGELOG.md), with what replaces it, and is still written until the version that
removes it. A new version is announced in the changelog and gets its own examples. Read
`event_schema_version` on each line, because Agents on different SDK releases write to the same
logs.

## Examples

Each file is every lifecycle line of one real turn, run by the test suite with a scripted model
provider and a stand-in for the platform. The ids name nothing.

| File | What it shows |
| --- | --- |
| [`direct-chat.jsonl`](./agent-telemetry/v1/direct-chat.jsonl) | A chat request answered in one model call |
| [`dispatched-task.jsonl`](./agent-telemetry/v1/dispatched-task.jsonl) | A Task the platform dispatched: `task_uid`, no `request_id`, and the dispatch's trace |
| [`multiple-model-calls.jsonl`](./agent-telemetry/v1/multiple-model-calls.jsonl) | Two tool calls and three model calls, with their usage |
| [`model-retry.jsonl`](./agent-telemetry/v1/model-retry.jsonl) | A model call that failed because the context was too long, and the call that replaced it |
| [`failed-tool.jsonl`](./agent-telemetry/v1/failed-tool.jsonl) | A tool that raised, logged as failed, and an MCP tool that answered with an error, logged as completed |
| [`handoff.jsonl`](./agent-telemetry/v1/handoff.jsonl) | Work sent to another Agent twice, as a Message it answered and as a Task it accepted |
| [`failed-handoff.jsonl`](./agent-telemetry/v1/failed-handoff.jsonl) | A send the platform refused, and one whose answer was lost |
| [`cancellation.jsonl`](./agent-telemetry/v1/cancellation.jsonl) | A turn stopped while the model was replying |
