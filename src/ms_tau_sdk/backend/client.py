"""Typed async client for Main Sequence TAU SDK's backend contracts."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, TypeVar
from urllib.parse import urlencode

import httpx
import structlog
from pydantic import BaseModel, TypeAdapter, ValidationError
from tau_coding.oauth import account_id_from_access_token

from ms_tau_sdk.errors import (
    BackendConflictError,
    BackendError,
    BackendTimeoutError,
    ConfigurationError,
    LocalModeUnsupportedError,
    SessionNotFoundError,
)
from ms_tau_sdk.logging import TraceSpan
from ms_tau_sdk.protocols.a2a_roles import platform_message_to_binding
from ms_tau_sdk.protocols.caller_context import outbound_headers
from ms_tau_sdk.settings import TauSDKSettings

from .assertions import ASSERTION_HEADER
from .auth import BackendAuth
from .hydrate_endpoint import (
    CustomHydrateEndpoint,
    LocalAddressHydrateEndpoint,
    ReleaseHydrateEndpoint,
)
from .models import (
    MODEL_RELAY_VERSION,
    AgentCardEnvelope,
    AgentSession,
    AgentTask,
    AgentTaskCreateResult,
    AgentTaskDispatch,
    AgentTaskEventPage,
    AgentTaskExecutionAttempt,
    AgentTaskSnapshot,
    DirectoryUser,
    LocalChatSessionPage,
    LocalChatTranscript,
    LocalConversationMessagePage,
    LocalConversationPage,
    ProviderControl,
    ProviderCredential,
    ProviderExecutionEvidence,
    ReleaseRuntimeAccess,
    RuntimeActivityPatch,
    RuntimeLease,
    RuntimeLeaseReleaseRequest,
    RuntimeLeaseRenewRequest,
    RuntimeLeaseRequest,
    RuntimeState,
    RuntimeStatePatch,
    SessionEntryAppendRequest,
    SessionEntryBatchAppendRequest,
    SessionEntryBatchAppendResponse,
    SessionEntryList,
    SessionEntryRecord,
    TauResumeSnapshotUploadRequest,
    TauResumeSnapshotUploadResponse,
    TauRuntimeBootstrap,
    TauRuntimeBootstrapRequest,
)
from .routes import (
    AGENT_TASKS,
    MODEL_PROVIDERS,
    agent_session,
    agent_session_agent_card,
    agent_session_entries,
    agent_session_entries_append,
    agent_session_entries_append_batch,
    agent_session_runtime_cancel_request,
    agent_session_runtime_lease,
    agent_session_runtime_state,
    agent_session_tau_resume_snapshot,
    agent_session_tau_runtime_activity,
    agent_session_tau_runtime_bootstrap,
    agent_task_operation,
    model_provider_credentials,
    resource_release_runtime_access,
    user,
    user_team_memberships,
)

T = TypeVar("T")
RETRYABLE_BACKEND_STATUS_CODES = frozenset({500, 502, 503, 504})
logger = structlog.get_logger(__name__)
PATH_IDENTIFIER_PATTERN = re.compile(
    r"(?<=/)(?:[0-9a-f]{8}-[0-9a-f-]{27,}|[0-9]+)(?=/|$)",
    re.IGNORECASE,
)
# A delegated call names the session the runtime is serving and proves the runtime's lease on it,
# beside the runtime's own credential. The platform finds the person in its own record of that
# session's active turn or Task attempt: the call never names a person.
ACTING_FOR_SESSION_HEADER = "X-MainSequence-Acting-For-Session"
LEASE_HOLDER_HEADER = "X-MainSequence-Lease-Holder"
LEASE_TOKEN_HEADER = "X-MainSequence-Lease-Token"


def _dependency_operation(method: str, path: str) -> str:
    normalized_path = PATH_IDENTIFIER_PATTERN.sub("{id}", path.split("?", 1)[0])
    return f"{method.upper()} {normalized_path[:192]}"


def _field_error_paths(value: object, *, prefix: str = "") -> list[str]:
    if isinstance(value, Mapping):
        paths: list[str] = []
        for key, child in value.items():
            child_prefix = f"{prefix}.{key}" if prefix else str(key)
            paths.extend(_field_error_paths(child, prefix=child_prefix))
        return paths
    if isinstance(value, list):
        paths = []
        for index, child in enumerate(value):
            child_prefix = f"{prefix}.{index}" if prefix else str(index)
            paths.extend(_field_error_paths(child, prefix=child_prefix))
        return paths
    return [prefix] if prefix else []


@dataclass(frozen=True, slots=True)
class LeaseProof:
    """The session a delegated call serves, and the runtime's lease on that session."""

    session_uid: str
    holder_id: str
    # The lease token never appears in repr() or str().
    lease_token: str = field(repr=False)

    def headers(self) -> dict[str, str]:
        return {
            ACTING_FOR_SESSION_HEADER: self.session_uid,
            LEASE_HOLDER_HEADER: self.holder_id,
            LEASE_TOKEN_HEADER: self.lease_token,
        }


def answer_without_request_credentials(response: httpx.Response) -> httpx.Response:
    """Copy an answer onto a request that carries no headers, so no credential travels with it.

    The body is already decoded, so the encoding and length headers of the original answer are
    left out.
    """

    headers = [
        (name, value)
        for name, value in response.headers.multi_items()
        if name.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
    ]
    return httpx.Response(
        response.status_code,
        headers=headers,
        content=response.content,
        request=httpx.Request(response.request.method, response.request.url),
    )


def _backend_rejection_log_fields(detail: object) -> dict[str, object]:
    if not isinstance(detail, Mapping):
        return {}
    fields: dict[str, object] = {}
    error_code = detail.get("error_code")
    error_detail = detail.get("error_detail")
    if isinstance(error_code, str):
        fields["backend_error_code"] = error_code[:128]
    if isinstance(error_detail, str):
        fields["backend_error_detail"] = error_detail[:500]
    paths = sorted(set(_field_error_paths(detail.get("field_errors"))))
    if paths:
        fields["backend_field_error_paths"] = paths[:64]
    return fields


