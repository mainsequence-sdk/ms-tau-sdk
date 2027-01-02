"""Structlog configuration aligned with the Main Sequence platform backend."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import stat
import sys
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from types import TracebackType
from typing import Any, cast

import structlog
from concurrent_log_handler import ConcurrentRotatingFileHandler
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from structlog.contextvars import (
    bind_contextvars,
    clear_contextvars,
    get_contextvars,
    reset_contextvars,
    unbind_contextvars,
)
from structlog.typing import EventDict, Processor, WrappedLogger

from ms_tau_sdk import __version__
from ms_tau_sdk.protocols.caller_context import (
    caller_context_scope,
    recorded_baggage,
    span_scope,
    trace_parent_context,
)

SENSITIVE_EXACT_KEYS = {
    "api_key",
    "authorization",
    "client_ip",
    "client_secret",
    "content",
    "contents",
    "cookie",
    "credential",
    "credentials",
    "error_message",
    "exception",
    "messages",
    "password",
    "prompt",
    "prompt_excerpt",
    "prompt_hash",
    "prompt_text",
    "proxy_authorization",
    "remote_ip",
    "request_body",
    "response_body",
    "secret",
    "set_cookie",
    "system_prompt",
    "token",
    "tool_args",
    "tool_arguments",
    "tool_input",
    "tool_output",
    "tool_result",
    "user_agent",
}
BEARER_PATTERN = re.compile(r"(?i)\bbearer\s+(?!bearer\b)[A-Za-z0-9._~+/=-]+")
# Google's transport sends its key, and in a hosted session the relay pass, as a query parameter,
# so a logged request URL such as httpx's request line would carry it (ADR 0030).
KEY_QUERY_PATTERN = re.compile(r"(?i)([?&]key=)(?!\[REDACTED\])[^&#\s\"'()]+")
CALLSITE_PARAMETERS = {
    structlog.processors.CallsiteParameter.PATHNAME,
    structlog.processors.CallsiteParameter.FILENAME,
    structlog.processors.CallsiteParameter.MODULE,
    structlog.processors.CallsiteParameter.LINENO,
    structlog.processors.CallsiteParameter.FUNC_NAME,
}
MAX_CORRELATION_LENGTH = 128
CORRELATION_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
TRACEPARENT_PATTERN = re.compile(r"^[0-9a-f]{2}-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")
RUNTIME_INSTANCE_UID = str(uuid.uuid4())
PROCESS_STARTED_AT = time.monotonic()
PLATFORM_PROBE_PATHS = frozenset({"/health", "/ready", "/ms-health-deployment"})
PROBE_FAILURE_LOG_INTERVAL_SECONDS = 60.0
LOCAL_LOG_MAX_BYTES = 10 * 1024 * 1024
LOCAL_LOG_BACKUP_COUNT = 5
MAX_EXCEPTION_FRAMES = 24
PLATFORM_EVENT_PREFIXES = (
    "http.request.",
    "runtime.",
    "agent.",
    "dependency.call.",
)
# The version of the contract the Agent lifecycle lines follow, on each of them as
# ``event_schema_version``: docs/reference/agent-telemetry.md defines the lines and says which
# changes need a new version.
AGENT_EVENT_SCHEMA_VERSION = 1
AGENT_LIFECYCLE_EVENTS = frozenset(
    {
        "agent.run.accepted",
        "agent.run.started",
        "agent.run.completed",
        "agent.run.failed",
        "agent.run.cancelled",
        "agent.turn.started",
        "agent.turn.completed",
        "agent.turn.failed",
        "agent.turn.cancelled",
        "agent.model.started",
        "agent.model.completed",
        "agent.model.failed",
        "agent.tool.started",
        "agent.tool.completed",
        "agent.tool.failed",
        "agent.handoff.started",
        "agent.handoff.completed",
        "agent.handoff.failed",
    }
)

ENVIRONMENT_CONTEXT_FIELDS: dict[str, tuple[str, ...]] = {
    "organization_uid": ("MAINSEQUENCE_ORGANIZATION_UID", "ORGANIZATION_UID"),
    "code_repository_uid": ("MAINSEQUENCE_CODE_REPOSITORY_UID",),
    "organization_environment_uid": ("MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID",),
    "coding_agent_service_uid": (
        "MAINSEQUENCE_CODING_AGENT_SERVICE_UID",
        "CODING_AGENT_SERVICE_UID",
    ),
    "deployment_run_uid": (
        "MAINSEQUENCE_DEPLOYMENT_RUN_UID",
        "DEPLOYMENT_RUN_UID",
    ),
    "runtime_revision": ("K_REVISION", "RUNTIME_REVISION"),
    "code_revision": ("SOURCE_COMMIT_SHA", "CODE_REVISION"),
    "image_uid": ("MAINSEQUENCE_IMAGE_UID", "IMAGE_UID"),
    "image_digest": ("MAINSEQUENCE_IMAGE_DIGEST", "IMAGE_DIGEST"),
    "agent_config_revision": ("AGENT_CONFIG_REVISION",),
    "toolset_revision": ("TOOLSET_REVISION",),
    "model_config_revision": ("MODEL_CONFIG_REVISION",),
}


def conversation_log_fields(
    prompt: str,
    *,
    include_excerpt: bool,
    message_count: int | None = None,
) -> dict[str, object]:
    """Build safe-by-default metadata for a validated conversation prompt."""

    del include_excerpt
    fields: dict[str, object] = {"input_size_bytes": len(prompt.encode("utf-8"))}
    if message_count is not None:
        fields["message_count"] = message_count
    return fields


def _sanitize(value: object, *, key: str = "") -> object:
    normalized_key = key.lower().replace("-", "_")
    if normalized_key in SENSITIVE_EXACT_KEYS or normalized_key.endswith(
        ("_credential", "_password", "_secret", "_token")
    ):
        return "[REDACTED]"
    if isinstance(value, Mapping):
        return {
            str(child_key): _sanitize(child, key=str(child_key))
            for child_key, child in value.items()
        }
    if isinstance(value, list | tuple | set):
        return [_sanitize(child) for child in value]
    if isinstance(value, str):
        return KEY_QUERY_PATTERN.sub(
            r"\1[REDACTED]", BEARER_PATTERN.sub("Bearer [REDACTED]", value)
        )
    return value


def safe_log(
    bound_logger: Any,
    method: str,
    event: str,
    **fields: object,
) -> None:
    """Keep a telemetry failure from changing request or agent behavior."""

    try:
        getattr(bound_logger, method)(event, **fields)
    except Exception:  # pragma: no cover - verified with an intentionally failing logger
        return


def new_span_id() -> str:
    """A W3C span id: 16 lowercase hex digits."""

    return uuid.uuid4().hex[:16]


class TraceSpan:
    """One span of the current trace, a child of the span the work is in (ADR 0031).

    A span exists only inside a trace: work whose log context holds no ``trace_id`` and
    ``span_id``, such as a lease renewal, gets none, and its ``log_fields`` are empty. While the
    span is open, the work's log lines carry it as ``span_id`` with the enclosing span as
    ``parent_span_id``, and it is the current OpenTelemetry span, so the calls made inside it name
    it as their parent. The terminal log line of the lifecycle it covers records it.
    """

    __slots__ = ("_sampled", "_scope", "_tokens", "parent_span_id", "span_id", "trace_id")

    def __init__(self) -> None:
        context = get_contextvars()
        trace_id = context.get("trace_id")
        parent_span_id = context.get("span_id")
        traced = isinstance(trace_id, str) and isinstance(parent_span_id, str)
        self.trace_id = trace_id if traced else None
        self.parent_span_id = parent_span_id if traced else None
        self.span_id = new_span_id() if traced else None
        self._sampled = context.get("trace_sampled") is not False
        self._scope: contextlib.ExitStack | None = None
        self._tokens: Mapping[str, Any] | None = None

    @property
    def log_fields(self) -> dict[str, str]:
        """The span's ``span_id`` and ``parent_span_id``, for a line written outside the span."""

        if self.span_id is None or self.parent_span_id is None:
            return {}
        return {"span_id": self.span_id, "parent_span_id": self.parent_span_id}

    def open(self) -> TraceSpan:
        """Make the span the one the work is in, until ``close()``."""

        fields = self.log_fields
        if not fields or self._scope is not None or self.trace_id is None:
            return self
        scope = contextlib.ExitStack()
        scope.enter_context(span_scope(self.trace_id, fields["span_id"], sampled=self._sampled))
        self._scope = scope
        self._tokens = bind_contextvars(**fields)
        return self

    def close(self) -> None:
        """Return the work to the enclosing span. Closing twice, or unopened, does nothing."""

        scope, tokens = self._scope, self._tokens
        self._scope = self._tokens = None
        if tokens is not None:
            reset_contextvars(**tokens)
        if scope is not None:
            scope.close()

    def __enter__(self) -> TraceSpan:
        return self.open()

    def __exit__(self, *_exc_info: object) -> None:
        self.close()


