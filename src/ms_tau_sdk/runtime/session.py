"""One lease-owned loaded Tau coding session."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

from tau_agent.types import JSONValue
from tau_coding import CodingSession
from tau_coding.reload import CodingReloadSummary

from ms_tau_sdk.backend.mcp import MainSequenceMCPClient
from ms_tau_sdk.backend.models import SessionSubowner, TauTurnCommit
from ms_tau_sdk.resources.selection import ResolvedRuntimeResources
from ms_tau_sdk.runtime.events import TauRuntimeEvent, translate_tau_event
from ms_tau_sdk.runtime.extensions import ProjectExtensionState, log_project_resources
from ms_tau_sdk.runtime.provenance import PROVENANCE_NAMESPACE, TurnProvenance
from ms_tau_sdk.sessions.storage import BackendSessionStorage

type PlatformEvent = tuple[str, dict[str, JSONValue]]


@dataclass(slots=True)
class ActiveSessionRuntime:
    session_uid: str
    holder_id: str
    coding_session: CodingSession
    storage: BackendSessionStorage
    provider: object
    provider_name: str = ""
    model: str = ""
    # The Agent the session belongs to, as the platform named it when the session loaded.
    agent_uid: str | None = None
    # The person the owner named when it created the session, as the platform returned it at
    # load (ADR 0028). Stamped into each turn's provenance; never read for admission here.
    subowner: SessionSubowner | None = None
    mcp_client: MainSequenceMCPClient | None = None
    # The tool call ids of A2A sends that raised after they were passed on, until the turn's
    # observer reads them.
    unanswered_sends: set[str] = field(default_factory=set)
    lease_renew_task: asyncio.Task[None] | None = None
    persistence_task: asyncio.Task[object] | None = None
    pending_snapshot_commit: TauTurnCommit | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_used_at: float = field(default_factory=time.monotonic)
    lease_lost: bool = False
    evicting: bool = False
    cancellation_requested: bool = False
    runtime_activity: str = "loading"
    activity_revision: int = 0
    activity_sequence: int = 0
    active_turn_uid: str | None = None
    # The person the platform recorded as the active turn's requester when the turn started.
    requester_user_uid: str | None = None
    runtime_config_sha256: str = ""
    provider_control_schema: int = 0
    catalog_digest: str = ""
    project_extension_state: ProjectExtensionState | None = None
    validate_tool_catalog: Callable[[CodingSession], None] | None = None
    development_resources: bool = False
    # The Agent's selection of `.tau` resources from session bootstrap (ADR 0026), if any.
    runtime_resources: ResolvedRuntimeResources | None = None

    async def reload(self) -> CodingReloadSummary:
        """Reload Tau resources and reject an invalid replacement catalog."""
        async with self.lock:
            summary = await self.coding_session.reload()
            if self.validate_tool_catalog is not None:
                self.validate_tool_catalog(self.coding_session)
            if self.project_extension_state is not None:
                self.project_extension_state.update_from_session(self.coding_session)
            log_project_resources(
                self.coding_session,
                session_uid=self.session_uid,
                cwd=self.coding_session.cwd,
                development_resources=self.development_resources,
                phase="reload",
                selection=(
                    self.runtime_resources.summary() if self.runtime_resources is not None else None
                ),
            )
            return summary

    async def prompt(
        self,
        content: str,
        *,
        durability_task: Callable[[], asyncio.Task[object]],
        provenance: TurnProvenance | None = None,
        platform_event: PlatformEvent | None = None,
    ) -> AsyncIterator[TauRuntimeEvent]:
        if self.evicting:
            raise RuntimeError("Session runtime is being evicted")
        if self.cancellation_requested:
            raise RuntimeError("Session runtime cancellation has been requested")
        if self.persistence_task is not None:
            await asyncio.shield(self.persistence_task)
        async with self.lock:
            if self.evicting:
                raise RuntimeError("Session runtime is being reconfigured")
            if self.validate_tool_catalog is not None:
                self.validate_tool_catalog(self.coding_session)
            self.last_used_at = time.monotonic()
            settled_event: TauRuntimeEvent | None = None
            if provenance:
                # Stamp the turn with a tau-native custom entry: it is part of
                # the canonical entry contract, stays out of the model context,
                # reloads as a first-class entry, and rides the turn's commit
                # batch, so the send path gains no request.
                stamp: dict[str, JSONValue] = dict(provenance)
                if self.subowner is not None:
                    # The platform's projection copies only the keys it knows; these stay in
                    # the entry for the application's own projections and local history.
                    stamp["subownerIssuerUid"] = self.subowner.issuer_uid
                    stamp["subownerSubject"] = self.subowner.subject
                await self.coding_session.append_custom_entry(PROVENANCE_NAMESPACE, stamp)
            if platform_event is not None:
                namespace, payload = platform_event
                await self.coding_session.append_custom_entry(namespace, dict(payload))
            async for event in self.coding_session.prompt(content):
                translated = translate_tau_event(event)
                if settled_event is not None and translated.type != "agent_settled":
                    raise RuntimeError("Tau emitted model or tool activity after output completion")
                if translated.type == "agent_settled":
                    settled_event = translated
                else:
                    yield translated
            task = durability_task()
            self.persistence_task = task
            yield settled_event or TauRuntimeEvent(type="agent_settled")
            yield TauRuntimeEvent(type="lifecycle", data={"phase": "saving"})
            await asyncio.shield(task)
            yield TauRuntimeEvent(type="lifecycle", data={"phase": "durable"})
            yield TauRuntimeEvent(type="persistence_settled")
            self.last_used_at = time.monotonic()

    def cancel(self, *, force: bool = False) -> bool:
        if not force and not self.coding_session.is_running:
            return False
        self.coding_session.cancel()
        return True
