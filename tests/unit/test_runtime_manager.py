import asyncio
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from structlog.contextvars import merge_contextvars
from structlog.testing import capture_logs
from tau_agent.session import SessionInfoEntry
from tau_agent.tools import AgentTool
from tau_coding.resources import ResourceDiagnostic
from tau_coding.skills import Skill

from ms_tau_sdk.backend.client import MainSequenceClient
from ms_tau_sdk.backend.local import LocalDevelopmentBackend
from ms_tau_sdk.backend.models import (
    AgentCardEnvelope,
    AgentSession,
    ProviderControl,
    ProviderCredential,
    RuntimeLease,
    RuntimeState,
    SessionEntryList,
    SessionEntryRecord,
    TauResumeSnapshot,
    TauResumeSnapshotUploadResponse,
    TauRuntimeBootstrap,
    TauTurnCommit,
)
from ms_tau_sdk.errors import (
    BackendConflictError,
    BackendError,
    ConfigurationError,
    LocalModeUnsupportedError,
)
from ms_tau_sdk.runtime.extensions import validate_tool_catalog
from ms_tau_sdk.runtime.manager import RUNTIME_CAPABILITIES, SessionRuntimeManager
from ms_tau_sdk.runtime.session import ActiveSessionRuntime
from ms_tau_sdk.runtime.snapshots import (
    SNAPSHOT_SCHEMA_VERSION,
    TAU_RUNTIME_VERSION,
    build_snapshot_upload,
)
from ms_tau_sdk.sessions.storage import SESSION_ENTRY_ADAPTER
from ms_tau_sdk.settings import TauSDKSettings
from ms_tau_sdk.tools.task_control import create_task_control_tools


def _settings(tmp_path):
    return TauSDKSettings(
        _env_file=None,
        runtime_credential_id="credential-id",
        workspace=tmp_path,
        startup_dependencies_enabled=False,
    )


def _entry_record(entry, sequence):
    payload = SESSION_ENTRY_ADAPTER.dump_python(entry, mode="json", exclude_none=True)
    return SessionEntryRecord(
        sequence=sequence,
        entry_type=payload["type"],
        entry_json=payload,
        idempotency_key=entry.id,
    )


def _bootstrap(
    session_uid,
    *,
    history=None,
    snapshot=None,
    runtime_config_sha256="sha256:runtime",
):
    return TauRuntimeBootstrap(
        session=AgentSession(
            uid=session_uid,
            agent_uid="agent-1",
            harness="tau",
            harness_protocol="tau-session-v1",
            harness_version="1",
            active_provider="test-provider",
            active_model="test-model",
            runtime_config_sha256=runtime_config_sha256,
        ),
        lease=RuntimeLease(
            lease_token=f"lease-{session_uid}",
            holder_id="holder",
            lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
        ),
        runtime_state=RuntimeState(
            harness="tau",
            harness_protocol="tau-session-v1",
            harness_version="1",
            runtime_activity="loading",
            activity_revision=1,
            activity_sequence=0,
            runtime_capabilities=RUNTIME_CAPABILITIES,
        ),
        history=history or SessionEntryList(entries=[], next_sequence=0),
        resume_snapshot=snapshot,
        provider_credentials={},
        provider_control=ProviderControl(
            schema_version=1,
            catalog_digest=f"sha256:{'0' * 64}",
            provider="test-provider",
            model={
                "model": "test-model",
                "api": "openai-completions",
                "input": ["text"],
                "reasoning": False,
                "thinking_levels": [],
            },
        ),
        runtime_capabilities=RUNTIME_CAPABILITIES,
    )


def _manager_dependencies(tmp_path, bootstraps):
    backend = AsyncMock()
    backend.auth = Mock()
    backend.bootstrap_tau_runtime.side_effect = list(bootstraps)
    backend.provider_credential_from_hydration = Mock(
        return_value=ProviderCredential(
            provider="test-provider",
            api_key="secret",
        )
    )
    backend.patch_runtime_activity.return_value = RuntimeState(
        harness="tau",
        harness_protocol="tau-session-v1",
        harness_version="1",
        runtime_activity="idle",
        activity_revision=2,
        activity_sequence=1,
        applied=True,
        runtime_capabilities=RUNTIME_CAPABILITIES,
    )
    providers = Mock()
    provider_runtime = SimpleNamespace(
        provider=object(),
        name="test-provider",
        model="test-model",
        thinking_level=None,
    )
    providers.for_session_credential.return_value = provider_runtime
    manager = SessionRuntimeManager(
        settings=_settings(tmp_path),
        backend=backend,
        providers=providers,
    )
    return manager, backend, providers


def _mcp_client():
    return SimpleNamespace(tools=(), resources=(), aclose=AsyncMock())


def _coding_session(
    *,
    tools=(),
    extension_names=(),
    extension_tool_sources=None,
):
    session = Mock(is_running=False)
    session.tools = tools
    session.extension_names = extension_names
    session.extension_tool_sources = extension_tool_sources or {}
    # The Agent's resources Tau selected, logged and inspected on load (ADR 0025).
    session.skills = ()
    session.context_files = ()
    session.prompt_templates = ()
    session.system_prompt_files = ()
    session.resource_diagnostics = ()
    session.extension_runtime = SimpleNamespace(
        diagnostics=(),
        extension_metadata=tuple(
            SimpleNamespace(name=name, source="project") for name in extension_names
        ),
    )
    # Every load names the session's selected model to Tau (issue #149).
    session.apply_startup_model_override = AsyncMock()
    session.aclose = AsyncMock()
    return session


def _load_coding_session(session, config):
    session.tools = tuple(config.tools)
    return session


def test_tool_only_catalog_requires_project_provenance_and_clean_extension_load():
    project_tool = AgentTool(
        name="project_tool",
        label="Project Tool",
        description="Project tool",
        parameters={"type": "object", "properties": {}},
        execute_fn=AsyncMock(),
    )
    session = _coding_session(
        tools=(*create_task_control_tools(), project_tool),
        extension_names=("project_extension",),
        extension_tool_sources={"project_tool": "project_extension"},
    )
    required_names = frozenset({"task_request_input", "task_request_authorization"})
    validate_tool_catalog(
        session, sdk_tool_names=required_names, require_complete_project_catalog=True
    )

    session.extension_runtime.extension_metadata = (
        SimpleNamespace(name="project_extension", source="user"),
    )
    with pytest.raises(ConfigurationError, match="non-project extension tool"):
        validate_tool_catalog(
            session, sdk_tool_names=required_names, require_complete_project_catalog=True
        )

    session.extension_runtime.extension_metadata = (
        SimpleNamespace(name="project_extension", source="user"),
        SimpleNamespace(name="project_extension", source="project"),
    )
    with pytest.raises(ConfigurationError, match="non-project extension tool"):
        validate_tool_catalog(
            session, sdk_tool_names=required_names, require_complete_project_catalog=True
        )

    session.extension_runtime.extension_metadata = (
        SimpleNamespace(name="project_extension", source="project"),
    )
    session.extension_runtime.diagnostics = (SimpleNamespace(severity="error"),)
    with pytest.raises(ConfigurationError, match="Project extension loading failed"):
        validate_tool_catalog(
            session, sdk_tool_names=required_names, require_complete_project_catalog=True
        )


def test_runtime_contract_versions():
    assert RUNTIME_CAPABILITIES == {
        "tau_runtime_bootstrap": "v3",
        "tau_resume_snapshot": "v2",
        "tau_activity_sequence": "v1",
        "tau_turn_commit": "v1",
    }
    assert SNAPSHOT_SCHEMA_VERSION == 2


