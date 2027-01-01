"""Content-free lifecycle instrumentation for translated Tau events.

docs/reference/agent-telemetry.md is the versioned contract of these lines: a change to a field here
is a change to it, and it says which ones need a new version.

Each model call attempt, tool call and handoff is its own span, a child of the span it starts in
(ADR 0031). Its terminal line records it. A model or tool call starts in the turn's span. A tool
call's span is also the current span while the tool runs, so the platform and MCP calls the tool
makes name it as their parent. A model call's span names nothing: model calls carry no caller
context.

A handoff is an ``a2a.send_message`` tool call, the one place where this runtime gives work to
another agent: Tau has no handoff events. It has lines of its own beside the tool call's. Its span
is the tool call's child and the current one while the send runs, so the send's request to the
platform names the handoff as its parent. Its outcome says what became of the send, not of the
work. The platform answers a failed send with an error result, which Tau does not mark, so the
result's own flag is read too, and a send whose answer was lost is ``unknown``. The ids come from
the call's arguments, which a model wrote, and from its result; only a UUID is taken for one.

A tool call's lines carry no attempt number. Tau does not retry a tool: a second call to the same
tool is a new call the model chose to make, and Tau's events name no earlier call it repeats.
Whether it is a retry is therefore unknown, and neither the tool's name nor its arguments are used
to guess. ``retryable`` says only that the failure is of a kind that may be tried again.

Two latencies are measured, each to a different first output:

- ``model_first_token_ms``, on a model call's terminal line, is that call's own: to its first text,
  thinking or tool call. It is Tau's measurement, which starts when the request is made. A reply
  that carries none is timed here instead, from the event that opens it, which Tau sends once the
  provider answers; that leaves out the wait for the connection. A call with no output has none.
- ``first_token_ms``, on the turn's and the run's lines, is what the caller waits for: from the
  start of the turn to its first text, tool calls and earlier model calls included.

Token usage is read from the event that ends a model call, and from no other: Tau repeats a reply,
its usage included, on the events that end the turn and the run. The call's terminal line carries
that call's counts, and the turn's and the run's lines the sum over its calls. Counts are Tau's,
a total included: none is worked out from the others here.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import structlog

from ms_tau_sdk.logging import TraceSpan, safe_log
from ms_tau_sdk.tools.mainsequence_mcp import A2A_SEND_TAU_TOOL

from .events import TauRuntimeEvent
from .failures import (
    TerminalAssistantFailure,
    is_terminal_assistant_message,
    terminal_assistant_failure,
)

# What counts as a model call's first output: the events Tau's own timing counts, and the
# ``message_delta`` of a stream that is not Tau's.
_MODEL_OUTPUT_EVENTS = frozenset(
    {
        "message_delta",
        "text_delta",
        "thinking_delta",
        "toolcall_delta",
        "toolcall_end",
        "toolcall_start",
    }
)

# The platform's code for a send whose answer was lost: the other agent may have run it.
_AMBIGUOUS_SEND = "a2a_transport_outcome_ambiguous"
_ERROR_CODE = re.compile(r"[a-z][a-z0-9_]{0,127}")


def _bounded(value: object, *, limit: int = 128) -> str | None:
    normalized = str(value or "").strip()
    return normalized[:limit] if normalized else None


def _first(mapping: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        value = mapping.get(name)
        if value is not None:
            return value
    return None


def _nested_mapping(value: object, *names: str) -> Mapping[str, Any]:
    current = value
    for name in names:
        if not isinstance(current, Mapping):
            return {}
        current = current.get(name)
    return current if isinstance(current, Mapping) else {}


def _uuid(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class _HandoffTarget:
    """Who receives the work, as far as it is known."""

    agent_uid: str | None
    session_uid: str | None
    task_uid: str | None

    @classmethod
    def named_by(cls, fields: Mapping[str, Any]) -> _HandoffTarget:
        """Read a send's arguments or its result, which use the same names."""

        return cls(
            agent_uid=_uuid(fields.get("agent_uid")),
            session_uid=_uuid(fields.get("agent_session_uid")),
            task_uid=_uuid(fields.get("task_uid")),
        )

    def completed_by(self, other: _HandoffTarget) -> _HandoffTarget:
        return _HandoffTarget(
            agent_uid=other.agent_uid or self.agent_uid,
            session_uid=other.session_uid or self.session_uid,
            task_uid=other.task_uid or self.task_uid,
        )