def _bind_context(
    _logger: WrappedLogger,
    _method_name: str,
    event_dict: EventDict,
) -> EventDict:
    context = get_contextvars()
    for key, value in context.items():
        event_dict.setdefault(key, value)
    event_dict.setdefault("request_id", context.get("request_id"))
    return event_dict


def _add_caller_context(
    _logger: WrappedLogger,
    _method_name: str,
    event_dict: EventDict,
) -> EventDict:
    """Record the current caller context's ``mainsequence.`` keys as ``baggage``, as a claim."""

    if "baggage" not in event_dict:
        members = recorded_baggage()
        if members:
            event_dict["baggage"] = members
    return event_dict


def _add_source(
    _logger: WrappedLogger,
    _method_name: str,
    event_dict: EventDict,
) -> EventDict:
    pathname = event_dict.get("pathname") or event_dict.get("filename")
    lineno = event_dict.get("lineno")
    if pathname and lineno:
        event_dict["source"] = f"{pathname}:{lineno}"
    return event_dict


def _add_severity(
    _logger: WrappedLogger,
    _method_name: str,
    event_dict: EventDict,
) -> EventDict:
    level = str(event_dict.get("level") or "").upper()
    if level:
        event_dict["severity"] = level
    return event_dict


def _add_component(
    _logger: WrappedLogger,
    _method_name: str,
    event_dict: EventDict,
) -> EventDict:
    event_dict.setdefault("component", event_dict.get("logger") or "ms_tau_sdk")
    return event_dict