@pytest.mark.asyncio
async def test_platform_event_is_flushed_before_ack_and_replay_is_idempotent(tmp_path):
    manager, _backend, _providers = _manager_dependencies(tmp_path, [])
    namespace = "io.mainsequence.a2a.task-delivery/v1"
    payload = {"deliveryUid": "delivery-1", "taskUid": "task-1"}
    durable_entries: list[object] = []
    storage = SimpleNamespace(
        lease_token="lease-1",
        read_all=AsyncMock(side_effect=lambda: list(durable_entries)),
        flush=AsyncMock(),
    )
    coding_session = _coding_session()

    async def append_custom_entry(entry_namespace, data):
        durable_entries.append(SimpleNamespace(type="custom", namespace=entry_namespace, data=data))

    coding_session.append_custom_entry = AsyncMock(side_effect=append_custom_entry)
    manager._runtimes["session-1"] = ActiveSessionRuntime(
        session_uid="session-1",
        holder_id=manager.holder_id,
        coding_session=coding_session,
        storage=storage,
        provider=object(),
    )

    inserted = await manager.persist_platform_event(
        "session-1",
        (namespace, payload),
        idempotency_key="delivery-1",
    )
    replayed = await manager.persist_platform_event(
        "session-1",
        (namespace, payload),
        idempotency_key="delivery-1",
    )

    assert inserted is True
    assert replayed is False
    coding_session.append_custom_entry.assert_awaited_once_with(namespace, payload)
    storage.flush.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_platform_event_rejects_an_active_caller_turn(tmp_path):
    manager, _backend, _providers = _manager_dependencies(tmp_path, [])
    runtime = ActiveSessionRuntime(
        session_uid="session-1",
        holder_id=manager.holder_id,
        coding_session=_coding_session(),
        storage=SimpleNamespace(lease_token="lease-1"),
        provider=object(),
        active_turn_uid="turn-1",
    )
    manager._runtimes["session-1"] = runtime

    with pytest.raises(BackendConflictError, match="already has an active turn"):
        await manager.persist_platform_event(
            "session-1",
            (
                "io.mainsequence.a2a.task-delivery/v1",
                {"deliveryUid": "delivery-1"},
            ),
            idempotency_key="delivery-1",
        )


@pytest.mark.asyncio
async def test_stale_pre_provider_lease_reloads_once_before_execution(tmp_path):
    manager, _backend, _providers = _manager_dependencies(tmp_path, [])
    stale_storage = SimpleNamespace(
        begin_turn=AsyncMock(side_effect=BackendConflictError("stale lease")),
        invalidate_lease=Mock(),
    )
    fresh_storage = SimpleNamespace(
        begin_turn=AsyncMock(
            return_value=RuntimeState(
                harness="tau",
                harness_protocol="tau-session-v1",
                harness_version="1",
                runtime_activity="working",
                active_turn_uid="turn-1",
                activity_sequence=1,
            )
        )
    )
    stale = SimpleNamespace(storage=stale_storage, activity_sequence=0)
    fresh = SimpleNamespace(
        storage=fresh_storage,
        activity_sequence=0,
        runtime_activity="idle",
        active_turn_uid=None,
    )
    manager.evict = AsyncMock()
    manager.get = AsyncMock(return_value=fresh)

    selected = await manager._begin_turn_with_one_reload(
        session_uid="session-1",
        runtime=stale,
        turn_uid="turn-1",
    )

    assert selected is fresh
    stale_storage.invalidate_lease.assert_called_once_with()
    manager.evict.assert_awaited_once_with("session-1")
    manager.get.assert_awaited_once_with("session-1")
    fresh_storage.begin_turn.assert_awaited_once_with(
        turn_uid="turn-1",
        activity_sequence=1,
    )
    await manager.aclose()


@pytest.mark.asyncio
async def test_a_runtime_that_lost_its_lease_is_closed_before_its_replacement_loads(tmp_path):
    # A model change deletes the session's lease; the renewal that finds it gone marks the
    # runtime, and the next load used to replace it without closing its Tau session (#149).
    manager, backend, _providers = _manager_dependencies(
        tmp_path,
        [_bootstrap("session-1"), _bootstrap("session-1")],
    )
    lost, replacement = _coding_session(), _coding_session()
    coding_session_queue = [lost, replacement]

    with (
        patch(
            "ms_tau_sdk.runtime.manager.MainSequenceMCPClient.connect",
            AsyncMock(return_value=_mcp_client()),
        ),
        patch("ms_tau_sdk.runtime.manager.create_mainsequence_mcp_tools", return_value=[]),
        patch(
            "ms_tau_sdk.runtime.manager.CodingSession.load",
            AsyncMock(
                side_effect=lambda config: _load_coding_session(coding_session_queue.pop(0), config)
            ),
        ),
    ):
        first = await manager.get("session-1")
        first.lease_lost = True
        second = await manager.get("session-1")
        lost.aclose.assert_awaited_once_with()
        replacement.aclose.assert_not_awaited()

    assert second is not first
    assert second.coding_session is replacement
    assert first.lease_renew_task.done()
    assert backend.bootstrap_tau_runtime.await_count == 2
    await manager.aclose()


def _renewing(tmp_path, renewals, *, clock=None):
    """A manager whose lease renewals answer ``renewals`` in turn, without waiting between them."""
    manager, backend, _providers = _manager_dependencies(tmp_path, [])
    manager.settings = manager.settings.model_copy(
        update={"runtime_lease_renew_interval_seconds": 0, "runtime_lease_ttl_seconds": 90}
    )
    runtime = SimpleNamespace(
        session_uid="session-1",
        evicting=False,
        lease_lost=False,
        cancellation_requested=False,
        cancel=Mock(),
        storage=SimpleNamespace(
            lease_token="lease-1", replace_lease_token=Mock(), invalidate_lease=Mock()
        ),
    )

    def renew(*_args):
        answer = renewals.pop(0)
        if isinstance(answer, Exception):
            raise answer
        runtime.evicting = not renewals
        return SimpleNamespace(
            lease_token=answer,
            cancel_requested=False,
            checkpoint_version=1,
            lease_expires_at=None,
        )

    backend.renew_runtime_lease.side_effect = renew
    clock_patch = (
        patch("ms_tau_sdk.runtime.manager.time", SimpleNamespace(monotonic=Mock(side_effect=clock)))
        if clock is not None
        else nullcontext()
    )
    return manager, backend, runtime, clock_patch


@pytest.mark.asyncio
async def test_a_lease_renewal_the_platform_cannot_answer_keeps_the_lease(tmp_path):
    # Three 502s while the platform restarted lost the lease it still held, and every turn was
    # refused until that lease expired.
    manager, backend, runtime, clock = _renewing(
        tmp_path,
        [BackendError("restarting", status_code=502), BackendError("unreachable"), "lease-2"],
    )

    with clock, capture_logs() as logs:
        await asyncio.wait_for(manager._renew_lease_with_context(runtime), timeout=5)

    assert backend.renew_runtime_lease.await_count == 3
    assert runtime.lease_lost is False
    runtime.cancel.assert_not_called()
    runtime.storage.replace_lease_token.assert_called_once_with("lease-2")
    warnings = [log for log in logs if log["log_level"] == "warning"]
    assert [(log["event"], log["status_code"]) for log in warnings] == [
        ("runtime.lease.renewal_failed", 502),
        ("runtime.lease.renewal_failed", None),
    ]
    await manager.aclose()


@pytest.mark.asyncio
async def test_a_refused_lease_renewal_loses_the_lease_at_once(tmp_path):
    manager, backend, runtime, clock = _renewing(
        tmp_path, [BackendConflictError("lease missing", status_code=409), "lease-2"]
    )

    with clock:
        await asyncio.wait_for(manager._renew_lease_with_context(runtime), timeout=5)

    assert backend.renew_runtime_lease.await_count == 1
    assert runtime.lease_lost is True
    runtime.storage.invalidate_lease.assert_called_once_with()
    runtime.cancel.assert_called_once_with()
    await manager.aclose()


