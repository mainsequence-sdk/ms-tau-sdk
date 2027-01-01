"""The Agent lifecycle lines follow their published contract, docs/reference/agent-telemetry.md.

The reference is the contract: these tests read its field tables and its example files, and hold the
lines of real turns to both. A turn here is the application's own: a request to the real app, its
session runtime and Tau's own loop and session, with a scripted model provider and a stand-in for
the platform's client.

To record the examples again after an addition, run this file with ``UPDATE_TELEMETRY_EXAMPLES=1``.
A change that the reference says needs a new version gets a new version and a new directory instead.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
import structlog
from mcp import types as mcp_types
from tau_agent.events import (
    MessageEndEvent,
    MessageStartEvent,
    ToolExecutionEndEvent,
    ToolExecutionStartEvent,
)
from tau_agent.messages import AssistantMessage, TextContent, ToolCall, Usage, UserMessage
from tau_agent.provider_events import (
    AssistantDoneEvent,
    AssistantErrorEvent,
    AssistantStartEvent,
    TextDeltaEvent,
    ToolCallEndEvent,
    ToolCallStartEvent,
)
from tau_agent.session import MessageEntry
from tau_agent.tools import AgentToolResult

from ms_tau_sdk.app import create_app
from ms_tau_sdk.application import ApplicationServices
from ms_tau_sdk.backend.models import (
    AgentSession,
    AgentTask,
    AgentTaskDispatch,
    AgentTaskExecutionAttempt,
    ProviderControl,
    ProviderCredential,
    RuntimeLease,
    RuntimeState,
    SessionEntryBatchAppendRequest,
    SessionEntryBatchAppendResponse,
    SessionEntryList,
    SessionEntryRecord,
    TauRuntimeBootstrap,
    TauTurnCommit,
)
from ms_tau_sdk.logging import (
    AGENT_EVENT_SCHEMA_VERSION,
    AGENT_LIFECYCLE_EVENTS,
    configure_logging,
)
from ms_tau_sdk.protocols.caller_context import outbound_headers
from ms_tau_sdk.providers.factory import ProviderFactory, ProviderRuntime
from ms_tau_sdk.runtime.events import translate_tau_event
from ms_tau_sdk.runtime.manager import RUNTIME_CAPABILITIES, SessionRuntimeManager
from ms_tau_sdk.runtime.observability import TauTurnObserver
from ms_tau_sdk.sessions.storage import SESSION_ENTRY_ADAPTER
from ms_tau_sdk.settings import TauSDKSettings

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = ROOT / "docs/reference/agent-telemetry.md"
EXAMPLES = ROOT / f"docs/reference/agent-telemetry/v{AGENT_EVENT_SCHEMA_VERSION}"
UPDATE = os.getenv("UPDATE_TELEMETRY_EXAMPLES") == "1"

MODEL = "gpt-5.4"
SEND = "mainsequence__a2a_send_message"
SESSION_UID = "5e551011-0000-4000-8000-000000000001"
AGENT_UID = "a9e27000-0000-4000-8000-000000000001"
USER_UID = "05e20000-0000-4000-8000-000000000001"
TASK_UID = "7a5c0000-0000-4000-8000-000000000001"
DISPATCH_UID = "d15bac00-0000-4000-8000-000000000001"
TARGET_AGENT_UID = "a9e27000-0000-4000-8000-000000000002"
TARGET_SESSION_UID = "5e551011-0000-4000-8000-000000000002"
TARGET_TASK_UID = "7a5c0000-0000-4000-8000-000000000002"
DISPATCH_TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
CALLER = {"X-Caller-Kind": "user", "X-User-UID": USER_UID, "X-Username": "someone"}

# Content that passes through a turn and must reach no lifecycle line.
PROMPT = "PRIVATE-PROMPT what changed since yesterday?"
REPLY = "PRIVATE-REPLY nothing changed."
FILE_TEXT = "PRIVATE-FILE-TEXT"
FILE_NAME = "PRIVATE-FILE-NAME.txt"
TOOL_ERROR = "PRIVATE-TOOL-ERROR"
SENT = "PRIVATE-SENT-MESSAGE"
ANSWER = "PRIVATE-ANSWER"
MODEL_ERROR = "PRIVATE-MODEL-ERROR context length exceeded"
PRIVATE = "PRIVATE-"


# --- The published contract ---------------------------------------------------------------------


@dataclass(frozen=True)
class Field:
    name: str
    json_type: str
    nullable: bool
    on: frozenset[str]
    optional: bool
    use: str

    def is_on(self, event: str) -> bool:
        family, suffix = event.removeprefix("agent.").split(".")
        terminal = suffix in {"completed", "failed", "cancelled"}
        return bool(
            {"all", suffix, f"{family}.{suffix}", *(["terminal"] if terminal else [])} & self.on
        )

    def accepts(self, value: object) -> bool:
        if value is None:
            return self.nullable
        if isinstance(value, bool):
            return self.json_type == "boolean"
        expected: dict[str, type | tuple[type, ...]] = {
            "string": str,
            "integer": int,
            "number": (int, float),
            "object": dict,
        }
        return isinstance(value, expected.get(self.json_type, ()))


FAMILY_SECTIONS = {
    "run": "Runs and turns",
    "turn": "Runs and turns",
    "model": "Model calls",
    "tool": "Tool calls",
    "handoff": "Handoffs",
}


def _table(section: str) -> list[list[str]]:
    """The rows of the first table under a heading of the reference."""

    text = REFERENCE.read_text(encoding="utf-8")
    [body] = re.findall(rf"^#+ {re.escape(section)}\n(.*?)(?=^#+ |\Z)", text, re.M | re.S)
    lines = [line for line in body.splitlines() if line.startswith("|")]
    return [[cell.strip() for cell in line.strip("|").split("|")] for line in lines[2:]]


def _fields(section: str) -> list[Field]:
    fields = []
    for name, json_type, on, use, _meaning in _table(section):
        placement = {part.strip() for part in on.split(",")}
        fields.append(
            Field(
                name=name.strip("`"),
                json_type=json_type.removesuffix(" or null"),
                nullable=json_type.endswith(" or null"),
                on=frozenset(placement - {"optional"}),
                optional="optional" in placement,
                use=use,
            )
        )
    return fields


def _published(event: str) -> tuple[dict[str, Field], dict[str, Field]]:
    """The fields the reference gives an event: those of the event, and the context's."""

    family = event.split(".")[1]
    own = [*_fields("Every lifecycle line"), *_fields(FAMILY_SECTIONS[family])]
    context = _fields("Context of the request or Task")
    return (
        {field.name: field for field in own if field.is_on(event)},
        {field.name: field for field in context},
    )