def _remove_platform_callsite(
    _logger: WrappedLogger,
    _method_name: str,
    event_dict: EventDict,
) -> EventDict:
    event = str(event_dict.get("event") or "")
    if event.startswith(PLATFORM_EVENT_PREFIXES):
        for key in (
            "pathname",
            "filename",
            "module",
            "lineno",
            "func_name",
            "source",
        ):
            event_dict.pop(key, None)
    return event_dict


def _environment_context() -> dict[str, object]:
    fields: dict[str, object] = {
        "runtime_instance_uid": RUNTIME_INSTANCE_UID,
        "sdk_version": f"ms-tau-sdk/{__version__}",
    }
    for field, names in ENVIRONMENT_CONTEXT_FIELDS.items():
        for name in names:
            value = str(os.getenv(name) or "").strip()
            if value:
                fields[field] = value[:MAX_CORRELATION_LENGTH]
                break
    return fields


def _add_event_envelope(
    _logger: WrappedLogger,
    _method_name: str,
    event_dict: EventDict,
) -> EventDict:
    event_dict.pop("organization_project_environment_uid", None)
    event_dict.pop("project_environment_uid", None)
    event_dict.setdefault("event_id", str(uuid.uuid4()))
    event_dict.setdefault("message", str(event_dict.get("event") or ""))
    if str(event_dict.get("event") or "") in AGENT_LIFECYCLE_EVENTS:
        event_dict["event_schema_version"] = AGENT_EVENT_SCHEMA_VERSION
    environment_context = _environment_context()
    for key, value in environment_context.items():
        if key != "organization_environment_uid":
            event_dict.setdefault(key, value)
    trusted_environment_uid = environment_context.get(
        "organization_environment_uid"
    ) or get_contextvars().get(
        "organization_environment_uid",
    )
    if trusted_environment_uid is not None:
        event_dict["organization_environment_uid"] = trusted_environment_uid
    return event_dict