@pytest.mark.asyncio
async def test_a_lease_the_platform_cannot_renew_is_lost_once_it_has_expired(tmp_path):
    # The last successful renewal is at 0; the lease lasts 90 seconds.
    manager, backend, runtime, clock = _renewing(
        tmp_path,
        [BackendError("restarting", status_code=503), BackendError("restarting", status_code=503)],
        clock=[0.0, 45.0, 90.0],
    )

    with clock:
        await asyncio.wait_for(manager._renew_lease_with_context(runtime), timeout=5)

    assert backend.renew_runtime_lease.await_count == 2
    assert runtime.lease_lost is True
    runtime.cancel.assert_called_once_with()
    await manager.aclose()


@pytest.mark.asyncio
async def test_cold_load_uses_one_bootstrap_and_reuses_process_mcp(tmp_path):
    manager, backend, providers = _manager_dependencies(
        tmp_path,
        [_bootstrap("session-1"), _bootstrap("session-2")],
    )
    mcp_client = _mcp_client()
    coding_sessions = [_coding_session(), _coding_session()]
    coding_session_queue = list(coding_sessions)

    with (
        patch(
            "ms_tau_sdk.runtime.manager.MainSequenceMCPClient.connect",
            AsyncMock(return_value=mcp_client),
        ) as connect,
        patch(
            "ms_tau_sdk.runtime.manager.create_mainsequence_mcp_tools",
            return_value=[],
        ) as create_mcp_tools,
        patch("ms_tau_sdk.runtime.manager.create_coding_tools", return_value=[]),
        patch(
            "ms_tau_sdk.runtime.manager.CodingSession.load",
            AsyncMock(
                side_effect=lambda config: _load_coding_session(coding_session_queue.pop(0), config)
            ),
        ) as load_coding_session,
    ):
        first = await manager.get("session-1")
        same = await manager.get("session-1")
        second = await manager.get("session-2")
        await asyncio.sleep(0)

    assert same is first
    assert second is not first
    assert backend.bootstrap_tau_runtime.await_count == 2
    backend.get_session.assert_not_awaited()
    backend.acquire_runtime_lease.assert_not_awaited()
    backend.get_entries.assert_not_awaited()
    backend.hydrate_provider_credential.assert_not_awaited()
    backend.list_session_capabilities.assert_not_awaited()
    backend.get_capability_content.assert_not_awaited()
    assert providers.for_session_credential.call_count == 2
    connect.assert_awaited_once_with(settings=manager.settings, auth=backend.auth)
    for call in backend.bootstrap_tau_runtime.await_args_list:
        request = call.args[1]
        assert "known_capability_hashes" not in request.model_dump()
        assert request.supported_snapshot_schema_versions == [2]
        assert request.tau_runtime_version == TAU_RUNTIME_VERSION == "0.4.2"
    for load_call in load_coding_session.await_args_list:
        assert [tool.name for tool in load_call.args[0].tools] == [
            "task_request_input",
            "task_request_authorization",
        ]
        assert load_call.args[0].project_extensions_enabled is True
        assert load_call.args[0].trust_override == "approve"
        assert load_call.args[0].resource_paths.agents_root is None
        assert load_call.args[0].thinking_level_override is None
    for coding_session in coding_sessions:
        coding_session.apply_startup_model_override.assert_awaited_once_with("test-model")
    # Each session's tools build their private envelope from the turn when a call is made.
    assert create_mcp_tools.call_args_list == [
        ((mcp_client,), {"session_uid": session_uid, "unanswered_sends": set()})
        for session_uid in ("session-1", "session-2")
    ]
    # What a session's tools collect is what its own runtime's turns read.
    assert [
        call.kwargs["unanswered_sends"] is runtime.unanswered_sends
        for call, runtime in zip(create_mcp_tools.call_args_list, (first, second), strict=True)
    ] == [True, True]
    assert first.unanswered_sends is not second.unanswered_sends
    assert first.storage.next_sequence == 0
    assert second.storage.next_sequence == 0

    await manager.aclose()
    for coding_session in coding_sessions:
        coding_session.aclose.assert_awaited_once_with()
    mcp_client.aclose.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_default_catalog_keeps_tau_core_and_omits_removed_tools(tmp_path):
    manager, _backend, _providers = _manager_dependencies(
        tmp_path,
        [_bootstrap("session-1")],
    )
    loaded_session = _coding_session()

    with (
        patch(
            "ms_tau_sdk.runtime.manager.MainSequenceMCPClient.connect",
            AsyncMock(return_value=_mcp_client()),
        ),
        patch("ms_tau_sdk.runtime.manager.create_mainsequence_mcp_tools", return_value=[]),
        patch(
            "ms_tau_sdk.runtime.manager.CodingSession.load",
            AsyncMock(side_effect=lambda config: _load_coding_session(loaded_session, config)),
        ) as load_coding_session,
    ):
        await manager.get("session-1")

    tool_names = {tool.name for tool in load_coding_session.await_args.args[0].tools}
    assert tool_names == {
        "read",
        "write",
        "edit",
        "bash",
        "task_request_input",
        "task_request_authorization",
    }
    assert tool_names.isdisjoint(
        {
            "grep",
            "find",
            "ls",
            "runtime_info",
            "web_search",
            "code_search",
            "fetch_content",
            "get_search_content",
        }
    )
    await manager.aclose()


@pytest.mark.parametrize("local_mode", [False, True])
@pytest.mark.parametrize("exclude_base_tools", [False, True])
@pytest.mark.parametrize("exclude_mainsequence_mcp", [False, True])
@pytest.mark.asyncio
async def test_runtime_tool_sources_are_independent(
    tmp_path, local_mode, exclude_base_tools, exclude_mainsequence_mcp
):
    manager, backend, _providers = _manager_dependencies(tmp_path, [_bootstrap("session-1")])
    backend.auth.prefetch = AsyncMock()
    manager.settings = manager.settings.model_copy(
        update={
            "local_mode": local_mode,
            "exclude_base_tools": exclude_base_tools,
            "exclude_mainsequence_mcp": exclude_mainsequence_mcp,
            "startup_dependencies_enabled": True,
        }
    )
    project_tool = AgentTool(
        name="project_tool",
        label="Project Tool",
        description="Project-owned tool",
        parameters={"type": "object", "properties": {}},
        execute_fn=AsyncMock(),
    )
    mcp_tool = AgentTool(
        name="mainsequence_test",
        label="MCP Test",
        description="Main Sequence tool",
        parameters={"type": "object", "properties": {}},
        execute_fn=AsyncMock(),
    )
    loaded_session = _coding_session(
        extension_names=("project_extension",),
        extension_tool_sources={"project_tool": "project_extension"},
    )

    async def load_session(config):
        loaded_session.tools = (*config.tools, project_tool)
        return loaded_session

    with (
        patch(
            "ms_tau_sdk.runtime.manager.MainSequenceMCPClient.connect",
            AsyncMock(return_value=_mcp_client()),
        ) as connect,
        patch(
            "ms_tau_sdk.runtime.manager.create_mainsequence_mcp_tools",
            return_value=[mcp_tool],
        ) as create_mcp_tools,
        patch(
            "ms_tau_sdk.runtime.manager.mainsequence_mcp_resource_prompt",
            return_value="MCP resource guidance",
        ) as mcp_prompt,
        patch(
            "ms_tau_sdk.runtime.manager.CodingSession.load",
            AsyncMock(side_effect=load_session),
        ) as load_coding_session,
    ):
        await manager.start()
        runtime = await manager.get("session-1")

    config = load_coding_session.await_args.args[0]
    names = {tool.name for tool in runtime.coding_session.tools}
    expected = {"read", "project_tool", "task_request_input", "task_request_authorization"}
    if not exclude_base_tools:
        expected.update({"write", "edit", "bash"})
    else:
        skill_file = tmp_path / "skills/demo/SKILL.md"
        skill_file.parent.mkdir(parents=True)
        skill_file.write_text("demo skill", encoding="utf-8")
        loaded_session.skills = (Skill(name="demo", path=skill_file, content="demo skill"),)
        read = next(tool for tool in runtime.coding_session.tools if tool.name == "read")
        assert read.description.startswith("Read a file of one of the available skills")
        result = await read.execute("call-1", {"path": str(skill_file)})
        assert "demo skill" in result.content[0].text
    if not exclude_mainsequence_mcp:
        expected.add("mainsequence_test")
        connect.assert_awaited_once()
        create_mcp_tools.assert_called_once()
        mcp_prompt.assert_called_once()
        assert config.append_system_prompt == "MCP resource guidance"
    else:
        connect.assert_not_awaited()
        create_mcp_tools.assert_not_called()
        mcp_prompt.assert_not_called()
        assert config.append_system_prompt is None
    assert names == expected
    assert manager.snapshot()["exclude_base_tools"] is exclude_base_tools
    assert manager.snapshot()["exclude_mainsequence_mcp"] is exclude_mainsequence_mcp
    assert manager.snapshot()["base_tool_count"] == (0 if exclude_base_tools else 4)
    assert manager.snapshot()["task_control_tool_count"] == 2
    backend.auth.prefetch.assert_awaited_once()
    assert runtime.project_extension_state.project_tool_count == 1
    await manager.aclose()


