# Compatibility Policy

Version `1.0.0` establishes the first stable Main Sequence TAU SDK contract. The project follows
semantic versioning for these supported surfaces:

- the exported Python API: `ms_tau_sdk.create_app`, `TauSDKSettings`, `__version__`,
  `current_requester`, `platform_client`, `register_deployment_readiness_hook`, and
  `RUNTIME_HEALTH_ABI_VERSION`, and from 3.0.0 `ms_tau_sdk.model_relay` and its
  `ms_tau_sdk.model_relay.contract` cases (see the [public API](./public-api.md));
- the `ms-tau` command and its workspace-bound startup behavior;
- documented `MAINSEQUENCE_TAU_*`, `MAINSEQUENCE_ENDPOINT`, `MAINSEQUENCE_AUTH_MODE`, and
  `MAINSEQUENCE_RUNTIME_CREDENTIAL_ID`, `MAINSEQUENCE_RUNTIME_IDENTITY_TOKEN_FILE`,
  `MAINSEQUENCE_ACCESS_TOKEN`, `MAINSEQUENCE_REFRESH_TOKEN`, `MAINSEQUENCE_CLI`, `TAU_LOCAL_*`,
  `TAU_EXCLUDE_BASE_TOOLS`, `TAU_EXCLUDE_MAINSEQUENCE_MCP`, and
  `TAU_INCLUDE_DEVELOPMENT_RESOURCES` settings, and the platform's
  hosting settings `MAINSEQUENCE_CALLER_AUTH_MODE`, `MAINSEQUENCE_CALLER_ASSERTION_ISSUER`,
  `MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL`, `MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID`,
  `APP_NAME`, `FASTAPI_PUBLIC_BASE_URL`, and `MAINSEQUENCE_A2A_MESSAGE_LIMIT_SECONDS`;
- the request-identity declaration `create_app` sets for the platform launcher;
- documented health, readiness, chat, response, session, and A2A HTTP/wire behavior;
- packaged Tau defaults and Tau-native project `.tau` precedence; and
- the documented absence of SDK-owned container/deployment artifacts and optional tool baggage.

A runtime the platform hosts admits a request only with the platform's signed assertion, and lets
only a session's owner, an Organization admin, or the Agent that delegated to it address that
session (ADR 0019). Callers of a
hosted runtime go through the platform, which forwards the assertion; platform probes use
`/ms-health-deployment`, which `create_app()` answers outside request identity. A runtime that
is not hosted handles requests as before.

The documented local-mode workflow is one `mainsequence login` and no token in the project `.env`:
local mode asks the Main Sequence CLI for its access token. The `MAINSEQUENCE_ACCESS_TOKEN` and
`MAINSEQUENCE_REFRESH_TOKEN` pair stays supported in the process environment, as the alternative
for launchers and CI. Reading that pair from the project `.env` file is deprecated. It still works
and startup logs a warning.

A major release is required to remove or incompatibly change one of those surfaces. Minor releases
may add backward-compatible settings, APIs, routes, or behavior. Patch releases contain compatible
fixes. Every release records relevant changes in the changelog and passes the same distribution,
consumer, project-configuration, and protocol contracts.

## Agent lifecycle log lines

The `agent.*` log lines have a version of their own, `event_schema_version`, which is not the SDK's
version. The [Agent telemetry contract](./agent-telemetry.md#what-can-change) says what may change
within a version and what needs a new one.

## Requester and MCP availability

Acting for a person depends on the Agent's administrator configuration and on the person's own
permissions. An SDK upgrade does not add permissions. See the
[Security and access guide](./security-model.md#availability).

Declared-application MCP connections first shipped in [2.0.6](../../CHANGELOG.md#206--2026-10-07).
The delegation envelope shipped in [2.0.7](../../CHANGELOG.md#207--2026-10-08), in one cutover with
the matching platform change and with no transition: 2.0.7 and later releases work only with that
platform, and earlier releases no longer act for people.

## 3.0.0: hosted model calls through a relay

3.0.0 is a breaking release with no transition and no setting to turn it off
([ADR 0030](../adrs/0030-hosted-model-calls-go-through-a-relay.md)). A hosted runtime receives a
session pass and a relay address instead of a model-provider secret, announces the relay in its
bootstrap and hydrate requests, and refuses an answer without `relay_definition`. The platform
refuses a hosted runtime that does not announce the relay. So a hosted runtime on 2.x cannot
start a session on a platform that serves the relay, and a hosted runtime on 3.0.0 cannot start
one on a platform, or a custom hydrate endpoint, that does not. Local mode is unchanged.

Upgrade in this order:

1. the platform serves its model relay;
2. an application with its own hydrate endpoint serves its relay with `ms_tau_sdk.model_relay`
   and answers hosted runtimes a pass and its relay address;
3. hosted runtimes upgrade to 3.0.0.

A dependency range such as `ms-tau-sdk>=2.0.32,<3` does not pick 3.0.0 up. Raise it when the
first two steps are done for every place the Agent runs.

## Branch and Release Standard

| Branch | Role | Publishes to PyPI |
| --- | --- | --- |
| `feat/*` | work in progress | nothing |
| `development` | where features land, by merge or direct push; nothing is tagged here | `X.Y.Z.devN`, automatically |
| `main` | receives `development` when a release is decided, through a pull request | `X.Y.Z`, automatically, when the pull request is merged |

A merge to `main` is the release, and every push to `development` publishes one development release
of the version `pyproject.toml` declares, such as `1.2.6.dev41`, which sorts before its final
(`1.2.5 < 1.2.6.dev41 < 1.2.6`). The [release process](./releasing.md#registry-publication)
describes both workflows. `development` reaches `main` through a **merge commit**; a squash or
rebase would create new commits and stop the two branches sharing history, and the release
workflow could no longer merge the release back into `development`.

Development releases do not reach ordinary consumers: `pip` and `uv` ignore them unless one is
pinned exactly or `--pre` is passed. They carry no compatibility promise — the surfaces above are
promised by final releases only.

Modules not exported by `ms_tau_sdk.__all__`, internal classes, logs beyond their documented stable
fields, and implementation-specific diagnostics are private. Importing them does not create a
compatibility promise.

Tau remains pinned exactly because its resource precedence, extension lifecycle, provider catalog,
thinking levels, and storage protocol directly affect SDK behavior. Updating Tau requires the full
configuration, provider, persistence, distribution, clean-install, and consumer-fixture gates.

Security or external-service requirements can force a breaking change. Such a change requires an
ADR, a major version, and migration documentation; silent fallback to a retired SDK mode is not
allowed.