def _sanitize_event(
    _logger: WrappedLogger,
    _method_name: str,
    event_dict: EventDict,
) -> EventDict:
    return {str(key): _sanitize(value, key=str(key)) for key, value in event_dict.items()}


def _safe_exception(
    _logger: WrappedLogger,
    _method_name: str,
    event_dict: EventDict,
) -> EventDict:
    """Retain traceback locations, never an exception's untrusted message or locals."""

    exc_info = event_dict.pop("exc_info", None)
    if exc_info is True:
        exc_info = sys.exc_info()
    if not isinstance(exc_info, tuple) or len(exc_info) != 3:
        return event_dict

    error_type, error, traceback_node = exc_info
    if isinstance(error_type, type):
        event_dict.setdefault("error_type", error_type.__name__)
    elif error is not None:
        event_dict.setdefault("error_type", type(error).__name__)

    frames: list[dict[str, object]] = []
    while isinstance(traceback_node, TracebackType) and len(frames) < MAX_EXCEPTION_FRAMES:
        code = traceback_node.tb_frame.f_code
        frames.append(
            {
                "filename": code.co_filename,
                "lineno": traceback_node.tb_lineno,
                "func_name": code.co_name,
            }
        )
        traceback_node = traceback_node.tb_next
    if frames:
        event_dict["exception_frames"] = frames
    if isinstance(traceback_node, TracebackType):
        event_dict["exception_frames_truncated"] = True
    return event_dict


class ClickableConsoleRenderer(structlog.dev.ConsoleRenderer):
    """Render readable one-line logs without dropping structured fields."""

    def __call__(
        self,
        logger: WrappedLogger,
        method_name: str,
        event_dict: EventDict,
    ) -> str:
        console_event = dict(event_dict)
        message = console_event.pop("message", None)
        if isinstance(message, str) and message:
            console_event["event"] = message

        # ConsoleRenderer already renders logger and level prominently.
        console_event.pop("severity", None)
        console_event.pop("component", None)
        console_event.pop("source", None)
        return super().__call__(logger, method_name, console_event)


def _common_processors() -> list[Processor]:
    return [
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _bind_context,
        _add_caller_context,
        structlog.dev.set_exc_info,
        _safe_exception,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.CallsiteParameterAdder(CALLSITE_PARAMETERS),
        _add_source,
        _add_severity,
        _add_component,
        _remove_platform_callsite,
        _add_event_envelope,
        _sanitize_event,
    ]


def _formatter(
    *,
    renderer: Processor,
    foreign_pre_chain: list[Processor],
) -> structlog.stdlib.ProcessorFormatter:
    return structlog.stdlib.ProcessorFormatter(
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
        foreign_pre_chain=foreign_pre_chain,
    )


def _handler(
    *,
    stream: Any,
    renderer: Processor,
    foreign_pre_chain: list[Processor],
) -> logging.Handler:
    handler = logging.StreamHandler(stream)
    handler.setFormatter(_formatter(renderer=renderer, foreign_pre_chain=foreign_pre_chain))
    handler._ms_tau_owned = True  # type: ignore[attr-defined]
    return handler