def _binding_message(task: AgentTask, record: Mapping[str, Any]) -> dict[str, Any]:
    try:
        return platform_message_to_binding(
            record,
            context_id=task.context_id,
            task_id=task.task_id,
        )
    except ValueError as error:
        raise BackendError(
            f"Backend Task {task.task_id} has an invalid Message: {error}"
        ) from error


def _with_binding_messages(task: AgentTask) -> AgentTask:
    """Return ``task`` with the Messages the platform stores as Main Sequence binding Messages."""

    update: dict[str, Any] = {}
    if task.latest_message is not None:
        update["latest_message"] = _binding_message(task, task.latest_message)
    if task.history is not None:
        update["history"] = [_binding_message(task, record) for record in task.history]
    return task.model_copy(update=update) if update else task


class MainSequenceClient:
    def __init__(
        self,
        settings: TauSDKSettings,
        auth: BackendAuth,
        *,
        client: httpx.AsyncClient | None = None,
        hydrate_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self.auth = auth
        self._client = client or httpx.AsyncClient(
            base_url=settings.backend_url,
            timeout=self._timeout(settings),
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
        )
        self._owns_client = client is None
        self.auth.bind_client(self._client)
        # A custom hydrate endpoint is called through its own client, never through the
        # platform's, so no platform cookie or header can reach it (ADR 0027).
        self._hydrate_http = hydrate_client
        self._owns_hydrate_http = hydrate_client is None
        self._hydrate_endpoint = self._custom_hydrate_endpoint()

    @property
    def model_relay_release(self) -> ReleaseHydrateEndpoint | None:
        """The hydrate release, which serves the model relay of the sessions it hydrates."""

        endpoint = self._hydrate_endpoint
        return endpoint if isinstance(endpoint, ReleaseHydrateEndpoint) else None

    @staticmethod
    def _timeout(settings: TauSDKSettings) -> httpx.Timeout:
        return httpx.Timeout(
            connect=settings.backend_connect_timeout_seconds,
            read=settings.backend_read_timeout_seconds,
            write=settings.backend_write_timeout_seconds,
            pool=settings.backend_pool_timeout_seconds,
        )

    def _custom_hydrate_endpoint(self) -> CustomHydrateEndpoint | None:
        """The custom endpoint every hydration goes to instead of the platform backend, or None."""

        release_uid = self.settings.provider_credential_hydrate_release_uid
        if release_uid is not None:

            async def resolve(uid: str) -> ReleaseRuntimeAccess:
                # The runtime's own access, without a delegation: hydration serves the session.
                return await self.resolve_release_runtime_access(uid, proof=None)

            return ReleaseHydrateEndpoint(
                self.settings,
                release_uid,
                resolve=resolve,
                http=self._hydrate_http_client,
            )
        origin = self.settings.local_provider_credential_hydrate_url
        if origin is not None and self.settings.local_mode:
            return LocalAddressHydrateEndpoint(
                self.settings, origin, http=self._hydrate_http_client
            )
        return None

    @property
    def relays_model_calls(self) -> bool:
        """Whether this runtime's sessions call models only through a relay (ADR 0030).

        A hosted runtime announces the relay in its bootstrap and hydrate requests and accepts
        only a relayed credential. Local mode announces nothing and runs on the real credential.
        """
        return not self.settings.local_mode

    def _hydrate_http_client(self) -> httpx.AsyncClient:
        if self._hydrate_http is None:
            self._hydrate_http = httpx.AsyncClient(
                timeout=self._timeout(self.settings),
                follow_redirects=False,
            )
        return self._hydrate_http

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
        if self._owns_hydrate_http and self._hydrate_http is not None:
            await self._hydrate_http.aclose()

    async def begin_local_conversation_message(
        self,
        message: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        """Reserve a direct local A2A requester Message or return its completed replay."""

        del message
        raise LocalModeUnsupportedError("Local conversation persistence requires TAU local mode")

    async def complete_local_conversation_message(
        self,
        context_id: str,
        request_message_id: str,
        message: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Persist one direct local A2A responder Message exactly once."""

        del context_id, request_message_id, message
        raise LocalModeUnsupportedError("Local conversation persistence requires TAU local mode")

    async def list_local_conversations(
        self,
        *,
        limit: int,
        cursor: str | None,
    ) -> LocalConversationPage:
        del limit, cursor
        raise LocalModeUnsupportedError("Local conversation discovery requires TAU local mode")

    async def get_local_conversation_messages(
        self,
        context_id: str,
        *,
        limit: int,
        before_sequence: int | None,
    ) -> LocalConversationMessagePage:
        del context_id, limit, before_sequence
        raise LocalModeUnsupportedError("Local conversation history requires TAU local mode")

    async def begin_local_chat_turn(self, session_uid: str, prompt: str) -> None:
        """Record that `/api/chat` is starting a turn in a local session."""

        del session_uid, prompt
        raise LocalModeUnsupportedError("Local chat sessions require TAU local mode")

    async def list_local_chat_sessions(
        self,
        *,
        limit: int,
        cursor: str | None,
    ) -> LocalChatSessionPage:
        del limit, cursor
        raise LocalModeUnsupportedError("Local chat session discovery requires TAU local mode")

    async def get_local_chat_transcript(
        self,
        session_uid: str,
        *,
        turn_uid: str | None = None,
    ) -> LocalChatTranscript:
        del session_uid, turn_uid
        raise LocalModeUnsupportedError("Local chat session history requires TAU local mode")

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: Mapping[str, Any] | None = None,
        idempotent: bool = False,
        include_status: bool = False,
        dependency_fields: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        attempts = 3 if idempotent else 1
        force_auth = False
        auth_retried = False
        transport_attempt = 0
        last_error: Exception | None = None
        while transport_attempt < attempts:
            attempt_started_at = time.monotonic()
            attempt_number = transport_attempt + 1
            operation = _dependency_operation(method, path)
            # Each attempt is a span, the parent it names to the platform (ADR 0031).
            span = TraceSpan()
            with span:
                caller_context = outbound_headers(headers or ())
            try:
                response = await self._client.request(
                    method,
                    path,
                    # The caller context of the work goes on with the call; a header the call
                    # sets wins.
                    headers={
                        **caller_context,
                        **(headers or {}),
                        **await self.auth.headers(force=force_auth),
                    },
                    json=json,
                )
                response_detail = self._safe_body(response) if not response.is_success else None
                status_outcome = (
                    "success"
                    if response.is_success
                    else "rejected"
                    if response.status_code < 500
                    else "failed"
                )
                logger.info(
                    "dependency.call.completed",
                    message="Backend dependency call completed",
                    **span.log_fields,
                    dependency_type="api",
                    dependency_name="mainsequence_backend",
                    dependency_operation=operation,
                    target_system="mainsequence_backend",
                    dependency_attempt=attempt_number,
                    status_code=response.status_code,
                    duration_ms=round(
                        (time.monotonic() - attempt_started_at) * 1000,
                        3,
                    ),
                    outcome=status_outcome,
                    retryable=response.status_code in RETRYABLE_BACKEND_STATUS_CODES,
                    circuit_breaker_state="not_configured",
                    **_backend_rejection_log_fields(response_detail),
                    **dict(dependency_fields or {}),
                )
                if response.status_code == 401 and not auth_retried:
                    auth_retried = True
                    force_auth = True
                    continue
                if idempotent and response.status_code in RETRYABLE_BACKEND_STATUS_CODES:
                    transport_attempt += 1
                    if transport_attempt < attempts:
                        delay_seconds = 0.25 * (2 ** (transport_attempt - 1))
                        logger.warning(
                            "backend.request.retrying",
                            message="Retrying idempotent backend request",
                            method=method,
                            path=path,
                            status_code=response.status_code,
                            attempt=transport_attempt + 1,
                            max_attempts=attempts,
                            delay_seconds=delay_seconds,
                        )
                        await asyncio.sleep(delay_seconds)
                        continue
                if response.status_code == 404:
                    raise SessionNotFoundError(f"Backend resource not found: {path}")
                if response.status_code == 409:
                    raise BackendConflictError(
                        f"Backend conflict for {path}",
                        status_code=response.status_code,
                        detail=response_detail,
                    )
                if not response.is_success:
                    raise BackendError(
                        f"Backend request failed: {method} {path}",
                        status_code=response.status_code,
                        detail=response_detail,
                    )
                if len(response.content) > self.settings.backend_max_response_bytes:
                    raise BackendError("Backend response exceeded configured size limit")
                data = response.json() if response.content else None
                return (data, response.status_code) if include_status else data
            except httpx.TransportError as error:
                logger.warning(
                    "dependency.call.failed",
                    message="Backend dependency call failed",
                    **span.log_fields,
                    dependency_type="api",
                    dependency_name="mainsequence_backend",
                    dependency_operation=operation,
                    target_system="mainsequence_backend",
                    dependency_attempt=attempt_number,
                    duration_ms=round(
                        (time.monotonic() - attempt_started_at) * 1000,
                        3,
                    ),
                    error_type=type(error).__name__,
                    outcome="failed",
                    retryable=idempotent,
                    circuit_breaker_state="not_configured",
                    **dict(dependency_fields or {}),
                )
                last_error = error
                transport_attempt += 1
                if transport_attempt >= attempts:
                    break
                await asyncio.sleep(0.25 * (2 ** (transport_attempt - 1)))
        if isinstance(last_error, httpx.TimeoutException):
            timeout_phase = (
                "connect"
                if isinstance(last_error, httpx.ConnectTimeout)
                else "write"
                if isinstance(last_error, httpx.WriteTimeout)
                else "pool"
                if isinstance(last_error, httpx.PoolTimeout)
                else "read"
            )
            raise BackendTimeoutError(
                "Backend request timed out",
                timeout_seconds=getattr(self._client.timeout, timeout_phase),
            ) from last_error
        raise BackendError(f"Backend transport failed: {last_error}") from last_error

    @staticmethod
    def _safe_body(response: httpx.Response) -> object:
        try:
            return response.json()
        except ValueError:
            return response.text[:500]

    @staticmethod
    def _dump(model: BaseModel) -> dict[str, Any]:
        return model.model_dump(mode="json", exclude_none=True)

    async def get_session(self, session_uid: str) -> AgentSession:
        data = await self._request(
            "GET",
            agent_session(session_uid),
            idempotent=True,
        )
        try:
            return AgentSession.model_validate(data)
        except ValidationError as error:
            invalid_fields = sorted(
                {
                    ".".join(str(part) for part in item["loc"])
                    for item in error.errors(include_input=False)
                }
            )
            raise BackendError(
                "Backend session response does not satisfy the required harness "
                f"contract: {', '.join(invalid_fields)}",
                detail=error.errors(include_input=False),
            ) from error

    async def get_user(self, user_uid: str) -> DirectoryUser:
        """Look a User of the Organization up, as the platform's directory shows it."""

        data = await self._request("GET", user(user_uid), idempotent=True)
        return DirectoryUser.model_validate(data)

    async def team_memberships(
        self, user_uid: str, team_uids: list[str], *, caller_assertion: str
    ) -> set[str]:
        """Return which of ``team_uids`` the person ``user_uid`` is an active member of (#103).

        ``caller_assertion`` is the verified assertion of the request that asks, sent only with
        this call; ``user_uid`` must be the person it names. The platform answers at most 100
        teams per call and leaves out the ones it does not count.
        """

        query = urlencode({"team_uid__in": ",".join(team_uids)})
        try:
            data = await self._request(
                "GET",
                f"{user_team_memberships(user_uid)}?{query}",
                idempotent=True,
                headers={ASSERTION_HEADER: caller_assertion},
            )
        except SessionNotFoundError as error:
            raise BackendError(
                "The platform has no team membership check for this person.", status_code=404
            ) from error
        answered = data.get("team_uids") if isinstance(data, dict) else None
        if not isinstance(answered, list) or not all(isinstance(uid, str) for uid in answered):
            raise BackendError("The platform's team membership answer is invalid.")
        return set(answered) & set(team_uids)

    async def list_model_providers(
        self, *, organization_environment_uid: str | None = None
    ) -> dict[str, Any]:
        """Read the authenticated user's safe provider catalog from Main Sequence."""
        query = (
            urlencode({"organization_environment_uid": organization_environment_uid})
            if organization_environment_uid
            else ""
        )
        path = MODEL_PROVIDERS + (f"?{query}" if query else "")
        data = await self._request("GET", path, idempotent=True)
        if not isinstance(data, dict) or not isinstance(data.get("providers"), list):
            raise BackendError("Backend model-provider catalog response is invalid")
        return data

    async def update_session_config(
        self,
        session_uid: str,
        *,
        provider: str,
        model: str,
        thinking_level: str | None,
        custom_id: str | None = None,
    ) -> AgentSession:
        payload: dict[str, Any] = {
            "llm_provider": provider,
            "llm_model": model,
        }
        if thinking_level is not None:
            payload["llm_thinking"] = thinking_level
        if custom_id is not None:
            payload["custom_id"] = custom_id
        data = await self._request(
            "PATCH",
            agent_session(session_uid),
            json=payload,
            idempotent=True,
        )
        session = AgentSession.model_validate(data)
        if custom_id is not None and session.custom_id != custom_id:
            raise BackendError("Backend did not select the requested configured provider")
        return session

    async def select_session_model(
        self,
        session_uid: str,
        *,
        provider: str,
        model: str,
        thinking_level: str | None,
        holder_id: str,
        custom_id: str | None = None,
    ) -> AgentSession | None:
        """Record the selection of a session that is not loaded, without hydrating it."""

        del session_uid, provider, model, thinking_level, holder_id, custom_id
        raise LocalModeUnsupportedError("Model selection requires TAU local mode")

    async def restore_session_model(
        self,
        session_uid: str,
        previous: AgentSession | None,
    ) -> None:
        """Undo ``select_session_model`` without hydrating."""

        del session_uid, previous
        raise LocalModeUnsupportedError("Model selection requires TAU local mode")

    async def get_agent_card(self, session_uid: str) -> AgentCardEnvelope:
        data = await self._request(
            "GET",
            agent_session_agent_card(session_uid),
            idempotent=True,
        )
        return AgentCardEnvelope.model_validate(data)

    async def get_entries(self, session_uid: str) -> SessionEntryList:
        entries: list[SessionEntryRecord] = []
        after_sequence: int | None = None
        next_sequence = 0
        while True:
            query = {"limit": 500}
            if after_sequence is not None:
                query["after_sequence"] = after_sequence
            data = await self._request(
                "GET",
                f"{agent_session_entries(session_uid)}?{urlencode(query)}",
                idempotent=True,
            )
            if isinstance(data, list):
                records = TypeAdapter(list[SessionEntryRecord]).validate_python(data)
                entries.extend(records)
                next_sequence = len(entries)
                break
            page = SessionEntryList.model_validate(data)
            entries.extend(page.entries)
            next_sequence = page.next_sequence
            if not page.has_more:
                break
            if page.next_after_sequence is None:
                raise BackendError(
                    "Backend entry page reports has_more without next_after_sequence"
                )
            if after_sequence == page.next_after_sequence:
                raise BackendError("Backend entry pagination did not advance")
            after_sequence = page.next_after_sequence
        return SessionEntryList(entries=entries, next_sequence=next_sequence)

    async def append_entry(
        self,
        session_uid: str,
        request: SessionEntryAppendRequest,
    ) -> SessionEntryRecord:
        data = await self._request(
            "POST",
            agent_session_entries_append(session_uid),
            json=self._dump(request),
            idempotent=True,
        )
        return SessionEntryRecord.model_validate(data)

    async def append_entries(
        self,
        session_uid: str,
        request: SessionEntryBatchAppendRequest,
    ) -> SessionEntryBatchAppendResponse:
        canonical_bytes = sum(
            len(
                json.dumps(
                    item.entry,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    sort_keys=True,
                ).encode("utf-8")
            )
            for item in request.entries
        )
        data = await self._request(
            "POST",
            agent_session_entries_append_batch(session_uid),
            json=self._dump(request),
            idempotent=True,
            dependency_fields={
                "persistence_phase": "batch_append",
                "entry_count": len(request.entries),
                "canonical_bytes": canonical_bytes,
                "expected_sequence": request.expected_sequence,
            },
        )
        return SessionEntryBatchAppendResponse.model_validate(data)

    async def bootstrap_tau_runtime(
        self,
        session_uid: str,
        request: TauRuntimeBootstrapRequest,
    ) -> TauRuntimeBootstrap:
        data = await self._request(
            "POST",
            agent_session_tau_runtime_bootstrap(session_uid),
            json=self._dump(request),
            idempotent=True,
            dependency_fields={
                "bootstrap_request_uid": request.bootstrap_request_uid,
                "persistence_phase": "runtime_bootstrap",
            },
        )
        return TauRuntimeBootstrap.model_validate(data)

    async def upload_tau_resume_snapshot(
        self,
        session_uid: str,
        request: TauResumeSnapshotUploadRequest,
    ) -> TauResumeSnapshotUploadResponse:
        data = await self._request(
            "PUT",
            agent_session_tau_resume_snapshot(session_uid),
            json=self._dump(request),
            idempotent=True,
            dependency_fields={
                "turn_uid": request.last_committed_turn_uid,
                "persistence_phase": "snapshot_upload",
                "base_sequence": request.base_sequence,
            },
        )
        return TauResumeSnapshotUploadResponse.model_validate(data)

    async def patch_runtime_activity(
        self,
        session_uid: str,
        request: RuntimeActivityPatch,
        *,
        caller_assertion: str | None = None,
    ) -> RuntimeState:
        """Publish runtime activity.

        ``caller_assertion`` is the verified caller assertion of the request that starts a turn.
        It is sent only with the transition that marks that turn active, so that the platform
        can record who asked for it; the answer then names that person in
        ``requester_user_uid``, or None.
        """

        data = await self._request(
            "PATCH",
            agent_session_tau_runtime_activity(session_uid),
            json=self._dump(request),
            idempotent=True,
            headers={ASSERTION_HEADER: caller_assertion} if caller_assertion else None,
        )
        return RuntimeState.model_validate(data)

    async def resolve_release_runtime_access(
        self,
        release_uid: str,
        *,
        proof: LeaseProof | None,
    ) -> ReleaseRuntimeAccess:
        """Obtain access to an application release.

        With ``proof`` the call carries the delegation of the person the turn serves, and the
        token acts for that person. Without it the token is the runtime's own.
        """

        data = await self._request(
            "POST",
            resource_release_runtime_access(release_uid),
            headers=proof.headers() if proof is not None else None,
        )
        try:
            return ReleaseRuntimeAccess.model_validate(data)
        except ValidationError:
            pass
        # Raised outside the handler: a validation error repeats its input, which holds the token.
        raise BackendError("Backend release access response is invalid")

    async def platform_request(
        self,
        method: str,
        path: str,
        *,
        proof: LeaseProof | None,
        params: Any = None,
        json: Any = None,
        content: bytes | str | None = None,
        data: Any = None,
        files: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        """Send one call to a platform path, with the runtime's own credential.

        With ``proof`` the call also carries the delegation of the person the turn serves. ``path``
        is relative to the configured platform base URL, and the call never leaves that origin or
        follows a redirect. The answer is returned on a copy of the request that carries no header,
        so neither the credential nor the lease proof travels with it.
        """

        base = httpx.URL(self.settings.backend_url)
        url = httpx.URL(f"{self.settings.backend_url}{path}")
        if not path.startswith("/") or (url.scheme, url.host, url.port) != (
            base.scheme,
            base.host,
            base.port,
        ):
            raise ValueError("A platform call takes a path on the platform's base URL")
        delegation = proof.headers() if proof is not None else {}
        force_auth = False
        operation = _dependency_operation(method, path)
        while True:
            started_at = time.monotonic()
            failure = ""
            span = TraceSpan()
            with span:
                caller_context = outbound_headers(headers or ())
            try:
                response = await self._client.request(
                    method,
                    url,
                    params=params,
                    json=json,
                    content=content,
                    data=data,
                    files=files,
                    headers={
                        **caller_context,
                        **dict(headers or {}),
                        **delegation,
                        **await self.auth.headers(force=force_auth),
                    },
                    follow_redirects=False,
                )
            except httpx.HTTPError as error:
                failure = type(error).__name__
            if failure:
                logger.warning(
                    "dependency.call.failed",
                    message="Platform call failed",
                    **span.log_fields,
                    dependency_type="api",
                    dependency_name="mainsequence_backend",
                    dependency_operation=operation,
                    target_system="mainsequence_backend",
                    requester_bound=proof is not None,
                    duration_ms=round((time.monotonic() - started_at) * 1000, 3),
                    error_type=failure,
                    outcome="failed",
                )
                # Raised outside the handler: the error holds the request and its credentials.
                raise BackendError(f"Platform call failed: {failure}")
            logger.info(
                "dependency.call.completed",
                message="Platform call completed",
                **span.log_fields,
                dependency_type="api",
                dependency_name="mainsequence_backend",
                dependency_operation=operation,
                target_system="mainsequence_backend",
                requester_bound=proof is not None,
                status_code=response.status_code,
                duration_ms=round((time.monotonic() - started_at) * 1000, 3),
                outcome=(
                    "success"
                    if response.is_success
                    else "rejected"
                    if response.status_code < 500
                    else "failed"
                ),
            )
            if response.status_code == 401 and not force_auth:
                force_auth = True
                continue
            if len(response.content) > self.settings.backend_max_response_bytes:
                raise BackendError("Backend response exceeded configured size limit")
            return answer_without_request_credentials(response)

    async def acquire_runtime_lease(
        self,
        session_uid: str,
        request: RuntimeLeaseRequest,
    ) -> RuntimeLease:
        data = await self._request(
            "POST",
            agent_session_runtime_lease(session_uid, "acquire"),
            json=self._dump(request),
        )
        return RuntimeLease.model_validate(data)

    async def renew_runtime_lease(
        self,
        session_uid: str,
        request: RuntimeLeaseRenewRequest,
    ) -> RuntimeLease:
        data = await self._request(
            "POST",
            agent_session_runtime_lease(session_uid, "renew"),
            json=self._dump(request),
            idempotent=True,
        )
        return RuntimeLease.model_validate(data)

    async def release_runtime_lease(
        self,
        session_uid: str,
        request: RuntimeLeaseReleaseRequest,
    ) -> None:
        await self._request(
            "POST",
            agent_session_runtime_lease(session_uid, "release"),
            json=self._dump(request),
            idempotent=True,
        )

    async def get_runtime_state(self, session_uid: str) -> RuntimeState:
        data = await self._request(
            "GET",
            agent_session_runtime_state(session_uid),
            idempotent=True,
        )
        return RuntimeState.model_validate(data)

    async def patch_runtime_state(
        self,
        session_uid: str,
        request: RuntimeStatePatch,
    ) -> RuntimeState:
        data = await self._request(
            "PATCH",
            agent_session_runtime_state(session_uid),
            json=self._dump(request),
            idempotent=True,
        )
        return RuntimeState.model_validate(data)

    async def request_runtime_cancel(
        self,
        session_uid: str,
        *,
        reason: str = "user_requested",
        message: str = "",
        requested_by_holder_id: str = "",
    ) -> RuntimeState:
        data = await self._request(
            "POST",
            agent_session_runtime_cancel_request(session_uid),
            json={
                "reason": reason,
                "message": message,
                "requested_by_holder_id": requested_by_holder_id,
            },
            idempotent=True,
        )
        return RuntimeState.model_validate(data)

    async def hydrate_provider_credential(
        self,
        provider: str,
        *,
        model: str,
        session_uid: str,
        holder_id: str,
        custom_id: str | None = None,
    ) -> ProviderExecutionEvidence:
        payload: dict[str, Any] = {
            "agent_session_uid": session_uid,
            "providers": [provider],
            "holder_id": holder_id,
            "supported_provider_control_schema_versions": [1],
            "execution_selection": {"provider": provider, "model": model},
        }
        if self.relays_model_calls:
            payload["supported_model_relay_versions"] = [MODEL_RELAY_VERSION]
        if custom_id is not None:
            payload["custom_id"] = custom_id
        evidence = await self._hydrate(provider, model=model, payload=payload)
        if custom_id is not None and evidence.credential.custom_id != custom_id:
            raise BackendError("Backend did not hydrate the requested configured provider")
        return evidence

    async def hydrate_local_provider_credential(
        self,
        provider: str,
        *,
        model: str,
        thinking_level: str | None,
        holder_id: str,
        custom_id: str | None = None,
        organization_environment_uid: str | None = None,
        agent_session_uid: str | None = None,
    ) -> ProviderExecutionEvidence:
        """Hydrate a selection the user's policies allow, using the backend's access checks.

        With a custom hydrate endpoint the body also names ``agent_session_uid``, the local
        session the hydration is for, so that the endpoint answers the credential of the person
        that session serves (ADR 0027). Without one, the body is the platform backend's and never
        names a session.
        """
        selection: dict[str, str] = {"provider": provider, "model": model}
        if thinking_level:
            selection["thinking_level"] = thinking_level
        payload: dict[str, Any] = {}
        if self._hydrate_endpoint is not None:
            if not agent_session_uid:
                raise ConfigurationError(
                    "A custom provider credential hydrate endpoint hydrates only for a session"
                )
            payload["agent_session_uid"] = agent_session_uid
        payload.update(
            {
                "providers": [provider],
                "holder_id": holder_id,
                "supported_provider_control_schema_versions": [1],
                "execution_selection": selection,
            }
        )
        if organization_environment_uid is not None:
            payload["organization_environment_uid"] = organization_environment_uid
        if custom_id is not None:
            payload["custom_id"] = custom_id
        evidence = await self._hydrate(provider, model=model, payload=payload)
        if custom_id is not None and evidence.credential.custom_id != custom_id:
            raise BackendError("Backend did not hydrate the requested configured provider")
        return evidence

    async def _hydrate(
        self,
        provider: str,
        *,
        model: str,
        payload: Mapping[str, Any],
    ) -> ProviderExecutionEvidence:
        """Post one hydrate body to the platform backend, or to the custom endpoint if one is set.

        A body that announces the model relay accepts only a relayed answer, and one that does
        not accepts none (ADR 0030).
        """

        relayed = MODEL_RELAY_VERSION in payload.get("supported_model_relay_versions", ())
        if self._hydrate_endpoint is None:
            data = await self._request(
                "POST",
                model_provider_credentials("hydrate"),
                json=payload,
                idempotent=True,
            )
            return self._provider_evidence(provider, data, relayed=relayed, source="Backend")
        data = await self._hydrate_endpoint.hydrate(payload)
        return self._custom_provider_evidence(provider, model=model, data=data, relayed=relayed)

    def _custom_provider_evidence(
        self,
        provider: str,
        *,
        model: str,
        data: Mapping[str, Any],
        relayed: bool,
    ) -> ProviderExecutionEvidence:
        """Check a custom answer against the platform backend's contract (ADR 0027, section 3).

        It holds exactly one credential, for the selected provider, with the endpoint's stable
        ``uid``; nothing missing or revoked; and the provider control of the selected provider and
        model. An error names fields, never their values.
        """

        source = "The provider credential hydrate endpoint"
        credentials = data.get("credentials")
        if not isinstance(credentials, Mapping) or list(credentials) != [provider]:
            raise BackendError(f"{source} must answer exactly one credential, for {provider}")
        if data.get("missing") or data.get("revoked"):
            raise BackendError(f"{source} answered a missing or revoked credential")
        hydrated = credentials[provider]
        uid = hydrated.get("uid") if isinstance(hydrated, Mapping) else None
        if not isinstance(uid, str) or not uid.strip():
            raise BackendError(f"{source} must name the stable uid of its credential")
        raw = hydrated.get("credential")
        kind = hydrated.get("credential_kind")
        if not isinstance(raw, Mapping):
            raise BackendError(f"{source} answered an invalid credential for {provider}")
        if kind is not None and raw.get("type") is not None and raw.get("type") != kind:
            raise BackendError(f"{source} answered a credential whose type is not its kind")
        evidence: ProviderExecutionEvidence | None = None
        invalid_fields: list[str] = []
        try:
            evidence = self._provider_evidence(provider, data, relayed=relayed, source=source)
        except ValidationError as error:
            invalid_fields = sorted(
                {".".join(str(part) for part in item["loc"]) for item in error.errors()}
            )
        if evidence is None:
            # Raised outside the handler: a validation error repeats its input, a credential.
            raise BackendError(
                f"{source} answered invalid credential fields: {', '.join(invalid_fields)}"
            )
        control = evidence.provider_control
        if control.provider != provider or control.model.model != model:
            raise BackendConflictError(
                f"{source}'s provider control does not match the session's selection"
            )
        return evidence

    def _provider_evidence(
        self,
        provider: str,
        data: object,
        *,
        relayed: bool,
        source: str,
    ) -> ProviderExecutionEvidence:
        if not isinstance(data, dict):
            raise BackendError("Backend provider hydration response is invalid")
        try:
            provider_control = ProviderControl.model_validate(data.get("provider_control"))
        except ValidationError as error:
            raise BackendError(
                "Backend provider hydration omitted valid provider-control evidence"
            ) from error
        return ProviderExecutionEvidence(
            credential=self.provider_credential_from_hydration(
                provider,
                data,
                relayed=relayed,
                source=source,
            ),
            provider_control=provider_control,
        )

    @staticmethod
    def provider_credential_from_hydration(
        provider: str,
        data: object,
        *,
        relayed: bool = False,
        source: str = "Backend",
    ) -> ProviderCredential:
        """Parse one hydrated credential entry.

        ``relayed`` says that the runtime announced the model relay, so the entry must be the
        relayed one of ADR 0030: a session pass beside a ``relay_definition``, with no address or
        headers. Without it the entry must carry no ``relay_definition``. An error names fields,
        never their values.
        """
        credentials = data.get("credentials", {}) if isinstance(data, dict) else {}
        hydrated = credentials.get(provider)
        if not isinstance(hydrated, dict):
            raise BackendError(f"No active backend credential for provider {provider}")
        raw = hydrated.get("credential", {})
        if not isinstance(raw, dict):
            raise BackendError(f"Backend credential for {provider} is invalid")
        credential_kind = str(hydrated.get("credential_kind") or raw.get("type") or "api_key")
        access_token = raw.get("access_token") or raw.get("access")
        account_id = raw.get("account_id")
        relay_definition = hydrated.get("relay_definition")
        if relayed:
            relay_base_url = (
                relay_definition.get("base_url") if isinstance(relay_definition, dict) else None
            )
            if not isinstance(relay_base_url, str) or not relay_base_url.strip():
                raise ConfigurationError(
                    f"{source} answered no relay_definition for {provider}: a hosted session "
                    "calls models only through the model relay"
                )
            if raw.get("base_url") is not None or raw.get("headers"):
                raise ConfigurationError(
                    f"{source} answered a relayed credential for {provider} with base_url or "
                    "headers"
                )
            # A pass is not a token: the account id is never read out of it.
            if provider == "openai-codex" and not account_id:
                raise ConfigurationError(
                    f"{source} answered a relayed openai-codex credential without account_id"
                )
        elif relay_definition is not None:
            raise ConfigurationError(
                f"{source} answered relay_definition for {provider} to a runtime that does not "
                "call models through the model relay"
            )
        elif provider == "openai-codex" and isinstance(access_token, str) and not account_id:
            account_id = account_id_from_access_token(access_token)
        return ProviderCredential.model_validate(
            {
                "provider": provider,
                "custom_id": hydrated.get("custom_id"),
                "model_provider_credential_uid": hydrated.get("uid"),
                "organization_environment_uid": hydrated.get("organization_environment_uid"),
                "owner_user_uid": hydrated.get("user_uid"),
                "credential_kind": credential_kind,
                "api_key": raw.get("api_key") or raw.get("key"),
                "access_token": access_token,
                "expires_at": raw.get("expires_at") or raw.get("expires"),
                "account_id": account_id,
                "base_url": raw.get("base_url"),
                "headers": raw.get("headers", {}),
                "api": raw.get("api"),
                # Server-owned, beside the saved credential and never inside it.
                "catalog_definition": hydrated.get("catalog_definition"),
                "relay_definition": relay_definition,
                "metadata": {
                    "version": hydrated.get("version"),
                    "credential_hash": hydrated.get("credential_hash"),
                },
            }
        )

    async def create_task(
        self,
        payload: Mapping[str, Any],
        *,
        caller_assertion: str | None = None,
    ) -> AgentTaskCreateResult:
        """Create an A2A Task, or answer the existing one with the same ID.

        ``caller_assertion`` is the verified caller assertion of the request that asks for the
        Task. Presented beside the runtime's credential, it lets the platform record that person
        as the Task's requester, which the answer names in ``requester_user_uid``.
        """

        data, status_code = await self._request(
            "POST",
            AGENT_TASKS,
            json=payload,
            idempotent=True,
            include_status=True,
            headers={ASSERTION_HEADER: caller_assertion} if caller_assertion else None,
        )
        return AgentTaskCreateResult(
            task=_with_binding_messages(AgentTask.model_validate(data)),
            created=status_code == 201,
        )

    async def list_tasks(self, **filters: Any) -> list[AgentTask]:
        query = urlencode({key: value for key, value in filters.items() if value is not None})
        path = AGENT_TASKS + (f"?{query}" if query else "")
        data = await self._request("GET", path, idempotent=True)
        values = data.get("results", []) if isinstance(data, dict) else data
        return [
            _with_binding_messages(task)
            for task in TypeAdapter(list[AgentTask]).validate_python(values or [])
        ]

    async def _task_uid_by_protocol_id(self, task_id: str) -> str:
        tasks = await self.list_tasks(task_id=task_id)
        if not tasks:
            raise SessionNotFoundError(f"A2A task not found: {task_id}")
        return tasks[0].uid

    async def get_task_by_protocol_id(
        self,
        task_id: str,
        *,
        history_length: int | None = None,
    ) -> AgentTask:
        """Return the complete Task that the protocol ID names.

        The platform's Task list finds the Task but answers only the counts of its outputs, so
        the Task is then read in full.
        """

        task_uid = await self._task_uid_by_protocol_id(task_id)
        return await self.get_task(task_uid, history_length=history_length)

    async def get_task(
        self,
        task_uid: str,
        *,
        history_length: int | None = None,
    ) -> AgentTask:
        query = (
            f"?{urlencode({'history_length': history_length})}"
            if history_length is not None
            else ""
        )
        data = await self._request(
            "GET",
            f"{AGENT_TASKS}{task_uid}/{query}",
            idempotent=True,
        )
        return _with_binding_messages(AgentTask.model_validate(data))

    async def list_task_messages(
        self,
        task: AgentTask,
        *,
        history_length: int,
    ) -> list[dict[str, Any]]:
        """Return the latest ``history_length`` Messages of ``task``, oldest first."""

        query = urlencode({"history_length": max(0, min(int(history_length), 100))})
        data = await self._request(
            "GET",
            f"{agent_task_operation(task.uid, 'messages')}?{query}",
            idempotent=True,
        )
        values = data.get("results", []) if isinstance(data, dict) else data
        if not isinstance(values, list) or any(not isinstance(item, dict) for item in values):
            raise BackendError("Backend Task-message response is invalid")
        return [_binding_message(task, item) for item in values]

    async def get_task_snapshot(self, task_uid: str) -> AgentTaskSnapshot:
        data = await self._request(
            "GET",
            agent_task_operation(task_uid, "snapshot"),
            idempotent=True,
        )
        snapshot = AgentTaskSnapshot.model_validate(data)
        return snapshot.model_copy(update={"task": _with_binding_messages(snapshot.task)})

    async def get_task_snapshot_by_protocol_id(self, task_id: str) -> AgentTaskSnapshot:
        return await self.get_task_snapshot(await self._task_uid_by_protocol_id(task_id))

    async def list_task_events(
        self,
        task_uid: str,
        *,
        after_sequence: int,
        limit: int = 100,
    ) -> AgentTaskEventPage:
        query = urlencode({"after_sequence": max(0, int(after_sequence)), "limit": int(limit)})
        data = await self._request(
            "GET",
            f"{agent_task_operation(task_uid, 'events')}?{query}",
            idempotent=True,
        )
        return AgentTaskEventPage.model_validate(data)

    async def claim_task_dispatch(
        self,
        task_uid: str,
        *,
        holder_id: str,
        lease_token: str,
        dispatch_uid: str,
        executor_runtime_id: str = "",
        executor_instance_id: str = "",
    ) -> AgentTaskExecutionAttempt:
        payload: dict[str, Any] = {
            "holder_id": holder_id,
            "lease_token": lease_token,
            "dispatch_uid": dispatch_uid,
            "executor_runtime_id": executor_runtime_id,
            "executor_instance_id": executor_instance_id,
        }
        data = await self._request(
            "POST",
            agent_task_operation(task_uid, "dispatches/claim"),
            json=payload,
            idempotent=True,
        )
        return AgentTaskExecutionAttempt.model_validate(data)

    async def list_task_dispatches(self, task_uid: str) -> list[AgentTaskDispatch]:
        data = await self._request(
            "GET",
            agent_task_operation(task_uid, "dispatches"),
            idempotent=True,
        )
        return TypeAdapter(list[AgentTaskDispatch]).validate_python(data)

    async def start_task_attempt(
        self,
        task_uid: str,
        *,
        attempt_uid: str,
        holder_id: str,
        lease_token: str,
        turn_uid: str,
    ) -> AgentTaskExecutionAttempt:
        data = await self._request(
            "POST",
            agent_task_operation(task_uid, "attempts/start"),
            json={
                "attempt_uid": attempt_uid,
                "holder_id": holder_id,
                "lease_token": lease_token,
                "turn_uid": turn_uid,
            },
            idempotent=True,
        )
        return AgentTaskExecutionAttempt.model_validate(data)

    async def create_task_output(
        self,
        task_uid: str,
        *,
        attempt_uid: str,
        holder_id: str,
        lease_token: str,
        artifact_id: str,
        parts: list[dict[str, Any]],
        name: str = "",
        description: str = "",
        metadata: Mapping[str, Any] | None = None,
        extensions: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "attempt_uid": attempt_uid,
            "holder_id": holder_id,
            "lease_token": lease_token,
            "artifact_id": artifact_id,
            "parts": parts,
            "name": name,
            "description": description,
        }
        if metadata is not None:
            payload["metadata"] = dict(metadata)
        if extensions is not None:
            payload["extensions"] = dict(extensions)
        data = await self._request(
            "POST",
            agent_task_operation(task_uid, "outputs/create"),
            json=payload,
            idempotent=True,
        )
        if not isinstance(data, dict):
            raise BackendError("Backend Task output-create response is invalid")
        return data

    async def append_task_output(
        self,
        task_uid: str,
        *,
        attempt_uid: str,
        holder_id: str,
        lease_token: str,
        output_uid: str,
        expected_revision: int,
        parts: list[dict[str, Any]],
        metadata: Mapping[str, Any] | None = None,
        extensions: Mapping[str, Any] | None = None,
        last_chunk: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "attempt_uid": attempt_uid,
            "holder_id": holder_id,
            "lease_token": lease_token,
            "output_uid": output_uid,
            "expected_revision": expected_revision,
            "parts": parts,
            "last_chunk": last_chunk,
        }
        if metadata is not None:
            payload["metadata"] = dict(metadata)
        if extensions is not None:
            payload["extensions"] = dict(extensions)
        data = await self._request(
            "POST",
            agent_task_operation(task_uid, "outputs/append"),
            json=payload,
            idempotent=True,
        )
        if not isinstance(data, dict):
            raise BackendError("Backend Task output-append response is invalid")
        return data

    async def finalize_task_output(
        self,
        task_uid: str,
        *,
        attempt_uid: str,
        holder_id: str,
        lease_token: str,
        output_uid: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        data = await self._request(
            "POST",
            agent_task_operation(task_uid, "outputs/finalize"),
            json={
                "attempt_uid": attempt_uid,
                "holder_id": holder_id,
                "lease_token": lease_token,
                "output_uid": output_uid,
                "expected_revision": expected_revision,
            },
            idempotent=True,
        )
        if not isinstance(data, dict):
            raise BackendError("Backend Task output-finalize response is invalid")
        return data

    async def settle_task_attempt(
        self,
        task_uid: str,
        *,
        attempt_uid: str,
        holder_id: str,
        lease_token: str,
        status: str,
        status_message: Mapping[str, Any] | None = None,
        outcome_category: str = "",
        failure_detail: str = "",
    ) -> AgentTaskExecutionAttempt:
        payload: dict[str, Any] = {
            "attempt_uid": attempt_uid,
            "holder_id": holder_id,
            "lease_token": lease_token,
            "status": status,
        }
        if status_message is not None:
            payload["status_message"] = dict(status_message)
        if outcome_category:
            payload["outcome_category"] = outcome_category
        if failure_detail:
            payload["failure_detail"] = failure_detail
        data = await self._request(
            "POST",
            agent_task_operation(task_uid, "attempts/settle"),
            json=payload,
            idempotent=True,
        )
        return AgentTaskExecutionAttempt.model_validate(data)

    async def continue_task(
        self,
        task_uid: str,
        message: Mapping[str, Any],
        *,
        caller_assertion: str | None = None,
    ) -> AgentTask:
        """Continue an interrupted A2A Task.

        ``caller_assertion`` is the verified caller assertion of the request that continues it,
        so that the platform can record that person as the continuation's requester.
        """

        data = await self._request(
            "POST",
            agent_task_operation(task_uid, "continue"),
            json=message,
            idempotent=True,
            headers={ASSERTION_HEADER: caller_assertion} if caller_assertion else None,
        )
        return _with_binding_messages(AgentTask.model_validate(data))

    async def cancel_task(self, task_uid: str) -> AgentTask:
        data = await self._request(
            "POST",
            agent_task_operation(task_uid, "cancel"),
            json={},
            idempotent=True,
        )
        return _with_binding_messages(AgentTask.model_validate(data))
