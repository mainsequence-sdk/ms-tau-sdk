# Quickstart

Main Sequence TAU SDK runs inside your project environment and uses the current directory as its
workspace.

## Install and lock

With `uv`:

```bash
uv add ms-tau-sdk
```

The project lockfile is the record of the exact SDK, Tau, provider, and transport versions that
run in your local environment. A hosted Agent runs what the committed `requirements.txt` lists; see
[hosted Agents](#hosted-agents).

When a coding agent will develop or debug the TAU integration, explicitly copy the skills from the
installed SDK version:

```bash
uv run ms-tau skills sync --path .
```

The managed copies are written to `.agents/skills/ms_tau_sdk/`. Re-run the same command after an
SDK update. Installing the package and starting the runtime do not copy files automatically. These
are instructions for the coding agent that works on the repository; the Agent the repository
deploys does not read them, nor anything else under `.agents/` or the root `AGENTS.md`, unless the
host sets `TAU_INCLUDE_DEVELOPMENT_RESOURCES=true` because the Agent is itself a coding agent.

### Hosted Agents

When Main Sequence hosts the runtime, it installs the packages that the committed
`requirements.txt` at the repository root lists, or, without that file, the dependencies that the
root `pyproject.toml` declares. It installs them once for each content of that file and reuses them
for every later commit, on every branch in the same Environment, until the file or the base image
changes, so a commit that changes only code does not install dependencies again. After adding or
upgrading the SDK, or a package that project code or an extension imports, refresh the file and
commit it with `uv.lock`:

```bash
mainsequence code-repository sync
```

A package that `pyproject.toml` declares but `requirements.txt` does not list, `ms-tau-sdk`
included, is not installed, and code that imports it fails in the hosted runtime. The SDK version a
hosted runtime runs is the one `requirements.txt` pins; `code-repository sync` pins every version,
and an unpinned line stays as first resolved until the file changes. Pin the SDK from the package
index or a Git commit, never from a local path: the hosted build refuses local paths other than the
repository itself, and `-r` or `-c` references.

The hosted runtime runs the repository's files from `/workspace`, its working directory and
therefore the SDK workspace, with `/workspace/src` and `/workspace` on `PYTHONPATH`. The project
itself is not installed. Keep its top-level packages directly under `src/` or the repository root,
and do not rely on `importlib.metadata` for the project's own version or entry points, on the
console scripts its `pyproject.toml` declares, or on extensions compiled from its sources. The Main
Sequence CLI documentation lists every rule for the file in
[Dependencies and the deployed image](https://mainsequence-sdk.github.io/mainsequence-sdk/knowledge/cli/#dependencies-and-the-deployed-image).

## Configure runtime authentication

Set the runtime credential supplied for the process and the file that holds the runtime's
projected workload identity token:

```bash
export MAINSEQUENCE_RUNTIME_CREDENTIAL_ID="<runtime-credential-id>"
export MAINSEQUENCE_RUNTIME_IDENTITY_TOKEN_FILE="/var/run/secrets/mainsequence.io/runtime-identity/token"
```

The SDK exchanges the credential, proven with the token, for short-lived access credentials.
Runtime credentials require the token file: startup fails without the setting, and the SDK reads
the file for every exchange because the token is rotated; see
[Settings and credentials](../reference/settings.md#managed-authenticated-startup). Do not put the
credential or the token in source control or `.tau` files.

Set `MAINSEQUENCE_ENDPOINT` only when the project must use a non-default Main Sequence API URL.

## Run

From the project root:

```bash
uv run ms-tau
```

The process listens on `0.0.0.0:8787` by default. `/health`, `/ready`, and `/version` report process
state without exposing secrets.

## Compose with an existing ASGI application

Create a project-owned shim such as `api/tau/main.py`:

```python
from ms_tau_sdk import create_app

app = create_app()
```

Then run the same application through your chosen ASGI server:

```bash
uv run uvicorn api.tau.main:app --host 0.0.0.0 --port 8787
```

Both entry paths use the same settings, routers, authentication client, Tau lifecycle, persistence,
streaming, and shutdown behavior.

`create_app()` also installs request identity. When Main Sequence hosts the runtime, it admits only
requests that carry the platform's signed assertion, and the platform launcher serves the
application only because `create_app()` declares that in `app.state.mainsequence_request_identity`.
Expose the application object `create_app()` returns, as above, rather than mounting it inside
another application. See [request identity](../reference/runtime-contract.md#request-identity).

## Run in local development mode

Use local mode when changing project code or `.tau` behavior and you do not want development
conversations to create or modify platform AgentSession state:

```bash
mainsequence login   # once; the session is kept by the CLI, not in .env

export MAINSEQUENCE_AUTH_MODE=jwt
export TAU_LOCAL_MODE=true
export TAU_LOCAL_PROVIDER=openai
export TAU_LOCAL_MODEL=gpt-5.4
uv run ms-tau
```

`TAU_LOCAL_PROVIDER` and `TAU_LOCAL_MODEL` name the model a new session starts on. Leave both out
when a client, such as Tau Board, selects a model for each session with
`PUT /api/chat/session-model`; a session's turns fail until one is selected.

Log in once with a Main Sequence CLI that provides `mainsequence auth token`. Local mode asks
that CLI for a short-lived access token at startup and again when the token is about to expire.
No token is exported and none is written to the project `.env`. The SDK looks for the CLI in
`MAINSEQUENCE_CLI`, then beside the Python interpreter, then on `PATH`. The runtime package itself
has no dependency on the `mainsequence` Python distribution and does not read the CLI's private
credential store.

Launchers and CI can export `MAINSEQUENCE_ACCESS_TOKEN` and `MAINSEQUENCE_REFRESH_TOKEN` instead.
With both set, the SDK uses that pair and the public refresh endpoint and never runs the CLI. A
pair kept in the project `.env` still works, but it is deprecated and startup logs a warning.
Running `mainsequence refresh-token` in that directory removes the token lines.

Local mode creates its workspace-scoped SQLite state lazily on the first chat or public A2A
request. Chat may omit `sessionUid`; the response's `X-Agent-Session-Uid` header contains the
effective local identifier. A2A Message and Task requests use workspace-local context identities
and persist task status, messages, artifacts, events, cancellation, and continuation locally.
Provider authorization, credential hydration, model inference, and Main Sequence MCP remain
remote. MCP tools operate on real platform resources.

Local A2A callers do not send managed-gateway `X-Caller-*` headers. Use REST or JSON-RPC
`message:send`, request `configuration.responseKind: "task"` for Task execution, or use
`message:stream` for SSE. Task list/get/cancel/subscribe and continuation after `input_required` or
`auth_required` use the same SQLite store and survive restart. Platform discovery, internal
dispatch/caller-delivery hooks, push notifications, and `resume_caller` remain unavailable;
outbound MCP Task workflows use polling.

The standard Task state is the terminality authority. Normal execution errors settle as `failed`
with a safe responder status Message. Local startup and periodic reconciliation reschedule an
unclaimed `submitted` Task, but do not blindly replay a stale `working` Task whose external effects
are uncertain; that Task fails with `ambiguous_execution_outcome`. A
`task_terminalization_unknown` stream error means the terminal write itself was not proven—retrieve
or subscribe to the Task while recovery resolves it.

Local mode defaults to `127.0.0.1:8787`. Explicitly binding another interface exposes a process
that acts with the authenticated user's live Main Sequence authority.

For multiple provider accounts or Environments, follow
[named provider selection](../guides/project-configuration.md#named-providers-and-policies).
Before giving people policies on a deployed Agent, review the
[Security and access guide](../reference/security-model.md#agent-policies) for what each policy
allows, conversation privacy, the Agent's own grants, and administrator-enabled requester access.

## Customize Tau

Add a project `.tau/SYSTEM.md` to replace the packaged behavioral default. Add the Agent's
skills, prompt templates, project instructions (`.tau/AGENTS.md`), hooks, or extensions under
`.tau/`, the only directory the deployed Agent reads. See
[project configuration](../guides/project-configuration.md).