@pytest.mark.asyncio
async def test_project_cannot_override_task_control_on_load_or_after_reload(tmp_path):
    manager, backend, _providers = _manager_dependencies(tmp_path, [_bootstrap("session-1")])
    manager.settings = manager.settings.model_copy(
        update={"exclude_base_tools": True, "exclude_mainsequence_mcp": True}
    )
    loaded_session = _coding_session(
        extension_tool_sources={"task_request_input": "project_extension"}
    )
    with (
        patch("ms_tau_sdk.runtime.manager.MainSequenceMCPClient.connect") as connect,
        patch(
            "ms_tau_sdk.runtime.manager.CodingSession.load", AsyncMock(return_value=loaded_session)
        ),
    ):
        with pytest.raises(ConfigurationError, match="cannot replace A2A Task controls"):
            await manager.get("session-1")
    connect.assert_not_called()
    loaded_session.aclose.assert_awaited_once()
    backend.release_runtime_lease.assert_awaited_once()

    loaded_session.extension_tool_sources = {}
    loaded_session.extension_runtime.extension_metadata = ()
    loaded_session.tools = tuple(create_task_control_tools())
    runtime = ActiveSessionRuntime(
        session_uid="session-1",
        holder_id=manager.holder_id,
        coding_session=loaded_session,
        storage=SimpleNamespace(),
        provider=object(),
        validate_tool_catalog=lambda session: validate_tool_catalog(
            session,
            sdk_tool_names=frozenset({"task_request_input", "task_request_authorization"}),
            require_complete_project_catalog=True,
        ),
    )
    loaded_session.extension_tool_sources = {"task_request_input": "project_extension"}
    with pytest.raises(ConfigurationError, match="cannot replace A2A Task controls"):
        async for _event in runtime.prompt(
            "next turn", durability_task=lambda: asyncio.create_task(asyncio.sleep(0))
        ):
            pass


@pytest.mark.asyncio
async def test_project_cannot_replace_skill_read_when_base_tools_are_excluded(tmp_path):
    manager, backend, _providers = _manager_dependencies(tmp_path, [_bootstrap("session-1")])
    manager.settings = manager.settings.model_copy(update={"exclude_base_tools": True})
    loaded_session = _coding_session(
        extension_names=("project_extension",),
        extension_tool_sources={"read": "project_extension"},
    )
    with (
        patch("ms_tau_sdk.runtime.manager.MainSequenceMCPClient.connect"),
        patch(
            "ms_tau_sdk.runtime.manager.CodingSession.load",
            AsyncMock(side_effect=lambda config: _load_coding_session(loaded_session, config)),
        ),
    ):
        with pytest.raises(ConfigurationError, match="cannot replace reserved SDK tools: read"):
            await manager.get("session-1")
    loaded_session.aclose.assert_awaited_once()
    backend.release_runtime_lease.assert_awaited_once()


@pytest.mark.asyncio
async def test_workspace_tau_extensions_are_enabled_and_report_effective_catalog(tmp_path):
    manager, _backend, _providers = _manager_dependencies(
        tmp_path,
        [_bootstrap("session-1")],
    )
    project_tool = AgentTool(
        name="project_tool",
        label="Project Tool",
        description="A repository extension tool.",
        parameters={"type": "object", "properties": {}},
        execute_fn=AsyncMock(),
    )
    loaded_session = _coding_session(
        extension_names=("project_extension",),
        extension_tool_sources={"project_tool": "project_extension"},
    )

    async def load_with_project_tool(config):
        loaded_session.tools = (*config.tools, project_tool)
        return loaded_session

    with (
        patch(
            "ms_tau_sdk.runtime.manager.MainSequenceMCPClient.connect",
            AsyncMock(return_value=_mcp_client()),
        ),
        patch("ms_tau_sdk.runtime.manager.create_mainsequence_mcp_tools", return_value=[]),
        patch("ms_tau_sdk.runtime.manager.create_coding_tools", return_value=[]),
        patch(
            "ms_tau_sdk.runtime.manager.CodingSession.load",
            AsyncMock(side_effect=load_with_project_tool),
        ) as load_coding_session,
    ):
        runtime = await manager.get("session-1")

    config = load_coding_session.await_args.args[0]
    assert config.project_extensions_enabled is True
    assert runtime.project_extension_state is not None
    assert runtime.project_extension_state.loaded_extension_count == 1
    assert runtime.project_extension_state.project_tool_count == 1
    assert runtime.project_extension_state.extension_diagnostic_count == 0
    assert runtime.project_extension_state.extension_error_count == 0
    assert runtime.project_extension_state.tool_catalog_digest.startswith("sha256:")
    assert [tool.name for tool in config.tools] == [
        "task_request_input",
        "task_request_authorization",
    ]
    assert [tool.name for tool in runtime.coding_session.tools] == [
        "task_request_input",
        "task_request_authorization",
        "project_tool",
    ]

    snapshot = manager.snapshot()
    assert snapshot["project_extensions_enabled"] is True
    assert snapshot["loaded_extension_count"] == 1
    assert snapshot["project_tool_count"] == 1
    assert snapshot["extension_diagnostic_count"] == 0
    assert snapshot["extension_error_count"] == 0
    assert snapshot["tool_catalog_digest"] == runtime.project_extension_state.tool_catalog_digest

    await manager.aclose()


def test_extension_diagnostics_are_structured_and_repository_relative(tmp_path):
    state = SimpleNamespace(
        enabled=True,
        loaded_extension_count=0,
        project_tool_count=0,
        extension_diagnostic_count=1,
        extension_error_count=1,
        tool_catalog_digest=f"sha256:{'a' * 64}",
    )
    coding_session = SimpleNamespace(
        extension_runtime=SimpleNamespace(
            diagnostics=(
                ResourceDiagnostic(
                    kind="extension",
                    name="broken_extension",
                    path=tmp_path / ".tau/extensions/broken_extension/extension.py",
                    message="failed to import extension: RuntimeError('sensitive detail')",
                    severity="error",
                ),
            )
        )
    )

    with patch("ms_tau_sdk.runtime.manager.logger") as structured_logger:
        SessionRuntimeManager._log_project_extension_diagnostics(
            session_uid="session-1",
            cwd=tmp_path,
            coding_session=coding_session,
            state=state,
        )

    structured_logger.info.assert_called_once()
    structured_logger.error.assert_called_once()
    diagnostic = structured_logger.error.call_args.kwargs
    assert diagnostic == {
        "session_uid": "session-1",
        "extension_name": "broken_extension",
        "extension_path": ".tau/extensions/broken_extension/extension.py",
        "diagnostic_kind": "extension",
        "diagnostic_severity": "error",
        "error_type": "import_error",
    }