@dataclass(frozen=True, slots=True)
class _Handoff:
    uid: str
    started: float
    target: _HandoffTarget
    span: TraceSpan


def _usage(data: Mapping[str, Any]) -> dict[str, int]:
    """Return the counts one response reports, in Tau's names or a provider's."""

    candidates = [
        data,
        _nested_mapping(data, "usage"),
        _nested_mapping(data, "message", "usage"),
        _nested_mapping(data, "response", "usage"),
    ]
    aliases = {
        "input_tokens": ("input_tokens", "input", "prompt_tokens"),
        "output_tokens": ("output_tokens", "output", "completion_tokens"),
        "cached_input_tokens": (
            "cached_input_tokens",
            "cache_read_tokens",
            "cacheRead",
            "cache_read",
        ),
        "cache_write_tokens": ("cache_write_tokens", "cacheWrite", "cache_write"),
        "reasoning_tokens": ("reasoning_tokens", "thinking_tokens", "reasoning"),
        "total_tokens": ("total_tokens", "total", "totalTokens"),
    }
    fields: dict[str, int] = {}
    for candidate in candidates:
        for field, names in aliases.items():
            value = _first(candidate, *names)
            if (
                isinstance(value, int | float)
                and not isinstance(value, bool)
                and field not in fields
            ):
                fields[field] = int(value)
    return fields


def _result_size(data: Mapping[str, Any]) -> int | None:
    result = _first(data, "result", "output")
    if result is None:
        return None
    try:
        return len(json.dumps(result, default=str, separators=(",", ":")).encode())
    except (TypeError, ValueError, OverflowError):
        return None