def _assert_follows_the_reference(line: dict[str, Any], *, in_a_turn: bool = True) -> None:
    event = line["event"]
    own, context = _published(event)
    if not in_a_turn:
        # An observer that is run alone has no request, session or turn around it.
        every = {field.name for field in _fields("Every lifecycle line")}
        own = {
            name: field
            for name, field in own.items()
            if name not in every or name in line or not name.endswith("_uid")
        }
    missing = [name for name, field in own.items() if not field.optional and name not in line]
    assert missing == [], f"{event} lacks {missing}"
    undocumented = [name for name in line if name not in own and name not in context]
    assert undocumented == [], f"{event} carries fields the reference does not have"
    for name, value in line.items():
        field = own.get(name) or context[name]
        assert field.accepts(value), f"{event} {name}={value!r} is not a {field.json_type}"


def _lifecycle_lines(output: str) -> list[dict[str, Any]]:
    lines = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    return [line for line in lines if line["event"].startswith("agent.")]


# --- Real turns ---------------------------------------------------------------------------------

type Reply = AssistantMessage | str
UNTIL_STOPPED = "until stopped"


class ScriptedProvider:
    """A model provider that streams the scripted replies, one for each request it gets."""

    def __init__(self, replies: Iterable[Reply]) -> None:
        self.replies = list(replies)
        self.requests = 0
        self.replying = asyncio.Event()

    async def aclose(self) -> None:
        return None

    def stream_response(self, **options: Any) -> AsyncIterator[Any]:
        return self._stream(self.replies.pop(0), options.get("signal"))

    async def _stream(self, reply: Reply, signal: Any) -> AsyncIterator[Any]:
        self.requests += 1
        await asyncio.sleep(0.02)
        if isinstance(reply, str):
            yield AssistantStartEvent(partial=AssistantMessage(model=MODEL))
            self.replying.set()
            # Tau's cancellation token can only be asked.
            while signal is None or not signal.is_cancelled():  # noqa: ASYNC110
                await asyncio.sleep(0.005)
            yield AssistantErrorEvent(
                reason="aborted",
                error=AssistantMessage(model=MODEL, stop_reason="aborted", error_message="stopped"),
            )
            return
        if reply.stop_reason == "error":
            yield AssistantErrorEvent(reason="error", error=reply)
            return
        yield AssistantStartEvent(partial=AssistantMessage(model=MODEL))
        await asyncio.sleep(0.01)
        if reply.tool_calls:
            yield ToolCallStartEvent(content_index=0, partial=reply)
            yield ToolCallEndEvent(content_index=0, tool_call=reply.tool_calls[0], partial=reply)
        else:
            yield TextDeltaEvent(content_index=0, delta=REPLY, partial=reply)
        yield AssistantDoneEvent(reason=reply.stop_reason, message=reply)


def _says(usage: Usage) -> AssistantMessage:
    return AssistantMessage(model=MODEL, stop_reason="stop", content=REPLY, usage=usage)


def _calls(call_id: str, tool: str, arguments: dict[str, Any], usage: Usage) -> AssistantMessage:
    return AssistantMessage(
        model=MODEL,
        stop_reason="toolUse",
        usage=usage,
        content=[ToolCall(id=call_id, name=tool, arguments=arguments)],
    )


def _long_history() -> SessionEntryList:
    """More than Tau keeps when it compacts, and less than it compacts without being asked to."""

    text = "word " * 8000
    records: list[SessionEntryRecord] = []
    parent_id: str | None = None
    for sequence in range(6):
        message = (
            UserMessage(content=text)
            if sequence % 2 == 0
            else AssistantMessage(model=MODEL, stop_reason="stop", content=text)
        )
        entry = MessageEntry(parent_id=parent_id, message=message)
        parent_id = entry.id
        records.append(
            SessionEntryRecord(
                sequence=sequence,
                entry_type="message",
                entry_json=SESSION_ENTRY_ADAPTER.dump_python(entry, mode="json", exclude_none=True),
                idempotency_key=entry.id,
            )
        )
    return SessionEntryList(entries=records, next_sequence=len(records))