def _local_file_handler(path: Path, processors: list[Processor]) -> logging.Handler:
    log_dir = path.parent
    if log_dir.is_symlink():
        raise OSError(f"Local log directory must not be a symlink: {log_dir}")
    log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    log_dir.chmod(0o700)

    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError(f"Local log path is not a regular file: {path}")
        os.fchmod(descriptor, 0o600)
    finally:
        os.close(descriptor)

    handler = ConcurrentRotatingFileHandler(
        path,
        maxBytes=LOCAL_LOG_MAX_BYTES,
        backupCount=LOCAL_LOG_BACKUP_COUNT,
        encoding="utf-8",
        chmod=0o600,
        umask=0o177,
    )
    handler.setFormatter(
        _formatter(
            renderer=structlog.processors.JSONRenderer(
                serializer=json.dumps,
                default=str,
                separators=(",", ":"),
            ),
            foreign_pre_chain=processors,
        )
    )
    handler._ms_tau_owned = True  # type: ignore[attr-defined]
    return handler


def configure_logging(
    level: str,
    *,
    machine_sink: bool = True,
    human_sink: bool = False,
    file_path: Path | None = None,
) -> None:
    """Configure native Structlog and foreign stdlib logs through one contract."""

    processors = _common_processors()
    file_handler = _local_file_handler(file_path, processors) if file_path is not None else None
    clear_contextvars()
    structlog.configure(
        processors=[
            *processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )

    handlers: list[logging.Handler] = []
    if machine_sink:
        handlers.append(
            _handler(
                stream=sys.stdout,
                renderer=structlog.processors.JSONRenderer(
                    serializer=json.dumps,
                    default=str,
                    separators=(",", ":"),
                ),
                foreign_pre_chain=processors,
            )
        )
    if human_sink:
        handlers.append(
            _handler(
                stream=sys.stderr,
                renderer=ClickableConsoleRenderer(
                    colors=sys.stderr.isatty(),
                    exception_formatter=structlog.dev.plain_traceback,
                ),
                foreign_pre_chain=processors,
            )
        )
    if file_handler is not None:
        handlers.append(file_handler)

    root = logging.getLogger()
    old_handlers = list(root.handlers)
    root.handlers.clear()
    for handler in old_handlers:
        if getattr(handler, "_ms_tau_owned", False):
            handler.close()
    root.setLevel(level.upper())
    for handler in handlers:
        root.addHandler(handler)

    logging.captureWarnings(True)
    logging.getLogger("uvicorn.access").disabled = True


def _request_field(scope: Scope, name: bytes) -> str | None:
    for header_name, value in scope.get("headers", ()):
        if header_name.lower() == name:
            return cast(bytes, value).decode("latin-1")
    return None


def _bounded_identifier(value: object) -> str | None:
    normalized = str(value or "").strip()
    if not normalized or len(normalized) > MAX_CORRELATION_LENGTH:
        return None
    return normalized if CORRELATION_PATTERN.fullmatch(normalized) else None


def _request_id(scope: Scope) -> str:
    return _bounded_identifier(_request_field(scope, b"x-request-id")) or str(uuid.uuid4())


def _w3c_id(value: object, length: int) -> str | None:
    """``value`` when it is a W3C trace or span id of ``length`` hex digits, else ``None``."""

    if not isinstance(value, str) or len(value) != length or value == "0" * length:
        return None
    return value if re.fullmatch(r"[0-9a-f]+", value) else None


def _trace_context(scope: Scope) -> tuple[str, str | None, bool]:
    """The request span's trace id, parent span id and sampled flag.

    The parent is the request's ``traceparent``, unless the ASGI server that runs the application
    already recorded a span for the request in the same trace, in ``scope["state"]``: the platform's
    launcher does, and its span is then the parent. That state is set in-process; a request header
    other than ``traceparent`` never names a parent.
    """

    raw = str(_request_field(scope, b"traceparent") or "").strip().lower()
    match = TRACEPARENT_PATTERN.fullmatch(raw)
    inbound: tuple[str, str, bool] | None = None
    if match and match.group(1) != "0" * 32 and match.group(2) != "0" * 16:
        inbound = match.group(1), match.group(2), bool(int(match.group(3), 16) & 1)
    state = scope.get("state")
    if isinstance(state, Mapping):
        server_trace_id = _w3c_id(state.get("trace_id"), 32)
        server_span_id = _w3c_id(state.get("span_id"), 16)
        same_trace = inbound is None or inbound[0] == server_trace_id
        if server_trace_id and server_span_id and same_trace:
            return server_trace_id, server_span_id, inbound[2] if inbound else True
    if inbound is not None:
        return inbound
    # A trace the runtime starts is sampled: it records every span of it (ADR 0031).
    return uuid.uuid4().hex, None, True


def _route_path(scope: Scope) -> str:
    route = scope.get("route")
    route_path = getattr(route, "path", None)
    return str(route_path or "__unmatched__")


def bind_request_log_fields(scope: Scope, **fields: object) -> None:
    """Add safe request-local fields to terminal and nested application logs."""

    state = scope.setdefault("state", {})
    request_fields = state.setdefault("request_log_fields", {})
    if not isinstance(request_fields, dict):
        request_fields = {}
        state["request_log_fields"] = request_fields
    clean = {str(key): value for key, value in fields.items() if value is not None}
    reserved = {
        "component",
        "runtime_kind",
        "request_id",
        "trace_id",
        "span_id",
        "parent_span_id",
        "organization_environment_uid",
    }
    for key, value in clean.items():
        if key not in reserved or key not in request_fields:
            request_fields[key] = value
    clean = {key: request_fields[key] for key in clean if key in request_fields}
    bind_contextvars(**clean)


def bind_request_identity_log_fields(
    scope: Scope,
    *,
    user_uid: str | None,
    auth_outcome: str,
) -> None:
    """Replace the request's identity log fields with what request identity established.

    The access log first describes the caller from gateway headers. A runtime that verifies
    the platform's signed assertion states the verified user, or none, instead.
    """

    state = scope.setdefault("state", {})
    request_fields = state.get("request_log_fields")
    if isinstance(request_fields, dict) and user_uid is None:
        request_fields.pop("user_uid", None)
    if user_uid is None:
        unbind_contextvars("user_uid")
    bind_request_log_fields(
        scope,
        principal_type="user" if user_uid else "anonymous",
        auth_outcome=auth_outcome,
        user_uid=user_uid,
    )


def _content_length(scope: Scope) -> int | None:
    value = _request_field(scope, b"content-length")
    try:
        parsed = int(value) if value is not None else None
    except ValueError:
        return None
    return parsed if parsed is not None and parsed >= 0 else None


def _status_class(status_code: int) -> str:
    return f"{max(1, min(status_code // 100, 9))}xx"


def _outcome(status_code: int, *, disconnected: bool = False) -> str:
    if disconnected:
        return "disconnected"
    if status_code >= 500:
        return "failed"
    if status_code >= 400:
        return "rejected"
    return "success"


class RequestContextMiddleware:
    """Bind request context and emit structured access events for ASGI traffic."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.logger = structlog.get_logger("ms_tau_sdk.http")
        self.active_requests = 0
        self.request_count = 0
        self._probe_health: dict[str, bool] = {}
        self._probe_failure_logged_at: dict[str, float] = {}

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        clear_contextvars()
        request_id = _request_id(scope)
        trace_id, parent_span_id, trace_sampled = _trace_context(scope)
        span_id = new_span_id()
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        state["trace_id"] = trace_id
        state["span_id"] = span_id
        started_at = time.monotonic()
        method = str(scope.get("method") or "").upper()
        status_code = 500
        response_size_bytes = 0
        observed_request_size_bytes = 0
        first_byte_ms: float | None = None
        streaming = False
        disconnected = False
        response_started = False
        terminal_emitted = False
        self.active_requests += 1
        self.request_count += 1

        user_uid = _bounded_identifier(_request_field(scope, b"x-user-uid"))
        service_uid = _bounded_identifier(_request_field(scope, b"x-coding-agent-service-uid"))
        caller_kind = _bounded_identifier(_request_field(scope, b"x-caller-kind"))
        caller_agent_uid = _bounded_identifier(_request_field(scope, b"x-caller-agent-uid"))
        environment_uid = _bounded_identifier(
            _request_field(
                scope,
                b"x-organization-environment-uid",
            )
        )
        base_fields: dict[str, object] = {
            **_environment_context(),
            "component": "ms_tau_sdk.http",
            "runtime_kind": "coding_agent",
            "request_id": request_id,
            "trace_id": trace_id,
            "span_id": span_id,
            "trace_sampled": trace_sampled,
            "http_method": method,
            "protocol": f"HTTP/{scope.get('http_version', '')}",
            "principal_type": "user" if user_uid else "anonymous",
            "auth_outcome": "authenticated" if user_uid else "anonymous",
            "active_requests_at_start": self.active_requests,
            "cold_start": self.request_count == 1,
            "process_uptime_ms": round(
                (time.monotonic() - PROCESS_STARTED_AT) * 1000,
                3,
            ),
        }
        if parent_span_id is not None:
            base_fields["parent_span_id"] = parent_span_id
        if user_uid is not None:
            base_fields["user_uid"] = user_uid
        if service_uid is not None:
            base_fields["coding_agent_service_uid"] = service_uid
        if caller_kind is not None:
            base_fields["caller_kind"] = caller_kind
        if caller_agent_uid is not None:
            base_fields["caller_agent_uid"] = caller_agent_uid
        if environment_uid is not None:
            base_fields["organization_environment_uid"] = environment_uid
            state["organization_environment_uid"] = environment_uid
        request_size = _content_length(scope)
        if request_size is not None:
            base_fields["request_size_bytes"] = request_size
        bind_request_log_fields(scope, **base_fields)

        async def receive_with_context() -> Message:
            nonlocal disconnected, observed_request_size_bytes
            message = await receive()
            if message["type"] == "http.request":
                observed_request_size_bytes += len(message.get("body", b""))
            if message["type"] == "http.disconnect":
                disconnected = True
            return message

        def terminal_fields(*, outcome: str | None = None) -> dict[str, object]:
            request_fields = state.get("request_log_fields")
            fields = (
                {str(key): value for key, value in request_fields.items()}
                if isinstance(request_fields, Mapping)
                else {}
            )
            fields.update(
                {
                    "message": "HTTP request completed",
                    "http_method": method,
                    "route": _route_path(scope),
                    "status_code": status_code,
                    "status_class": _status_class(status_code),
                    "duration_ms": round(
                        (time.monotonic() - started_at) * 1000,
                        3,
                    ),
                    "response_size_bytes": response_size_bytes,
                    "is_streaming": streaming,
                    "client_disconnected": disconnected,
                    "outcome": outcome or _outcome(status_code, disconnected=disconnected),
                }
            )
            fields["request_size_bytes"] = (
                request_size if request_size is not None else observed_request_size_bytes
            )
            if status_code == 422:
                fields["validation_error_count"] = 1
            operation_id = getattr(scope.get("route"), "operation_id", None)
            if operation_id:
                fields["operation_id"] = str(operation_id)[:MAX_CORRELATION_LENGTH]
            if first_byte_ms is not None:
                fields["first_byte_ms"] = first_byte_ms
            return fields

        def log_terminal(event: str, fields: Mapping[str, object]) -> None:
            nonlocal terminal_emitted
            if terminal_emitted:
                return
            terminal_emitted = True
            probe_path = str(scope.get("path") or "")
            if probe_path in PLATFORM_PROBE_PATHS:
                outcome = str(fields.get("outcome") or "")
                raw_status = fields.get("status_code")
                status = raw_status if isinstance(raw_status, int) else 500
                healthy = outcome == "success" and status < 400
                previous = self._probe_health.get(probe_path)
                self._probe_health[probe_path] = healthy
                probe_fields = {
                    key: fields[key]
                    for key in (
                        "component",
                        "runtime_kind",
                        "organization_uid",
                        "code_repository_uid",
                        "organization_environment_uid",
                        "resource_release_uid",
                        "coding_agent_service_uid",
                        "runtime_instance_uid",
                        "runtime_revision",
                        "request_id",
                        "trace_id",
                        "span_id",
                        "status_code",
                        "status_class",
                        "duration_ms",
                        "outcome",
                    )
                    if key in fields
                }
                probe_fields["probe_path"] = probe_path
                if healthy:
                    if previous is False:
                        safe_log(
                            self.logger,
                            "info",
                            "runtime.probe.recovered",
                            message="Runtime probe recovered",
                            **probe_fields,
                        )
                    return

                now = time.monotonic()
                last_logged_at = self._probe_failure_logged_at.get(probe_path)
                should_log = (
                    previous is not False
                    or last_logged_at is None
                    or now - last_logged_at >= PROBE_FAILURE_LOG_INTERVAL_SECONDS
                )
                if should_log:
                    self._probe_failure_logged_at[probe_path] = now
                    safe_log(
                        self.logger,
                        "error" if status >= 500 else "warning",
                        "runtime.probe.failed",
                        message="Runtime probe failed",
                        **probe_fields,
                    )
                return
            if fields.get("outcome") == "failed":
                safe_log(self.logger, "error", event, **dict(fields))
            elif fields.get("outcome") in {"rejected", "cancelled", "disconnected"}:
                safe_log(self.logger, "warning", event, **dict(fields))
            else:
                safe_log(self.logger, "info", event, **dict(fields))

        async def send_with_context(message: Message) -> None:
            nonlocal first_byte_ms, response_size_bytes, response_started
            nonlocal status_code, streaming
            if message["type"] == "http.response.start":
                response_started = True
                status_code = int(message["status"])
                headers = list(message.get("headers", ()))
                if not any(name.lower() == b"x-request-id" for name, _value in headers):
                    headers.append((b"x-request-id", request_id.encode("ascii")))
                message["headers"] = headers
                first_byte_ms = round((time.monotonic() - started_at) * 1000, 3)
                for name, value in headers:
                    if name.lower() == b"content-type":
                        bind_request_log_fields(
                            scope,
                            content_type=value.decode("latin-1").split(";", 1)[0],
                        )
                        break
            elif message["type"] == "http.response.body":
                response_size_bytes += len(message.get("body", b""))
                streaming = streaming or bool(message.get("more_body", False))

            await send(message)

        # The request's span is the current span, so the calls made for it name it as their parent
        # and the request's ``traceparent`` is its parent (ADR 0031).
        request_span = contextlib.ExitStack()
        headers = scope.get("headers", ())
        request_span.enter_context(caller_context_scope(trace_parent_context(headers)))
        request_span.enter_context(span_scope(trace_id, span_id, sampled=trace_sampled))
        try:
            await self.app(scope, receive_with_context, send_with_context)
            log_terminal("http.request.completed", terminal_fields())
        except asyncio.CancelledError:
            log_terminal(
                "http.request.cancelled",
                terminal_fields(outcome="cancelled"),
            )
            raise
        except Exception as error:
            fields = terminal_fields(outcome="failed")
            fields.update(
                message="HTTP request failed",
                error_type=type(error).__name__,
                response_started=response_started,
            )
            log_terminal("http.request.failed", fields)
            raise
        finally:
            self.active_requests -= 1
            request_span.close()
            clear_contextvars()


__all__ = [
    "RequestContextMiddleware",
    "TraceSpan",
    "bind_request_identity_log_fields",
    "bind_request_log_fields",
    "configure_logging",
    "conversation_log_fields",
    "new_span_id",
    "safe_log",
]
