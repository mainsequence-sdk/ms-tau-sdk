"""Concurrent, lease-aware Tau session runtime manager."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import secrets
import socket
import time
import uuid
from collections.abc import AsyncIterator, Coroutine, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import structlog
from jsonschema.exceptions import SchemaError, ValidationError
from jsonschema.validators import validator_for
from opentelemetry.context import Context
from structlog.contextvars import (
    bind_contextvars,
    bound_contextvars,
    clear_contextvars,
    get_contextvars,
    unbind_contextvars,
)
from tau_agent.tools import AgentTool, AgentToolResult
from tau_agent.types import JSONValue
from tau_coding import CodingSession, CodingSessionConfig
from tau_coding.tools import create_coding_tools

from ms_tau_sdk.backend.assertions import CallerAssertion
from ms_tau_sdk.backend.client import (
    RETRYABLE_BACKEND_STATUS_CODES,
    LeaseProof,
    MainSequenceClient,
)
from ms_tau_sdk.backend.mcp import MainSequenceMCPClient
from ms_tau_sdk.backend.models import (
    MODEL_RELAY_VERSION,
    AgentRuntimeActivity,
    AgentSession,
    ProviderControl,
    ProviderExecutionEvidence,
    RuntimeActivityPatch,
    RuntimeLeaseReleaseRequest,
    RuntimeLeaseRenewRequest,
    TauRuntimeBootstrapRequest,
    TauTurnCommit,
)
from ms_tau_sdk.errors import (
    BackendConflictError,
    BackendError,
    ConfigurationError,
    ExtensionSourceError,
    LeaseLostError,
    LocalModeUnsupportedError,
    SessionBusyError,
    ToolValidationError,
    ToolWorkbenchError,
)
from ms_tau_sdk.logging import TraceSpan, conversation_log_fields
from ms_tau_sdk.protocols.caller_context import caller_context_scope
from ms_tau_sdk.providers.factory import ProviderFactory
from ms_tau_sdk.resources.loader import tau_resource_paths
from ms_tau_sdk.resources.selection import (
    RUNTIME_RESOURCES_SCHEMA_VERSION,
    ResolvedRuntimeResources,
    parse_runtime_resources,
    resolve_runtime_resources,
)
from ms_tau_sdk.runtime.events import TauRuntimeEvent
from ms_tau_sdk.runtime.extensions import (
    PROJECT_EXTENSION_SOURCES,
    TASK_CONTROL_TOOL_NAMES,
    ProjectExtensionState,
    log_project_resources,
    project_resources_summary,
    validate_tool_catalog,
)
from ms_tau_sdk.runtime.live_turns import LiveTurn, LocalChatTurn
from ms_tau_sdk.runtime.observability import TauTurnObserver
from ms_tau_sdk.runtime.provenance import TurnProvenance
from ms_tau_sdk.runtime.requester import (
    CallerDelivery,
    Requester,
    TurnRequesterBinding,
    bind_turn_requester,
    canonical_requester_uid,
    detach_turn_requester,
    register_runtime_platform,
    release_runtime_platform,
    unbind_turn_requester,
)
from ms_tau_sdk.runtime.snapshots import (
    SNAPSHOT_SCHEMA_VERSION,
    TAU_RUNTIME_VERSION,
    build_snapshot_upload,
    canonical_json_bytes,
    restore_snapshot,
    sha256_json,
)
from ms_tau_sdk.runtime.task_context import TaskExecutionContext, active_task_execution
from ms_tau_sdk.sessions.storage import SESSION_ENTRY_ADAPTER, BackendSessionStorage
from ms_tau_sdk.settings import TauSDKSettings
from ms_tau_sdk.tools.mainsequence_mcp import (
    create_mainsequence_mcp_tools,
    mainsequence_mcp_resource_prompt,
)
from ms_tau_sdk.tools.mcp_applications import (
    application_connector,
    check_local_applications,
    create_mcp_application_tools,
    local_application_connector,
)
from ms_tau_sdk.tools.skill_read import create_skill_read_tool
from ms_tau_sdk.tools.task_control import create_task_control_tools

from .session import ActiveSessionRuntime, PlatformEvent

logger = structlog.get_logger(__name__)
RUNTIME_CAPABILITIES = {
    "tau_runtime_bootstrap": "v3",
    "tau_resume_snapshot": "v2",
    "tau_activity_sequence": "v1",
    "tau_turn_commit": "v1",
}
BASE_TOOL_NAMES = frozenset({"read", "write", "edit", "bash"})
TOOL_TEST_ARGUMENT_MAX_BYTES = 256 * 1024
TOOL_TEST_OUTPUT_MAX_BYTES = 1024 * 1024
TOOL_TEST_UPDATE_MAX_BYTES = 64 * 1024
TOOL_TEST_TIMEOUT_SECONDS = 60
TOOL_CONFIRMATION_TTL_SECONDS = 60
EXTENSION_SOURCE_MAX_BYTES = 256 * 1024
_TOOL_TEST_END = object()


@dataclass(frozen=True, slots=True)
class RuntimeExecutionFence:
    holder_id: str
    lease_token: str


class ToolTestCancellationToken:
    """Cancellation signal passed to a project tool by the local workbench."""

    def __init__(self) -> None:
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def is_cancelled(self) -> bool:
        return self._cancelled


@dataclass(frozen=True, slots=True)
class ToolTestConfirmation:
    session_uid: str
    tool_name: str
    catalog_digest: str
    arguments_digest: str
    expires_at: float


@dataclass(slots=True)
class ToolTestExecution:
    test_uid: str
    session_uid: str
    tool_name: str
    queue: asyncio.Queue[dict[str, object] | object]
    cancellation: ToolTestCancellationToken
    task: asyncio.Task[object] | None = None
    owns_runtime_lock: bool = False

    async def events(self) -> AsyncIterator[dict[str, object]]:
        while True:
            event = await self.queue.get()
            if event is _TOOL_TEST_END:
                return
            assert isinstance(event, dict)
            yield event


def _repository_relative_path(path: Path | None, *, cwd: Path) -> str | None:
    if path is None:
        return None
    try:
        return path.resolve().relative_to(cwd.resolve()).as_posix()
    except ValueError:
        return None


def _extension_diagnostic_type(message: str) -> str:
    normalized = message.lower()
    if "failed to import" in normalized:
        return "import_error"
    if "setup failed" in normalized:
        return "setup_error"
    if "duplicate" in normalized or "already registered" in normalized:
        return "registration_conflict"
    if "does not exist" in normalized:
        return "missing_entry"
    if "must be" in normalized or "does not define" in normalized:
        return "invalid_extension"
    return "tau_extension_diagnostic"


def _source_uid(session_uid: str, source_id: str) -> str:
    return sha256_json([session_uid, source_id]).removeprefix("sha256:")[:24]


def _metadata_for_owner(coding_session: CodingSession, owner: str) -> object | None:
    matches = [
        item for item in coding_session.extension_runtime.extension_metadata if item.name == owner
    ]
    return matches[0] if len(matches) == 1 else None


def _tool_category(coding_session: CodingSession, tool_name: str) -> tuple[str, object | None]:
    owner = coding_session.extension_tool_sources.get(tool_name)
    if owner is not None:
        metadata = _metadata_for_owner(coding_session, owner)
        source = str(getattr(metadata, "source", "unknown"))
        if source in PROJECT_EXTENSION_SOURCES:
            source = "project"
        return f"{source}_extension", metadata
    if tool_name in TASK_CONTROL_TOOL_NAMES:
        return "protocol", None
    if tool_name in BASE_TOOL_NAMES:
        return "tau_coding", None
    return "mainsequence_mcp", None


def _canonical_arguments(arguments: Mapping[str, JSONValue]) -> dict[str, JSONValue]:
    payload = canonical_json_bytes(dict(arguments))
    if len(payload) > TOOL_TEST_ARGUMENT_MAX_BYTES:
        raise ToolValidationError(
            "Tool arguments exceed the local workbench limit",
            detail={"maxBytes": TOOL_TEST_ARGUMENT_MAX_BYTES},
        )
    value = json.loads(payload)
    if not isinstance(value, dict):
        raise ToolValidationError("Tool arguments must be a JSON object")
    return value


def _bounded_tool_result(result: AgentToolResult, *, limit: int) -> dict[str, object]:
    payload = result.model_dump(mode="json", exclude_none=True)
    encoded = canonical_json_bytes(payload)
    if len(encoded) <= limit:
        return {"result": payload, "truncated": False, "originalBytes": len(encoded)}
    text = result.text
    retained = text.encode("utf-8")[: min(limit // 2, 64 * 1024)].decode("utf-8", errors="ignore")
    return {
        "result": {
            "content": ([{"type": "text", "text": retained}] if retained else []),
            "details": None,
        },
        "truncated": True,
        "originalBytes": len(encoded),
    }


class SessionRuntimeManager:
    def __init__(
        self,
        *,
        settings: TauSDKSettings,
        backend: MainSequenceClient,
        providers: ProviderFactory,
    ) -> None:
        self.settings = settings
        self.backend = backend
        self.providers = providers
        self.holder_id = f"{socket.gethostname()}:{uuid.uuid4().hex}"
        self._runtimes: dict[str, ActiveSessionRuntime] = {}
        self._load_locks: dict[str, asyncio.Lock] = {}
        self._registry_lock = asyncio.Lock()
        self._eviction_task: asyncio.Task[None] | None = None
        self._background_tasks: set[asyncio.Task[object]] = set()
        self._a2a_task_executions: dict[str, asyncio.Task[object]] = {}
        self._a2a_caller_deliveries: dict[str, asyncio.Task[object]] = {}
        self._live_turns: dict[str, LiveTurn] = {}
        self._local_chat_turns: dict[str, asyncio.Task[object]] = {}
        self._tool_test_confirmations: dict[str, ToolTestConfirmation] = {}
        self._tool_test_executions: dict[str, ToolTestExecution] = {}
        self._mcp_client: MainSequenceMCPClient | None = None
        self._mcp_lock = asyncio.Lock()
        self._requester_http_client: httpx.AsyncClient | None = None
        # Calls project code makes outside a turn go through this runtime, with no delegation.
        self._process_binding = register_runtime_platform(
            platform=backend,
            application_http=self._requester_http,
            settings=settings,
        )
        self._startup_ready = False
        self._local_state_ready = False
        self._auth_ready = False
        # The name of the local credential source for health. It is never a credential value.
        self._auth_source = settings.local_auth_source() if settings.local_mode else None
        self._provider_control_ready = False
        self._snapshot_restore_count = 0
        self._snapshot_fallback_count = 0
        self._snapshot_upload_count = 0
        self._draining = False
        self._closed = False

    async def start(self) -> None:
        local_applications = self.settings.local_mcp_applications
        if self.settings.local_mode and local_applications:
            await check_local_applications(local_applications)
            # The developer's token goes to these origins, so the developer is told (ADR 0032).
            listed = ", ".join(
                f"{application.name} at {application.origin}" for application in local_applications
            )
            logger.warning(
                "local.mcp_applications.token_sent",
                message=(
                    "Local mode sends your Main Sequence access token to the local applications "
                    f"in TAU_LOCAL_MCP_APPLICATIONS: {listed}. Any program listening on those "
                    "ports receives it and can act as you on Main Sequence until it expires. "
                    "Run only your own API there."
                ),
                applications=[application.name for application in local_applications],
            )
        state_ready = getattr(self.backend, "state_ready", None)
        if state_ready is not None:
            self._local_state_ready = bool(await state_ready())
        if self.settings.startup_dependencies_enabled:
            await self.backend.auth.prefetch()
            self._auth_ready = True
            prefetch_provider = getattr(self.backend, "prefetch_provider", None)
            if prefetch_provider is not None:
                # With a custom hydrate endpoint there is no session to hydrate for at readiness,
                # and without a configured model there is nothing to hydrate: the process is ready
                # without a provider credential, and each session hydrates before its first turn
                # (ADR 0027, amended 2026-11-10; ADR 0005, amended 2026-12-01).
                self._provider_control_ready = bool(await prefetch_provider())
            if not self.settings.exclude_mainsequence_mcp:
                await self._get_mcp_client()
        self._startup_ready = True
        if self._eviction_task is None:
            self._eviction_task = asyncio.create_task(
                self._eviction_loop(),
                name="ms-tau-session-eviction",
            )

    def snapshot(self) -> dict[str, object]:
        extension_states = [
            runtime.project_extension_state
            for runtime in self._runtimes.values()
            if runtime.project_extension_state is not None
        ]
        tool_catalog_digests = {
            state.tool_catalog_digest for state in extension_states if state.tool_catalog_digest
        }
        recovery_snapshot = (
            getattr(self.backend, "a2a_recovery_snapshot", None)
            if self.settings.local_mode
            else None
        )
        local_task_recovery = (
            recovery_snapshot()
            if callable(recovery_snapshot) and not inspect.iscoroutinefunction(recovery_snapshot)
            else None
        )
        return {
            "mode": "local" if self.settings.local_mode else "managed",
            "exclude_base_tools": self.settings.exclude_base_tools,
            "exclude_mainsequence_mcp": self.settings.exclude_mainsequence_mcp,
            "include_development_resources": self.settings.include_development_resources,
            "base_tool_count": 0 if self.settings.exclude_base_tools else 4,
            "task_control_tool_count": 2,
            "workspace_digest": self.settings.workspace_digest,
            "holder_id": self.holder_id,
            "loaded_sessions": len(self._runtimes),
            "working_sessions": sum(
                runtime.runtime_activity == "working" for runtime in self._runtimes.values()
            ),
            "lease_lost_sessions": sum(runtime.lease_lost for runtime in self._runtimes.values()),
            "startup_ready": self._startup_ready,
            "local_store_ready": (self._local_state_ready if self.settings.local_mode else None),
            "mainsequence_auth_ready": self._auth_ready,
            "mainsequence_auth_source": self._auth_source,
            "provider_control_ready": (
                self._provider_control_ready
                if self.settings.local_mode
                and self.settings.provider_credential_source == "mainsequence"
                and self.settings.local_provider
                and self.settings.local_model
                else None
            ),
            "provider_credential_source": self.settings.provider_credential_source,
            "mcp_connected": self._mcp_client is not None,
            "mcp_tool_count": len(self._mcp_client.tools) if self._mcp_client else 0,
            "mcp_resource_count": len(self._mcp_client.resources) if self._mcp_client else 0,
            # The names of the developer's own applications, never their origins (ADR 0032).
            "local_mcp_applications": (
                [application.name for application in self.settings.local_mcp_applications]
                if self.settings.local_mode
                else None
            ),
            "snapshot_restore_count": self._snapshot_restore_count,
            "snapshot_fallback_count": self._snapshot_fallback_count,
            "snapshot_upload_count": self._snapshot_upload_count,
            "a2a_task_recovery": local_task_recovery,
            "a2a_task_policy": (
                {
                    "wait_timeout_seconds": self.settings.a2a_task_wait_timeout_seconds,
                    "reconcile_interval_seconds": (
                        self.settings.local_a2a_task_reconcile_interval_seconds
                    ),
                    "stale_after_seconds": self.settings.local_a2a_task_stale_after_seconds,
                    "pending_timeout_seconds": (
                        self.settings.local_a2a_task_pending_timeout_seconds
                    ),
                    "max_recovery_attempts": (self.settings.local_a2a_task_max_recovery_attempts),
                }
                if self.settings.local_mode
                else {"wait_timeout_seconds": self.settings.a2a_task_wait_timeout_seconds}
            ),
            "project_extensions_enabled": True,
            "loaded_extension_count": max(
                (state.loaded_extension_count for state in extension_states),
                default=0,
            ),
            "project_tool_count": max(
                (state.project_tool_count for state in extension_states),
                default=0,
            ),
            "extension_diagnostic_count": max(
                (state.extension_diagnostic_count for state in extension_states),
                default=0,
            ),
            "extension_error_count": max(
                (state.extension_error_count for state in extension_states),
                default=0,
            ),
            "tool_catalog_digest": (
                next(iter(tool_catalog_digests)) if len(tool_catalog_digests) == 1 else None
            ),
        }

    def _loaded_local_runtime(self, session_uid: str) -> ActiveSessionRuntime:
        if not self.settings.local_mode:
            raise LocalModeUnsupportedError("Agent inspection is available only in local mode")
        runtime = self._runtimes.get(session_uid)
        if runtime is None or runtime.evicting or runtime.lease_lost:
            raise ToolWorkbenchError(
                "The local session is not loaded",
                detail={"reason": "session_not_loaded", "sessionUid": session_uid},
            )
        return runtime

    @staticmethod
    def _assert_tool_workbench_idle(runtime: ActiveSessionRuntime) -> None:
        if (
            runtime.lock.locked()
            or runtime.active_turn_uid is not None
            or runtime.runtime_activity == "working"
            or runtime.coding_session.is_running
        ):
            raise SessionBusyError(
                "The local session is busy; wait for its active operation to finish"
            )

    @staticmethod
    def _project_tool(
        runtime: ActiveSessionRuntime,
        tool_name: str,
        catalog_digest: str,
    ) -> AgentTool:
        state = runtime.project_extension_state
        if state is None or not state.tool_catalog_digest:
            raise ToolWorkbenchError("The loaded session has no inspectable tool catalog")
        if catalog_digest != state.tool_catalog_digest:
            raise ToolWorkbenchError(
                "The tool catalog changed; refresh the Agent view before continuing",
                detail={"reason": "stale_catalog", "catalogDigest": state.tool_catalog_digest},
            )
        tool = next(
            (
                candidate
                for candidate in runtime.coding_session.tools
                if candidate.name == tool_name
            ),
            None,
        )
        if tool is None:
            raise ToolWorkbenchError("The selected tool is not in the effective catalog")
        category, _metadata = _tool_category(runtime.coding_session, tool.name)
        if category != "project_extension":
            raise ToolWorkbenchError(
                "Only project extension tools can run in the local workbench",
                detail={"reason": "tool_not_project_owned", "category": category},
            )
        if tool.parameters.get("type") != "object":
            raise ToolWorkbenchError(
                "The project tool does not declare an object argument schema",
                detail={"reason": "unsupported_tool_schema"},
            )
        return tool

    @staticmethod
    def _prepare_tool_arguments(
        tool: AgentTool,
        arguments: Mapping[str, JSONValue],
    ) -> dict[str, JSONValue]:
        canonical = _canonical_arguments(arguments)
        schema = dict(tool.parameters)
        try:
            validator_type = validator_for(schema)
            validator_type.check_schema(schema)
            errors = sorted(
                validator_type(schema).iter_errors(canonical),
                key=lambda item: tuple(str(part) for part in item.absolute_path),
            )
        except SchemaError as error:
            raise ToolWorkbenchError(
                "The project tool declares an invalid JSON Schema",
                detail={"reason": "invalid_tool_schema"},
            ) from error
        if errors:
            issues = [
                {
                    "path": "/".join(str(part) for part in error.absolute_path),
                    "message": error.message[:512],
                }
                for error in errors[:32]
            ]
            raise ToolValidationError(
                "Tool arguments do not match the declared schema",
                detail={"issues": issues},
            )
        if tool.prepare_arguments is not None:
            try:
                prepared = tool.prepare_arguments(canonical)
            except (TypeError, ValueError, ValidationError) as error:
                raise ToolValidationError(
                    "Tool argument preparation rejected the supplied values",
                    detail={"issues": [{"path": "", "message": str(error)[:512]}]},
                ) from error
            canonical = _canonical_arguments(prepared)
        return canonical

    async def local_agent_inspection(self, session_uid: str) -> dict[str, object]:
        """Describe one already-loaded local runtime without loading or mutating it."""

        if not self.settings.local_mode:
            raise LocalModeUnsupportedError("Agent inspection is available only in local mode")
        runtime = self._runtimes.get(session_uid)
        if runtime is None or runtime.evicting or runtime.lease_lost:
            return {
                "available": False,
                "reason": "session_not_loaded",
                "sessionUid": session_uid,
            }
        coding_session = runtime.coding_session
        state = runtime.project_extension_state
        if state is None:
            return {
                "available": False,
                "reason": "catalog_unavailable",
                "sessionUid": session_uid,
            }
        catalog_digest = state.tool_catalog_digest
        metadata = coding_session.extension_runtime.extension_metadata
        tools: list[dict[str, object]] = []
        for tool in sorted(coding_session.tools, key=lambda item: item.name):
            category, owner_metadata = _tool_category(coding_session, tool.name)
            owner = coding_session.extension_tool_sources.get(tool.name)
            source_uid = None
            if (
                category == "project_extension"
                and owner_metadata is not None
                and getattr(owner_metadata, "path", None) is not None
            ):
                source_uid = _source_uid(
                    session_uid,
                    str(getattr(owner_metadata, "source_id", "")),
                )
            schema = json.loads(canonical_json_bytes(dict(tool.parameters)))
            schema_supported = isinstance(schema, dict) and schema.get("type") == "object"
            testable = category == "project_extension" and schema_supported
            reason = None
            if category != "project_extension":
                reason = "Only project extension tools are runnable"
            elif not schema_supported:
                reason = "An object JSON Schema is required"
            tools.append(
                {
                    "name": tool.name,
                    "label": tool.label,
                    "description": tool.description,
                    "parameters": schema,
                    "executionMode": tool.execution_mode,
                    "category": category,
                    "extension": owner,
                    "sourceUid": source_uid,
                    "testable": testable,
                    "testingReason": reason,
                }
            )
        extensions: list[dict[str, object]] = []
        for item in metadata:
            path = getattr(item, "path", None)
            is_project = item.source in PROJECT_EXTENSION_SOURCES
            extensions.append(
                {
                    "name": item.name,
                    "origin": "project" if is_project else item.source,
                    "hidden": item.hidden,
                    "entryPath": (
                        _repository_relative_path(path, cwd=self.settings.workspace)
                        if is_project
                        else None
                    ),
                    "sourceUid": (
                        _source_uid(session_uid, item.source_id)
                        if is_project and path is not None
                        else None
                    ),
                    "tools": sorted(
                        name
                        for name, owner in coding_session.extension_tool_sources.items()
                        if owner == item.name
                    ),
                }
            )
        diagnostics = [
            {
                "kind": diagnostic.kind,
                "name": diagnostic.name,
                "severity": diagnostic.severity,
                "errorType": _extension_diagnostic_type(diagnostic.message),
                "path": _repository_relative_path(
                    diagnostic.path,
                    cwd=self.settings.workspace,
                ),
            }
            for diagnostic in coding_session.extension_runtime.diagnostics
        ]
        card = await self.backend.get_agent_card(session_uid)
        if (
            self._runtimes.get(session_uid) is not runtime
            or state.tool_catalog_digest != catalog_digest
        ):
            raise ToolWorkbenchError(
                "The loaded session changed during inspection",
                detail={"reason": "stale_catalog"},
            )
        return {
            "available": True,
            "sessionUid": session_uid,
            "agentUid": card.agent_uid,
            "agentSessionUid": card.agent_session_uid,
            "agentCard": card.agent_card,
            "catalogDigest": catalog_digest,
            "busy": (
                runtime.lock.locked()
                or runtime.active_turn_uid is not None
                or runtime.runtime_activity == "working"
                or runtime.coding_session.is_running
            ),
            "model": {"provider": runtime.provider_name, "model": runtime.model},
            "tools": tools,
            "extensions": extensions,
            "diagnostics": diagnostics,
            "resources": project_resources_summary(
                coding_session,
                cwd=self.settings.workspace,
                development_resources=self.settings.include_development_resources,
                selection=(
                    runtime.runtime_resources.summary()
                    if runtime.runtime_resources is not None
                    else None
                ),
            ),
        }

    def local_extension_source(self, session_uid: str, source_uid: str) -> dict[str, object]:
        """Read one registered project extension entry file through an opaque identity."""

        runtime = self._loaded_local_runtime(session_uid)
        match = next(
            (
                item
                for item in runtime.coding_session.extension_runtime.extension_metadata
                if item.source in PROJECT_EXTENSION_SOURCES
                and item.path is not None
                and _source_uid(session_uid, item.source_id) == source_uid
            ),
            None,
        )
        if match is None:
            raise ExtensionSourceError("The project extension source is not registered")
        assert match.path is not None
        registered = Path(match.path)
        try:
            if registered.is_symlink():
                raise ExtensionSourceError("Symlinked extension source is not viewable")
            candidate = registered.resolve(strict=True)
            workspace = self.settings.workspace.resolve(strict=True)
            extension_root = (workspace / ".tau" / "extensions").resolve(strict=True)
            candidate.relative_to(workspace)
            candidate.relative_to(extension_root)
        except (OSError, ValueError) as error:
            raise ExtensionSourceError(
                "The registered extension source is outside the project boundary"
            ) from error
        if match.source_id != f"extension:{candidate.as_uri()}":
            raise ExtensionSourceError("The registered extension source changed after loading")
        if not candidate.is_file():
            raise ExtensionSourceError("The registered extension source is not a regular file")
        size = candidate.stat().st_size
        if size > EXTENSION_SOURCE_MAX_BYTES:
            raise ExtensionSourceError(
                "The project extension source exceeds the display limit",
                detail={"maxBytes": EXTENSION_SOURCE_MAX_BYTES},
            )
        raw = candidate.read_bytes()
        if b"\x00" in raw:
            raise ExtensionSourceError("Binary extension source is not viewable")
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ExtensionSourceError("Extension source must be UTF-8") from error
        return {
            "sourceUid": source_uid,
            "name": match.name,
            "path": candidate.relative_to(workspace).as_posix(),
            "content": content,
            "bytes": len(raw),
        }

    def _expire_tool_confirmations(self) -> None:
        now = time.monotonic()
        self._tool_test_confirmations = {
            token: confirmation
            for token, confirmation in self._tool_test_confirmations.items()
            if confirmation.expires_at > now
        }
        while len(self._tool_test_confirmations) >= 256:
            self._tool_test_confirmations.pop(next(iter(self._tool_test_confirmations)))

    def validate_project_tool_test(
        self,
        session_uid: str,
        tool_name: str,
        *,
        catalog_digest: str,
        arguments: Mapping[str, JSONValue],
    ) -> dict[str, object]:
        """Validate a project tool payload and issue a bound, single-use confirmation."""

        runtime = self._loaded_local_runtime(session_uid)
        self._assert_tool_workbench_idle(runtime)
        tool = self._project_tool(runtime, tool_name, catalog_digest)
        canonical = self._prepare_tool_arguments(tool, arguments)
        self._expire_tool_confirmations()
        token = secrets.token_urlsafe(32)
        self._tool_test_confirmations[token] = ToolTestConfirmation(
            session_uid=session_uid,
            tool_name=tool_name,
            catalog_digest=catalog_digest,
            arguments_digest=sha256_json(canonical),
            expires_at=time.monotonic() + TOOL_CONFIRMATION_TTL_SECONDS,
        )
        return {
            "ok": True,
            "sessionUid": session_uid,
            "toolName": tool_name,
            "catalogDigest": catalog_digest,
            "arguments": canonical,
            "confirmation": token,
            "expiresInSeconds": TOOL_CONFIRMATION_TTL_SECONDS,
        }

    async def start_project_tool_test(
        self,
        session_uid: str,
        tool_name: str,
        *,
        catalog_digest: str,
        arguments: Mapping[str, JSONValue],
        confirmation: str,
    ) -> ToolTestExecution:
        """Start one confirmed project-tool invocation against an idle loaded session."""

        runtime = self._loaded_local_runtime(session_uid)
        self._assert_tool_workbench_idle(runtime)
        self._expire_tool_confirmations()
        evidence = self._tool_test_confirmations.pop(confirmation, None)
        canonical = _canonical_arguments(arguments)
        expected = ToolTestConfirmation(
            session_uid=session_uid,
            tool_name=tool_name,
            catalog_digest=catalog_digest,
            arguments_digest=sha256_json(canonical),
            expires_at=evidence.expires_at if evidence is not None else 0,
        )
        if evidence != expected:
            raise ToolWorkbenchError(
                "Tool execution confirmation is missing, expired, or does not match",
                detail={"reason": "invalid_confirmation"},
            )
        tool = self._project_tool(runtime, tool_name, catalog_digest)
        await runtime.lock.acquire()
        try:
            if (
                runtime.active_turn_uid is not None
                or runtime.runtime_activity == "working"
                or runtime.coding_session.is_running
                or self._runtimes.get(session_uid) is not runtime
            ):
                raise SessionBusyError("The local session became busy before the tool test")
            tool = self._project_tool(runtime, tool_name, catalog_digest)
            test_uid = str(uuid.uuid4())
            execution = ToolTestExecution(
                test_uid=test_uid,
                session_uid=session_uid,
                tool_name=tool_name,
                queue=asyncio.Queue(maxsize=128),
                cancellation=ToolTestCancellationToken(),
                owns_runtime_lock=True,
            )
            tool_test_coroutine = self._execute_project_tool_test(
                runtime, tool, canonical, execution
            )
            task = self.create_background_task(
                tool_test_coroutine,
                name=f"ms-tau-tool-test-{session_uid}-{test_uid}",
                operation_uid=test_uid,
            )
            execution.task = task
            task.add_done_callback(
                lambda _task: self._release_unstarted_tool_test(
                    runtime, execution, tool_test_coroutine
                )
            )
            self._tool_test_executions[test_uid] = execution
            return execution
        except BaseException:
            runtime.lock.release()
            raise

    def _release_unstarted_tool_test(
        self,
        runtime: ActiveSessionRuntime,
        execution: ToolTestExecution,
        coroutine: Coroutine[Any, Any, object],
    ) -> None:
        """Release ownership when cancellation prevents the worker from starting."""

        if not execution.owns_runtime_lock:
            return
        coroutine.close()
        execution.owns_runtime_lock = False
        runtime.lock.release()
        self._tool_test_executions.pop(execution.test_uid, None)
        execution.cancellation.cancel()
        self._tool_test_event(execution, {"type": "cancelled", "testUid": execution.test_uid})
        self._tool_test_event(execution, {"type": "finished", "outcome": "cancelled"})
        self._tool_test_event(execution, _TOOL_TEST_END)

    @staticmethod
    def _tool_test_event(
        execution: ToolTestExecution,
        event: dict[str, object] | object,
    ) -> None:
        try:
            execution.queue.put_nowait(event)
        except asyncio.QueueFull:
            if isinstance(event, dict) and event.get("type") == "update":
                return
            with contextlib.suppress(asyncio.QueueEmpty):
                execution.queue.get_nowait()
            execution.queue.put_nowait(event)

    async def _execute_project_tool_test(
        self,
        runtime: ActiveSessionRuntime,
        tool: AgentTool,
        arguments: dict[str, JSONValue],
        execution: ToolTestExecution,
    ) -> object:
        started_at = time.monotonic()
        self._tool_test_event(
            execution,
            {
                "type": "started",
                "testUid": execution.test_uid,
                "toolCallId": execution.test_uid,
                "toolName": execution.tool_name,
            },
        )
        logger.info(
            "runtime.tool_workbench.started",
            session_uid=execution.session_uid,
            tool_name=execution.tool_name,
            test_uid=execution.test_uid,
            source="tool_workbench",
        )
        accepting_updates = True

        def on_update(update: AgentToolResult) -> None:
            if not accepting_updates:
                return
            bounded = _bounded_tool_result(update, limit=TOOL_TEST_UPDATE_MAX_BYTES)
            self._tool_test_event(
                execution,
                {"type": "update", "testUid": execution.test_uid, **bounded},
            )

        status = "completed"
        try:
            async with asyncio.timeout(TOOL_TEST_TIMEOUT_SECONDS):
                result = await tool.execute(
                    execution.test_uid,
                    arguments,
                    signal=execution.cancellation,
                    on_update=on_update,
                )
            bounded = _bounded_tool_result(result, limit=TOOL_TEST_OUTPUT_MAX_BYTES)
            self._tool_test_event(
                execution,
                {"type": "completed", "testUid": execution.test_uid, **bounded},
            )
        except TimeoutError:
            status = "timed_out"
            execution.cancellation.cancel()
            self._tool_test_event(
                execution,
                {
                    "type": "error",
                    "testUid": execution.test_uid,
                    "error": "tool_test_timed_out",
                    "message": "The project tool exceeded the 60 second workbench timeout",
                },
            )
        except asyncio.CancelledError:
            status = "cancelled"
            execution.cancellation.cancel()
            self._tool_test_event(
                execution,
                {"type": "cancelled", "testUid": execution.test_uid},
            )
        except Exception as error:
            status = "failed"
            self._tool_test_event(
                execution,
                {
                    "type": "error",
                    "testUid": execution.test_uid,
                    "error": "project_tool_failed",
                    "errorType": type(error).__name__,
                    "message": f"Project tool failed with {type(error).__name__}",
                },
            )
        finally:
            accepting_updates = False
            runtime.last_used_at = time.monotonic()
            if execution.owns_runtime_lock:
                execution.owns_runtime_lock = False
                runtime.lock.release()
            if self._tool_test_executions.get(execution.test_uid) is execution:
                self._tool_test_executions.pop(execution.test_uid, None)
            logger.info(
                "runtime.tool_workbench.completed",
                session_uid=execution.session_uid,
                tool_name=execution.tool_name,
                test_uid=execution.test_uid,
                source="tool_workbench",
                outcome=status,
                duration_ms=round((time.monotonic() - started_at) * 1000, 3),
            )
            self._tool_test_event(execution, {"type": "finished", "outcome": status})
            self._tool_test_event(execution, _TOOL_TEST_END)
        return None

    def cancel_project_tool_test(self, session_uid: str, test_uid: str) -> bool:
        execution = self._tool_test_executions.get(test_uid)
        if execution is None or execution.session_uid != session_uid:
            return False
        execution.cancellation.cancel()
        if execution.task is not None:
            execution.task.cancel()
        return True

    @property
    def draining(self) -> bool:
        return self._draining or self._closed

    @property
    def deployment_ready(self) -> bool:
        """Whether TAU bootstrap completed and the runtime still accepts work."""

        return self._startup_ready and not self.draining

    async def task_execution_fence(self, session_uid: str) -> RuntimeExecutionFence:
        """Acquire/load the canonical runtime and expose its existing session lease."""

        runtime = await self.get(session_uid)
        if runtime.lease_lost:
            raise LeaseLostError(f"Runtime lease was lost for session {session_uid}")
        return RuntimeExecutionFence(
            holder_id=self.holder_id,
            lease_token=runtime.storage.lease_token,
        )

    async def _get_mcp_client(self) -> MainSequenceMCPClient:
        if self._mcp_client is not None:
            return self._mcp_client
        async with self._mcp_lock:
            if self._mcp_client is None:
                started_at = time.monotonic()
                self._mcp_client = await MainSequenceMCPClient.connect(
                    settings=self.settings,
                    auth=self.backend.auth,
                )
                logger.info(
                    "runtime.mcp.catalog.completed",
                    tool_count=len(self._mcp_client.tools),
                    resource_count=len(self._mcp_client.resources),
                    duration_ms=round((time.monotonic() - started_at) * 1000, 3),
                    outcome="success",
                )
        return self._mcp_client

    async def get(self, session_uid: str) -> ActiveSessionRuntime:
        if self._draining or self._closed:
            raise RuntimeError("Main Sequence TAU SDK runtime is shutting down")
        runtime = self._runtimes.get(session_uid)
        if runtime is not None and self._reusable(runtime):
            return runtime
        async with self._registry_lock:
            load_lock = self._load_locks.setdefault(session_uid, asyncio.Lock())
        async with load_lock:
            runtime = self._runtimes.get(session_uid)
            if runtime is not None and self._reusable(runtime):
                return runtime
            if runtime is not None and not runtime.evicting:
                # A runtime that lost its lease, or a stopped local one, is closed before its
                # replacement loads, as a lease renewal replaces a cancelled managed one; the
                # next turn runs on a fresh load.
                await self._evict_with_context(session_uid)
            return await self._load(session_uid)

    def _reusable(self, runtime: ActiveSessionRuntime) -> bool:
        if runtime.evicting or runtime.lease_lost:
            return False
        return not (self.settings.local_mode and runtime.cancellation_requested)

    async def _load(self, session_uid: str) -> ActiveSessionRuntime:
        with bound_contextvars(
            session_uid=session_uid,
            agent_session_uid=session_uid,
        ):
            return await self._load_with_context(session_uid)

    async def _load_with_context(
        self,
        session_uid: str,
    ) -> ActiveSessionRuntime:
        return await self._load_v2(session_uid)

    async def _load_v2(self, session_uid: str) -> ActiveSessionRuntime:
        load_started_at = time.monotonic()
        bootstrap_request_uid = str(uuid.uuid4())
        logger.info(
            "runtime.session.load.started",
            message="Loading Tau session runtime through bootstrap v2",
            session_uid=session_uid,
            holder_id=self.holder_id,
            bootstrap_request_uid=bootstrap_request_uid,
        )
        bootstrap = await self.backend.bootstrap_tau_runtime(
            session_uid,
            TauRuntimeBootstrapRequest(
                holder_id=self.holder_id,
                ttl_seconds=self.settings.runtime_lease_ttl_seconds,
                bootstrap_request_uid=bootstrap_request_uid,
                supported_snapshot_schema_versions=[SNAPSHOT_SCHEMA_VERSION],
                supported_provider_control_schema_versions=[1],
                supported_runtime_resources_schema_versions=[RUNTIME_RESOURCES_SCHEMA_VERSION],
                supported_model_relay_versions=(
                    [MODEL_RELAY_VERSION] if self.backend.relays_model_calls else []
                ),
                tau_runtime_version=TAU_RUNTIME_VERSION,
            ),
        )
        missing_capabilities = {
            name: version
            for name, version in RUNTIME_CAPABILITIES.items()
            if bootstrap.runtime_capabilities.get(name) != version
        }
        if missing_capabilities:
            raise ConfigurationError(
                "Backend does not advertise the complete Tau bootstrap v2 contract: "
                + ", ".join(sorted(missing_capabilities))
            )
        hydrates_from_release = (
            not self.settings.local_mode and self.settings.provider_credential_source == "release"
        )
        if hydrates_from_release:
            # The bootstrap still answers the session owner's platform credential, but the
            # session never runs on it: it is dropped here, before anything reads or logs it
            # (ADR 0027, section 7).
            bootstrap = bootstrap.model_copy(update={"provider_credentials": {}})
        session = bootstrap.session
        session_extra = session.model_extra or {}
        if session.harness != "tau":
            raise ConfigurationError(
                f"Session {session_uid} uses harness {session.harness!r}; "
                "this Tau runtime can only resume Tau sessions"
            )
        lease = bootstrap.lease
        try:
            snapshot_selected = bootstrap.resume_snapshot is not None
            fallback_reason = (
                bootstrap.history.model_extra.get("snapshot_fallback_reason")
                if bootstrap.history.model_extra
                else None
            )
            if bootstrap.resume_snapshot is not None:
                restore_started_at = time.monotonic()
                try:
                    restored = restore_snapshot(
                        snapshot=bootstrap.resume_snapshot,
                        history_delta=bootstrap.history,
                        runtime_config_sha256=str(session_extra.get("runtime_config_sha256", "")),
                    )
                    initial_entries = restored.entries
                    initial_next_sequence = restored.next_sequence
                    self._snapshot_restore_count += 1
                    logger.info(
                        "runtime.snapshot.restore.completed",
                        agent_session_uid=session_uid,
                        base_sequence=bootstrap.resume_snapshot.base_sequence,
                        delta_entry_count=len(bootstrap.history.entries),
                        duration_ms=round(
                            (time.monotonic() - restore_started_at) * 1000,
                            3,
                        ),
                        outcome="success",
                    )
                except (BackendConflictError, ValueError) as error:
                    snapshot_selected = False
                    fallback_reason = type(error).__name__
                    self._snapshot_fallback_count += 1
                    durable = await self.backend.get_entries(session_uid)
                    initial_entries = [
                        SESSION_ENTRY_ADAPTER.validate_python(record.entry_json)
                        for record in durable.entries
                    ]
                    initial_next_sequence = durable.next_sequence
                    logger.warning(
                        "runtime.snapshot.restore.completed",
                        agent_session_uid=session_uid,
                        outcome="fallback",
                        fallback_reason=fallback_reason,
                        duration_ms=round(
                            (time.monotonic() - restore_started_at) * 1000,
                            3,
                        ),
                    )
            else:
                self._snapshot_fallback_count += 1
                durable = (
                    await self.backend.get_entries(session_uid)
                    if bootstrap.history.has_more
                    else bootstrap.history
                )
                initial_entries = [
                    SESSION_ENTRY_ADAPTER.validate_python(record.entry_json)
                    for record in durable.entries
                ]
                initial_next_sequence = durable.next_sequence

            storage = BackendSessionStorage(
                backend=self.backend,
                session_uid=session_uid,
                lease_token=lease.lease_token,
                holder_id=self.holder_id,
                initial_entries=initial_entries,
                initial_next_sequence=initial_next_sequence,
            )
            provider_name = session.active_provider or ""
            if hydrates_from_release:
                provider_session, evidence = await self._hydrate_from_release(
                    session,
                    provider_control=bootstrap.provider_control,
                )
            else:
                provider_session = session
                evidence = ProviderExecutionEvidence(
                    credential=self.backend.provider_credential_from_hydration(
                        provider_name,
                        bootstrap.provider_credentials,
                        relayed=self.backend.relays_model_calls,
                    ),
                    provider_control=bootstrap.provider_control,
                )
            provider_runtime = self.providers.for_session_credential(
                provider_session,
                holder_id=self.holder_id,
                evidence=evidence,
            )
            mcp_client = (
                None if self.settings.exclude_mainsequence_mcp else await self._get_mcp_client()
            )
            cwd = self._resolve_cwd()
            # The Agent's own prompt, skills and extensions (ADR 0026), read and resolved before
            # Tau runs any project code. Without a selection the Agent loads the whole `.tau/`.
            selection = parse_runtime_resources(bootstrap.runtime_resources)
            runtime_resources: ResolvedRuntimeResources | None = (
                resolve_runtime_resources(selection, cwd=cwd) if selection is not None else None
            )
            selection_summary = (
                runtime_resources.summary() if runtime_resources is not None else None
            )
            project_extension_state = ProjectExtensionState(enabled=True)
            tools = []
            if self.settings.exclude_base_tools:
                # Tau lists skills only when a tool named `read` exists. The tool runs only in
                # this session's turns, after `coding_session` is bound below.
                tools.append(create_skill_read_tool(cwd=cwd, skills=lambda: coding_session.skills))
            else:
                tools.extend(create_coding_tools(cwd=cwd))
            unanswered_sends: set[str] = set()
            if mcp_client is not None:
                # A hosted call names this session, and carries the delegation while the turn
                # serves a person; both come from the turn's binding when the call is made.
                tools.extend(
                    create_mainsequence_mcp_tools(
                        mcp_client,
                        session_uid=None if self.settings.local_mode else session_uid,
                        unanswered_sends=unanswered_sends,
                    )
                )
            if self.settings.local_mode:
                # The developer's own applications, reached only at their loopback origins with
                # the developer's own token; local mode resolves no release (ADR 0032).
                tools.extend(
                    create_mcp_application_tools(
                        self.settings.local_mcp_applications,
                        connect=local_application_connector(self.settings, self.backend.auth),
                        tool_timeout_seconds=self.settings.mcp_tool_timeout_seconds,
                        open_timeout_seconds=self.settings.backend_read_timeout_seconds,
                    )
                )
            else:
                tools.extend(
                    create_mcp_application_tools(
                        bootstrap.mcp_applications,
                        connect=application_connector(self.settings),
                        tool_timeout_seconds=self.settings.mcp_tool_timeout_seconds,
                        open_timeout_seconds=self.settings.backend_read_timeout_seconds,
                    )
                )
            tools.extend(create_task_control_tools())
            sdk_tool_names = frozenset(tool.name for tool in tools)
            if len(sdk_tool_names) != len(tools):
                raise ConfigurationError("SDK tool sources contain duplicate names")
            require_complete_project_catalog = (
                self.settings.exclude_base_tools and self.settings.exclude_mainsequence_mcp
            )
            reserved_sdk_tool_names = (
                frozenset({"read"}) if self.settings.exclude_base_tools else frozenset()
            )

            def check_catalog(session: CodingSession) -> None:
                validate_tool_catalog(
                    session,
                    sdk_tool_names=sdk_tool_names,
                    require_complete_project_catalog=require_complete_project_catalog,
                    reserved_sdk_tool_names=reserved_sdk_tool_names,
                )
                if runtime_resources is not None:
                    runtime_resources.verify(session)

            coding_session = await CodingSession.load(
                CodingSessionConfig(
                    provider=provider_runtime.provider,
                    provider_name=provider_runtime.name,
                    model=provider_runtime.model,
                    thinking_level=provider_runtime.thinking_level,
                    # A resumed Tau session runs the level its history last recorded unless an
                    # override names one; the session's selection decides it.
                    thinking_level_override=provider_runtime.thinking_level,
                    storage=storage,
                    cwd=cwd,
                    tools=tools,
                    session_id=session_uid,
                    append_system_prompt=(
                        mainsequence_mcp_resource_prompt(mcp_client)
                        if mcp_client is not None
                        else None
                    ),
                    resource_paths=tau_resource_paths(
                        cwd,
                        state_home=self.settings.tau_state_home,
                        include_development_resources=(self.settings.include_development_resources),
                        skills=(
                            runtime_resources.skill_names if runtime_resources is not None else None
                        ),
                    ),
                    custom_system_prompt=(
                        runtime_resources.custom_system_prompt
                        if runtime_resources is not None
                        else None
                    ),
                    skills_enabled=(
                        runtime_resources.skills_enabled if runtime_resources is not None else True
                    ),
                    project_extensions_enabled=(
                        runtime_resources.project_extensions_enabled
                        if runtime_resources is not None
                        else True
                    ),
                    extension_paths=(
                        runtime_resources.extension_paths if runtime_resources is not None else ()
                    ),
                    trust_override="approve",
                )
            )
            try:
                check_catalog(coding_session)
                # Tau resumes a session on the model its history last recorded. A selection
                # changed since then is recorded in that history before the first turn.
                await coding_session.apply_startup_model_override(provider_runtime.model)
            except BaseException:
                with contextlib.suppress(Exception):
                    await coding_session.aclose()
                raise
            project_extension_state.update_from_session(coding_session)
            self._log_project_extension_diagnostics(
                session_uid=session_uid,
                cwd=cwd,
                coding_session=coding_session,
                state=project_extension_state,
            )
            log_project_resources(
                coding_session,
                session_uid=session_uid,
                cwd=cwd,
                development_resources=self.settings.include_development_resources,
                phase="load",
                selection=selection_summary,
            )
            runtime = ActiveSessionRuntime(
                session_uid=session_uid,
                holder_id=self.holder_id,
                coding_session=coding_session,
                storage=storage,
                provider=provider_runtime.provider,
                provider_name=provider_runtime.name,
                model=provider_runtime.model,
                agent_uid=session.agent_uid,
                subowner=session.subowner,
                mcp_client=mcp_client,
                unanswered_sends=unanswered_sends,
                runtime_config_sha256=str(session_extra.get("runtime_config_sha256", "")),
                provider_control_schema=bootstrap.provider_control.schema_version,
                catalog_digest=bootstrap.provider_control.catalog_digest,
                project_extension_state=project_extension_state,
                validate_tool_catalog=check_catalog,
                development_resources=self.settings.include_development_resources,
                runtime_resources=runtime_resources,
            )
            state = bootstrap.runtime_state
            runtime.runtime_activity = state.runtime_activity or "loading"
            runtime.activity_revision = state.activity_revision or 0
            runtime.activity_sequence = state.activity_sequence or 0
            runtime.active_turn_uid = state.active_turn_uid
            self._schedule_activity(
                runtime,
                runtime_activity="idle",
                active_turn_uid=None,
            )
            runtime.lease_renew_task = asyncio.create_task(
                self._renew_lease(runtime),
                name=f"ms-tau-lease-{session_uid}",
            )
            self._runtimes[session_uid] = runtime
            logger.info(
                "runtime.session.load.completed",
                message="Loaded Tau session runtime through bootstrap v2",
                session_uid=session_uid,
                provider=provider_runtime.name,
                model=provider_runtime.model,
                snapshot_selected=snapshot_selected,
                snapshot_fallback_reason=fallback_reason,
                history_entry_count=len(initial_entries),
                mcp_tool_count=len(mcp_client.tools) if mcp_client is not None else 0,
                mcp_resource_count=len(mcp_client.resources) if mcp_client is not None else 0,
                provider_control_schema=bootstrap.provider_control.schema_version,
                catalog_digest=bootstrap.provider_control.catalog_digest,
                project_extensions_enabled=project_extension_state.enabled,
                loaded_extension_count=project_extension_state.loaded_extension_count,
                project_tool_count=project_extension_state.project_tool_count,
                extension_diagnostic_count=(project_extension_state.extension_diagnostic_count),
                extension_error_count=project_extension_state.extension_error_count,
                tool_catalog_digest=project_extension_state.tool_catalog_digest,
                provider_credential_source=self.settings.provider_credential_source,
                contract="tau-bootstrap-v2",
                duration_ms=round((time.monotonic() - load_started_at) * 1000, 3),
            )
            return runtime
        except BaseException:
            with contextlib.suppress(Exception):
                await self.backend.release_runtime_lease(
                    session_uid,
                    RuntimeLeaseReleaseRequest(
                        lease_token=lease.lease_token,
                        holder_id=self.holder_id,
                        reason="runtime_load_failed",
                    ),
                )
            raise

    async def _hydrate_from_release(
        self,
        session: AgentSession,
        *,
        provider_control: ProviderControl,
    ) -> tuple[AgentSession, ProviderExecutionEvidence]:
        """Hydrate a hosted session from the custom hydrate release before its first turn.

        The release must answer the provider control the bootstrap projected for the session. The
        session's platform binding names the owner's platform credential, which the session does
        not run on, so the provider is built from a copy without it; the release's credential uid
        must instead stay the same across refreshes (ADR 0027, section 7).
        """

        provider_name = session.active_provider
        model = session.active_model
        if not provider_name or not model:
            raise ConfigurationError(
                f"Session {session.uid} does not have an active provider and model"
            )
        evidence = await self.backend.hydrate_provider_credential(
            provider_name,
            model=model,
            session_uid=session.uid,
            holder_id=self.holder_id,
        )
        if (
            evidence.provider_control.provider != provider_control.provider
            or evidence.provider_control.model != provider_control.model
        ):
            raise BackendConflictError(
                "The provider credential hydrate release's provider control does not match "
                "the session's"
            )
        return (
            session.model_copy(update={"model_provider_credential_uid": None}),
            ProviderExecutionEvidence(
                credential=evidence.credential,
                provider_control=provider_control,
            ),
        )

    @staticmethod
    def _log_project_extension_diagnostics(
        *,
        session_uid: str,
        cwd: Path,
        coding_session: CodingSession,
        state: ProjectExtensionState,
    ) -> None:
        diagnostics = coding_session.extension_runtime.diagnostics
        logger.info(
            "runtime.project_extensions.load.completed",
            session_uid=session_uid,
            enabled=state.enabled,
            loaded_extension_count=state.loaded_extension_count,
            project_tool_count=state.project_tool_count,
            tool_catalog_digest=state.tool_catalog_digest,
            diagnostic_count=state.extension_diagnostic_count,
            diagnostic_error_count=state.extension_error_count,
        )
        for diagnostic in diagnostics:
            path = _repository_relative_path(diagnostic.path, cwd=cwd)
            log = logger.error if diagnostic.severity == "error" else logger.warning
            log(
                "runtime.project_extensions.diagnostic",
                session_uid=session_uid,
                extension_name=diagnostic.name,
                extension_path=path,
                diagnostic_kind=diagnostic.kind,
                diagnostic_severity=diagnostic.severity,
                error_type=_extension_diagnostic_type(diagnostic.message),
            )

    def _resolve_cwd(self) -> Path:
        workspace = self.settings.workspace.resolve()
        if not workspace.exists() or not workspace.is_dir():
            raise ValueError(f"MAINSEQUENCE_TAU_WORKSPACE is not a directory: {workspace}")
        return workspace

    async def prompt(
        self,
        session_uid: str,
        content: str,
        *,
        provenance: TurnProvenance | None = None,
        platform_event: PlatformEvent | None = None,
        turn_uid: str | None = None,
        caller_assertion: CallerAssertion | None = None,
        caller_delivery: CallerDelivery | None = None,
        deadline: float | None = None,
    ) -> AsyncIterator[TauRuntimeEvent]:
        """Run one turn in a session.

        ``caller_assertion`` is the verified caller assertion of the hosted chat or A2A Message
        request that starts the turn. It is presented only when the turn is marked active.
        ``caller_delivery`` is, instead, the caller delivery that a turn the platform starts
        resumes the session for. It is named only when the turn is marked active.
        ``deadline`` is the event-loop time by which the request that waits for the turn must be
        answered. The turn then ends at that deadline or at its own time limit, whichever comes
        first, and either one stops it the same way.
        """

        agent_uid = await self._session_agent_uid(session_uid)
        agent_run_uid = str(uuid.uuid4())
        resolved_turn_uid = turn_uid or str(uuid.uuid4())
        with (
            bound_contextvars(
                session_uid=session_uid,
                agent_session_uid=session_uid,
                agent_run_uid=agent_run_uid,
                turn_uid=resolved_turn_uid,
                agent_uid=agent_uid,
            ),
            # The run's span: its ``agent.run.*`` lines record it (ADR 0031).
            TraceSpan(),
        ):
            async for event in self._prompt_with_context(
                session_uid,
                content,
                provenance=provenance,
                platform_event=platform_event,
                caller_assertion=caller_assertion,
                caller_delivery=caller_delivery,
                deadline=deadline,
            ):
                yield event

    async def _session_agent_uid(self, session_uid: str) -> str:
        """Name the Agent a session belongs to, which every log line of its turns carries.

        A loaded session already knows its Agent; before the first load the platform is asked.
        """

        runtime = self._runtimes.get(session_uid)
        if runtime is not None and runtime.agent_uid is not None:
            return runtime.agent_uid
        card = await self.backend.get_agent_card(session_uid)
        return card.agent_uid

    async def _prompt_with_context(
        self,
        session_uid: str,
        content: str,
        *,
        provenance: TurnProvenance | None = None,
        platform_event: PlatformEvent | None = None,
        caller_assertion: CallerAssertion | None = None,
        caller_delivery: CallerDelivery | None = None,
        deadline: float | None = None,
    ) -> AsyncIterator[TauRuntimeEvent]:
        live_turn = self._open_live_turn(session_uid, content, provenance)
        try:
            async for event in self._run_turn(
                session_uid,
                content,
                provenance=provenance,
                platform_event=platform_event,
                caller_assertion=caller_assertion,
                caller_delivery=caller_delivery,
                deadline=deadline,
            ):
                if live_turn is not None:
                    live_turn.observe(event)
                yield event
        finally:
            if live_turn is not None:
                self._close_live_turn(live_turn)

    def _open_live_turn(
        self,
        session_uid: str,
        content: str,
        provenance: TurnProvenance | None,
    ) -> LiveTurn | None:
        """Track a local turn in memory so chat history can show it before it commits."""

        if not self.settings.local_mode or session_uid in self._live_turns:
            return None
        live_turn = LiveTurn(
            session_uid=session_uid,
            turn_uid=str(get_contextvars().get("turn_uid") or ""),
            prompt=content,
            provenance=dict(provenance) if provenance else None,
        )
        self._live_turns[session_uid] = live_turn
        return live_turn

    def _close_live_turn(self, live_turn: LiveTurn) -> None:
        """Stop tracking a turn once its entries are durable or will not become durable."""

        def release(_task: object = None) -> None:
            if self._live_turns.get(live_turn.session_uid) is live_turn:
                self._live_turns.pop(live_turn.session_uid, None)

        runtime = self._runtimes.get(live_turn.session_uid)
        persistence = runtime.persistence_task if runtime is not None else None
        if persistence is not None and not persistence.done():
            persistence.add_done_callback(release)
        else:
            release()

    def live_turn(self, session_uid: str) -> LiveTurn | None:
        """Return the local turn running for a session, if any."""

        return self._live_turns.get(session_uid)

    def local_session_running(self, session_uid: str) -> bool:
        """Whether this process is running, starting, or settling a turn for a session."""

        return (
            session_uid in self._local_chat_turns
            or session_uid in self._live_turns
            or self.session_turn_active(session_uid)
        )

    def _require_idle_local_session(self, session_uid: str) -> None:
        if self.local_session_running(session_uid):
            raise SessionBusyError(
                "The local session is already running a turn; stop it or wait for it to finish",
                detail={"sessionUid": session_uid},
            )

    async def start_local_chat_turn(
        self,
        session_uid: str,
        content: str,
        *,
        provenance: TurnProvenance | None = None,
    ) -> LocalChatTurn:
        """Record and start a local chat turn that runs to its durable end.

        The turn runs in a manager-owned task, so a client that disconnects or
        reloads does not cancel it. Only an explicit cancellation stops it early.
        A session runs one turn at a time: a second turn is refused while one is
        running.
        """

        if not self.settings.local_mode:
            raise LocalModeUnsupportedError("Detached chat turns are available only in local mode")
        self._require_idle_local_session(session_uid)
        await self.backend.begin_local_chat_turn(session_uid, content)
        self._require_idle_local_session(session_uid)
        turn = LocalChatTurn(session_uid)
        task = self.create_background_task(
            self._drive_local_chat_turn(turn, content, provenance),
            name=f"ms-tau-local-chat-{session_uid}",
        )
        self._local_chat_turns[session_uid] = task

        def discard(completed: asyncio.Task[object]) -> None:
            if self._local_chat_turns.get(session_uid) is completed:
                self._local_chat_turns.pop(session_uid, None)

        task.add_done_callback(discard)
        return turn

    async def _drive_local_chat_turn(
        self,
        turn: LocalChatTurn,
        content: str,
        provenance: TurnProvenance | None,
    ) -> object:
        try:
            async for event in self.prompt(turn.session_uid, content, provenance=provenance):
                turn.publish(event)
        except asyncio.CancelledError:
            turn.fail(RuntimeError("Main Sequence TAU SDK runtime is shutting down"))
            raise
        except Exception as error:
            if not turn.attached:
                logger.warning(
                    "chat.turn.failed",
                    message="Local chat turn failed after its client disconnected",
                    session_uid=turn.session_uid,
                    agent_session_uid=turn.session_uid,
                    error_type=type(error).__name__,
                )
            turn.fail(error)
            return None
        turn.finish()
        with contextlib.suppress(RuntimeError):
            self.mark_response_delivered(turn.session_uid)
        return None

    async def _run_turn(
        self,
        session_uid: str,
        content: str,
        *,
        provenance: TurnProvenance | None = None,
        platform_event: PlatformEvent | None = None,
        caller_assertion: CallerAssertion | None = None,
        caller_delivery: CallerDelivery | None = None,
        deadline: float | None = None,
    ) -> AsyncIterator[TauRuntimeEvent]:
        logger.info(
            "agent.run.accepted",
            message="Accepted Tau agent run",
            session_uid=session_uid,
            agent_session_uid=session_uid,
            agent_type="tau_coding",
            is_streaming=True,
            **conversation_log_fields(
                content,
                include_excerpt=self.settings.log_payloads,
            ),
        )
        yield TauRuntimeEvent(
            type="lifecycle",
            data={"phase": "loading_session"},
        )
        runtime = await self.get(session_uid)
        if runtime.lease_lost:
            raise LeaseLostError(f"Runtime lease was lost for session {session_uid}")
        if runtime.cancellation_requested:
            raise LeaseLostError(f"Runtime cancellation was requested for session {session_uid}")
        context = get_contextvars()
        turn_uid = str(context.get("turn_uid") or uuid.uuid4())
        task_context = active_task_execution()
        # Only a hosted chat or A2A Message turn presents its request's caller assertion, and only
        # a hosted turn the platform starts for a caller delivery names that delivery. Whatever the
        # turn presents, the platform's answer names the person the turn serves, or nobody.
        presented = (
            caller_assertion
            if task_context is None and self._requester_identity_verified()
            else None
        )
        delivery = (
            caller_delivery
            if presented is None and task_context is None and self._requester_identity_verified()
            else None
        )
        runtime = await self._begin_turn_with_one_reload(
            session_uid=session_uid,
            runtime=runtime,
            turn_uid=turn_uid,
            caller_assertion=presented,
            caller_delivery_uid=delivery.uid if delivery is not None else None,
        )
        if runtime.subowner is not None:
            # Opaque ids, like the baggage keys the runtime already records (ADR 0028).
            bind_contextvars(
                subowner_issuer_uid=runtime.subowner.issuer_uid,
                subowner_subject=runtime.subowner.subject,
            )
        requester_binding = TurnRequesterBinding(
            session_uid=session_uid,
            requester=self._turn_requester(runtime, task_context),
            lease_proof=lambda: LeaseProof(
                session_uid=session_uid,
                holder_id=self.holder_id,
                lease_token=runtime.storage.lease_token,
            ),
            platform=self.backend,
            application_http=self._requester_http,
            settings=self.settings,
        )
        yield TauRuntimeEvent(type="lifecycle", data={"phase": "generating"})

        started_at = time.monotonic()
        terminal_status = "completed"
        error_type: str | None = None
        output_complete = False
        observer = TauTurnObserver(
            provider=runtime.provider_name,
            model=runtime.model,
            agent_uid=runtime.agent_uid,
            session_uid=session_uid,
            unanswered_sends=runtime.unanswered_sends,
        )
        logger.info(
            "agent.run.started",
            message="Started Tau agent run",
            session_uid=session_uid,
            agent_session_uid=session_uid,
            agent_type="tau_coding",
            provider=runtime.provider_name,
            model=runtime.model,
            is_streaming=True,
        )
        limit_at = asyncio.get_running_loop().time() + self.settings.turn_timeout_seconds
        turn_limit = asyncio.timeout_at(limit_at if deadline is None else min(limit_at, deadline))
        requester_token = bind_turn_requester(requester_binding)
        # The turn's span, inside the run's: its ``agent.turn.*`` lines record it (ADR 0031).
        turn_span = TraceSpan().open()
        logger.info(
            "agent.turn.started",
            message="Started Tau turn",
            agent_session_uid=session_uid,
            agent_type="tau_coding",
            provider=runtime.provider_name,
            model=runtime.model,
            is_streaming=True,
        )
        try:
            try:
                async with turn_limit:
                    async for event in runtime.prompt(
                        content,
                        provenance=provenance,
                        platform_event=platform_event,
                        durability_task=lambda: self.create_background_task(
                            self._settle_turn_durability(runtime, turn_uid),
                            name=f"ms-tau-turn-persist-{session_uid}-{turn_uid}",
                        ),
                    ):
                        observer.observe(event)
                        if event.type == "agent_settled":
                            output_complete = True
                        yield event
                    if output_complete and runtime.persistence_task is not None:
                        commit = runtime.persistence_task.result()
                        if not isinstance(commit, TauTurnCommit):
                            raise RuntimeError("Tau durability task omitted its turn commit")
                        runtime.pending_snapshot_commit = commit
            except TimeoutError:
                terminal_status = "timed_out"
                error_type = "TimeoutError"
                runtime.cancel(force=True)
                raise
        except asyncio.CancelledError:
            if turn_limit.expired():
                # The request's own timer for the same deadline cancelled the turn in the same
                # step, so the turn's limit could not report itself. It still expired.
                terminal_status = "timed_out"
                error_type = "TimeoutError"
                runtime.cancel(force=True)
            elif not output_complete:
                terminal_status = "cancelled"
                error_type = "CancelledError"
            raise
        except Exception as error:
            if terminal_status == "completed":
                terminal_status = "failed"
            error_type = type(error).__name__
            raise
        finally:
            # The requester's binding ends with the turn.
            unbind_turn_requester(requester_binding, requester_token)
            runtime.requester_user_uid = None
            if runtime.subowner is not None:
                unbind_contextvars("subowner_issuer_uid", "subowner_subject")
            if terminal_status == "completed" and observer.terminal_failure is not None:
                failure = observer.terminal_failure
                terminal_status = "cancelled" if failure.reason == "aborted" else "failed"
                error_type = failure.error_type
            if not output_complete and runtime.runtime_activity == "working":
                self._schedule_activity(
                    runtime,
                    runtime_activity="idle",
                    active_turn_uid=None,
                )
            log = logger.info if terminal_status == "completed" else logger.warning
            outcome = (
                "success"
                if terminal_status == "completed"
                else "cancelled"
                if terminal_status == "cancelled"
                else "failed"
            )
            terminal_event = (
                "completed"
                if terminal_status == "completed"
                else "cancelled"
                if terminal_status == "cancelled"
                else "failed"
            )
            terminal_fields = {
                "agent_session_uid": session_uid,
                "agent_type": "tau_coding",
                "provider": runtime.provider_name,
                "model": runtime.model,
                "terminal_status": terminal_status,
                "outcome": outcome,
                "error_type": error_type,
                "duration_ms": round(
                    (time.monotonic() - started_at) * 1000,
                    3,
                ),
                **observer.terminal_fields(),
            }
            observer.close()
            log(
                f"agent.turn.{terminal_event}",
                message="Finished Tau turn",
                **terminal_fields,
            )
            turn_span.close()
            log(
                f"agent.run.{terminal_event}",
                message="Finished Tau agent run",
                **terminal_fields,
            )

    async def _begin_turn_with_one_reload(
        self,
        *,
        session_uid: str,
        runtime: ActiveSessionRuntime,
        turn_uid: str,
        caller_assertion: CallerAssertion | None = None,
        caller_delivery_uid: str | None = None,
    ) -> ActiveSessionRuntime:
        for begin_attempt in range(2):
            runtime.activity_sequence += 1
            # An expired assertion is not presented, and the platform then records nobody.
            presented = caller_assertion.unexpired_token() if caller_assertion else None
            named: dict[str, str] = (
                {"caller_assertion": presented}
                if presented
                else {"caller_delivery_uid": caller_delivery_uid}
                if caller_delivery_uid
                else {}
            )
            try:
                state = await runtime.storage.begin_turn(
                    turn_uid=turn_uid,
                    activity_sequence=runtime.activity_sequence,
                    **named,
                )
            except BackendConflictError:
                if begin_attempt:
                    raise
                runtime.storage.invalidate_lease()
                await self.evict(session_uid)
                runtime = await self.get(session_uid)
                continue
            runtime.runtime_activity = state.runtime_activity or "working"
            runtime.active_turn_uid = state.active_turn_uid
            runtime.activity_sequence = state.activity_sequence or runtime.activity_sequence
            # The answer to every turn start names the person the turn serves, or nobody.
            runtime.requester_user_uid = canonical_requester_uid(state.requester_user_uid)
            return runtime
        raise AssertionError("Tau turn reload loop did not terminate")

    def _requester_identity_verified(self) -> bool:
        """Whether this runtime verifies who calls it, so that a turn can have a requester."""

        return not self.settings.local_mode and self.settings.request_identity_mode == "assertion"

    def _turn_requester(
        self,
        runtime: ActiveSessionRuntime,
        task_context: TaskExecutionContext | None,
    ) -> Requester | None:
        """Name the person a turn serves, or None.

        A Task attempt serves the person the platform named for running the Task, which its
        execution context holds; the platform's answer to a Task attempt's turn start names
        nobody. Any other turn, a chat or A2A Message turn and a turn the platform starts for a
        caller delivery, serves the person the platform's answer to the turn start names.
        """

        if not self._requester_identity_verified():
            return None
        uid = task_context.requester_uid if task_context is not None else runtime.requester_user_uid
        if uid is None:
            return None
        return Requester(uid=uid)

    def _requester_http(self) -> httpx.AsyncClient:
        """The client for calls to platform applications, made when first used."""

        if self._requester_http_client is None:
            self._requester_http_client = httpx.AsyncClient(
                timeout=httpx.Timeout(
                    connect=self.settings.backend_connect_timeout_seconds,
                    read=self.settings.backend_read_timeout_seconds,
                    write=self.settings.backend_write_timeout_seconds,
                    pool=self.settings.backend_pool_timeout_seconds,
                ),
                follow_redirects=False,
            )
        return self._requester_http_client

    async def _transition_runtime_activity(
        self,
        runtime: ActiveSessionRuntime,
        *,
        runtime_activity: AgentRuntimeActivity,
        active_turn_uid: str | None,
    ) -> None:
        state = await self.backend.patch_runtime_activity(
            runtime.session_uid,
            RuntimeActivityPatch(
                holder_id=self.holder_id,
                lease_token=runtime.storage.lease_token,
                expected_activity_revision=runtime.activity_revision,
                runtime_activity=runtime_activity,
                active_turn_uid=active_turn_uid,
            ),
        )
        runtime.runtime_activity = state.runtime_activity or runtime_activity
        runtime.active_turn_uid = state.active_turn_uid
        if state.activity_revision is None:
            raise RuntimeError("Backend omitted Tau activity_revision")
        runtime.activity_revision = state.activity_revision

    def _schedule_activity(
        self,
        runtime: ActiveSessionRuntime,
        *,
        runtime_activity: AgentRuntimeActivity,
        active_turn_uid: str | None,
    ) -> int:
        runtime.activity_sequence += 1
        sequence = runtime.activity_sequence
        runtime.runtime_activity = runtime_activity
        runtime.active_turn_uid = active_turn_uid
        self.create_background_task(
            self._publish_activity(
                runtime,
                runtime_activity=runtime_activity,
                active_turn_uid=active_turn_uid,
                activity_sequence=sequence,
            ),
            name=(f"ms-tau-activity-{runtime.session_uid}-{sequence}-{runtime_activity}"),
        )
        return sequence

    async def _publish_activity(
        self,
        runtime: ActiveSessionRuntime,
        *,
        runtime_activity: AgentRuntimeActivity,
        active_turn_uid: str | None,
        activity_sequence: int,
    ) -> object:
        started_at = time.monotonic()
        state = await self.backend.patch_runtime_activity(
            runtime.session_uid,
            RuntimeActivityPatch(
                holder_id=self.holder_id,
                lease_token=runtime.storage.lease_token,
                activity_sequence=activity_sequence,
                runtime_activity=runtime_activity,
                active_turn_uid=active_turn_uid,
            ),
        )
        logger.info(
            "runtime.activity.publish.completed",
            agent_session_uid=runtime.session_uid,
            turn_uid=active_turn_uid,
            activity_sequence=activity_sequence,
            runtime_activity=runtime_activity,
            applied=state.applied,
            duration_ms=round((time.monotonic() - started_at) * 1000, 3),
            outcome="success",
        )
        return state

    async def _settle_turn_durability(
        self,
        runtime: ActiveSessionRuntime,
        turn_uid: str,
    ) -> object:
        runtime.activity_sequence += 1
        commit_sequence = runtime.activity_sequence
        try:
            commit = await runtime.storage.commit_turn(
                turn_uid=turn_uid,
                activity_sequence=commit_sequence,
            )
        except Exception as error:
            logger.exception(
                "runtime.session.persistence.failed",
                message="Tau turn output completed but persistence failed",
                agent_session_uid=runtime.session_uid,
                persistence_phase="durability",
                error_type=type(error).__name__,
                error_message=str(error),
            )
            raise
        runtime.runtime_activity = "idle"
        runtime.active_turn_uid = None
        logger.info(
            "runtime.persistence.durable",
            message="Tau turn entries are durable",
            agent_session_uid=runtime.session_uid,
            turn_uid=turn_uid,
            next_sequence=commit.next_sequence,
            persistence_phase="durability",
        )
        return commit

    async def _upload_resume_snapshot(
        self,
        runtime: ActiveSessionRuntime,
        commit: TauTurnCommit,
    ) -> object:
        started_at = time.monotonic()
        entries = await runtime.storage.entries_at_sequence(commit.next_sequence)
        request = build_snapshot_upload(
            holder_id=self.holder_id,
            lease_token=runtime.storage.lease_token,
            entries=entries,
            base_sequence=commit.next_sequence,
            last_committed_turn_uid=commit.turn_uid,
            runtime_config_sha256=runtime.runtime_config_sha256,
        )
        result = await self.backend.upload_tau_resume_snapshot(
            runtime.session_uid,
            request,
        )
        if result.applied:
            self._snapshot_upload_count += 1
        logger.info(
            "runtime.snapshot.upload.completed",
            agent_session_uid=runtime.session_uid,
            turn_uid=commit.turn_uid,
            base_sequence=commit.next_sequence,
            canonical_bytes=len(request.model_dump_json(exclude={"lease_token"}).encode("utf-8")),
            applied=result.applied,
            replayed=result.replayed,
            duration_ms=round((time.monotonic() - started_at) * 1000, 3),
            outcome="success",
        )
        return result

    async def cancel(self, session_uid: str) -> bool:
        runtime = self._runtimes.get(session_uid)
        if runtime is None:
            return False
        runtime.cancellation_requested = True
        cancelled = runtime.cancel()
        if self.settings.local_mode and not runtime.evicting:
            # A managed lease renewal replaces a cancelled runtime. The local store
            # clears the request when the stopped turn commits, so replace it here.
            with contextlib.suppress(RuntimeError):
                self.create_background_task(
                    self._evict_after_cancellation(runtime),
                    name=f"ms-tau-cancel-evict-{session_uid}",
                )
        return cancelled

    def session_turn_active(self, session_uid: str) -> bool:
        runtime = self._runtimes.get(session_uid)
        return bool(
            runtime is not None and (runtime.active_turn_uid is not None or runtime.lock.locked())
        )

    async def persist_platform_event(
        self,
        session_uid: str,
        platform_event: PlatformEvent,
        *,
        idempotency_key: str,
    ) -> bool:
        """Persist one signed control-plane event before acknowledging its delivery."""

        runtime = await self.get(session_uid)
        if runtime.active_turn_uid is not None or runtime.lock.locked():
            raise BackendConflictError(f"Session {session_uid} already has an active turn")
        namespace, payload = platform_event
        async with runtime.lock:
            entries = await runtime.storage.read_all()
            for entry in entries:
                if (
                    getattr(entry, "type", None) == "custom"
                    and getattr(entry, "namespace", None) == namespace
                    and str(getattr(entry, "data", {}).get("deliveryUid") or "") == idempotency_key
                ):
                    return False
            await runtime.coding_session.append_custom_entry(namespace, dict(payload))
            await runtime.storage.flush()
            return True

    def mark_response_delivered(self, session_uid: str) -> bool:
        """Schedule the latest durable snapshot after the transport terminal event."""
        runtime = self._runtimes.get(session_uid)
        if runtime is None or runtime.pending_snapshot_commit is None:
            return False
        commit = runtime.pending_snapshot_commit
        runtime.pending_snapshot_commit = None
        self.create_background_task(
            self._upload_resume_snapshot(runtime, commit),
            name=f"ms-tau-snapshot-upload-{session_uid}-{commit.turn_uid}",
        )
        logger.info(
            "runtime.snapshot.upload.scheduled",
            agent_session_uid=session_uid,
            turn_uid=commit.turn_uid,
            base_sequence=commit.next_sequence,
            outcome="accepted",
        )
        return True

    def create_background_task(
        self,
        coroutine: Coroutine[Any, Any, object],
        *,
        name: str,
        operation_uid: str | None = None,
        caller_context: Context | None = None,
    ) -> asyncio.Task[object]:
        """Run ``coroutine`` detached from the turn that starts it.

        The work keeps the caller context of the work that starts it, or runs in
        ``caller_context`` when one is given.
        """

        if self._draining or self._closed:
            coroutine.close()
            raise RuntimeError("Main Sequence TAU SDK runtime is shutting down")
        parent = get_contextvars()
        detached_fields = {
            field: parent[field]
            for field in (
                "trace_id",
                "user_uid",
                "principal_type",
                "coding_agent_service_uid",
                "agent_session_uid",
                "a2a_task_id",
                "a2a_context_id",
                "task_uid",
                "agent_uid",
                "agent_run_uid",
                "turn_uid",
                "code_repository_uid",
                "organization_environment_uid",
            )
            if parent.get(field) is not None
        }
        detached_fields.update(
            operation_uid=operation_uid or str(uuid.uuid4()),
            causation_event_id=parent.get("causation_event_id"),
            origin_request_id=parent.get("request_id"),
            # Detached work writes no terminal line of its own, so it is no span of its own: the
            # spans inside it are children of the span that started it (ADR 0031).
            span_id=parent.get("span_id"),
            parent_span_id=parent.get("parent_span_id"),
            trace_sampled=parent.get("trace_sampled"),
        )

        async def run_detached() -> object:
            clear_contextvars()
            # Detached work never acts for the requester of the turn that started it.
            detach_turn_requester()
            bind_contextvars(
                **{key: value for key, value in detached_fields.items() if value is not None}
            )
            try:
                with (
                    caller_context_scope(caller_context)
                    if caller_context is not None
                    else contextlib.nullcontext()
                ):
                    return await coroutine
            finally:
                clear_contextvars()

        task = asyncio.create_task(run_detached(), name=name)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_task_done)
        return task

    def create_a2a_task_execution(
        self,
        task_uid: str,
        coroutine: Coroutine[Any, Any, object],
        *,
        name: str,
        caller_context: Context | None = None,
    ) -> tuple[asyncio.Task[object], bool]:
        """Deduplicate local accelerators; the platform's dispatch remains recovery owner.

        The execution runs in ``caller_context``, the Task's caller context, when one is given,
        and otherwise in the caller context of the work that starts it.
        """

        existing = self._a2a_task_executions.get(task_uid)
        if existing is not None and not existing.done():
            coroutine.close()
            return existing, False
        task = self.create_background_task(
            coroutine,
            name=name,
            operation_uid=task_uid,
            caller_context=caller_context,
        )
        self._a2a_task_executions[task_uid] = task

        def discard(completed: asyncio.Task[object]) -> None:
            if self._a2a_task_executions.get(task_uid) is completed:
                self._a2a_task_executions.pop(task_uid, None)

        task.add_done_callback(discard)
        return task, True

    def create_a2a_caller_delivery(
        self,
        delivery_uid: str,
        coroutine: Coroutine[Any, Any, object],
        *,
        name: str,
    ) -> tuple[asyncio.Task[object], bool]:
        existing = self._a2a_caller_deliveries.get(delivery_uid)
        if existing is not None and not existing.done():
            coroutine.close()
            return existing, False
        task = self.create_background_task(
            coroutine,
            name=name,
            operation_uid=delivery_uid,
        )
        self._a2a_caller_deliveries[delivery_uid] = task

        def discard(completed: asyncio.Task[object]) -> None:
            if self._a2a_caller_deliveries.get(delivery_uid) is completed:
                self._a2a_caller_deliveries.pop(delivery_uid, None)

        task.add_done_callback(discard)
        return task, True

    def _background_task_done(self, task: asyncio.Task[object]) -> None:
        self._background_tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error(
                "runtime.background.failed",
                message="Background runtime task failed",
                task_name=task.get_name(),
                error_type=type(error).__name__,
                error_message=str(error),
            )

    async def _drain_background_tasks(self) -> None:
        tasks = tuple(self._background_tasks)
        if not tasks:
            return
        _done, pending = await asyncio.wait(
            tasks,
            timeout=self.settings.shutdown_grace_seconds,
        )
        if pending:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        logger.info(
            "runtime.shutdown.background_drained",
            message="Drained background runtime tasks",
            completed_count=len(tasks) - len(pending),
            cancelled_count=len(pending),
        )

    async def _renew_lease(self, runtime: ActiveSessionRuntime) -> None:
        clear_contextvars()
        # The lease outlives the request that loaded the session, so its renewals carry no
        # caller's context.
        with (
            caller_context_scope(Context()),
            bound_contextvars(
                session_uid=runtime.session_uid,
                agent_session_uid=runtime.session_uid,
                operation_uid=str(uuid.uuid4()),
            ),
        ):
            await self._renew_lease_with_context(runtime)

    async def _renew_lease_with_context(
        self,
        runtime: ActiveSessionRuntime,
    ) -> None:
        renewed_at = time.monotonic()
        try:
            while not runtime.evicting and not self._closed:
                await asyncio.sleep(self.settings.runtime_lease_renew_interval_seconds)
                attempted_at = time.monotonic()
                try:
                    lease = await self.backend.renew_runtime_lease(
                        runtime.session_uid,
                        RuntimeLeaseRenewRequest(
                            lease_token=runtime.storage.lease_token,
                            holder_id=self.holder_id,
                            ttl_seconds=self.settings.runtime_lease_ttl_seconds,
                        ),
                    )
                except BackendError as error:
                    # A platform that cannot answer for a moment still holds the lease for this
                    # runtime until it expires; only a refusal or that expiry loses it.
                    unavailable = not isinstance(error, BackendConflictError) and (
                        error.backend_status is None
                        or error.backend_status in RETRYABLE_BACKEND_STATUS_CODES
                    )
                    if not unavailable or (
                        attempted_at - renewed_at >= self.settings.runtime_lease_ttl_seconds
                    ):
                        raise
                    logger.warning(
                        "runtime.lease.renewal_failed",
                        message=(
                            "Could not renew backend runtime lease; keeping it until it expires"
                        ),
                        session_uid=runtime.session_uid,
                        error_type=type(error).__name__,
                        status_code=error.backend_status,
                    )
                    continue
                renewed_at = attempted_at
                runtime.storage.replace_lease_token(lease.lease_token)
                if lease.cancel_requested:
                    runtime.cancellation_requested = True
                    runtime.cancel(force=True)
                    self.create_background_task(
                        self._evict_after_cancellation(runtime),
                        name=f"ms-tau-cancel-evict-{runtime.session_uid}",
                    )
                    return
                logger.debug(
                    "runtime.lease.renewed",
                    message="Renewed backend runtime lease",
                    session_uid=runtime.session_uid,
                    checkpoint_version=lease.checkpoint_version,
                    lease_expires_at=lease.lease_expires_at,
                )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            runtime.lease_lost = True
            runtime.storage.invalidate_lease()
            runtime.cancel()
            logger.exception(
                "runtime.lease.lost",
                message="Lost backend runtime lease",
                session_uid=runtime.session_uid,
                error_type=type(error).__name__,
                error_message=str(error),
            )

    async def _evict_after_cancellation(
        self,
        runtime: ActiveSessionRuntime,
    ) -> object:
        async with runtime.lock:
            pass
        if self._runtimes.get(runtime.session_uid) is runtime:
            await self.evict(runtime.session_uid)
        return None

    async def _eviction_loop(self) -> None:
        try:
            while not self._closed:
                await asyncio.sleep(self.settings.session_eviction_interval_seconds)
                cutoff = time.monotonic() - self.settings.session_idle_ttl_seconds
                candidates = [
                    session_uid
                    for session_uid, runtime in self._runtimes.items()
                    if runtime.last_used_at < cutoff and not runtime.lock.locked()
                ]
                for session_uid in candidates:
                    await self.evict(session_uid)
        except asyncio.CancelledError:
            raise

    async def evict(self, session_uid: str) -> None:
        with bound_contextvars(session_uid=session_uid):
            await self._evict_with_context(session_uid)

    def running_thinking_level(self, session_uid: str) -> str | None:
        """The thinking level a loaded session runs at, which may differ from its selection."""
        runtime = self._runtimes.get(session_uid)
        return runtime.coding_session.thinking_level if runtime is not None else None

    async def change_session_model(
        self,
        session_uid: str,
        *,
        provider: str,
        model: str,
        thinking_level: str | None,
        custom_id: str | None = None,
    ) -> None:
        """Switch an idle session and reload it with backend-authorized evidence.

        A session this process has not loaded is never loaded on its previous selection, or on the
        configured one when it does not exist yet: its selection is recorded without hydrating,
        and one load hydrates only the new selection. A custom hydrate endpoint may refuse any
        other (ADR 0027), and without one the old selection's hydrate is wasted work. When that
        load fails, the previous selection is put back without hydrating it, and the caller gets
        the new selection's failure.
        """
        if not self.settings.local_mode:
            raise BackendConflictError("Board model selection requires local mode")
        async with self._registry_lock:
            load_lock = self._load_locks.setdefault(session_uid, asyncio.Lock())
        async with load_lock:
            runtime = self._runtimes.get(session_uid)
            if runtime is None:
                await self._select_unloaded_session_model(
                    session_uid,
                    provider=provider,
                    model=model,
                    thinking_level=thinking_level,
                    custom_id=custom_id,
                )
                return
            async with runtime.lock:
                if runtime.coding_session.is_running or runtime.runtime_activity == "working":
                    raise BackendConflictError("Cannot change a model while the session is working")
                if runtime.persistence_task is not None:
                    await asyncio.shield(runtime.persistence_task)
                previous = await self.backend.get_session(session_uid)
                if previous.active_provider is None or previous.active_model is None:
                    raise BackendConflictError("Session has no model to restore")
                runtime.evicting = True
                try:
                    await self.backend.update_session_config(
                        session_uid,
                        provider=provider,
                        model=model,
                        thinking_level=thinking_level,
                        **({"custom_id": custom_id} if custom_id is not None else {}),
                    )
                except BaseException:
                    runtime.evicting = False
                    raise
            await self._evict_with_context(session_uid, force=True)
            try:
                await self._load(session_uid)
            except Exception:
                try:
                    # The previous selection and binding are put back as they were, without a
                    # hydrate of their own; reloading the session it was running hydrates them.
                    await self.backend.restore_session_model(session_uid, previous)
                    await self._load(session_uid)
                except Exception:
                    logger.exception(
                        "runtime.session.model_change_rollback_failed",
                        session_uid=session_uid,
                    )
                raise
            logger.info(
                "runtime.session.model_changed",
                session_uid=session_uid,
                provider=provider,
                model=model,
                thinking_level=thinking_level,
            )

    async def _select_unloaded_session_model(
        self,
        session_uid: str,
        *,
        provider: str,
        model: str,
        thinking_level: str | None,
        custom_id: str | None,
    ) -> None:
        """Change the model of a session that is not loaded, under its load lock.

        Its selection is recorded without hydrating, a new session being created on it, and one
        load hydrates only that selection. When the load fails the previous selection is put back
        without hydrating or loading it, since the session was not loaded, and the load's failure
        is raised.
        """

        previous = await self.backend.select_session_model(
            session_uid,
            provider=provider,
            model=model,
            thinking_level=thinking_level,
            holder_id=self.holder_id,
            **({"custom_id": custom_id} if custom_id is not None else {}),
        )
        try:
            await self._load(session_uid)
        except Exception:
            try:
                await self.backend.restore_session_model(session_uid, previous)
            except Exception:
                logger.exception(
                    "runtime.session.model_change_rollback_failed",
                    session_uid=session_uid,
                )
            raise
        logger.info(
            "runtime.session.model_changed",
            session_uid=session_uid,
            provider=provider,
            model=model,
            thinking_level=thinking_level,
        )

    async def _evict_with_context(self, session_uid: str, *, force: bool = False) -> None:
        runtime = self._runtimes.get(session_uid)
        if runtime is None or (runtime.evicting and not force):
            return
        runtime.evicting = True
        if runtime.lock.locked():
            runtime.cancel()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self.settings.shutdown_grace_seconds):
                    async with runtime.lock:
                        pass
        try:
            async with asyncio.timeout(self.settings.shutdown_grace_seconds):
                await runtime.coding_session.aclose()
        except Exception as error:
            logger.exception(
                "runtime.session.close_failed",
                message="Could not close Tau coding session during runtime eviction",
                session_uid=session_uid,
                error_type=type(error).__name__,
                error_message=str(error),
            )
        persistence_flushed = False
        try:
            async with asyncio.timeout(self.settings.shutdown_grace_seconds):
                if runtime.persistence_task is not None:
                    await asyncio.shield(runtime.persistence_task)
                else:
                    await runtime.storage.flush()
            persistence_flushed = True
        except Exception as error:
            logger.exception(
                "runtime.session.persistence_flush_failed",
                message="Could not flush Tau entries before runtime eviction",
                session_uid=session_uid,
                error_type=type(error).__name__,
                error_message=str(error),
            )
        if runtime.lease_renew_task:
            runtime.lease_renew_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await runtime.lease_renew_task
        if persistence_flushed:
            with contextlib.suppress(Exception):
                await self.backend.release_runtime_lease(
                    session_uid,
                    RuntimeLeaseReleaseRequest(
                        lease_token=runtime.storage.lease_token,
                        holder_id=self.holder_id,
                        reason="runtime_eviction",
                    ),
                )
                logger.info(
                    "runtime.lease.released",
                    message="Released backend runtime lease",
                    session_uid=session_uid,
                    holder_id=self.holder_id,
                )
        close = getattr(runtime.provider, "aclose", None)
        if close is not None:
            with contextlib.suppress(Exception):
                await close()
        # A turn may have loaded a replacement while this runtime was closing.
        if self._runtimes.get(session_uid) is runtime:
            self._runtimes.pop(session_uid, None)
        logger.info(
            "runtime.session.evicted",
            message="Evicted Tau session runtime",
            session_uid=session_uid,
        )

    async def aclose(self) -> None:
        if self._closed:
            return
        self._draining = True
        if self._eviction_task:
            self._eviction_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._eviction_task
        await self._drain_background_tasks()
        self._closed = True
        await asyncio.gather(
            *(self.evict(session_uid) for session_uid in list(self._runtimes)),
            return_exceptions=True,
        )
        if self._mcp_client is not None:
            with contextlib.suppress(Exception):
                await self._mcp_client.aclose()
        release_runtime_platform(self._process_binding)
        if self._requester_http_client is not None:
            with contextlib.suppress(Exception):
                await self._requester_http_client.aclose()