class Platform:
    """The platform's side of a hosted session and its Task, as answers of the runtime's client."""

    def __init__(self, settings: TauSDKSettings, history: SessionEntryList) -> None:
        self.state = RuntimeState(
            harness="tau",
            harness_protocol="tau-session-v1",
            harness_version="1",
            runtime_activity="working",
            activity_revision=1,
            activity_sequence=0,
            runtime_capabilities=RUNTIME_CAPABILITIES,
        )
        self.control = ProviderControl(
            schema_version=1,
            catalog_digest=f"sha256:{'0' * 64}",
            provider="openai",
            model={
                "model": MODEL,
                "api": "openai-responses",
                "input": ["text"],
                "reasoning": False,
                "thinking_levels": [],
            },
        )
        self.credential = ProviderCredential(provider="openai", api_key="PRIVATE-KEY")
        self.settled = asyncio.Event()
        self.attempt_turn_uid: str | None = None
        client = AsyncMock()
        client.auth = Mock()
        client.settings = settings
        client.bootstrap_tau_runtime.side_effect = lambda *_args, **_options: TauRuntimeBootstrap(
            session=AgentSession(
                uid=SESSION_UID,
                agent_uid=AGENT_UID,
                harness="tau",
                harness_protocol="tau-session-v1",
                harness_version="1",
                active_provider="openai",
                active_model=MODEL,
                runtime_config_sha256="sha256:runtime",
            ),
            lease=RuntimeLease(
                lease_token="PRIVATE-LEASE",
                holder_id="holder",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            ),
            runtime_state=self.state,
            history=history,
            resume_snapshot=None,
            provider_credentials={},
            provider_control=self.control,
            runtime_capabilities=RUNTIME_CAPABILITIES,
        )
        client.provider_credential_from_hydration = Mock(return_value=self.credential)
        client.patch_runtime_activity.return_value = self.state
        client.get_agent_card.return_value = SimpleNamespace(agent_uid=AGENT_UID)
        client.append_entries.side_effect = self._append_entries
        client.request_runtime_cancel.return_value = SimpleNamespace(
            cancel_state="requested", working=True
        )
        client.get_task.side_effect = self._task
        client.list_task_dispatches.return_value = [
            AgentTaskDispatch(uid=DISPATCH_UID, state="pending")
        ]
        attempt = AgentTaskExecutionAttempt(
            uid="attempt-1", dispatch_uid=DISPATCH_UID, attempt_number=1, state="claimed"
        )
        client.claim_task_dispatch.return_value = attempt
        client.start_task_attempt.side_effect = self._start_attempt(attempt)
        client.settle_task_attempt.side_effect = self._settle
        client.create_task_output.return_value = {"uid": "output-1", "revision": 1}
        client.append_task_output.return_value = {"uid": "output-1", "revision": 2}
        client.finalize_task_output.return_value = {"uid": "output-1", "revision": 2}
        self.client = client

    async def _append_entries(
        self, _session_uid: str, request: SessionEntryBatchAppendRequest
    ) -> SessionEntryBatchAppendResponse:
        records = [
            SessionEntryRecord(
                sequence=request.expected_sequence + offset,
                entry_type=item.entry["type"],
                entry_json=item.entry,
                idempotency_key=item.idempotency_key,
            )
            for offset, item in enumerate(request.entries)
        ]
        next_sequence = request.expected_sequence + len(records)
        committed = request.turn is not None and request.turn.phase == "committed"
        return SessionEntryBatchAppendResponse(
            entries=records,
            next_sequence=next_sequence,
            created_count=len(records),
            replayed=False,
            turn_commit=TauTurnCommit(
                turn_uid=request.turn.turn_uid,
                next_sequence=next_sequence,
                committed_at=datetime.now(UTC),
            )
            if committed and request.turn is not None
            else None,
            runtime_state=self.state,
        )

    async def _task(self, _task_uid: str) -> AgentTask:
        return AgentTask(
            uid=TASK_UID,
            task_id="task-1",
            context_id=SESSION_UID,
            agent_session_uid=SESSION_UID,
            agent_uid=AGENT_UID,
            status="completed" if self.settled.is_set() else "submitted",
            cancellation_requested=False,
            dispatch_uid=DISPATCH_UID,
            latest_message={
                "messageId": "message-1",
                "role": "ROLE_REQUESTER",
                "parts": [{"text": PROMPT}],
            },
            metadata={
                "execution": {
                    "output_contract": {"mode": "none", "schema": None, "repair_attempts": 3},
                    "provenance": {"channel": "a2a", "origin": "agent"},
                }
            },
        )

    def _start_attempt(self, attempt: AgentTaskExecutionAttempt) -> Callable[..., Awaitable[Any]]:
        async def start(_task_uid: str, *, turn_uid: str, **_options: Any) -> Any:
            self.attempt_turn_uid = turn_uid
            return attempt.model_copy(update={"state": "running"})

        return start

    async def _settle(self, *_args: Any, **_options: Any) -> None:
        self.settled.set()


@dataclass
class HostedRuntime:
    http: Any
    manager: SessionRuntimeManager
    platform: Platform
    provider: ScriptedProvider
    # The span each platform MCP call named as its parent, in order.
    mcp_parents: list[str]
    sessions: list[Any] = field(default_factory=list)

    async def chat(self) -> None:
        response = await self.http.post(
            "/api/chat", json={"sessionUid": SESSION_UID, "message": PROMPT}, headers=CALLER
        )
        assert response.status_code == 200

    async def model_is_replying(self) -> None:
        async with asyncio.timeout(5):
            await self.provider.replying.wait()


async def _finished_chat(runtime: HostedRuntime) -> None:
    await runtime.chat()


async def _stopped_chat(runtime: HostedRuntime) -> None:
    chat = asyncio.create_task(runtime.chat())
    await runtime.model_is_replying()
    response = await runtime.http.post(
        "/api/chat/session/cancel", json={"sessionUid": SESSION_UID}, headers=CALLER
    )
    assert response.status_code == 200
    await chat