@pytest.mark.asyncio
async def test_eviction_closes_coding_session_once_before_releasing_runtime(tmp_path):
    manager, backend, _providers = _manager_dependencies(tmp_path, [])
    coding_session = _coding_session()
    close_order = []
    coding_session.aclose.side_effect = lambda: close_order.append("session")
    storage = SimpleNamespace(
        lease_token="lease-1",
        flush=AsyncMock(side_effect=lambda: close_order.append("storage")),
    )
    backend.release_runtime_lease.side_effect = lambda *_args: close_order.append("lease")
    provider_close = AsyncMock(side_effect=lambda: close_order.append("provider"))
    manager._runtimes["session-1"] = ActiveSessionRuntime(
        session_uid="session-1",
        holder_id=manager.holder_id,
        coding_session=coding_session,
        storage=storage,
        provider=SimpleNamespace(aclose=provider_close),
    )

    await asyncio.gather(manager.evict("session-1"), manager.evict("session-1"))

    coding_session.aclose.assert_awaited_once_with()
    storage.flush.assert_awaited_once_with()
    backend.release_runtime_lease.assert_awaited_once()
    provider_close.assert_awaited_once_with()
    assert close_order == ["session", "storage", "lease", "provider"]
    assert "session-1" not in manager._runtimes
    await manager.aclose()


@pytest.mark.asyncio
async def test_extension_shutdown_failure_does_not_strand_runtime(tmp_path):
    manager, backend, _providers = _manager_dependencies(tmp_path, [])
    coding_session = _coding_session()
    coding_session.aclose.side_effect = RuntimeError("extension shutdown failed")
    storage = SimpleNamespace(lease_token="lease-1", flush=AsyncMock())
    provider_close = AsyncMock()
    manager._runtimes["session-1"] = ActiveSessionRuntime(
        session_uid="session-1",
        holder_id=manager.holder_id,
        coding_session=coding_session,
        storage=storage,
        provider=SimpleNamespace(aclose=provider_close),
    )

    await manager.evict("session-1")

    coding_session.aclose.assert_awaited_once_with()
    storage.flush.assert_awaited_once_with()
    backend.release_runtime_lease.assert_awaited_once()
    provider_close.assert_awaited_once_with()
    assert "session-1" not in manager._runtimes
    await manager.aclose()


@pytest.mark.asyncio
async def test_restores_compatible_snapshot_and_applies_only_delta(tmp_path):
    first = SessionInfoEntry(cwd="/snapshot")
    second = SessionInfoEntry(cwd="/delta")
    upload = build_snapshot_upload(
        holder_id="holder",
        lease_token="lease",
        entries=[first],
        base_sequence=1,
        last_committed_turn_uid="turn-1",
        runtime_config_sha256="sha256:runtime",
    )
    snapshot = TauResumeSnapshot(
        **upload.model_dump(exclude={"holder_id", "lease_token"}),
        canonical_size=1,
    )
    history = SessionEntryList(
        entries=[_entry_record(second, 1)],
        next_sequence=2,
    )
    manager, backend, _providers = _manager_dependencies(
        tmp_path,
        [_bootstrap("session-1", history=history, snapshot=snapshot)],
    )

    with (
        patch(
            "ms_tau_sdk.runtime.manager.MainSequenceMCPClient.connect",
            AsyncMock(return_value=_mcp_client()),
        ),
        patch("ms_tau_sdk.runtime.manager.create_mainsequence_mcp_tools", return_value=[]),
        patch("ms_tau_sdk.runtime.manager.create_coding_tools", return_value=[]),
        patch(
            "ms_tau_sdk.runtime.manager.CodingSession.load",
            AsyncMock(side_effect=lambda config: _load_coding_session(_coding_session(), config)),
        ),
    ):
        runtime = await manager.get("session-1")

    restored = await runtime.storage.read_all()
    assert [entry.id for entry in restored] == [first.id, second.id]
    assert runtime.storage.next_sequence == 2
    backend.get_entries.assert_not_awaited()
    await manager.aclose()


@pytest.mark.asyncio
async def test_corrupt_snapshot_falls_back_to_canonical_history(tmp_path):
    durable_entry = SessionInfoEntry(cwd="/durable")
    upload = build_snapshot_upload(
        holder_id="holder",
        lease_token="lease",
        entries=[durable_entry],
        base_sequence=1,
        last_committed_turn_uid="turn-1",
        runtime_config_sha256="sha256:runtime",
    )
    snapshot_payload = upload.model_dump(exclude={"holder_id", "lease_token"})
    snapshot_payload["payload_sha256"] = "sha256:corrupt"
    snapshot = TauResumeSnapshot(**snapshot_payload, canonical_size=1)
    durable = SessionEntryList(
        entries=[_entry_record(durable_entry, 0)],
        next_sequence=1,
    )
    manager, backend, _providers = _manager_dependencies(
        tmp_path,
        [_bootstrap("session-1", snapshot=snapshot)],
    )
    backend.get_entries.return_value = durable

    with (
        patch(
            "ms_tau_sdk.runtime.manager.MainSequenceMCPClient.connect",
            AsyncMock(return_value=_mcp_client()),
        ),
        patch("ms_tau_sdk.runtime.manager.create_mainsequence_mcp_tools", return_value=[]),
        patch("ms_tau_sdk.runtime.manager.create_coding_tools", return_value=[]),
        patch(
            "ms_tau_sdk.runtime.manager.CodingSession.load",
            AsyncMock(side_effect=lambda config: _load_coding_session(_coding_session(), config)),
        ),
    ):
        runtime = await manager.get("session-1")

    assert [entry.id for entry in await runtime.storage.read_all()] == [durable_entry.id]
    backend.get_entries.assert_awaited_once_with("session-1")
    await manager.aclose()


@pytest.mark.asyncio
async def test_startup_readiness_waits_for_auth_and_shared_mcp(tmp_path):
    backend = AsyncMock()
    auth_started = asyncio.Event()
    release_auth = asyncio.Event()
    mcp_started = asyncio.Event()
    release_mcp = asyncio.Event()

    async def prefetch():
        auth_started.set()
        await release_auth.wait()

    async def connect(**_kwargs):
        mcp_started.set()
        await release_mcp.wait()
        return _mcp_client()

    backend.auth.prefetch.side_effect = prefetch
    manager = SessionRuntimeManager(
        settings=_settings(tmp_path).model_copy(update={"startup_dependencies_enabled": True}),
        backend=backend,
        providers=Mock(),
    )

    with patch(
        "ms_tau_sdk.runtime.manager.MainSequenceMCPClient.connect",
        AsyncMock(side_effect=connect),
    ):
        start_task = asyncio.create_task(manager.start())
        await auth_started.wait()
        assert manager.snapshot()["startup_ready"] is False
        release_auth.set()
        await mcp_started.wait()
        assert manager.snapshot()["startup_ready"] is False
        release_mcp.set()
        await start_task

    assert manager.snapshot()["startup_ready"] is True
    await manager.aclose()


