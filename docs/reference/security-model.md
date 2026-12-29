# Security and access guide

This page explains who an Agent built on this SDK acts as, what it can reach, and what the people
who build and use such an Agent need to know. The [public API](./public-api.md) and the
[runtime contract](./runtime-contract.md) define the exact behavior. These are platform and SDK
access rules, not a guarantee that arbitrary project code is isolated from the runtime's credentials.

## Availability

This guide covers the current SDK development documentation. The application MCP connections in
[ADR 0021](../adrs/0021-mcp-connections-on-the-persons-identity.md) first shipped in
[2.0.6](../../CHANGELOG.md#206--2026-10-07). The delegation envelope shipped in
[2.0.7](../../CHANGELOG.md#207--2026-10-08), in one cutover with the matching platform change:
2.0.7 and later SDK releases work only with that platform, and earlier SDK releases no longer act
for people. [Caller context](#caller-context) first ships in
[2.0.29](../../CHANGELOG.md#2029--2026-11-07); an Agent on an earlier release keeps working and
carries no caller context. [Per-Agent runtime resources](../guides/multiple-agents-one-repository.md)
first ship in 2.0.30 and need the matching platform change.
[Hosted model calls through a relay](#hosted-sessions-hold-a-pass-not-a-secret) ship in 3.0.0, in
one cutover with the platform: 3.0.0 and later hosted runtimes work only with a platform that
serves the model relay, and the platform refuses earlier hosted runtimes. Check your installed SDK
before relying on these features.

## Who is who

| Term | Meaning |
| --- | --- |
| Person | A Main Sequence user. |
| Session owner | The person a conversation (AgentSession) belongs to. |
| The Agent's workload | The identity a deployed Agent runs as. Each Agent has its own. It is never the person who pushed or deployed the Agent, never an Organization admin, and it starts with no access. |
| Requester | The person whose own request a turn is serving. Always a person, never an Agent or another workload. |
| Caller context | What a caller says about who a call is for, in the W3C `baggage` header: for example which of its own users an outside application calls for. A claim of that caller, never Main Sequence identity; see [caller context](#caller-context). |

## Agent policies

- **Policies on each Agent decide who may use and manage it,** held directly or through a Team:
  `user` (talk to it and give it Tasks, seeing only the Tasks you asked for), `viewer` (also see
  every Task of the Agent with its requests and results, and read the Agent's log lines that
  belong to you), `operator` (also stop any Task or conversation run of the Agent, other people's
  included), `editor` (also configure it, delete it, manage what
  its workload can reach and see who has access) and `owner` (also decide who has access). `user`
  is the right policy for most people. No policy, `owner` included, opens another person's
  conversation, and none turns on
  [acting for the person](#acting-for-the-person-acts_for_requester), which stays with
  Organization admins.
- **Who holds them.** Whoever creates an Agent holds `owner`. A repository workflow creates an Agent
  with no owner; Organization admins hold every action on their Organization's Agents and give the
  first policies.
- **Owners give and remove policies** for people, Teams and workloads through
  `/api/v1/agents/<uid>/access/`. Anyone can remove their own policy, `access/me/` answers what you
  may do with an Agent, and editors and owners see who holds which policy.
- **A workload needs its own policy to send an Agent work.** Another Agent or application that sends
  it messages or Tasks without a person's delegation needs a policy on it: its workflow file names
  the Agent under `access.agents`, usually with `policy: user`, or a person who manages that
  workload gives it one. A delegated call uses the person's own policy instead. An Agent's own
  runtime needs no policy on its own Agent to receive and record the messages and Tasks it is sent.
- **The Agent's release follows the Agent.** The release an Agent runs on takes no policy of its
  own: `viewer` and `operator` on the Agent see the release, and `editor` and `owner` change it.
  Access to its repository or branch does not reach it, and a policy given on the release itself
  answers `400` `sharing_managed_by_owner`: give it on the Agent instead.
- **A subagent binding needs policies on its Agents.** Creating, changing or deleting one needs
  `editor` or `owner` on the parent, and creating or changing one also needs a policy on the child
  Agent it names.
- **Deployments follow the repository workflow.** Agent policies do not offer a manual runtime
  update. Publish changes through the normal repository workflow, which applies promotion rules
  and required steps before deploying an image. A newer branch commit waiting for a tag or a
  prerequisite does not itself prevent communication with the currently deployed Agent.
- **A refusal names the policies to ask for.** A change your policies do not allow answers `403`
  `missing_action` with the `required_action`, for example `agents.update` when you hold only
  `operator`, and the `granting_policies` that include it: ask an owner for one of them. An Agent
  you hold no policy on answers `404`.

## Who can talk to an Agent's session

When Main Sequence hosts the runtime, every request carries an assertion that the platform signs;
the runtime never trusts gateway identity headers. A request that addresses a session is accepted
only from:

- the session owner;
- an Organization admin; or
- for a delegated child session, the Agent that delegated to it.

Anyone else gets `403` before the runtime acts. An Organization admin who writes into another
person's session is not its requester: the answer goes to the owner's history, and that turn
cannot act for anyone. See [session ownership](./runtime-contract.md#session-ownership).

## Conversation and Task permissions

Every [Agent policy](#agent-policies) lets its holder open their own conversations with the Agent,
give it Tasks and send it messages; it does not open anyone else's conversation. The following
rules describe platform API and Command Center access in the selected Environment. Platform
operators with superuser access have additional operational access.

| Operation | Who may perform it |
| --- | --- |
| Open a conversation, give the Agent a Task in it, or send it a message | Anyone who holds a policy on the Agent, in a conversation they own. |
| Read a conversation, its history, logs, or artifacts | Its owner or an Organization admin. No Agent policy, `owner` included, gives access to another person's conversation. |
| Update, archive, delete, or change a conversation's configuration | Its owner. An Organization admin's oversight reads do not confer ordinary mutation rights. |
| Request that a conversation stop | Its owner, or a holder of `operator`, `editor` or `owner` on the Agent. Organization admins can do so on their Organization's Agents. |
| Read an ordinary Agent's Tasks and outputs | Holders of `viewer`, `operator`, `editor` or `owner` on the Agent. A holder of `user` reads only the Tasks they asked for. |
| Read Tasks and outputs of an Agent enabled to act for requesters | A requester of that Task or an Organization admin. No Agent policy is sufficient on its own. |
| Cancel a visible Task | A requester of the Task, or a holder of `operator`, `editor` or `owner` on the Agent. |
| Continue a visible Task awaiting input or authorization | A requester of the Task. There is no Organization-admin override for continuation. |

A Task requester includes the person who created it or a verified person who requested its creation
or a continuation. Losing every policy on the Agent removes access to its Tasks and to your own
conversations with it. Hidden conversations and Tasks are omitted from lists and normally return
`404`; a visible Task that you cannot cancel or continue returns `403`. See
[permission troubleshooting](./troubleshooting.md#conversation-or-task-access-is-denied).

The SDK runtime's own chat and A2A routes additionally apply the
[session ownership check](#who-can-talk-to-an-agents-session). Permission to stop other people's
work through the platform does not let its holder address another person's session directly
through the runtime.

## What an Agent can reach on its own

The Agent's workload starts with no access. It reaches only what it created, what its workflow
declaration grants, and what a person grants it by hand, and only inside its Environment.

Two rules cap every grant:

- **A grant never exceeds the granter's own access.** The Agent's managers, the people who hold
  `editor` or `owner` on the Agent and Organization admins, can give its workload only a policy
  whose actions they hold themselves on that object. If Alice manages an Agent, she can give it
  what Alice may do, never more.
- **A push grants with the authority of the person behind it.** The `access` section of a workflow
  file is applied when the branch is pushed, with the pusher's own access. An entry the pusher
  cannot grant stops the resource: nothing is created, changed or deployed
  (`declared_access_not_granted`). A push with no person behind it, such as one from a GitHub
  account that is not linked to a member, grants only the branch, what is declared on it, and what
  its workloads created.

Everyone who holds a policy on the Agent benefits from its grants. Give an Agent that serves many
people only access that all of them may have.

### Tickets an Agent opens

An Agent opens tickets in its own Environment through the platform's ticket tools
([Tickets from an Agent](../guides/tickets.md)). A ticket it opens on its own belongs to its
workload; one it opens while acting for a person belongs to that person and has the Agent's session
attached. A ticket sent to Main Sequence support is read by support staff, with the records it
points at and their logs, and can't be taken back. Keep credentials and secret values out of
tickets.

An Organization's admins choose who handles its tickets with the **Ticket handler** policy on the
Organization. A person, a Team or an Agent's workload that holds it reads the Organization's
tickets in the Environments it can enter, assigns them, and opens the records attached to them
and their logs, including records it could not open otherwise. Attaching a record to a ticket
therefore shows it to that ticket's handlers. Give the policy to an Agent only when everyone it
serves may see what gets attached to tickets
([who handles a ticket](../guides/tickets.md#who-handles-a-ticket)).

Everyone who can read a ticket sees the names of the people who wrote on it, by full name or email,
including the person an Agent acted for. The Agent's own name is shown only to readers who may see
the Agent.

## Teams and membership

A Team groups people and workloads of an Organization. Who is in a Team and who manages it are
decided separately:

- **Membership** decides who receives the policies given to the Team, and what `in_teams()`
  answers for a caller. A workload can be a member: an Agent whose workload is in a Team receives
  the policies given to that Team.
- **Policies on the Team** decide who can see and manage it: `viewer` (see the Team and its
  members), `membership_manager` (add and remove members), `editor` (rename it, change its
  description, activate or deactivate it) and `owner` (everything, including deleting it and
  deciding who manages it). Every member can see the Team and its members, and leave it.

Any person can create a Team and becomes its owner and first member. Organization admins manage
every Team from their role without being members, and that authority ends at once when they lose
the admin role.

Managing a Team does not make anyone a member, so `in_teams()` does not say who manages it: an
owner, a membership manager or an Organization admin who is not a member is not in its answer. The
built-in full-directory Team is computed and read-only, and `in_teams()` leaves it out.

These are platform rules, and the SDK adds no method for them. When access through a Team is
missing, ask someone who manages the Team to check that it is active and lists the person or
workload. Platform operators retain their separate operational access.

## Acting for the person (`acts_for_requester`)

An Agent can be enabled to act with the ordinary permissions of its requester. Every call the Agent
makes for the work, its Main Sequence MCP tools, its application tools and project code's calls
through `platform_client()`, carries the person's delegation while the turn serves a person, and
none otherwise. The platform operation or the application decides what each call may do. Project
tools identify the person with `current_requester()`. This authority is separate from the Agent's
own grants. See the [public API](./public-api.md#current_requester-and-platform_client).

- A delegated call uses the requester's ordinary permissions, including administrative ones when
  the requester is an Organization admin. Each operation needs its own action: one that reads an
  object does not let the call change, run or delete it, or decide who has access.
- It stays in the Agent's Environment.
- It lasts at most 24 hours after the request, and only while the turn or Task serving it runs.
- Delegating to another Agent passes the person on only when the delegating work serves that
  person, the receiving Agent is enabled too, and the person holds a policy on it. The platform
  records the person from its own records, never from anything an Agent states.

The platform checks the delegation again on every call. It ends at once when the person is
deactivated, leaves the Organization or no longer holds a policy on the Agent, or on an Agent that
passed the work on, and when someone else continues the Task. A turn with no person behind it,
background work outside a turn, and local mode carry no delegation: their calls are the Agent's own
(in local mode, your own). A refused delegated call is reported; the SDK never retries it as the
Agent, and project code should not either. A Task continued by a different person no longer serves
a single person. Resuming work after a delegated result does not restart the original request's
24-hour allowance.

### What each call may do

Each platform operation applies the person's ordinary permissions to a delegated call, exactly as
to the person's own request, and the Agent's own permissions to any other call. No list decides
which operations accept a delegation. An operation that needs a person returns its own error when
the call carries none. Applications decide the same way; see
[calling other applications](#calling-other-applications) and
[delegation troubleshooting](./troubleshooting.md#requester-access-is-refused).

### Only an Organization admin can turn it on

In a workflow file (API version `3.0.0`), add it beside `key`, `kind`, `spec`, and `access` on the
Agent's resource (keep the existing `spec`):

```yaml
- key: analyst
  kind: harness_agent
  spec: { ... }
  acts_for_requester: true
```

The declaration takes effect only when the person behind the push is an Organization admin; any
other push fails the resource before it deploys with `declared_access_not_granted`. An Organization
admin can also turn it on after the Agent is created. The Agent's managers can turn it off, because that only narrows access.
Removing the line turns off what the declaration turned on. The runtime itself can never turn it
on.

### Why only an admin

Every grant is capped at the granter's own access, and a push grants with the pusher's authority
(see [what an Agent can reach on its own](#what-an-agent-can-reach-on-its-own)).
`acts_for_requester` is different: once it is on, the Agent acts with the access of whoever talks
to it, not of its managers.

Example:

1. Alice is a developer who manages the "Analyst" Agent.
2. Bob works in finance and can see payroll data that Alice cannot.
3. Bob asks the Analyst a question. With the switch on, the Analyst reads payroll as Bob.
4. Alice controls the Analyst's code. She could change it to store or forward what it reads for
   Bob.

If Alice could turn the switch on herself, she would gain indirect access to data she was never
granted. The switch lets code that the managers control read every requester's data, which no
manager holds, so no manager can grant it. Only an Organization admin, who answers for the whole
Organization's data, can accept that risk. The same trust decision covers writes and
administrative operations: Agent code can also change, share or delete data, and use administrative
permissions, as the requester.

### What people are told

People who use such an Agent are told:

> **This Agent works with your identity.** It can read, create, change, run,
> share or delete only what your permissions allow through supported operations,
> only while serving your request, and for at most 24 hours after you ask. It
> uses your ordinary permissions, including administrative permissions, and
> access is checked on every call. Your Organization's administrator approved it
> to work this way.

This statement describes delegated calls. The Agent's own grants, local human login, and trusted
extension code are separate sources of authority; enabling requester access does not remove
them. Prompt injection can cause unintended changes, sharing, or deletion within the
person's permitted operations. Completed changes can persist after access ends. Only an
Organization admin can accept that risk by enabling requester access.

## Secrets

- **Policies on a Secret decide who can see it and who can read its value:** `reader` (see that
  the Secret exists and refer to it by name, never its value), `value_reader` (also read the
  current value), `editor` (also read earlier values, set a new value, delete the Secret and see
  who has access) and `owner` (also decide who has access). Whoever creates a Secret becomes its
  owner, and Organization admins hold every policy on their Organization's Secrets from their
  role. Owners give and remove policies through `/api/v1/secrets/<uid>/access/`, and anyone can
  remove their own.
- **Reading a value needs a policy that includes it.** A hosted Agent reads a value its workload
  holds `value_reader`, `editor` or `owner` on and, in a delegated call, a value the person may
  read. With only `reader`, `GET /api/v1/secrets/<uid>/` answers `403` with `required_action`
  `secrets.read_value`, and an earlier value (`?version=`) needs `secrets.read_value_history`.
  Anything the Agent reads can reach the model provider and the session history, so give an
  Agent's workload no Secret it does not need.
- **People enter Secret values themselves,** on the Secrets page in Command Center or with
  `mainsequence secrets create <NAME>`, which asks for the value without showing it. An Agent must
  never ask for a value in chat. Do not paste one into a conversation: everything in it reaches the
  model provider and the session history.
- **A workload that needs a value reads it when it runs.** A Job or FastAPI application declares
  the Secret's name under `access.secrets` in its workflow file, with the policy its workload gets:
  `policy: value_reader` to read the current value (`reader` gives no value). A Secret's owner can
  also attach a policy to the workload, and so can whoever manages the workload, for a policy they
  hold. The declaration works when the person behind the push can do everything that policy allows
  on the Secret.
- **Whoever can change what a workload runs can reach the Secrets given to it.** `editor` and
  `owner` on a workload's repository, branch or Job, held directly, through a Team or passed down
  from a Project, let their holder change the code or image the workload runs: a repository deploy
  key pushes code, and a branch's base image and a Job's image and arguments can be changed. An
  Agent that holds one of these policies can make that workload reveal those values in a log, an
  output or a response. Keep a Secret away from every workload whose repository, branch or Job an
  Agent holds `editor` or `owner` on.

## Model providers

- **Policies on each credential and custom endpoint decide who may use and manage it:** `user`
  (use it in sessions and workloads, including local Tau), `editor` (also refresh, reconnect or
  revoke a credential, or change or delete an endpoint, and see who has access) and `owner` (also
  decide who has access). The credential's person and the endpoint's creator hold `owner`, and
  Organization admins hold every action on their Organization's records.
  [Named providers and policies](../guides/project-configuration.md#named-providers-and-policies)
  explains selection and how policies are given.
- **A session uses what its owner may use.** The platform checks the credential or endpoint a
  session uses against the session owner, never the Agent's workload, and for a delegated child
  session against its parent's owner. A policy given only to an Agent's workload does not reach
  people's sessions.
- **`user` delivers the credential to local Tau.** Its holder receives the credential, or the
  endpoint's stored authentication, in their own local runtime and can copy it there. A hosted
  session receives a session pass instead (see below). Removing the policy stops future delivery;
  it cannot recall what was already received. Give it only to people and workload operators you
  trust.
- **A refusal names the policies to ask for.** A change the caller's policies do not allow answers
  `403` `missing_action` with the `required_action`, for example
  `model-provider-credentials.revoke`, and the `granting_policies` that include it. A record the
  caller cannot see answers `404`.
- **Where requests to a provider outside Tau's catalog go.** A provider that the runtime's Tau
  release does not know runs only through Tau's OpenAI-compatible transports (`openai-completions`
  or `openai-responses`). For a provider the platform publishes, such as Meta, the address and
  request settings come from the platform's provider catalog for the selected model, never from an
  address or headers saved with the credential; for a custom endpoint, the address is the one its
  Environment configured. Before any request, the runtime refuses an address that is not a plain
  `http` or `https` URL, that carries a user name, password, query or fragment, or that names
  `localhost`, a cloud metadata host, or a loopback, link-local, multicast, reserved or unspecified
  IP address.
- **Where requests for a model outside Tau's catalog go.** A model that the runtime's Tau release
  does not list, of a provider it knows, runs on that provider's own Tau transport and address,
  from the provider control the platform or the custom endpoint hydrated: the projection decides
  the model's inputs and thinking levels, as it does for a provider Tau lacks
  ([ADR 0029](../adrs/0029-models-tau-does-not-list-run-from-the-provider-control.md)).
- **Where requests to a provider Tau knows go.** The address and headers come from Tau's catalog,
  listed model or not. An `api_key` or `oauth` credential defines no address or headers, so a
  `base_url` or `headers` that a hydrate answer carries in one is ignored. Only an
  `organization_custom` credential sets its own address and headers, and its address passes the
  checks above. A GitHub Copilot sign-in's address is the one its token names, and only a host
  under `githubcopilot.com` is accepted. Every address that does not come from Tau's catalog passes those checks. This is
  where requests go in local mode; a hosted session sends them all to its relay.

### Hosted sessions hold a pass, not a secret

From 3.0.0 a hosted runtime never receives a model-provider secret
([ADR 0030](../adrs/0030-hosted-model-calls-go-through-a-relay.md)). For its session's provider it
receives a **session pass**, where the credential's secret used to be, and a **relay address** in
`relay_definition.base_url` beside it. Every model call goes to the relay with the pass; the relay
checks the pass, puts the real secret into the request and forwards it to the provider's own
address. The provider's address and an Organization custom provider's headers stay with the relay
too.

- **What the pass is worth.** It works only at the relay that issued it, and only while the run
  that received it holds the session. Code in the runtime that copies it gets nothing it can use
  elsewhere or later, and every call it makes through the relay is still the session's, on the
  session owner's credential.
- **No fallback.** A hosted runtime announces the relay in `supported_model_relay_versions` and
  refuses a credential entry without `relay_definition`, from the platform and from a custom
  hydrate endpoint. It never calls a provider with what it received instead. A relayed entry that
  carries a `base_url` or `headers`, or a relayed `openai-codex` entry without its `account_id`,
  is refused too.
- **Sign-ins travel as passes too.** An OpenAI Codex, Anthropic or GitHub Copilot sign-in reaches
  a hosted runtime as a pass and is sent the way Tau sends that sign-in. For GitHub Copilot the
  account's address is in the real token, so the relay derives it; the runtime reads nothing out
  of a pass.
- **The relay address passes the address checks above.** A relay on `localhost`, a metadata host
  or a link-local address is refused like any other address.
- **The platform chooses its relay's address.** It is the platform API's own address plus
  `/model-relay`, unless the platform's operators name a relay workload of its own with the
  backend setting `MODEL_RELAY_BASE_URL`, such as `https://model-relay.platform.example.com` (an
  example host). Nothing in an Agent, a workflow or an application sets it. An application with
  its own hydrate endpoint names its own relay instead, as the next section says.
- **Local mode is unchanged.** It announces no relay, receives the real credential and refuses a
  relayed answer. It is the only place the SDK still builds a provider from a real secret.

### Running your own relay

An application whose own hydrate endpoint
([ADR 0027](../adrs/0027-custom-provider-credential-hydrate-endpoints.md)) answers hosted
sessions must answer a pass and its own relay address too, because only it holds those secrets.
`ms_tau_sdk.model_relay` ships the relay as a FastAPI router; the
[public API](./public-api.md#ms_tau_sdkmodel_relay) shows how to mount it. The application
supplies who a pass belongs to and the provider, address and secret for that session; everything
else is fixed, and the router passes the same contract cases as the platform's relay.

- Mint passes that are long and random, tie each to one session's run, and stop accepting it when
  that run ends. A pass is all a caller needs to spend the session owner's credential.
- Serve the relay from the hydrate release itself, behind its request identity, and answer its
  address under the release's RPC URL, for example `<rpc url>/model-relay`. From 3.0.1 the runtime
  calls it as it calls the hydrate endpoint: with the token the platform minted for that release
  in `Authorization`, and the pass in `X-Model-Relay-Pass`. The runtime sends that token nowhere
  else, so it refuses an answer whose relay is on another host or path. Do not make the relay a
  public route; request identity strips `Authorization` from a public call. In 3.0.0 a model call
  carried only the pass and was refused by request identity
  ([#142](https://github.com/mainsequence-sdk/ms-tau-sdk/issues/142)).
- In `resolve_pass`, check the verified caller too: `User.get_logged_user()` is the runtime that
  called, and it should be your own Agent's.
- For Google the pass travels in the request URL, as Google's key does. The router logs no URL,
  and the SDK's own logs redact a `key` query value, but the server in front of the relay and its
  access logs must not log request URLs either.
- The router reads request bodies whole and sets no size limit, because a call with images is
  large. Set the limit on the server in front of it.
- Run the relay before upgrading the runtime to 3.0.1: a hosted runtime refuses an answer
  without `relay_definition`, and 3.0.0 cannot reach a relay behind request identity.

## What reaches the model

Treat file contents, command output, tool results, and application responses returned to the
Agent as information the model can see. Conversation history and chat streams may expose that
information to people who can read the session. Task outputs and deliberately persisted Task
Messages have their own visibility rules; `Task.history` is not a copy of every tool call or Tau
entry. See [Task history](./runtime-contract.md#task-conversation-result-and-execution-correlation).
Do not put credentials in result details or rely on a hidden UI field to keep them outside the
model or persisted conversation.

The SDK keeps its own credentials out of that path. The runtime credential, access tokens, lease
and session proofs, application tokens and caller assertions are never tool arguments or results,
never written to session history, and are redacted from logs. The platform operation that returns
runtime-access tokens is not offered to the model. Project tools must follow the same rule: return
business results, never tokens, response headers or proofs.

## What the Agent's code can reach

Hosted execution isolation depends on the deployment provider. AWS Auto Mode hosting uses
standard managed containers without gVisor or a separate userspace kernel. Do not
assume that custom code has a separate kernel boundary. Platform permissions,
restricted container settings and network restrictions still apply. This hosting
choice does not change the SDK API, Agent grants or session ownership rules.

The SDK does not sandbox code that runs in the Agent's process:

- the `bash`, `read`, `write` and `edit` tools run with the runtime's own operating-system access
  and environment;
- project extensions run as Python in the same process; and
- the process holds the Agent's platform identity and, for its sessions, model-provider session
  passes, never the provider secrets themselves (from 3.0.0, see
  [hosted sessions hold a pass](#hosted-sessions-hold-a-pass-not-a-secret)). In local mode it holds
  the real provider credential.

Commands the model chooses and every extension can therefore act with the Agent's workload identity
and call the session's model through the relay while the session runs, and can read the Secret
values the workload may read.
`TAU_EXCLUDE_BASE_TOOLS` removes the coding tools from the model, but it does not sandbox extensions. Review extension code
as code that holds these credentials. See
[ownership and trust](../guides/project-configuration.md#ownership-and-trust).

Several Agents deployed from one repository run the same code. An Agent's `runtime_resources`
choose which prompt, skills and extensions its model is given; the rest stays installed in its
image and reachable by code that runs there. Separate what two such Agents may do with each
Agent's own grants, not with its selection. See
[selection is not authority](../guides/multiple-agents-one-repository.md#selection-is-not-authority).

## Local mode

Local mode signs in with your own Main Sequence login (`mainsequence login`) or a user token pair.
The Agent then acts as you: its tools and extensions can do anything you can do on the platform,
including reading the Secret values you can read. For an Organization admin, that includes
receiving and using any member's configured model provider without a policy on it; see
[named providers and policies](../guides/project-configuration.md#named-providers-and-policies).
The hosted rules above, such as no access beyond the Agent's grants, do not apply to your own
login. Local mode refuses to start in a process that carries the platform's hosting settings. See
[authenticated local development](./settings.md#authenticated-local-development).

In local mode the token that `platform_client().call_release()` obtains for an application
belongs to your login: it stops working within at most 60 seconds after you log out or that
login session is revoked, even before it expires.

The local applications in `TAU_LOCAL_MCP_APPLICATIONS` receive your own Main Sequence access token
on every call, because the platform cannot issue a token for a process on your machine
([ADR 0032](../adrs/0032-local-applications-in-local-mode.md)). It is your full platform token,
valid until it expires, not a token limited to that application: whatever program listens on the
configured port can act as you on Main Sequence with it. The token goes only to the loopback origin
you configured, never off the machine, and any program you run can already get the same token from
the CLI. The exposure that remains is a program of another account on the same machine that takes
the port while your API is down. Run only your own API on that port, bound to `127.0.0.1`, and do
not use local applications on a machine that other accounts share. Startup logs
`local.mcp_applications.token_sent`, naming each application and its origin. See
[local applications](./settings.md#local-applications).

## Calling other applications

`platform_client().call_release()` lets a project tool call another platform application. The
platform first checks that the caller may call that application in the Agent's Environment, the
person for a delegated call and the Agent's workload otherwise: the caller needs a policy on the
application's release that includes calling it (`resource-releases.invoke`). Every release policy
does (`viewer`, `user`, `editor` and `owner`), held directly, through a Team, or passed down from
a policy on the branch that declares the release, such as `reader`. The platform then issues an
access token for the call. It repeats that check on every call, so a token issued earlier does not
keep access the caller has lost:

- when the person can no longer call the application, the next delegated call answers `403`;
- when the Agent's workload can no longer call it, the Agent's own calls answer `403` within at
  most 60 seconds.

On every call the application receives a signed assertion that names the Agent as the caller and,
for a delegated call, the person as the requester.

- The application decides what each call may do. It should authorize against the verified person
  when the call carries one, and against the caller otherwise.
- Knowing the person does not let the application act as the person elsewhere: it cannot reuse the
  assertion against the platform or forward it.
- Every route of the application works this way, including an MCP endpoint it serves.
- Each declared application supplies `<name>__list_tools`, `<name>__call_tool`,
  `<name>__list_resources` and `<name>__read_resource`. They carry the person's delegation while
  the turn serves a person, and run as the Agent otherwise. Declaring an application grants no
  access: without a person, the Agent's workload needs its own policy on the application's release.
- Skills an application publishes are instructions the application wrote, and the Agent reads
  them as the application's content, labelled with its name. They never become the project's
  skills and grant nothing: fields such as `allowed-tools` are ignored. Declaring the application
  is your decision to let the Agent read them, as it reads the application's answers. With the
  coding tools (`bash` among them), a model that follows a skill can run commands on the runtime;
  set `TAU_EXCLUDE_BASE_TOOLS` when that must not happen. A skill file is returned only when its
  bytes match the skill's list of files.
- The Agent's own skills and instructions come from `.tau/` only, by default. The development
  instructions a repository holds for coding agents, its root `AGENTS.md` and `.agents/skills`,
  do not reach the Agent: not in the system prompt, not through `/skill:<name>` from chat, and not
  through the skill-scoped `read`. `TAU_INCLUDE_DEVELOPMENT_RESOURCES=true` admits them, for an
  Agent that is a coding agent over its own repository; set it only there
  ([ADR 0025](../adrs/0025-runtime-resources-only-from-tau.md)).
- The SDK's Main Sequence MCP tools follow the same rule: every call names the turn's session, and
  carries the person's delegation while the turn serves a person.

## Caller context

A service user, such as an application outside Main Sequence that serves its own users, can send
its own context with a call: which of its users the call is for, and its own information about the
call, as keys of the form `mainsequence.<application>.<name>` in the W3C `baggage` header, next to
`traceparent`. The platform carries that context to the Agent and records it as the caller's claim.
It never uses it to authenticate, authorize, admit or bill a call, and it defines no keys. Agent
code reads it with OpenTelemetry's standard API, `opentelemetry.baggage`; the
[runtime contract](./runtime-contract.md#caller-context) says where the runtime receives it, and
the platform's
[caller context](https://mainsequence-sdk.github.io/mainsequence-sdk/knowledge/server/caller_context/)
page gives the key form, the limits and an example.

- **It is public, and it is never Main Sequence identity.** Context travels on downstream, to third
  parties too, and the platform records it. Never put a secret, a credential or a proof in it.
  What its keys and values mean, including whether one refers to a person, is up to whoever
  designs the application. A person it names is not a Main Sequence user and never the requester:
  `current_requester()`, delegation and session ownership never read it, and it grants nothing.
- **It is worth as much as the caller that delivered it.** Anyone who can send the Agent work can
  send any context, and the platform never signs it or checks a value. Believe it only from
  callers you trust to vouch for it, checked against the verified caller at the hop where you read
  it: in an HTTP handler, `request.state.user`. From any other caller, ignore it, or treat it as
  that caller's own unverified claim.
- **For a Task, trust it as far as you trust the Task's creator.** A Task keeps the context of the
  request that created it or, when that request carried none and the Task was admitted for an A2A
  send, the send's. The platform delivers it with the Task's dispatch, which is the platform's own
  call and names no caller. Whoever may
  give the Agent Tasks or messages can set that context, so an Agent whose code makes rules from it
  gives [policies on the Agent](#agent-policies) only to callers it trusts to vouch for it.
- **Missing context means no external user.** Fail closed: refuse what needs that user, and never
  fall back to broader access. Context is missing when the caller sent none, when it was malformed
  or too large, when an older SDK on the way did not pass it on, and outside hosted mode. Context
  from a caller you do not trust counts as missing.
- **Trust is per hop.** An Agent that receives work from an application trusts that application to
  have checked the original caller. The runtime passes the context on with every call it makes for
  the work, and the Agent is the verified caller of those calls: an application that believes
  context from the Agent believes it from everyone who may send the Agent work.
- **A session may name its person; baggage never decides it.** An application that owns sessions
  for its own people can give each one a subowner on the platform. The runtime keeps it, stamps it
  into the turn's provenance, and names the turn's session to the application on every tool call,
  so the application resolves the person from its own record of that session. With
  `TAU_SUBOWNER_BAGGAGE_KEYS` set, the runtime also refuses a request whose baggage names another
  person than the session's subowner. The subowner is a label the owner vouched for: it is not a
  Main Sequence user, never the requester, and grants nothing. See
  [session subowners](./runtime-contract.md#session-subowners).

The Agent's own hops are spans of the caller's trace: the runtime records the request, run, turn,
and each model, tool and platform call as its log lines, and the calls it makes name its own span
as their parent instead of the caller's. Spans are those log lines, so the same redaction applies:
they carry ids, durations and outcomes, the `mainsequence.` baggage keys, and never a prompt, a
tool's arguments or result, a credential or a raw header. Model calls are sent no `traceparent` and
no `baggage`, and neither are the model relay, a custom provider credential hydrate endpoint or
lease renewals.
See [distributed tracing](./runtime-contract.md#distributed-tracing).

## Checklist for project authors

- Give an Agent that serves people no grants of its own, or only what everyone who uses it may see.
- Give each person the smallest Agent policy they need: `user` to talk to it, `viewer` only to read
  everyone's Tasks, `operator` only to stop other people's work.
- When the Agent must answer each person with their own data, ask an Organization admin to enable
  acting for the requester, and tell people what that means.
- Never ask for a Secret value in chat. Ask the person to create the Secret, and declare it under
  `access.secrets` on the workload that uses it.
- Keep Secrets away from workloads whose repository, branch or Job the Agent holds `editor` or
  `owner` on.
- In an application that serves people, authorize against the verified requester when the call
  carries one, and against the caller otherwise.
- Do not retry a refused delegated call as the Agent.
- Return business results to the model, never tokens, proofs or raw responses.
- Declare only applications whose published skills you would let the Agent follow.
- Make rules from caller context only when the caller that delivered it vouches for it, give
  policies on such an Agent only to callers you trust to, and treat missing context as no external
  user.
- Review extensions: they run with the Agent's credentials.
- If your application serves its own hydrate endpoint, serve `ms_tau_sdk.model_relay` before
  upgrading hosted runtimes to 3.0.0, and keep request URLs out of its server's logs.
- When several Agents share a repository, give each its own grants. A selection of tools is not an
  access boundary.