async def _dispatched_task(runtime: HostedRuntime) -> None:
    response = await runtime.http.post(
        "/internal/a2a/task-dispatch",
        json={"task_uid": TASK_UID, "dispatch_uid": DISPATCH_UID},
        headers={"traceparent": f"00-{DISPATCH_TRACE_ID}-00f067aa0ba902b7-01"},
    )
    assert response.json()["scheduled"] is True
    async with asyncio.timeout(5):
        await runtime.platform.settled.wait()


type Answer = mcp_types.CallToolResult | Exception | str


def _refused_by_the_tool(text: str = TOOL_ERROR) -> mcp_types.CallToolResult:
    return mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text=text)], is_error=True
    )


def _send(call_id: str, **arguments: str) -> AssistantMessage:
    return _calls(
        call_id, SEND, {"message": SENT, **arguments}, Usage(input=900, output=40, total_tokens=940)
    )


def _sent(**fields: str) -> mcp_types.CallToolResult:
    """The platform's answer to a send the other Agent took."""

    return mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text=ANSWER)],
        structured_content={
            "agent_uid": TARGET_AGENT_UID,
            "agent_session_uid": TARGET_SESSION_UID,
            "message_id": "message-1",
            "message": ANSWER,
            **fields,
        },
        is_error=False,
    )


def _not_sent(code: str, *, session_uid: str | None, agent_uid: str = TARGET_AGENT_UID) -> Answer:
    """The platform's answer to a send that failed: an MCP error result, which Tau does not mark."""

    return mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text=TOOL_ERROR)],
        structured_content={
            "status_code": 502,
            "body": {
                "code": code,
                "detail": TOOL_ERROR,
                "agent_uid": agent_uid,
                "agent_session_uid": session_uid,
                "message_id": "message-1",
                "correlation_id": "correlation-1",
            },
        },
        is_error=True,
    )


@dataclass(frozen=True)
class Scenario:
    replies: Callable[[], list[Reply]]
    drive: Callable[[HostedRuntime], Awaitable[None]] = _finished_chat
    history: Callable[[], SessionEntryList] = lambda: SessionEntryList(entries=[], next_sequence=0)
    # What the platform's MCP tools answer, one for each call.
    answers: Callable[[], list[Answer]] = list


SCENARIOS = {
    "direct-chat": Scenario(
        lambda: [_says(Usage(input=1200, output=60, reasoning=20, total_tokens=1260))]
    ),
    "dispatched-task": Scenario(
        lambda: [_says(Usage(input=900, output=45, total_tokens=945))], drive=_dispatched_task
    ),
    "multiple-model-calls": Scenario(
        lambda: [
            _calls(
                "call_1",
                "read",
                {"path": FILE_NAME},
                Usage(input=1200, output=60, cache_write=800, total_tokens=2060),
            ),
            _calls(
                "call_2",
                "read",
                {"path": FILE_NAME},
                Usage(input=150, output=40, cache_read=2000, total_tokens=2190),
            ),
            _says(Usage(input=90, output=220, cache_read=2150, total_tokens=2460)),
        ]
    ),
    "model-retry": Scenario(
        lambda: [
            AssistantMessage(model=MODEL, stop_reason="error", error_message=MODEL_ERROR),
            # Tau's own request to compact the history, which is no model call of the turn.
            _says(Usage(input=30000, output=700, total_tokens=30700)),
            _says(Usage(input=21000, output=80, total_tokens=21080)),
        ],
        history=_long_history,
    ),
    "failed-tool": Scenario(
        lambda: [
            _calls(
                "call_1",
                "read",
                {"path": "missing-" + FILE_NAME},
                Usage(input=1200, output=30, total_tokens=1230),
            ),
            _calls(
                "call_2",
                "mainsequence__report_read",
                {},
                Usage(input=1300, output=30, total_tokens=1330),
            ),
            _says(Usage(input=1400, output=50, total_tokens=1450)),
        ],
        answers=lambda: [_refused_by_the_tool()],
    ),
    "handoff": Scenario(
        lambda: [
            _send(
                "call_1",
                agent_uid=TARGET_AGENT_UID,
                handle_unique_id="review",
                response_kind="message",
            ),
            _send(
                "call_2",
                agent_uid=TARGET_AGENT_UID,
                agent_session_uid=TARGET_SESSION_UID,
                response_kind="task",
                completion_policy="poll",
            ),
            _says(Usage(input=1400, output=50, total_tokens=1450)),
        ],
        answers=lambda: [
            _sent(response_kind="message"),
            _sent(response_kind="task", task_uid=TARGET_TASK_UID),
        ],
    ),
    "failed-handoff": Scenario(
        lambda: [
            _send(
                "call_1",
                agent_uid=TARGET_AGENT_UID,
                handle_unique_id="review",
                response_kind="message",
            ),
            _send(
                "call_2",
                agent_uid=TARGET_AGENT_UID,
                handle_unique_id="review",
                response_kind="message",
            ),
            _says(Usage(input=1400, output=50, total_tokens=1450)),
        ],
        answers=lambda: [
            _not_sent("a2a_response_kind_unsupported", session_uid=None),
            _not_sent("a2a_transport_outcome_ambiguous", session_uid=TARGET_SESSION_UID),
        ],
    ),
    "cancellation": Scenario(lambda: [UNTIL_STOPPED], drive=_stopped_chat),
}


type RunScenario = Callable[..., Awaitable[tuple[list[dict[str, Any]], HostedRuntime]]]