@pytest.mark.asyncio
async def test_turn_commit_blocks_done_but_snapshot_upload_does_not(tmp_path):
    class SettlingCodingSession:
        is_running = False

        async def prompt(self, _content):
            yield {"type": "text_delta", "delta": "ok"}
            yield {"type": "agent_settled"}

        def cancel(self):
            return None

    manager = SessionRuntimeManager(
        settings=_settings(tmp_path),
        backend=AsyncMock(),
        providers=Mock(),
    )
    commit_started = asyncio.Event()
    release_commit = asyncio.Event()
    snapshot_started = asyncio.Event()
    release_snapshot = asyncio.Event()

    async def commit_turn(**_kwargs):
        commit_started.set()
        await release_commit.wait()
        return TauTurnCommit(
            turn_uid=_kwargs["turn_uid"],
            next_sequence=0,
            committed_at=datetime.now(UTC),
        )

    async def upload_snapshot(_session_uid, request):
        snapshot_started.set()
        assert "capability_set_sha256" not in request.model_dump()
        await release_snapshot.wait()
        return TauResumeSnapshotUploadResponse(
            applied=True,
            replayed=False,
            base_sequence=request.base_sequence,
            last_committed_turn_uid=request.last_committed_turn_uid,
            snapshot_schema_version=request.snapshot_schema_version,
            tau_runtime_version=request.tau_runtime_version,
            runtime_config_sha256=request.runtime_config_sha256,
            payload_sha256=request.payload_sha256,
            canonical_size=1,
        )

    storage = SimpleNamespace(
        lease_token="lease",
        begin_turn=AsyncMock(),
        commit_turn=AsyncMock(side_effect=commit_turn),
        entries_at_sequence=AsyncMock(return_value=[]),
        flush=AsyncMock(),
        invalidate_lease=Mock(),
    )
    manager.backend.upload_tau_resume_snapshot.side_effect = upload_snapshot
    manager._runtimes["session-1"] = ActiveSessionRuntime(
        session_uid="session-1",
        holder_id=manager.holder_id,
        coding_session=SettlingCodingSession(),
        storage=storage,
        provider=object(),
        provider_name="test-provider",
        model="test-model",
        runtime_config_sha256="sha256:runtime",
    )
    received = []

    async def consume():
        async for event in manager.prompt("session-1", "hello"):
            received.append(event)

    consume_task = asyncio.create_task(consume())
    await commit_started.wait()
    assert [event.type for event in received] == [
        "lifecycle",
        "lifecycle",
        "text_delta",
        "agent_settled",
        "lifecycle",
    ]
    assert not consume_task.done()
    manager.backend.patch_runtime_activity.assert_not_awaited()

    release_commit.set()
    await consume_task
    assert received[-2].data["phase"] == "durable"
    assert received[-1].type == "persistence_settled"
    assert consume_task.done()
    assert not snapshot_started.is_set()

    assert manager.mark_response_delivered("session-1") is True
    await snapshot_started.wait()
    assert manager.mark_response_delivered("session-1") is False

    release_snapshot.set()
    manager._runtimes.clear()
    await manager.aclose()


@pytest.mark.asyncio
async def test_every_log_line_of_a_turn_names_the_agent_of_its_loaded_session(tmp_path):
    class SettlingCodingSession:
        is_running = False

        async def prompt(self, _content):
            yield {"type": "text_delta", "delta": "ok"}
            yield {"type": "agent_settled"}

        def cancel(self):
            return None

    backend = AsyncMock()
    manager = SessionRuntimeManager(settings=_settings(tmp_path), backend=backend, providers=Mock())
    manager._runtimes["session-1"] = ActiveSessionRuntime(
        session_uid="session-1",
        holder_id=manager.holder_id,
        coding_session=SettlingCodingSession(),
        storage=SimpleNamespace(
            lease_token="lease",
            begin_turn=AsyncMock(),
            commit_turn=AsyncMock(
                side_effect=lambda **kwargs: TauTurnCommit(
                    turn_uid=kwargs["turn_uid"],
                    next_sequence=0,
                    committed_at=datetime.now(UTC),
                )
            ),
            entries_at_sequence=AsyncMock(return_value=[]),
            flush=AsyncMock(),
            invalidate_lease=Mock(),
        ),
        provider=object(),
        provider_name="test-provider",
        model="test-model",
        agent_uid="agent-of-session-1",
        runtime_config_sha256="sha256:runtime",
    )

    with capture_logs(processors=[merge_contextvars]) as lines:
        async for _event in manager.prompt("session-1", "hello"):
            pass

    assert {"agent.run.accepted", "agent.run.started", "agent.turn.started"} <= {
        line["event"] for line in lines
    }
    assert {line.get("agent_uid") for line in lines} == {"agent-of-session-1"}
    backend.get_agent_card.assert_not_awaited()
    manager._runtimes.clear()
    await manager.aclose()


@pytest.mark.asyncio
async def test_a_turn_names_the_agent_the_platform_reports_before_its_session_loads(tmp_path):
    manager, backend, _providers = _manager_dependencies(tmp_path, [])
    backend.get_agent_card.return_value = AgentCardEnvelope(
        agent_session_uid="session-1",
        agent_uid="agent-of-session-1",
    )
    backend.bootstrap_tau_runtime.side_effect = BackendError("bootstrap failed")

    with capture_logs(processors=[merge_contextvars]) as lines, pytest.raises(BackendError):
        async for _event in manager.prompt("session-1", "hello"):
            pass

    assert {"agent.run.accepted", "runtime.session.load.started"} <= {
        line["event"] for line in lines
    }
    assert {line.get("agent_uid") for line in lines} == {"agent-of-session-1"}
    backend.get_agent_card.assert_awaited_once_with("session-1")
    await manager.aclose()


@pytest.mark.asyncio
async def test_a_local_turn_names_the_workspace_agent(tmp_path):
    settings = TauSDKSettings(
        _env_file=None,
        workspace=tmp_path,
        local_state_root=tmp_path / "state",
        backend_url="http://backend.test",
        auth_mode="jwt",
        local_mode=True,
        access_token="mainsequence-access-token",
        refresh_token="mainsequence-refresh-token",
        startup_dependencies_enabled=False,
    )
    services = Mock(spec=MainSequenceClient)
    services.auth = Mock()
    services.hydrate_local_provider_credential = AsyncMock(
        side_effect=BackendError("no credential")
    )
    manager = SessionRuntimeManager(
        settings=settings,
        backend=LocalDevelopmentBackend(settings, services),
        providers=Mock(),
    )

    with capture_logs(processors=[merge_contextvars]) as lines, pytest.raises(BackendError):
        async for _event in manager.prompt(settings.local_session_uid(None), "hello"):
            pass

    assert "agent.run.accepted" in {line["event"] for line in lines}
    assert {line.get("agent_uid") for line in lines} == {settings.local_agent_uid}
    await manager.aclose()


@pytest.mark.asyncio
async def test_eviction_keeps_a_replacement_runtime_registered_while_it_closed(tmp_path):
    manager, _backend, _providers = _manager_dependencies(tmp_path, [])
    replacement = ActiveSessionRuntime(
        session_uid="session-1",
        holder_id=manager.holder_id,
        coding_session=_coding_session(),
        storage=SimpleNamespace(lease_token="lease-2", flush=AsyncMock()),
        provider=SimpleNamespace(aclose=AsyncMock()),
    )
    closing = _coding_session()

    def replace_while_closing() -> None:
        manager._runtimes["session-1"] = replacement

    closing.aclose.side_effect = replace_while_closing
    manager._runtimes["session-1"] = ActiveSessionRuntime(
        session_uid="session-1",
        holder_id=manager.holder_id,
        coding_session=closing,
        storage=SimpleNamespace(lease_token="lease-1", flush=AsyncMock()),
        provider=SimpleNamespace(aclose=AsyncMock()),
    )

    await manager.evict("session-1")

    assert manager._runtimes["session-1"] is replacement
    manager._runtimes.clear()
    await manager.aclose()


@pytest.mark.asyncio
async def test_managed_chat_turns_stay_bound_to_their_request(tmp_path):
    manager, _backend, _providers = _manager_dependencies(tmp_path, [])

    with pytest.raises(LocalModeUnsupportedError):
        await manager.start_local_chat_turn("session-1", "hello")
    assert manager.live_turn("session-1") is None
    await manager.aclose()