class TauTurnObserver:
    """Translate Tau's event stream into canonical safe lifecycle events."""

    def __init__(
        self,
        *,
        provider: str,
        model: str,
        agent_uid: str | None = None,
        session_uid: str | None = None,
        unanswered_sends: set[str] | None = None,
    ) -> None:
        self.provider = _bounded(provider) or "unknown"
        self.model = _bounded(model) or "unknown"
        # The turn's own Agent and session, which hand work over.
        self.agent_uid = agent_uid
        self.session_uid = session_uid
        self._unanswered_sends = unanswered_sends if unanswered_sends is not None else set()
        self.logger = structlog.get_logger("ms_tau_sdk.agent_lifecycle")
        self.started_at = time.monotonic()
        self.first_token_ms: float | None = None
        self.model_calls = 0
        self.tool_calls = 0
        self.handoffs = 0
        # The sum of what the turn's finished model calls reported.
        self.usage: dict[str, int] = {}
        self.terminal_failure: TerminalAssistantFailure | None = None
        self._model: tuple[str, float, int, TraceSpan] | None = None
        # The open model call's first output, as observed from the event that opened it.
        self._model_first_output_ms: float | None = None
        self._next_model_attempt = 1
        self._tools: dict[
            str,
            tuple[float, str, str, str | None, str, bool, str, TraceSpan],
        ] = {}
        # The one tool call whose span is current. Tau runs a turn's tool calls one at a time.
        self._current_tool: str | None = None
        # Each open send's handoff, by its tool call.
        self._handoffs: dict[str, _Handoff] = {}

    def observe(self, event: TauRuntimeEvent) -> None:
        event_type = event.type.lower()
        data = event.data
        # Tau announces the prompt, steering messages and tool results as it announces a reply;
        # only a reply is a model call.
        message = data.get("message")
        reply = not isinstance(message, Mapping) or message.get("role") in {None, "assistant"}

        if event_type in {"model_start", "model_request_start"} or (
            event_type == "message_start" and reply
        ):
            self._start_model()
        elif event_type in {"model_end", "model_response_end"} or (
            event_type == "message_end" and reply
        ):
            failure = terminal_assistant_failure(data) if event_type == "message_end" else None
            if failure is None:
                self._finish_model(data)
                if event_type == "message_end" and is_terminal_assistant_message(data):
                    self.terminal_failure = None
            else:
                self.terminal_failure = failure
                failure_data = dict(data)
                failure_data["error_type"] = failure.error_type
                if failure.status_code is not None:
                    failure_data["status_code"] = failure.status_code
                if failure.provider_error_type is not None:
                    failure_data["provider_error_type"] = failure.provider_error_type
                if failure.transport_phase is not None:
                    failure_data["transport_phase"] = failure.transport_phase
                if failure.attempts is not None:
                    failure_data["provider_attempts"] = failure.attempts
                if failure.retry_exhausted is not None:
                    failure_data["retry_exhausted"] = failure.retry_exhausted
                if failure.provider_duration_ms is not None:
                    failure_data["provider_duration_ms"] = failure.provider_duration_ms
                if failure.diagnostic_source is not None:
                    failure_data["diagnostic_source"] = failure.diagnostic_source
                if failure.failure_uid is not None:
                    failure_data["failure_uid"] = failure.failure_uid
                if failure.safe_summary is not None:
                    failure_data["provider_failure_summary"] = failure.safe_summary
                self._fail_model(failure_data, event_type="message_error")
        elif event_type in {
            "message_error",
            "model_error",
            "model_failed",
            "model_rate_limited",
            "rate_limited",
            "response_error",
        }:
            self._fail_model(data, event_type=event_type)

        if (
            event_type in _MODEL_OUTPUT_EVENTS
            and self._model is not None
            and self._model_first_output_ms is None
        ):
            self._model_first_output_ms = round((time.monotonic() - self._model[1]) * 1000, 3)

        if event_type in {"text_delta", "message_delta"} and self.first_token_ms is None:
            self.first_token_ms = round(
                (time.monotonic() - self.started_at) * 1000,
                3,
            )

        if event_type in {"tool_execution_start", "tool_start"}:
            self._start_tool(data)
        elif event_type in {"tool_execution_end", "tool_end"}:
            self._finish_tool(data)
        elif event_type in {"tool_execution_error", "tool_error", "tool_failed", "tool_timeout"}:
            self._finish_tool(data, event_type=event_type)

    def _count_usage(self, data: Mapping[str, Any]) -> dict[str, int]:
        """Add the finished model call's usage to the turn's, and return the call's."""

        usage = _usage(data)
        for field, value in usage.items():
            self.usage[field] = self.usage.get(field, 0) + value
        return usage

    def _start_model(self) -> None:
        if self._model is not None:
            return
        call_uid = str(uuid.uuid4())
        attempt = self._next_model_attempt
        span = TraceSpan()
        self._model = (call_uid, time.monotonic(), attempt, span)
        self._model_first_output_ms = None
        self.model_calls += 1
        safe_log(
            self.logger,
            "info",
            "agent.model.started",
            message="Model call started",
            **span.log_fields,
            model_call_uid=call_uid,
            model_provider=self.provider,
            model_name=self.model,
            model_operation="response",
            model_attempt=attempt,
        )

    def _first_output_ms(self, data: Mapping[str, Any]) -> float | None:
        """Return the finished call's time to first output, by Tau's clock when it gives one."""

        timing = _nested_mapping(data, "message", "timing")
        native = _first(timing, "timeToFirstOutputMs", "time_to_first_output_ms")
        if isinstance(native, int | float) and not isinstance(native, bool):
            return float(native)
        return self._model_first_output_ms

    def _finish_model(self, data: Mapping[str, Any]) -> None:
        if self._model is None:
            self._start_model()
        call_uid, started, attempt, span = self._model or (
            str(uuid.uuid4()),
            time.monotonic(),
            self._next_model_attempt,
            TraceSpan(),
        )
        usage = self._count_usage(data)
        model_duration_ms = round((time.monotonic() - started) * 1000, 3)
        safe_log(
            self.logger,
            "info",
            "agent.model.completed",
            message="Model call completed",
            **span.log_fields,
            model_call_uid=call_uid,
            model_provider=self.provider,
            model_name=self.model,
            model_operation="response",
            model_attempt=attempt,
            model_duration_ms=model_duration_ms,
            # A span's duration, under the name every terminal line gives it (ADR 0031).
            duration_ms=model_duration_ms,
            model_first_token_ms=self._first_output_ms(data),
            finish_reason=_bounded(_first(data, "stopReason", "stop_reason", "finish_reason")),
            provider_request_id=_bounded(_first(data, "provider_request_id", "response_id")),
            rate_limited=False,
            outcome="success",
            **usage,
        )
        self._model = None
        self._next_model_attempt = 1

    def _fail_model(self, data: Mapping[str, Any], *, event_type: str) -> None:
        if self._model is None:
            self._start_model()
        call_uid, started, attempt, span = self._model or (
            str(uuid.uuid4()),
            time.monotonic(),
            self._next_model_attempt,
            TraceSpan(),
        )
        error_type = (
            _bounded(_first(data, "provider_error_type", "error_type", "errorType")) or "ModelError"
        )
        raw_status_code = _first(data, "status_code", "status", "http_status")
        status_code = raw_status_code if isinstance(raw_status_code, int) else None
        rate_limited = (
            status_code == 429 or "rate_limit" in event_type or "ratelimit" in error_type.lower()
        )
        retry_exhausted = data.get("retry_exhausted")
        retryable = (
            rate_limited
            or status_code in {408, 409, 425, 500, 502, 503, 504}
            or error_type
            in {
                "ConnectError",
                "ConnectTimeout",
                "PoolTimeout",
                "ReadError",
                "ReadTimeout",
                "RemoteProtocolError",
                "WriteError",
                "WriteTimeout",
            }
        )
        explicit_duration = _first(data, "provider_duration_ms")
        model_duration_ms = (
            round(float(explicit_duration), 3)
            if isinstance(explicit_duration, int | float)
            and not isinstance(explicit_duration, bool)
            and explicit_duration >= 0
            else round((time.monotonic() - started) * 1000, 3)
        )
        safe_log(
            self.logger,
            "warning" if retryable else "error",
            "agent.model.failed",
            message="Model call failed",
            **span.log_fields,
            model_call_uid=call_uid,
            model_provider=self.provider,
            model_name=self.model,
            model_operation="response",
            model_attempt=attempt,
            model_duration_ms=model_duration_ms,
            duration_ms=model_duration_ms,
            model_first_token_ms=self._first_output_ms(data),
            model_error_type=error_type,
            status_code=status_code,
            provider_request_id=_bounded(_first(data, "provider_request_id", "response_id")),
            rate_limited=rate_limited,
            retryable=retryable,
            retry_exhausted=(retry_exhausted if isinstance(retry_exhausted, bool) else None),
            provider_attempts=_first(data, "provider_attempts", "attempts"),
            transport_phase=_bounded(data.get("transport_phase")),
            diagnostic_source=_bounded(data.get("diagnostic_source")),
            failure_uid=_bounded(data.get("failure_uid")),
            provider_failure_summary=_bounded(data.get("provider_failure_summary"), limit=256),
            outcome="rate_limited" if rate_limited else "failed",
            **self._count_usage(data),
        )
        self._model = None
        self._next_model_attempt = attempt + 1 if retryable else 1

    def _tool_identity(self, data: Mapping[str, Any]) -> tuple[str, str, str]:
        call_uid = _bounded(_first(data, "toolCallId", "tool_call_id", "id")) or str(uuid.uuid4())
        name = _bounded(_first(data, "toolName", "tool_name", "name")) or "unknown"
        category = _bounded(_first(data, "toolCategory", "tool_category")) or "other"
        return call_uid, name, category

    def _start_tool(self, data: Mapping[str, Any]) -> None:
        call_uid, name, category = self._tool_identity(data)
        target_system = _bounded(_first(data, "target_system", "targetSystem"))
        side_effect_class = _bounded(data.get("side_effect_class")) or "unknown"
        approval_required = bool(data.get("approval_required", False))
        requested_outcome = _bounded(_first(data, "approval_outcome", "approval_state"))
        approval_outcome = (
            requested_outcome
            if requested_outcome in {"approved", "rejected", "expired", "pending", "not_required"}
            else "pending"
            if approval_required
            else "not_required"
        )
        span = TraceSpan()
        self._tools[call_uid] = (
            time.monotonic(),
            name,
            category,
            target_system,
            side_effect_class,
            approval_required,
            approval_outcome,
            span,
        )
        if self._current_tool is None:
            self._current_tool = call_uid
            span.open()
        self.tool_calls += 1
        safe_log(
            self.logger,
            "info",
            "agent.tool.started",
            message="Tool call started",
            **span.log_fields,
            tool_call_uid=call_uid,
            tool_name=name,
            tool_category=category,
            target_system=target_system,
            side_effect_class=side_effect_class,
            approval_required=approval_required,
            approval_outcome=approval_outcome,
        )
        if name == A2A_SEND_TAU_TOOL:
            self._start_handoff(call_uid, data)

    def _finish_tool(self, data: Mapping[str, Any], *, event_type: str = "") -> None:
        call_uid, fallback_name, fallback_category = self._tool_identity(data)
        (
            started,
            name,
            category,
            target_system,
            side_effect_class,
            approval_required,
            approval_outcome,
            span,
        ) = self._tools.pop(
            call_uid,
            (
                time.monotonic(),
                fallback_name,
                fallback_category,
                None,
                "unknown",
                False,
                "not_required",
                TraceSpan(),
            ),
        )
        error_type = _bounded(_first(data, "errorType", "error_type"))
        if not error_type and event_type:
            error_type = "TimeoutError" if "timeout" in event_type else "ToolError"
        if not error_type and _first(data, "isError", "is_error") is True:
            # Tau says only that the call failed, for a tool that raised, a call it blocked or
            # aborted, and an unknown tool alike. The result's text is not read for a category.
            error_type = "ToolError"
        self._finish_handoff(call_uid, data, tool_error_type=error_type)
        outcome = "failed" if error_type else "success"
        retryable = error_type in {"TimeoutError", "ConnectionError"}
        safe_log(
            self.logger,
            "error" if error_type else "info",
            "agent.tool.failed" if error_type else "agent.tool.completed",
            message="Tool call completed" if not error_type else "Tool call failed",
            **span.log_fields,
            tool_call_uid=call_uid,
            tool_name=name,
            tool_category=category,
            target_system=target_system,
            side_effect_class=side_effect_class,
            approval_required=approval_required,
            approval_outcome=approval_outcome,
            result_size_bytes=_result_size(data),
            tool_error_type=error_type,
            retryable=retryable,
            tool_outcome=outcome,
            outcome=outcome,
            duration_ms=round((time.monotonic() - started) * 1000, 3),
        )
        if self._current_tool == call_uid:
            self._current_tool = None
            span.close()

    def _handoff_fields(
        self, call_uid: str, handoff: _Handoff, target: _HandoffTarget
    ) -> dict[str, Any]:
        return {
            **handoff.span.log_fields,
            "handoff_uid": handoff.uid,
            "tool_call_uid": call_uid,
            "source_agent_uid": self.agent_uid,
            "target_agent_uid": target.agent_uid,
            "parent_agent_session_uid": self.session_uid,
            "child_agent_session_uid": target.session_uid,
            "child_task_uid": target.task_uid,
            "handoff_reason_code": "delegation",
        }

    def _start_handoff(self, call_uid: str, data: Mapping[str, Any]) -> None:
        # Created while the tool call's span is the current one, so it is that span's child.
        handoff = _Handoff(
            uid=str(uuid.uuid4()),
            started=time.monotonic(),
            target=_HandoffTarget.named_by(_nested_mapping(data, "args")),
            span=TraceSpan(),
        )
        self._handoffs[call_uid] = handoff
        if self._current_tool == call_uid:
            handoff.span.open()
        self.handoffs += 1
        safe_log(
            self.logger,
            "info",
            "agent.handoff.started",
            message="Agent handoff started",
            **self._handoff_fields(call_uid, handoff, handoff.target),
        )

    def _finish_handoff(
        self, call_uid: str, data: Mapping[str, Any], *, tool_error_type: str | None
    ) -> None:
        handoff = self._handoffs.pop(call_uid, None)
        if handoff is None:
            return
        handoff.span.close()
        raw_call_id = str(_first(data, "toolCallId", "tool_call_id", "id"))
        unanswered = raw_call_id in self._unanswered_sends
        self._unanswered_sends.discard(raw_call_id)

        details = _nested_mapping(data, "result", "details")
        answer = _nested_mapping(details, "structured_content")
        # The platform puts a failure's fields, its code included, in the answer's body.
        answer = _nested_mapping(answer, "body") or answer
        code = answer.get("code")
        failed = tool_error_type is not None or details.get("is_error") is not False
        outcome = (
            "completed"
            if not failed
            else "unknown"
            if unanswered or code == _AMBIGUOUS_SEND
            else "failed"
        )
        safe_log(
            self.logger,
            "warning" if failed else "info",
            "agent.handoff.failed" if failed else "agent.handoff.completed",
            message="Agent handoff failed" if failed else "Agent handoff completed",
            **self._handoff_fields(
                call_uid,
                handoff,
                handoff.target.completed_by(_HandoffTarget.named_by(answer)),
            ),
            handoff_outcome=outcome,
            error_code=(
                code if failed and isinstance(code, str) and _ERROR_CODE.fullmatch(code) else None
            ),
            outcome="failed" if failed else "success",
            duration_ms=round((time.monotonic() - handoff.started) * 1000, 3),
        )

    def close(self) -> None:
        """End the spans of a tool call that never finished, when the turn ends."""

        if self._current_tool is not None:
            handoff = self._handoffs.get(self._current_tool)
            if handoff is not None:
                handoff.span.close()
            entry = self._tools.get(self._current_tool)
            self._current_tool = None
            if entry is not None:
                entry[-1].close()

    def terminal_fields(self) -> dict[str, object]:
        fields: dict[str, object] = {
            "execution_duration_ms": round(
                (time.monotonic() - self.started_at) * 1000,
                3,
            ),
            "first_token_ms": self.first_token_ms,
            "model_calls": self.model_calls,
            "tool_calls": self.tool_calls,
            "handoffs": self.handoffs,
            **self.usage,
        }
        if self.terminal_failure is not None:
            failure = self.terminal_failure
            fields.update(
                {
                    "provider_error_type": failure.provider_error_type,
                    "transport_phase": failure.transport_phase,
                    "provider_attempts": failure.attempts,
                    "retry_exhausted": failure.retry_exhausted,
                    "provider_duration_ms": failure.provider_duration_ms,
                    "diagnostic_source": failure.diagnostic_source,
                    "failure_uid": failure.failure_uid,
                    "provider_failure_summary": failure.safe_summary,
                }
            )
        return fields


__all__ = ["TauTurnObserver"]