@pytest.fixture
def run_scenario(
    asgi_client: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
    test_settings: TauSDKSettings,
    capsys: pytest.CaptureFixture[str],
) -> RunScenario:
    async def run(
        scenario: Scenario, **settings_update: Any
    ) -> tuple[list[dict[str, Any]], HostedRuntime]:
        settings = test_settings.model_copy(update=settings_update)
        (settings.workspace / FILE_NAME).write_text(FILE_TEXT, encoding="utf-8")
        platform = Platform(settings, scenario.history())
        provider = ScriptedProvider(scenario.replies())
        providers = Mock(spec=ProviderFactory)
        providers.for_session_credential.return_value = ProviderRuntime(
            name="openai",
            model=MODEL,
            thinking_level="off",
            provider=provider,  # type: ignore[arg-type]
            credential=platform.credential,
            provider_control=platform.control,
        )
        manager = SessionRuntimeManager(
            settings=settings, backend=platform.client, providers=providers
        )
        answers = scenario.answers()
        mcp_parents: list[str] = []

        async def call_tool(*_arguments: Any, **_options: Any) -> mcp_types.CallToolResult:
            mcp_parents.append(outbound_headers()["traceparent"].split("-")[2])
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            if isinstance(answer, str):
                await asyncio.Event().wait()
            return answer

        mcp = SimpleNamespace(
            tools=tuple(
                mcp_types.Tool(name=tool, input_schema={"type": "object", "properties": {}})
                for tool in ("report.read", "a2a.send_message")
            ),
            resources=(),
            aclose=AsyncMock(),
            call_tool=call_tool,
        )
        monkeypatch.setattr(
            "ms_tau_sdk.runtime.manager.MainSequenceMCPClient.connect", AsyncMock(return_value=mcp)
        )
        services = ApplicationServices(
            settings=settings,
            auth=platform.client.auth,
            backend=platform.client,
            providers=providers,
            runtime=manager,
        )
        app = create_app(settings, services_factory=lambda _settings: services)
        async with asgi_client(app, lifespan=True) as http:
            runtime = HostedRuntime(http, manager, platform, provider, mcp_parents)
            await scenario.drive(runtime)
            runtime.sessions = list(manager._runtimes.values())
        return _lifecycle_lines(capsys.readouterr().out), runtime

    return run


# --- The lines of real turns follow the reference and its examples ------------------------------

# Values that name one thing: another run has others, which relate to each other the same way.
IDS = {
    "event_id",
    "request_id",
    "origin_request_id",
    "trace_id",
    "span_id",
    "parent_span_id",
    "agent_run_uid",
    "turn_uid",
    "model_call_uid",
    "handoff_uid",
    "runtime_instance_uid",
}
# Measurements and facts of the process: another run has others of the same type.
MEASURED = {
    "timestamp",
    "sdk_version",
    "cold_start",
    "active_requests_at_start",
    "result_size_bytes",
}


def _is_measured(name: str) -> bool:
    return name in MEASURED or name.endswith("_ms")


@pytest.mark.parametrize("name", SCENARIOS)
async def test_a_real_turn_follows_the_reference_and_its_published_example(
    name: str, run_scenario: RunScenario
) -> None:
    lines, _runtime = await run_scenario(SCENARIOS[name])

    for line in lines:
        _assert_follows_the_reference(line)
        assert line["event_schema_version"] == AGENT_EVENT_SCHEMA_VERSION
    assert PRIVATE not in json.dumps(lines)

    path = EXAMPLES / f"{name}.jsonl"
    if UPDATE:
        path.parent.mkdir(parents=True, exist_ok=True)
        ordered = [
            {key: line[key] for key in sorted(line, key=lambda key: (key != "event", key))}
            for line in lines
        ]
        path.write_text("".join(f"{json.dumps(line)}\n" for line in ordered), encoding="utf-8")
    published = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    assert [line["event"] for line in lines] == [line["event"] for line in published]
    ids: dict[str, str] = {}
    for line, example in zip(lines, published, strict=True):
        # A consumer that reads the example's fields finds each of them on the runtime's line. A
        # field that is only on the line is an addition, which the version allows.
        lost = example.keys() - line.keys()
        assert lost == set(), f"{line['event']} lost {lost}: that needs a new schema version"
        for key, value in example.items():
            if value is None or line[key] is None:
                assert line[key] is value, f"{line['event']} {key}"
            elif key in IDS:
                assert ids.setdefault(value, line[key]) == line[key], f"{line['event']} {key}"
            elif not _is_measured(key):
                assert line[key] == value, f"{line['event']} {key}"
    assert len(set(ids.values())) == len(ids), "two ids of the example are one id of the turn"


async def test_a_dispatched_tasks_lines_lead_to_its_attempt(run_scenario: RunScenario) -> None:
    lines, runtime = await run_scenario(SCENARIOS["dispatched-task"])

    # The attempt is not on the lines: the platform's record of it holds the turn.
    assert runtime.platform.attempt_turn_uid is not None
    assert {line["turn_uid"] for line in lines} == {runtime.platform.attempt_turn_uid}
    assert {line["task_uid"] for line in lines} == {TASK_UID}
    assert {line["trace_id"] for line in lines} == {DISPATCH_TRACE_ID}
    assert {line["request_id"] for line in lines} == {None}
    assert all(line["origin_request_id"] for line in lines)


async def test_taus_own_requests_are_in_no_line_and_no_total(run_scenario: RunScenario) -> None:
    lines, runtime = await run_scenario(SCENARIOS["model-retry"])

    [turn] = [line for line in lines if line["event"] == "agent.turn.completed"]
    assert runtime.provider.requests == 3
    assert turn["model_calls"] == 2
    assert turn["total_tokens"] == 21080
    calls = [line for line in lines if line["event"] == "agent.model.started"]
    assert [call["model_attempt"] for call in calls] == [1, 1]


# --- Handoffs -----------------------------------------------------------------------------------


def _one_send(answer: Answer, **arguments: str) -> Scenario:
    return Scenario(
        lambda: [_send("call_1", **arguments), _says(Usage(input=9, output=1, total_tokens=10))],
        answers=lambda: [answer],
    )