@pytest.mark.asyncio
async def test_declared_applications_register_their_mcp_tools_in_a_hosted_session(tmp_path):
    from ms_tau_sdk.backend.models import MCPApplication

    bootstrap = _bootstrap("session-1").model_copy(
        update={
            "mcp_applications": [
                MCPApplication(
                    name="orders", resource_release_uid="6f2c7c52-2b41-4c4e-9c43-36d2e0a8f1aa"
                )
            ]
        }
    )
    manager, _backend, _providers = _manager_dependencies(tmp_path, [bootstrap])
    coding_session = _coding_session()

    with (
        patch(
            "ms_tau_sdk.runtime.manager.MainSequenceMCPClient.connect",
            AsyncMock(return_value=_mcp_client()),
        ),
        patch("ms_tau_sdk.runtime.manager.create_mainsequence_mcp_tools", return_value=[]),
        patch("ms_tau_sdk.runtime.manager.create_coding_tools", return_value=[]),
        patch(
            "ms_tau_sdk.runtime.manager.CodingSession.load",
            AsyncMock(side_effect=lambda config: _load_coding_session(coding_session, config)),
        ) as load_coding_session,
    ):
        await manager.get("session-1")
        await asyncio.sleep(0)

    assert [tool.name for tool in load_coding_session.await_args.args[0].tools] == [
        "orders__list_tools",
        "orders__call_tool",
        "orders__list_resources",
        "orders__read_resource",
        "task_request_input",
        "task_request_authorization",
    ]
    assert manager.snapshot()["local_mcp_applications"] is None
    await manager.aclose()


ALPACA_TOOLS = [
    "alpaca__list_tools",
    "alpaca__call_tool",
    "alpaca__list_resources",
    "alpaca__read_resource",
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("excluded", "expected"),
    [
        (True, ["read", *ALPACA_TOOLS, "task_request_input", "task_request_authorization"]),
        (
            False,
            [
                "read",
                "write",
                "edit",
                "bash",
                "mainsequence_test",
                *ALPACA_TOOLS,
                "task_request_input",
                "task_request_authorization",
            ],
        ),
    ],
    ids=["both_exclusions", "no_exclusion"],
)
async def test_local_mode_offers_the_tools_of_its_local_applications_only(
    tmp_path, excluded, expected
):
    from ms_tau_sdk.backend.models import MCPApplication
    from ms_tau_sdk.settings import LocalMCPApplication

    # Even a startup answer that names a release adds nothing in local mode (ADR 0032).
    bootstrap = _bootstrap("session-1").model_copy(
        update={
            "mcp_applications": [
                MCPApplication(
                    name="orders", resource_release_uid="6f2c7c52-2b41-4c4e-9c43-36d2e0a8f1aa"
                )
            ]
        }
    )
    manager, backend, _providers = _manager_dependencies(tmp_path, [bootstrap])
    backend.auth.prefetch = AsyncMock()
    manager.settings = manager.settings.model_copy(
        update={
            "local_mode": True,
            "exclude_base_tools": excluded,
            "exclude_mainsequence_mcp": excluded,
            "startup_dependencies_enabled": True,
            "local_mcp_applications": (
                LocalMCPApplication(name="alpaca", origin="http://127.0.0.1:8000"),
            ),
        }
    )
    mcp_tool = AgentTool(
        name="mainsequence_test",
        label="MCP Test",
        description="Main Sequence tool",
        parameters={"type": "object", "properties": {}},
        execute_fn=AsyncMock(),
    )
    coding_session = _coding_session()

    with (
        capture_logs() as logs,
        # Nothing is sent to a local application at startup or when a session loads.
        patch("ms_tau_sdk.tools.mcp_applications.MCPConnectionClient") as application_client,
        patch(
            "ms_tau_sdk.runtime.manager.MainSequenceMCPClient.connect",
            AsyncMock(return_value=_mcp_client()),
        ) as connect,
        patch("ms_tau_sdk.runtime.manager.create_mainsequence_mcp_tools", return_value=[mcp_tool]),
        patch(
            "ms_tau_sdk.runtime.manager.CodingSession.load",
            AsyncMock(side_effect=lambda config: _load_coding_session(coding_session, config)),
        ) as load_coding_session,
    ):
        await manager.start()
        await manager.get("session-1")

    assert [tool.name for tool in load_coding_session.await_args.args[0].tools] == expected
    assert connect.await_count == (0 if excluded else 1)
    application_client.assert_not_called()
    backend.resolve_release_runtime_access.assert_not_awaited()
    assert manager.snapshot()["startup_ready"] is True
    assert manager.snapshot()["local_mcp_applications"] == ["alpaca"]
    warnings = [log for log in logs if log["event"] == "local.mcp_applications.token_sent"]
    assert len(warnings) == 1
    assert warnings[0]["log_level"] == "warning"
    assert "your Main Sequence access token" in warnings[0]["message"]
    assert "alpaca at http://127.0.0.1:8000" in warnings[0]["message"]
    assert warnings[0]["applications"] == ["alpaca"]
    await manager.aclose()


@pytest.mark.asyncio
async def test_local_mode_without_local_applications_warns_of_nothing(tmp_path):
    manager, _backend, _providers = _manager_dependencies(tmp_path, [])
    manager.settings = manager.settings.model_copy(update={"local_mode": True})

    with capture_logs() as logs:
        await manager.start()

    assert manager.snapshot()["local_mcp_applications"] == []
    assert "local.mcp_applications.token_sent" not in [log["event"] for log in logs]
    await manager.aclose()


class _UnansweredCodingSession:
    """A Tau session whose turn never answers, so only a time limit ends it."""

    is_running = False

    def __init__(self) -> None:
        self.cancelled = 0

    async def prompt(self, _content):
        await asyncio.Event().wait()
        yield {"type": "agent_settled"}

    def cancel(self) -> None:
        self.cancelled += 1


def _manager_running(tmp_path, coding_session) -> SessionRuntimeManager:
    manager = SessionRuntimeManager(
        settings=_settings(tmp_path), backend=AsyncMock(), providers=Mock()
    )
    manager._runtimes["session-1"] = ActiveSessionRuntime(
        session_uid="session-1",
        holder_id=manager.holder_id,
        coding_session=coding_session,
        storage=SimpleNamespace(lease_token="lease", begin_turn=AsyncMock()),
        provider=object(),
        agent_uid="agent-1",
    )
    return manager


@pytest.mark.asyncio
async def test_a_turn_ends_at_the_deadline_of_the_request_that_waits_for_it(tmp_path):
    coding_session = _UnansweredCodingSession()
    manager = _manager_running(tmp_path, coding_session)
    # The turn's own limit, MAINSEQUENCE_TAU_TURN_TIMEOUT_SECONDS, is 900 seconds.
    deadline = asyncio.get_running_loop().time() + 0.1

    with capture_logs() as lines, pytest.raises(TimeoutError):
        async for _event in manager.prompt("session-1", "hello", deadline=deadline):
            pass

    assert coding_session.cancelled == 1
    assert [line["terminal_status"] for line in lines if line["event"] == "agent.turn.failed"] == [
        "timed_out"
    ]
    manager._runtimes.clear()
    await manager.aclose()


@pytest.mark.asyncio
async def test_a_turn_ended_together_with_its_request_still_reports_its_time_limit(tmp_path):
    coding_session = _UnansweredCodingSession()
    manager = _manager_running(tmp_path, coding_session)
    deadline = asyncio.get_running_loop().time() + 0.1

    # The request's own timer for the same deadline cancels the turn in the same step.
    with capture_logs() as lines, pytest.raises(TimeoutError):
        async with asyncio.timeout_at(deadline):
            async for _event in manager.prompt("session-1", "hello", deadline=deadline):
                pass

    assert coding_session.cancelled == 1
    assert [line["terminal_status"] for line in lines if line["event"] == "agent.turn.failed"] == [
        "timed_out"
    ]
    manager._runtimes.clear()
    await manager.aclose()


# Custom provider credential hydrate endpoints (ADR 0027, amended 2026-11-10)

HYDRATE_RELEASE_UID = "7d1c2f4e-0b6a-4f0e-9a51-3c2d8e9b1a77"
BOOTSTRAP_SECRET = "sk-bootstrap-credential-never-used"


