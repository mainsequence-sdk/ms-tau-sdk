# Tickets From An Agent

A ticket is a problem written down in one Organization Environment, for the Organization itself or
for Main Sequence support. A hosted Agent reaches tickets through the platform's own tools, which
the runtime offers to the model with the `mainsequence__` prefix like every other platform tool.
Nothing needs to be configured.

| Tool | What it does |
| --- | --- |
| `mainsequence__ticket_create` | Open a ticket: a `title`, a `description` and whom it is `addressed_to`, `organization` (default) or `support` |
| `mainsequence__ticket_list` | List the tickets the caller may read, by Environment, `state` or `addressed_to` |
| `mainsequence__ticket_get` | Read one ticket with its attachments and files |
| `mainsequence__ticket_update` | Change its `title`, `description` or `state` (`open`, `in_progress`, `resolved`, `closed`) |
| `mainsequence__ticket_escalate` | Send an Organization ticket to Main Sequence support |
| `mainsequence__ticket_comment_list` | List the comments the caller may read |
| `mainsequence__ticket_comment_create` | Write a comment seen by `everyone`, the `customer` only, or `support` only |
| `mainsequence__ticket_attachment_create` | Point the ticket at a record the caller can open: a deployment run, resource release, job run, Job, Agent, Agent session, GitHub issue or Artifact |
| `mainsequence__ticket_attachment_delete` | Detach a record; the record itself is untouched |

The Agent opens its tickets in its own Environment; it does not name one.

## Who opens the ticket

A call is made either for the person the turn serves or as the Agent, by the same rule as every
platform tool ([acting for the person](../reference/security-model.md#acting-for-the-person-acts_for_requester)):

- **The Agent acts for the person** (`acts_for_requester` is on and the turn serves a person). The
  ticket is opened for that person, who owns it, and the Agent's session is attached to it, with a
  log window from the session's start to the moment the ticket was opened (at most seven days). The
  ticket records the Agent too. The person needs to be allowed to open tickets in the Agent's
  Environment.
- **The call is the Agent's own.** The ticket is opened by the Agent's workload, which owns it,
  and no session is attached. Organization admins see it; nobody else does until it is shared, for
  example with `mainsequence__access_attach` on resource type `tickets`.

## What support sees

A ticket addressed to `support` is read by Main Sequence support staff, with the records it points
at and their logs. Sending a ticket to support can't be taken back. Comments with visibility
`customer` are never shown to support, and comments support writes with visibility `support` are
never shown to the Organization.

Do not put credentials, tokens or secret values in a ticket, its comments or its files.

## Logs

A ticket stores no log text. An attachment of a record with logs may carry `log_start_time`,
`log_end_time` and `log_filters` (`level`, `event`, `request_id`, `trace_id`, `outcome`); read the
logs with the record's own log tool, for example `mainsequence__job_run_logs`, with that window.
Logs past the Organization's retention are gone.

## Files

Files are not sent through the platform's tools: the tools carry only JSON. Code in the Agent's
project uploads a file through the ticket's file routes, for example with the `mainsequence`
Python SDK's `Ticket.upload_file()`. A file goes straight to the Organization's own storage; an
Organization that has not connected its cloud has tickets without files. `mainsequence__ticket_get`
lists a ticket's files.