TO_A_HANDLE = {
    "agent_uid": TARGET_AGENT_UID,
    "handle_unique_id": "review",
    "response_kind": "message",
}


def _handoff_lines(lines: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    [started, ended] = [line for line in lines if line["event"].startswith("agent.handoff.")]
    assert started["event"] == "agent.handoff.started"
    for line in (started, ended):
        _assert_follows_the_reference(line)
        # The Agent and session that hand over are the turn's own.
        assert line["source_agent_uid"] == line["agent_uid"] == AGENT_UID
        assert line["parent_agent_session_uid"] == line["agent_session_uid"] == SESSION_UID
    for shared in ("handoff_uid", "tool_call_uid", "span_id", "parent_span_id"):
        assert started[shared] == ended[shared]
    assert PRIVATE not in json.dumps(lines)
    return started, ended


async def test_a_handoff_is_the_span_between_its_tool_call_and_the_other_agents_work(
    run_scenario: RunScenario,
) -> None:
    lines, runtime = await run_scenario(SCENARIOS["handoff"])

    tools = [line for line in lines if line["event"] == "agent.tool.completed"]
    handoffs = [line for line in lines if line["event"] == "agent.handoff.completed"]
    [turn] = [line for line in lines if line["event"] == "agent.turn.completed"]
    assert len(tools) == len(handoffs) == turn["handoffs"] == turn["tool_calls"] == 2
    for tool, handoff in zip(tools, handoffs, strict=True):
        assert handoff["tool_call_uid"] == tool["tool_call_uid"]
        assert handoff["parent_span_id"] == tool["span_id"]
        assert tool["parent_span_id"] == turn["span_id"]
    # The call to the platform, and so all the other Agent does, hangs from the handoff.
    assert runtime.mcp_parents == [handoff["span_id"] for handoff in handoffs]
    assert len({handoff["handoff_uid"] for handoff in handoffs}) == 2


@pytest.mark.parametrize(
    ("arguments", "answer", "known_at_start", "known_at_end"),
    [
        (
            TO_A_HANDLE,
            _sent(response_kind="message"),
            (TARGET_AGENT_UID, None, None),
            (TARGET_AGENT_UID, TARGET_SESSION_UID, None),
        ),
        (
            {"task_uid": TARGET_TASK_UID, "response_kind": "task", "completion_policy": "poll"},
            _sent(response_kind="task", task_uid=TARGET_TASK_UID),
            (None, None, TARGET_TASK_UID),
            (TARGET_AGENT_UID, TARGET_SESSION_UID, TARGET_TASK_UID),
        ),
        (
            # The platform names no Agent for a Task it could not read.
            {"task_uid": TARGET_TASK_UID, "response_kind": "task", "completion_policy": "poll"},
            _not_sent("a2a_task_not_found", session_uid=None, agent_uid=""),
            (None, None, TARGET_TASK_UID),
            (None, None, TARGET_TASK_UID),
        ),
        (
            # A model writes the arguments: what is no UUID is never logged as one.
            {**TO_A_HANDLE, "agent_uid": "PRIVATE-the reviewer"},
            _refused_by_the_tool(),
            (None, None, None),
            (None, None, None),
        ),
    ],
    ids=["a new session", "an existing Task", "an unreadable Task", "an invented Agent"],
)
async def test_a_handoff_names_the_receiver_as_far_as_it_is_known(
    run_scenario: RunScenario,
    arguments: dict[str, str],
    answer: Answer,
    known_at_start: tuple[str | None, ...],
    known_at_end: tuple[str | None, ...],
) -> None:
    lines, _runtime = await run_scenario(_one_send(answer, **arguments))

    receiver = ("target_agent_uid", "child_agent_session_uid", "child_task_uid")
    started, ended = _handoff_lines(lines)
    assert tuple(started[name] for name in receiver) == known_at_start
    assert tuple(ended[name] for name in receiver) == known_at_end


@pytest.mark.parametrize(
    ("arguments", "answer", "tool_event", "outcome", "code"),
    [
        (
            TO_A_HANDLE,
            _not_sent("a2a_runtime_submission_blocked", session_uid=TARGET_SESSION_UID),
            "agent.tool.completed",
            "failed",
            "a2a_runtime_submission_blocked",
        ),
        (TO_A_HANDLE, _refused_by_the_tool(), "agent.tool.completed", "failed", None),
        (
            TO_A_HANDLE,
            _not_sent("PRIVATE-free text", session_uid=None),
            "agent.tool.completed",
            "failed",
            None,
        ),
        (
            TO_A_HANDLE,
            _not_sent("a2a_transport_outcome_ambiguous", session_uid=TARGET_SESSION_UID),
            "agent.tool.completed",
            "unknown",
            "a2a_transport_outcome_ambiguous",
        ),
        # Raised after the runtime passed the call on: the work may have arrived.
        (TO_A_HANDLE, TimeoutError(TOOL_ERROR), "agent.tool.failed", "unknown", None),
        # Raised before: the runtime refuses the arguments, so nothing was sent.
        (
            {**TO_A_HANDLE, "completion_policy": "poll"},
            TimeoutError("never called"),
            "agent.tool.failed",
            "failed",
            None,
        ),
    ],
    ids=["refused", "no code", "no safe code", "answer lost", "raised", "never sent"],
)
async def test_a_failed_send_is_a_failed_handoff_and_says_whether_it_may_have_arrived(
    run_scenario: RunScenario,
    arguments: dict[str, str],
    answer: Answer,
    tool_event: str,
    outcome: str,
    code: str | None,
) -> None:
    lines, runtime = await run_scenario(_one_send(answer, **arguments))

    _started, ended = _handoff_lines(lines)
    assert ended["event"] == "agent.handoff.failed"
    assert (ended["handoff_outcome"], ended["outcome"]) == (outcome, "failed")
    assert ended["error_code"] == code
    assert ended["level"] == "warning"
    # The send's own tool call line stays what it was.
    [tool] = [line for line in lines if line["event"] in {"agent.tool.completed", tool_event}]
    assert tool["event"] == tool_event
    [turn] = [line for line in lines if line["event"] == "agent.turn.completed"]
    assert turn["handoffs"] == 1
    # Nothing is left for a later turn to read.
    [session] = runtime.sessions
    assert session.unanswered_sends == set()


async def test_a_send_that_outlives_its_turn_leaves_a_handoff_without_a_terminal_line(
    run_scenario: RunScenario,
) -> None:
    lines, _runtime = await run_scenario(
        _one_send(UNTIL_STOPPED, **TO_A_HANDLE), turn_timeout_seconds=0.3
    )

    assert [line["event"] for line in lines][-5:] == [
        "agent.model.completed",
        "agent.tool.started",
        "agent.handoff.started",
        "agent.turn.failed",
        "agent.run.failed",
    ]
    for line in lines:
        _assert_follows_the_reference(line)
    # The open spans end with the turn: its lines and the run's are in their own.
    assert lines[-2]["parent_span_id"] == lines[-1]["span_id"]
    assert lines[-2]["handoffs"] == 1


async def test_a_turn_without_a_send_writes_no_handoff_line(run_scenario: RunScenario) -> None:
    lines, _runtime = await run_scenario(SCENARIOS["failed-tool"])

    assert not [line for line in lines if line["event"].startswith("agent.handoff.")]
    [turn] = [line for line in lines if line["event"] == "agent.turn.completed"]
    assert (turn["tool_calls"], turn["handoffs"]) == (2, 0)


# --- Turns that are torn down -------------------------------------------------------------------


async def _disconnected(runtime: HostedRuntime) -> None:
    async def read() -> None:
        async for _event in runtime.manager.prompt(SESSION_UID, PROMPT):
            pass

    client = asyncio.create_task(read())
    await runtime.model_is_replying()
    client.cancel()
    with pytest.raises(asyncio.CancelledError):
        await client


@pytest.mark.parametrize(
    ("drive", "settings", "terminal", "status", "error_type"),
    [
        (_finished_chat, {"turn_timeout_seconds": 0.1}, "failed", "timed_out", "TimeoutError"),
        (_disconnected, {}, "cancelled", "cancelled", "CancelledError"),
    ],
    ids=["time limit", "disconnected client"],
)
async def test_a_turn_that_is_torn_down_leaves_its_model_call_without_a_terminal_line(
    run_scenario: RunScenario,
    drive: Callable[[HostedRuntime], Awaitable[None]],
    settings: dict[str, Any],
    terminal: str,
    status: str,
    error_type: str,
) -> None:
    lines, _runtime = await run_scenario(Scenario(lambda: [UNTIL_STOPPED], drive=drive), **settings)

    assert [line["event"] for line in lines] == [
        "agent.run.accepted",
        "agent.run.started",
        "agent.turn.started",
        "agent.model.started",
        f"agent.turn.{terminal}",
        f"agent.run.{terminal}",
    ]
    for line in lines:
        _assert_follows_the_reference(line)
    assert lines[-1]["terminal_status"] == status
    assert lines[-1]["error_type"] == error_type


async def _session_that_does_not_load(runtime: HostedRuntime) -> None:
    runtime.platform.client.bootstrap_tau_runtime.side_effect = RuntimeError("PRIVATE-LOAD-ERROR")
    await runtime.chat()


async def test_a_session_that_does_not_load_writes_only_that_the_run_was_accepted(
    run_scenario: RunScenario,
) -> None:
    lines, _runtime = await run_scenario(Scenario(list, drive=_session_that_does_not_load))

    assert [line["event"] for line in lines] == ["agent.run.accepted"]
    _assert_follows_the_reference(lines[0])


# --- Native events the scripted turns do not produce --------------------------------------------


def _observed(capsys: pytest.CaptureFixture[str], *events: object) -> list[dict[str, Any]]:
    configure_logging("INFO")
    observer = TauTurnObserver(provider="openai", model=MODEL)
    for event in events:
        observer.observe(translate_tau_event(event))
    return _lifecycle_lines(capsys.readouterr().out)


def test_native_events_without_their_optional_fields_keep_every_required_field(
    capsys: pytest.CaptureFixture[str],
) -> None:
    lines = _observed(
        capsys,
        # The least each event can say.
        {"type": "message_start", "message": {"role": "assistant"}},
        {"type": "message_end", "message": {"role": "assistant"}},
        {"type": "message_start", "message": {"role": "assistant"}},
        {"type": "message_end", "message": {"role": "assistant", "stopReason": "error"}},
        {"type": "tool_execution_start", "toolCallId": "call_1"},
        {"type": "tool_execution_end", "toolCallId": "call_1"},
    )

    assert [line["event"] for line in lines] == [
        "agent.model.started",
        "agent.model.completed",
        "agent.model.started",
        "agent.model.failed",
        "agent.tool.started",
        "agent.tool.completed",
    ]
    for line in lines:
        _assert_follows_the_reference(line, in_a_turn=False)
    # Unknown is absent or null, and never zero.
    assert not [name for line in lines for name in line if name.endswith("_tokens")]
    assert lines[1]["model_first_token_ms"] is None
    assert lines[5]["result_size_bytes"] is None


def test_a_retryable_failure_counts_the_next_call_as_an_attempt(
    capsys: pytest.CaptureFixture[str],
) -> None:
    refused = AssistantMessage(
        model=MODEL,
        stop_reason="error",
        error_message=MODEL_ERROR,
        diagnostics=[
            {
                "type": "provider_error",
                "timestamp": 0,
                "details": {
                    "status_code": 429,
                    "error_type": "RateLimitError",
                    "attempts": 3,
                    "retry_exhausted": True,
                    "provider_duration_ms": 1500,
                },
            }
        ],
    )
    answered = _says(Usage(input=10, output=5, total_tokens=15))
    lines = _observed(
        capsys,
        MessageStartEvent(message=refused),
        MessageEndEvent(message=refused),
        MessageStartEvent(message=answered),
        MessageEndEvent(message=answered),
        MessageStartEvent(message=answered),
        MessageEndEvent(message=answered),
    )

    for line in lines:
        _assert_follows_the_reference(line, in_a_turn=False)
    failed = lines[1]
    assert failed["event"] == "agent.model.failed"
    assert (failed["outcome"], failed["status_code"]) == ("rate_limited", 429)
    assert (failed["provider_attempts"], failed["retry_exhausted"]) == (3, True)
    assert [line["model_attempt"] for line in lines] == [1, 1, 2, 2, 1, 1]
    # Each call keeps one id over its two lines, and no other call has it.
    uids = [line["model_call_uid"] for line in lines]
    assert uids[0::2] == uids[1::2] and len(set(uids)) == 3
    assert PRIVATE not in json.dumps(lines)


def test_a_result_and_arguments_never_reach_a_tool_calls_lines(
    capsys: pytest.CaptureFixture[str],
) -> None:
    lines = _observed(
        capsys,
        ToolExecutionStartEvent(
            tool_call_id="call_1", tool_name="read", args={"path": FILE_NAME, "token": "PRIVATE-T"}
        ),
        ToolExecutionEndEvent(
            tool_call_id="call_1",
            tool_name="read",
            result=AgentToolResult(content=[TextContent(text=TOOL_ERROR)]),
            is_error=True,
        ),
    )

    for line in lines:
        _assert_follows_the_reference(line, in_a_turn=False)
    assert lines[1]["tool_error_type"] == "ToolError"
    assert PRIVATE not in json.dumps(lines)


# --- The version --------------------------------------------------------------------------------


def test_the_reference_names_the_version_and_the_events_the_runtime_writes() -> None:
    assert f"**Schema version: {AGENT_EVENT_SCHEMA_VERSION}**" in REFERENCE.read_text(
        encoding="utf-8"
    )
    assert {row[0].strip("`") for row in _table("Events")} == AGENT_LIFECYCLE_EVENTS

    # Every lifecycle event named in the source, the terminal run and turn events built from their
    # outcome included, is one that gets the version.
    named: set[str] = set()
    for path in (ROOT / "src/ms_tau_sdk").rglob("*.py"):
        for prefix, suffix in re.findall(
            r'"(agent\.(?:run|turn|model|tool|handoff)\.)([a-z_]+|\{terminal_event\})"',
            path.read_text(encoding="utf-8"),
        ):
            suffixes = ("completed", "failed", "cancelled") if suffix[0] == "{" else (suffix,)
            named |= {f"{prefix}{each}" for each in suffixes}
    assert named == AGENT_LIFECYCLE_EVENTS


def test_every_published_field_says_how_monitoring_may_use_it() -> None:
    sections = {"Every lifecycle line", "Context of the request or Task", *FAMILY_SECTIONS.values()}
    fields = [field for section in sections for field in _fields(section)]

    assert {field.use for field in fields} == {"safe", "identifier", "exclude"}
    assert {field.name for field in fields if field.use == "exclude"} == {"baggage"}
    # An id names something its reader may have no access to.
    unguarded = {
        field.name
        for field in fields
        if field.use == "safe" and re.search(r"_(uid|id|subject)$", field.name)
    }
    assert unguarded == {"event_id", "runtime_instance_uid"}


def test_only_a_lifecycle_line_carries_the_version_and_nothing_replaces_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO")
    logger = structlog.get_logger("ms_tau_sdk.test")
    logger.info("agent.handoff.started", event_schema_version=99)
    logger.info("agent.project.event")
    logger.info("runtime.ready")
    # Project code may log anything as its event, and its line is still written.
    logger.info({"not": "a name"})
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]

    assert lines[0]["event_schema_version"] == AGENT_EVENT_SCHEMA_VERSION
    assert ["event_schema_version" in line for line in lines] == [
        True,
        False,
        False,
        False,
    ]


# --- The worked example -------------------------------------------------------------------------


def test_the_worked_example_adds_up() -> None:
    lines = [
        json.loads(line)
        for line in (EXAMPLES / "multiple-model-calls.jsonl").read_text("utf-8").splitlines()
    ]
    header = [
        "input_tokens",
        "cached_input_tokens",
        "cache_write_tokens",
        "output_tokens",
        "total_tokens",
    ]
    counted = [line for line in lines if "total_tokens" in line]
    assert _table("Worked example: usage per turn") == [
        [f"`{line['event']}`", *(str(line[name]) for name in header)] for line in counted
    ]

    calls = [line for line in counted if line["event"].startswith("agent.model.")]
    [turn] = [line for line in counted if line["event"].startswith("agent.turn.")]
    [run] = [line for line in counted if line["event"].startswith("agent.run.")]
    for name in header:
        assert sum(call[name] for call in calls) == turn[name] == run[name]
    assert sum(line["total_tokens"] for line in counted) == 3 * turn["total_tokens"] == 20130
    for line in counted:
        assert line["total_tokens"] == sum(line[name] for name in header[:-1])