def _release_manager(tmp_path, bootstrap):
    manager, backend, providers = _manager_dependencies(tmp_path, [bootstrap])
    manager.settings = TauSDKSettings(
        _env_file=None,
        runtime_credential_id="credential-id",
        workspace=tmp_path,
        startup_dependencies_enabled=False,
        provider_credential_hydrate_release_uid=HYDRATE_RELEASE_UID,
    )
    return manager, backend, providers


def _bound_bootstrap(session_uid):
    """A bootstrap the platform backend binds to the session owner's platform credential."""

    bootstrap = _bootstrap(session_uid)
    return bootstrap.model_copy(
        update={
            "session": bootstrap.session.model_copy(
                update={"model_provider_credential_uid": "platform-credential"}
            ),
            "provider_credentials": {
                "test-provider": {
                    "uid": "platform-credential",
                    "credential_kind": "api_key",
                    "credential": {"type": "api_key", "api_key": BOOTSTRAP_SECRET},
                }
            },
        }
    )


def _release_evidence(control):
    from ms_tau_sdk.backend.models import ProviderExecutionEvidence

    return ProviderExecutionEvidence(
        credential=ProviderCredential(
            provider="test-provider",
            model_provider_credential_uid="release-credential",
            api_key="release-secret",
        ),
        provider_control=control,
    )


def _load_patches(coding_session):
    return (
        patch(
            "ms_tau_sdk.runtime.manager.MainSequenceMCPClient.connect",
            AsyncMock(return_value=_mcp_client()),
        ),
        patch("ms_tau_sdk.runtime.manager.create_mainsequence_mcp_tools", return_value=[]),
        patch("ms_tau_sdk.runtime.manager.create_coding_tools", return_value=[]),
        patch(
            "ms_tau_sdk.runtime.manager.CodingSession.load",
            AsyncMock(side_effect=lambda config: _load_coding_session(coding_session, config)),
        ),
    )


@pytest.mark.asyncio
async def test_a_hosted_session_runs_on_the_release_credential_never_the_bootstraps(tmp_path):
    bootstrap = _bound_bootstrap("session-1")
    manager, backend, providers = _release_manager(tmp_path, bootstrap)
    backend.hydrate_provider_credential.return_value = _release_evidence(bootstrap.provider_control)
    connect, mcp_tools, coding_tools, load = _load_patches(_coding_session())

    with capture_logs() as lines, connect, mcp_tools, coding_tools, load:
        await manager.get("session-1")

    backend.provider_credential_from_hydration.assert_not_called()
    backend.hydrate_provider_credential.assert_awaited_once_with(
        "test-provider",
        model="test-model",
        session_uid="session-1",
        holder_id=manager.holder_id,
    )
    [call] = providers.for_session_credential.call_args_list
    session = call.args[0]
    evidence = call.kwargs["evidence"]
    # The platform binding names a credential the session does not run on.
    assert session.uid == "session-1"
    assert session.model_provider_credential_uid is None
    assert evidence.credential.model_provider_credential_uid == "release-credential"
    assert evidence.provider_control == bootstrap.provider_control
    assert BOOTSTRAP_SECRET not in str(lines)
    [loaded] = [line for line in lines if line["event"] == "runtime.session.load.completed"]
    assert loaded["provider_credential_source"] == "release"
    manager._runtimes.clear()
    await manager.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "control",
    [
        {"provider": "other-provider"},
        {"model": {"model": "other-model"}},
        {"model": {"input": ["text", "image"]}},
    ],
)
async def test_a_release_answer_for_another_projection_fails_the_load(tmp_path, control):
    bootstrap = _bound_bootstrap("session-1")
    manager, backend, providers = _release_manager(tmp_path, bootstrap)
    projected = bootstrap.provider_control.model_dump()
    projected.update({key: value for key, value in control.items() if key != "model"})
    projected["model"].update(control.get("model", {}))
    backend.hydrate_provider_credential.return_value = _release_evidence(
        ProviderControl.model_validate(projected)
    )
    connect, mcp_tools, coding_tools, load = _load_patches(_coding_session())

    with connect, mcp_tools, coding_tools, load, pytest.raises(BackendConflictError):
        await manager.get("session-1")

    providers.for_session_credential.assert_not_called()
    backend.release_runtime_lease.assert_awaited_once()
    await manager.aclose()


@pytest.mark.asyncio
async def test_a_hosted_release_hydration_failure_fails_the_load_without_a_value(tmp_path):
    manager, backend, providers = _release_manager(tmp_path, _bound_bootstrap("session-1"))
    backend.hydrate_provider_credential.side_effect = BackendConflictError(
        "The provider credential hydrate release refused the hydration",
        status_code=409,
        detail={"error_code": "model_provider_credential_unavailable"},
    )
    connect, mcp_tools, coding_tools, load = _load_patches(_coding_session())

    with connect, mcp_tools, coding_tools, load, pytest.raises(BackendConflictError):
        await manager.get("session-1")

    providers.for_session_credential.assert_not_called()
    backend.provider_credential_from_hydration.assert_not_called()
    backend.release_runtime_lease.assert_awaited_once()
    await manager.aclose()


def _local_endpoint_settings(tmp_path, **endpoint):
    return TauSDKSettings(
        _env_file=None,
        workspace=tmp_path,
        local_state_root=tmp_path / "state",
        backend_url="http://backend.test",
        auth_mode="jwt",
        local_mode=True,
        access_token="mainsequence-access-token",
        refresh_token="mainsequence-refresh-token",
        local_provider="openai",
        local_model="gpt-5.4",
        exclude_mainsequence_mcp=True,
        **endpoint,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("endpoint", "source"),
    [
        ({"local_provider_credential_hydrate_url": "http://127.0.0.1:8611"}, "local_address"),
        ({"provider_credential_hydrate_release_uid": HYDRATE_RELEASE_UID}, "release"),
    ],
)
async def test_local_readiness_is_ready_without_a_provider_credential(tmp_path, endpoint, source):
    settings = _local_endpoint_settings(tmp_path, **endpoint)
    services = Mock(spec=MainSequenceClient)
    services.auth = Mock(prefetch=AsyncMock())
    services.hydrate_local_provider_credential = AsyncMock()
    services.aclose = AsyncMock()
    manager = SessionRuntimeManager(
        settings=settings,
        backend=LocalDevelopmentBackend(settings, services),
        providers=Mock(),
    )

    await manager.start()
    snapshot = manager.snapshot()

    services.hydrate_local_provider_credential.assert_not_awaited()
    assert manager.deployment_ready
    assert snapshot["startup_ready"] is True
    assert snapshot["provider_control_ready"] is None
    assert snapshot["provider_credential_source"] == source
    await manager.aclose()


@pytest.mark.asyncio
async def test_local_readiness_without_an_endpoint_still_proves_provider_control(tmp_path):
    from ms_tau_sdk.backend.models import ProviderExecutionEvidence

    settings = _local_endpoint_settings(tmp_path)
    services = Mock(spec=MainSequenceClient)
    services.auth = Mock(prefetch=AsyncMock())
    services.hydrate_local_provider_credential = AsyncMock(
        return_value=ProviderExecutionEvidence(
            credential=ProviderCredential(provider="openai", api_key="secret"),
            provider_control=ProviderControl(
                schema_version=1,
                catalog_digest=f"sha256:{'0' * 64}",
                provider="openai",
                model={
                    "model": "gpt-5.4",
                    "api": "openai-responses",
                    "input": ["text"],
                    "reasoning": False,
                    "thinking_levels": [],
                },
            ),
        )
    )
    services.aclose = AsyncMock()
    manager = SessionRuntimeManager(
        settings=settings,
        backend=LocalDevelopmentBackend(settings, services),
        providers=Mock(),
    )

    await manager.start()
    snapshot = manager.snapshot()

    services.hydrate_local_provider_credential.assert_awaited_once()
    assert "agent_session_uid" not in services.hydrate_local_provider_credential.await_args.kwargs
    assert snapshot["provider_control_ready"] is True
    assert snapshot["provider_credential_source"] == "mainsequence"
    await manager.aclose()
