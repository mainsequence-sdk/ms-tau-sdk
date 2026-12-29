# Tickets From An Agent

A ticket is a problem written down in one Organization Environment, for the Organization itself or
for Main Sequence support. A hosted Agent reaches tickets through the platform's own tools, which
the runtime offers to the model with the `mainsequence__` prefix like every other platform tool.
Nothing needs to be configured.

| Tool | What it does |
| --- | --- |
| `mainsequence__ticket_create` | Open a ticket: a `title`, a `description` and whom it is `addressed_to`, `organization` (default) or `support` |
| `mainsequence__ticket_list` | List the tickets the caller may read, by Environment, `state` or `addressed_to`, or `opened_by_me`, `assigned_to_me`, `unassigned`, `side`, `organization_uid` and a `search` text |
| `mainsequence__ticket_get` | Read one ticket with its attachments and files |
| `mainsequence__ticket_update` | Change its `title`, `description` or `state` (`open`, `in_progress`, `resolved`, `closed`), or its `severity` for whoever handles it |
| `mainsequence__ticket_assign` | Assign the ticket to a person (`user_uid`) or a Team (`team_uid`) that handles tickets, or to nobody |
| `mainsequence__ticket_escalate` | Send an Organization ticket to Main Sequence support |
| `mainsequence__ticket_comment_list` | List the comments the caller may read |
| `mainsequence__ticket_comment_create` | Write a comment seen by `everyone`, the `customer` only, or `support` only |
| `mainsequence__ticket_attachment_create` | Point the ticket at a record the caller can open: a deployment run, resource release, job run, Job, Agent, Agent session, GitHub issue or Artifact |
| `mainsequence__ticket_attachment_delete` | Detach a record; the record itself is untouched |
| `mainsequence__ticket_attachment_get_record` | Read the record an attachment points at |
| `mainsequence__ticket_attachment_get_logs` | Read one page of an attached record's logs |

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

## Who wrote what

A ticket, each comment, each attached record and each file names who added it, next to their UIDs:
`created_by_user_name` and `created_by_agent_name` (`attached_by_user_name`,
`uploaded_by_user_name` and so on for records and files).

- A person is named by their full name, else their email, to everyone who can read the ticket,
  even someone who can't otherwise see that person in the Organization.
- An Agent, or another workload, is named only to a reader who may see it; otherwise the name is
  `null`. A ticket the Agent opens or writes on is therefore not enough to reveal the Agent's name
  to its readers.
- Acting for a person, the Agent's comment names both the person and the Agent; acting on its own,
  only the Agent.
- A reply from Main Sequence support names the staff member who wrote it.

## Who handles a ticket

Every ticket has two sides: the people who asked, and the people who handle it. A ticket addressed
to `organization` is handled inside the Organization; one addressed to `support` is handled by
Main Sequence support.

An Organization's admins decide who handles its tickets by giving the **Ticket handler** policy on
the Organization to people, workloads or Teams, for example with `mainsequence__access_attach` on
resource type `organizations`. An Agent's workload can hold it. Whoever holds it, in the
Environments they can enter:

- reads the Organization's tickets and changes, comments on and completes them;
- assigns them, to a person or a Team that also holds the policy (`mainsequence__ticket_assign`;
  send neither `user_uid` nor `team_uid` to assign to nobody);
- opens the records attached to them and their logs, even records they could not open otherwise.

`mainsequence__access_my_actions` on a ticket lists what the caller may do on it. `tickets.assign` and
`tickets.read_records` are the handlers' actions.

A ticket result carries `assigned_to_user_uid`, `assigned_to_user_name`, `assigned_to_team_uid`,
`assigned_to_team_name` and `assigned_at`. They are `null` on a ticket nobody is assigned to, and
always `null` on a ticket with Main Sequence support read from the Organization's side: the
Organization sees that support has the ticket, not who. `resolved_at` and `closed_at`, with
`resolved_by_user_name` and `closed_by_user_name`, say who completed it.

## What support sees

A ticket addressed to `support` is read by Main Sequence support staff, with the records it points
at and their logs. Attaching a record to a ticket shows it to the people who handle that ticket.
Sending a ticket to support can't be taken back. Comments with visibility `customer` are never
shown to the handling side, and comments written with visibility `support` are never shown to the
asking side. A handler can keep a comment to the handlers on an Organization's own ticket too.

Do not put credentials, tokens or secret values in a ticket, its comments or its files.

## Logs

A ticket stores no log text. An attachment of a record with logs may carry `log_start_time`,
`log_end_time` and `log_filters` (`level`, `event`, `request_id`, `trace_id`, `outcome`).
`mainsequence__ticket_attachment_get_logs` reads one page of those logs through the ticket, with
that window unless the call sends its own; `mainsequence__ticket_attachment_get_record` reads the
record. Both work for a caller who can open the record, and for a handler of the ticket. A record
type without logs answers "This record type has no logs.". Logs past the Organization's retention
are gone.

## Notifications

The platform tells people in Main Sequence when a ticket is opened for them to handle, assigned to
them, commented on, resolved, closed or reopened. A person is told only about what they can read.
Workloads, Agents included, get no notification: an Agent that follows tickets lists them, for
example with `assigned_to_me`.

## Files

Files are not sent through the platform's tools: the tools carry only JSON. Code in the Agent's
project uploads a file through the ticket's file routes, for example with the `mainsequence`
Python SDK's `Ticket.upload_file()`. A file goes straight to the Organization's own storage; an
Organization that has not connected its cloud has tickets without files. `mainsequence__ticket_get`
lists a ticket's files.
