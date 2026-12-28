"""Validated runtime settings."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, DotEnvSettingsSource, NoDecode, SettingsConfigDict

from .errors import ConfigurationError

ENV_FILE = ".env"
ACCESS_TOKEN_ENV = "MAINSEQUENCE_ACCESS_TOKEN"
REFRESH_TOKEN_ENV = "MAINSEQUENCE_REFRESH_TOKEN"
RUNTIME_CREDENTIAL_ID_ENV = "MAINSEQUENCE_RUNTIME_CREDENTIAL_ID"
RUNTIME_IDENTITY_TOKEN_FILE_ENV = "MAINSEQUENCE_RUNTIME_IDENTITY_TOKEN_FILE"
MAINSEQUENCE_CLI_ENV = "MAINSEQUENCE_CLI"
MAINSEQUENCE_CLI_NAME = "mainsequence"
# The variables the platform sets when it hosts the runtime. Their names are the platform's.
CALLER_AUTH_MODE_ENV = "MAINSEQUENCE_CALLER_AUTH_MODE"
CALLER_ASSERTION_ISSUER_ENV = "MAINSEQUENCE_CALLER_ASSERTION_ISSUER"
CALLER_ASSERTION_JWKS_URL_ENV = "MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL"
RESOURCE_RELEASE_UID_ENV = "APP_NAME"
FASTAPI_PUBLIC_BASE_URL_ENV = "FASTAPI_PUBLIC_BASE_URL"
ORGANIZATION_ENVIRONMENT_UID_ENV = "MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID"
A2A_MESSAGE_LIMIT_ENV = "MAINSEQUENCE_A2A_MESSAGE_LIMIT_SECONDS"
# The two custom provider credential hydrate endpoints (ADR 0027): a FastAPI release, in hosted and
# in local mode, or a loopback address of the developer's own, in local mode only. The release is
# named in TAU_, which a workflow file may declare; the platform reserves MAINSEQUENCE_ for what it
# issues, so the earlier name is read only as a fallback, where nothing reserves it (#144).
PROVIDER_CREDENTIAL_HYDRATE_RELEASE_UID_ENV = "TAU_PROVIDER_CREDENTIAL_HYDRATE_RELEASE_UID"
LEGACY_PROVIDER_CREDENTIAL_HYDRATE_RELEASE_UID_ENV = (
    "MAINSEQUENCE_TAU_PROVIDER_CREDENTIAL_HYDRATE_RELEASE_UID"
)
LOCAL_PROVIDER_CREDENTIAL_HYDRATE_URL_ENV = "TAU_LOCAL_PROVIDER_CREDENTIAL_HYDRATE_URL"
# Local mode only: the developer's own applications, by name, at loopback origins (ADR 0032).
LOCAL_MCP_APPLICATIONS_ENV = "TAU_LOCAL_MCP_APPLICATIONS"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
# The name of an application whose MCP an Agent uses, hosted or local (ADR 0021, ADR 0032). It
# is the prefix of the application's tools; `mainsequence` is the platform's own MCP.
MCP_APPLICATION_NAME = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
RESERVED_MCP_APPLICATION_NAMES = frozenset({"mainsequence"})
HOSTED_SIGNAL_ENVS = (
    RESOURCE_RELEASE_UID_ENV,
    FASTAPI_PUBLIC_BASE_URL_ENV,
    CALLER_ASSERTION_ISSUER_ENV,
    CALLER_ASSERTION_JWKS_URL_ENV,
)
LocalAuthSource = Literal["environment", "env_file", "cli"]
RequestIdentityMode = Literal["assertion", "local"]
# Where the process hydrates provider credentials: the platform backend, a release, or a
# loopback address.
ProviderCredentialSource = Literal["mainsequence", "release", "local_address"]


@dataclass(frozen=True, slots=True)
class LocalMCPApplication:
    """An application of the developer's own, named in ``TAU_LOCAL_MCP_APPLICATIONS``.

    It is reached only at its loopback origin and carries no release, so it is never resolved
    by the platform (ADR 0032).
    """

    name: str
    origin: str


class _RepeatedName(ValueError):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


def _refuse_repeated_names(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build a JSON object, refusing a key it names twice instead of keeping the last one."""

    entries: dict[str, object] = {}
    for key, value in pairs:
        if key in entries:
            raise _RepeatedName(key)
        entries[key] = value
    return entries


def _loopback_origin(value: str, setting: str = LOCAL_PROVIDER_CREDENTIAL_HYDRATE_URL_ENV) -> str:
    """Return the origin a local address names, or raise naming ``setting``.

    The value is an ``http`` or ``https`` origin on a loopback host (``127.0.0.1``, ``::1`` or
    ``localhost``) with an optional port, and no path other than ``/``, query, fragment or user
    information. An error never repeats the value, which could hold a password.
    """

    def invalid(reason: str) -> ValueError:
        return ValueError(f"{setting} {reason}")

    if any(character.isspace() for character in value) or "?" in value or "#" in value:
        raise invalid("must be an origin without whitespace, query or fragment")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise invalid("is not a valid http or https origin") from None
    if parts.scheme.lower() not in {"http", "https"}:
        raise invalid("must use http or https")
    if "@" in parts.netloc or parts.username is not None or parts.password is not None:
        raise invalid("must not carry a user name or password")
    host = (parts.hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise invalid("must name a loopback host: 127.0.0.1, ::1 or localhost")
    if port == 0:
        raise invalid("must name a port between 1 and 65535")
    if parts.path not in {"", "/"}:
        raise invalid("must be an origin, with no path")
    netloc = f"[{host}]" if ":" in host else host
    return f"{parts.scheme.lower()}://{netloc}" + (f":{port}" if port is not None else "")


def _default_state_root() -> Path:
    """Return the XDG-style user state directory for SDK-owned runtime state."""
    override = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(override) if override else Path.home() / ".local" / "state"
    return base / "ms-tau-sdk"


def find_mainsequence_cli(explicit: Path | None = None) -> Path | None:
    """Find the Main Sequence CLI that local mode asks for an access token.

    The order is the explicit ``MAINSEQUENCE_CLI`` path, a ``mainsequence`` executable in the
    directory of the running interpreter, then ``mainsequence`` on ``PATH``. The first that
    exists is returned. An explicit path that is not a file is an error, not a fallback.
    """
    if explicit is not None:
        candidate = explicit.expanduser().absolute()
        if not candidate.is_file():
            raise ConfigurationError(
                f"{MAINSEQUENCE_CLI_ENV} is set to {candidate}, which is not an existing file"
            )
        return candidate
    beside_interpreter = (
        shutil.which(MAINSEQUENCE_CLI_NAME, path=str(Path(sys.executable).parent))
        if sys.executable
        else None
    )
    found = beside_interpreter or shutil.which(MAINSEQUENCE_CLI_NAME)
    return Path(found) if found else None


class TauSDKSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
        populate_by_name=True,
        # The input holds credentials, so a validation error names the setting and the problem
        # but never echoes the configured values.
        hide_input_in_errors=True,
    )

    backend_url: str = Field(
        default="https://api.main-sequence.app",
        validation_alias="MAINSEQUENCE_ENDPOINT",
    )
    auth_mode: Literal["runtime_credential", "jwt"] = Field(
        default="runtime_credential",
        validation_alias="MAINSEQUENCE_AUTH_MODE",
    )
    runtime_credential_id: str | None = Field(
        default=None,
        validation_alias=RUNTIME_CREDENTIAL_ID_ENV,
    )
    # The file that holds the runtime's projected workload identity token, the only proof of the
    # runtime credential that the exchange sends. Only the path is a setting: the token is read by
    # each exchange and never kept here.
    runtime_identity_token_file: Path | None = Field(
        default=None,
        validation_alias=RUNTIME_IDENTITY_TOKEN_FILE_ENV,
    )
    access_token: SecretStr | None = Field(
        default=None,
        validation_alias=ACCESS_TOKEN_ENV,
    )
    refresh_token: SecretStr | None = Field(
        default=None,
        validation_alias=REFRESH_TOKEN_ENV,
    )
    mainsequence_cli: Path | None = Field(
        default=None,
        validation_alias=MAINSEQUENCE_CLI_ENV,
    )
    # Caller authentication of a hosted runtime. The platform sets these when it hosts the runtime;
    # `request_identity_mode` applies its rule. An empty value is the same as unset.
    caller_auth_mode: RequestIdentityMode | None = Field(
        default=None,
        validation_alias=CALLER_AUTH_MODE_ENV,
    )
    caller_assertion_issuer: str | None = Field(
        default=None,
        validation_alias=CALLER_ASSERTION_ISSUER_ENV,
    )
    caller_assertion_jwks_url: str | None = Field(
        default=None,
        validation_alias=CALLER_ASSERTION_JWKS_URL_ENV,
    )
    resource_release_uid: str | None = Field(
        default=None,
        validation_alias=RESOURCE_RELEASE_UID_ENV,
    )
    fastapi_public_base_url: str | None = Field(
        default=None,
        validation_alias=FASTAPI_PUBLIC_BASE_URL_ENV,
    )
    organization_environment_uid: str | None = Field(
        default=None,
        validation_alias=ORGANIZATION_ENVIRONMENT_UID_ENV,
    )
    # The platform's limit for a direct A2A Message, which holds its request open until the Agent
    # answers. The platform sets it when it hosts the runtime; unset means no platform limit.
    a2a_message_limit_seconds: float | None = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        validation_alias=A2A_MESSAGE_LIMIT_ENV,
    )
    # How long a team membership answer may be reused across requests (ADR-0019, #103). The
    # application chooses; 0 reuses an answer only within the same request.
    team_membership_cache_seconds: float = Field(
        default=0,
        ge=0,
        allow_inf_nan=False,
        validation_alias="TAU_TEAM_MEMBERSHIP_CACHE_SECONDS",
    )
    # The two baggage keys an application uses to name the person a call is for: the issuer's and
    # the subject's (ADR 0028). Set, a request to a session with a subowner must name the same pair
    # in its baggage. Unset, the runtime gives baggage no meaning, as ADR-0057 asks.
    subowner_baggage_keys: tuple[str, str] | None = Field(
        default=None,
        validation_alias="TAU_SUBOWNER_BAGGAGE_KEYS",
    )
    # The FastAPI release that serves provider credential hydration instead of the platform
    # backend, in hosted and in local mode (ADR 0027). Unset means the platform backend.
    provider_credential_hydrate_release_uid: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            PROVIDER_CREDENTIAL_HYDRATE_RELEASE_UID_ENV,
            LEGACY_PROVIDER_CREDENTIAL_HYDRATE_RELEASE_UID_ENV,
        ),
    )
    # Local mode only: the developer's own loopback service that serves provider credential
    # hydration instead of the platform backend (ADR 0027, amended 2026-11-10). Kept as its
    # origin.
    local_provider_credential_hydrate_url: str | None = Field(
        default=None,
        validation_alias=LOCAL_PROVIDER_CREDENTIAL_HYDRATE_URL_ENV,
    )
    # Local mode only: the developer's own applications whose MCP the Agent uses, each by name at
    # a loopback origin, in the order the setting names them (ADR 0032). The setting is a JSON
    # object, read here rather than decoded first, so that a name it repeats is refused.
    local_mcp_applications: Annotated[tuple[LocalMCPApplication, ...], NoDecode] = Field(
        default=(),
        validation_alias=LOCAL_MCP_APPLICATIONS_ENV,
    )
    local_mode: bool = Field(default=False, validation_alias="TAU_LOCAL_MODE")
    exclude_base_tools: bool = Field(default=False, validation_alias="TAU_EXCLUDE_BASE_TOOLS")
    exclude_mainsequence_mcp: bool = Field(
        default=False,
        validation_alias="TAU_EXCLUDE_MAINSEQUENCE_MCP",
    )
    # Read the repository as a coding harness: its `AGENTS.md` files and `.agents/` join the
    # Agent's `.tau` resources (ADR 0025). Off, the Agent reads `.tau` alone.
    include_development_resources: bool = Field(
        default=False,
        validation_alias="TAU_INCLUDE_DEVELOPMENT_RESOURCES",
    )
    local_custom_id: str | None = Field(default=None, validation_alias="TAU_LOCAL_CUSTOM_ID")
    local_organization_environment_uid: str | None = Field(
        default=None, validation_alias="TAU_LOCAL_ORGANIZATION_ENVIRONMENT_UID"
    )
    local_provider: str | None = Field(default=None, validation_alias="TAU_LOCAL_PROVIDER")
    local_model: str | None = Field(default=None, validation_alias="TAU_LOCAL_MODEL")
    local_thinking: (
        Literal[
            "off",
            "minimal",
            "low",
            "medium",
            "high",
            "xhigh",
            "max",
        ]
        | None
    ) = Field(default=None, validation_alias="TAU_LOCAL_THINKING")
    local_state_root: Path = Field(
        default_factory=lambda: Path.home() / ".tau" / "mainsequence",
        validation_alias="TAU_LOCAL_STATE_ROOT",
    )
    state_root: Path = Field(
        default_factory=_default_state_root,
        validation_alias="MAINSEQUENCE_TAU_STATE_ROOT",
    )
    host: str = Field(default="0.0.0.0", validation_alias="MAINSEQUENCE_TAU_HOST")
    port: int = Field(default=8787, validation_alias="MAINSEQUENCE_TAU_PORT")
    trusted_origins: tuple[str, ...] = Field(
        default=(),
        validation_alias="MAINSEQUENCE_TAU_TRUSTED_ORIGINS",
    )
    workspace: Path = Field(
        default_factory=Path.cwd,
        validation_alias="MAINSEQUENCE_TAU_WORKSPACE",
    )
    a2a_asset_root: Path = Field(
        default=Path("/tmp/ms-tau-a2a-assets"),
        validation_alias="MAINSEQUENCE_TAU_A2A_ASSET_ROOT",
    )
    a2a_max_inline_file_bytes: int = Field(
        default=20 * 1024 * 1024,
        validation_alias="MAINSEQUENCE_TAU_A2A_MAX_INLINE_FILE_BYTES",
    )
    a2a_max_aggregate_file_bytes: int = Field(
        default=40 * 1024 * 1024,
        gt=0,
        validation_alias="MAINSEQUENCE_TAU_A2A_MAX_AGGREGATE_FILE_BYTES",
    )
    a2a_max_inline_file_count: int = Field(
        default=8,
        ge=1,
        le=64,
        validation_alias="MAINSEQUENCE_TAU_A2A_MAX_INLINE_FILE_COUNT",
    )
    log_level: str = Field(default="INFO", validation_alias="MAINSEQUENCE_TAU_LOG_LEVEL")
    log_machine_sink: bool = Field(
        default=True,
        validation_alias="MAINSEQUENCE_TAU_LOG_MACHINE_SINK",
    )
    log_human_sink: bool = Field(
        default=False,
        validation_alias="MAINSEQUENCE_TAU_LOG_HUMAN_SINK",
    )
    log_payloads: bool = Field(
        default=False,
        validation_alias="MAINSEQUENCE_TAU_LOG_PAYLOADS",
    )
    backend_connect_timeout_seconds: float = Field(
        default=10.0,
        gt=0,
        validation_alias="MAINSEQUENCE_TAU_BACKEND_CONNECT_TIMEOUT_SECONDS",
    )
    backend_read_timeout_seconds: float = Field(
        default=60.0,
        gt=0,
        allow_inf_nan=False,
        validation_alias="MAINSEQUENCE_TAU_BACKEND_READ_TIMEOUT_SECONDS",
    )
    backend_write_timeout_seconds: float = Field(
        default=60.0,
        gt=0,
        validation_alias="MAINSEQUENCE_TAU_BACKEND_WRITE_TIMEOUT_SECONDS",
    )
    backend_pool_timeout_seconds: float = Field(
        default=10.0,
        gt=0,
        validation_alias="MAINSEQUENCE_TAU_BACKEND_POOL_TIMEOUT_SECONDS",
    )
    provider_timeout_seconds: float = Field(
        default=60.0,
        gt=0,
        validation_alias="MAINSEQUENCE_TAU_PROVIDER_TIMEOUT_SECONDS",
    )
    mcp_read_concurrency: int = Field(
        default=8,
        ge=1,
        validation_alias="MAINSEQUENCE_TAU_MCP_READ_CONCURRENCY",
    )
    # How long an application tool may run when its tool declares no time limit (ADR 0022).
    mcp_tool_timeout_seconds: float = Field(
        default=60.0,
        gt=0,
        validation_alias="TAU_MCP_TOOL_TIMEOUT_SECONDS",
    )
    # How long a starting release is waited for when this is not set and the platform states no
    # expected start time. Set, it is the limit; unset, the platform's expectation decides.
    mcp_application_ready_timeout_seconds: float = Field(
        default=300.0,
        gt=0,
        allow_inf_nan=False,
        validation_alias="TAU_MCP_APPLICATION_READY_TIMEOUT_SECONDS",
    )
    backend_max_response_bytes: int = Field(
        default=10 * 1024 * 1024,
        gt=0,
        validation_alias="MAINSEQUENCE_TAU_BACKEND_MAX_RESPONSE_BYTES",
    )
    startup_dependencies_enabled: bool = Field(
        default=True,
        validation_alias="MAINSEQUENCE_TAU_STARTUP_DEPENDENCIES_ENABLED",
    )
    session_entry_batch_max_entries: int = Field(
        default=100,
        ge=1,
        le=100,
        validation_alias="MAINSEQUENCE_TAU_SESSION_ENTRY_BATCH_MAX_ENTRIES",
    )
    session_entry_batch_max_bytes: int = Field(
        default=8 * 1024 * 1024,
        gt=0,
        le=8 * 1024 * 1024,
        validation_alias="MAINSEQUENCE_TAU_SESSION_ENTRY_BATCH_MAX_BYTES",
    )
    max_turn_output_bytes: int = Field(
        default=4 * 1024 * 1024,
        gt=0,
        validation_alias="MAINSEQUENCE_TAU_MAX_TURN_OUTPUT_BYTES",
    )
    a2a_task_output_flush_interval_ms: int = Field(
        default=200,
        ge=25,
        le=5000,
        validation_alias="MAINSEQUENCE_TAU_A2A_TASK_OUTPUT_FLUSH_INTERVAL_MS",
    )
    a2a_task_output_flush_bytes: int = Field(
        default=8 * 1024,
        ge=256,
        le=1024 * 1024,
        validation_alias="MAINSEQUENCE_TAU_A2A_TASK_OUTPUT_FLUSH_BYTES",
    )
    a2a_task_event_poll_interval_seconds: float = Field(
        default=0.5,
        ge=0.05,
        le=10,
        validation_alias="MAINSEQUENCE_TAU_A2A_TASK_EVENT_POLL_SECONDS",
    )
    a2a_task_wait_timeout_seconds: float = Field(
        default=30.0,
        ge=0.1,
        le=300,
        validation_alias="MAINSEQUENCE_TAU_A2A_TASK_WAIT_TIMEOUT_SECONDS",
    )
    local_a2a_task_reconcile_interval_seconds: float = Field(
        default=5.0,
        ge=0.1,
        le=60,
        validation_alias="TAU_LOCAL_A2A_TASK_RECONCILE_INTERVAL_SECONDS",
    )
    local_a2a_task_stale_after_seconds: float = Field(
        default=120.0,
        ge=1,
        validation_alias="TAU_LOCAL_A2A_TASK_STALE_AFTER_SECONDS",
    )
    local_a2a_task_pending_timeout_seconds: float = Field(
        default=300.0,
        ge=1,
        validation_alias="TAU_LOCAL_A2A_TASK_PENDING_TIMEOUT_SECONDS",
    )
    local_a2a_task_max_recovery_attempts: int = Field(
        default=3,
        ge=1,
        le=20,
        validation_alias="TAU_LOCAL_A2A_TASK_MAX_RECOVERY_ATTEMPTS",
    )
    runtime_lease_ttl_seconds: int = Field(
        default=90,
        ge=10,
        validation_alias="MAINSEQUENCE_TAU_SESSION_LEASE_TTL_SECONDS",
    )
    runtime_lease_renew_interval_seconds: int = Field(
        default=30,
        ge=1,
        validation_alias="MAINSEQUENCE_TAU_SESSION_LEASE_RENEW_SECONDS",
    )
    session_idle_ttl_seconds: int = Field(
        default=900,
        ge=1,
        validation_alias="MAINSEQUENCE_TAU_SESSION_IDLE_TTL_SECONDS",
    )
    session_eviction_interval_seconds: int = Field(
        default=30,
        ge=1,
        validation_alias="MAINSEQUENCE_TAU_SESSION_EVICTION_INTERVAL_SECONDS",
    )
    turn_timeout_seconds: int = Field(
        default=900,
        ge=1,
        validation_alias="MAINSEQUENCE_TAU_TURN_TIMEOUT_SECONDS",
    )
    shutdown_grace_seconds: int = Field(
        default=30,
        ge=1,
        validation_alias="MAINSEQUENCE_TAU_SHUTDOWN_GRACE_SECONDS",
    )

    @field_validator("backend_url")
    @classmethod
    def normalize_backend_url(cls, value: str) -> str:
        return value.rstrip("/")

    @field_validator("trusted_origins", mode="before")
    @classmethod
    def parse_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(item.strip() for item in value.split(",") if item.strip())
        return value

    @field_validator("subowner_baggage_keys", mode="before")
    @classmethod
    def parse_subowner_baggage_keys(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, str):
            if not value.strip():
                return None
            value = tuple(item.strip() for item in value.split(","))
        if isinstance(value, list | tuple):
            keys = tuple(str(item).strip() for item in value)
            if len(keys) != 2 or not all(keys) or keys[0] == keys[1]:
                raise ValueError(
                    "TAU_SUBOWNER_BAGGAGE_KEYS names exactly two different baggage keys, "
                    "the issuer's then the subject's, separated by a comma"
                )
            return keys
        return value

    @field_validator("workspace")
    @classmethod
    def validate_workspace(cls, value: Path) -> Path:
        candidate = value.expanduser()
        try:
            workspace = candidate.resolve(strict=True)
        except OSError as error:
            raise ValueError(f"Workspace does not exist: {candidate}") from error
        if not workspace.is_dir():
            raise ValueError(f"Workspace is not a directory: {workspace}")
        if not os.access(workspace, os.R_OK):
            raise ValueError(f"Workspace is not readable: {workspace}")
        return workspace

    @field_validator("local_provider", "local_model")
    @classmethod
    def normalize_local_selection(cls, value: str | None) -> str | None:
        normalized = str(value or "").strip()
        return normalized or None

    @field_validator("mainsequence_cli", "runtime_identity_token_file", mode="before")
    @classmethod
    def ignore_blank_paths(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("caller_auth_mode", mode="before")
    @classmethod
    def ignore_empty_caller_auth_mode(cls, value: object) -> object:
        # Only an empty value counts as unset, as for the platform launcher. Any other value must
        # name a mode exactly.
        return None if value == "" else value

    @field_validator("a2a_message_limit_seconds", mode="before")
    @classmethod
    def ignore_empty_message_limit(cls, value: object) -> object:
        # Only an empty value counts as unset. Any other value must be a number of seconds.
        return None if value == "" else value

    @field_validator("provider_credential_hydrate_release_uid", mode="before")
    @classmethod
    def validate_hydrate_release_uid(cls, value: object) -> object:
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        try:
            canonical = str(uuid.UUID(text))
        except ValueError:
            canonical = ""
        if canonical != text.lower():
            raise ValueError(
                f"{PROVIDER_CREDENTIAL_HYDRATE_RELEASE_UID_ENV} (or "
                f"{LEGACY_PROVIDER_CREDENTIAL_HYDRATE_RELEASE_UID_ENV}) must be the UID of a "
                "FastAPI release, such as 7d1c2f4e-0b6a-4f0e-9a51-3c2d8e9b1a77"
            )
        return canonical

    @field_validator("local_provider_credential_hydrate_url", mode="before")
    @classmethod
    def validate_local_hydrate_url(cls, value: object) -> object:
        if value is None:
            return None
        text = str(value).strip()
        return _loopback_origin(text) if text else None

    @field_validator("local_mcp_applications", mode="before")
    @classmethod
    def parse_local_mcp_applications(cls, value: object) -> object:
        if value is None:
            return ()
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return ()
            try:
                value = json.loads(text, object_pairs_hook=_refuse_repeated_names)
            except _RepeatedName as error:
                raise ValueError(
                    f"{LOCAL_MCP_APPLICATIONS_ENV} names the application {error.name!r} twice"
                ) from None
            except (ValueError, RecursionError):
                raise ValueError(
                    f"{LOCAL_MCP_APPLICATIONS_ENV} must be a JSON object from application name "
                    'to loopback origin, such as {"orders": "http://127.0.0.1:8000"}'
                ) from None
        if isinstance(value, list | tuple) and all(
            isinstance(item, LocalMCPApplication) for item in value
        ):
            value = {item.name: item.origin for item in value}
        if not isinstance(value, Mapping):
            raise ValueError(
                f"{LOCAL_MCP_APPLICATIONS_ENV} must be a JSON object from application name to "
                "loopback origin"
            )
        applications: list[LocalMCPApplication] = []
        for name, origin in value.items():
            if (
                not isinstance(name, str)
                or not MCP_APPLICATION_NAME.fullmatch(name)
                or name in RESERVED_MCP_APPLICATION_NAMES
            ):
                raise ValueError(
                    f"{LOCAL_MCP_APPLICATIONS_ENV} names an invalid application {name!r}: a "
                    "name is a lowercase letter, then up to 39 lowercase letters, digits or "
                    "underscores, and not mainsequence"
                )
            if not isinstance(origin, str) or not origin.strip():
                raise ValueError(
                    f"{LOCAL_MCP_APPLICATIONS_ENV} must give the application {name!r} its "
                    "loopback origin as a string"
                )
            applications.append(
                LocalMCPApplication(
                    name=name,
                    origin=_loopback_origin(
                        origin.strip(),
                        setting=f"{LOCAL_MCP_APPLICATIONS_ENV} application {name!r}",
                    ),
                )
            )
        return tuple(applications)

    @field_validator("local_state_root", "state_root")
    @classmethod
    def normalize_state_roots(cls, value: Path) -> Path:
        return value.expanduser().resolve()

    @model_validator(mode="after")
    def validate_runtime_contract(self) -> TauSDKSettings:
        if self.runtime_lease_renew_interval_seconds >= self.runtime_lease_ttl_seconds:
            raise ValueError(
                "MAINSEQUENCE_TAU_SESSION_LEASE_RENEW_SECONDS must be less than "
                "MAINSEQUENCE_TAU_SESSION_LEASE_TTL_SECONDS"
            )
        if not self.log_machine_sink and not self.log_human_sink:
            raise ValueError("At least one Main Sequence TAU SDK logging sink must be enabled")
        if self.local_provider_credential_hydrate_url is not None:
            if not self.local_mode:
                raise ValueError(
                    f"{LOCAL_PROVIDER_CREDENTIAL_HYDRATE_URL_ENV} is valid only with "
                    "TAU_LOCAL_MODE=true"
                )
            if self.provider_credential_hydrate_release_uid is not None:
                raise ValueError(
                    f"{LOCAL_PROVIDER_CREDENTIAL_HYDRATE_URL_ENV} and "
                    f"{PROVIDER_CREDENTIAL_HYDRATE_RELEASE_UID_ENV} both name a provider "
                    "credential hydrate endpoint. Set one of them"
                )
        if self.local_mcp_applications and not self.local_mode:
            raise ValueError(f"{LOCAL_MCP_APPLICATIONS_ENV} is valid only with TAU_LOCAL_MODE=true")
        if self.local_mode:
            if self.auth_mode != "jwt":
                raise ValueError("TAU_LOCAL_MODE requires MAINSEQUENCE_AUTH_MODE=jwt")
            if self.request_identity_mode == "assertion":
                raise ValueError(
                    "TAU_LOCAL_MODE cannot run with hosted caller authentication. Unset "
                    f"{CALLER_AUTH_MODE_ENV}=assertion and {', '.join(HOSTED_SIGNAL_ENVS)}: "
                    "the platform sets them only when it hosts the runtime"
                )
            if self.a2a_message_limit_seconds is not None:
                raise ValueError(
                    "TAU_LOCAL_MODE has no platform Message limit. Unset "
                    f"{A2A_MESSAGE_LIMIT_ENV}: the platform sets it only when it hosts the runtime"
                )
            if self.host == "0.0.0.0" and "host" not in self.model_fields_set:
                self.host = "127.0.0.1"
        elif self.auth_mode != "runtime_credential":
            raise ValueError(
                "MAINSEQUENCE_AUTH_MODE=jwt is supported only when TAU_LOCAL_MODE=true"
            )
        return self

    def _local_tokens(self) -> dict[str, str]:
        """Return the configured local user tokens by environment variable name."""
        configured: dict[str, str] = {}
        for name, secret in (
            (ACCESS_TOKEN_ENV, self.access_token),
            (REFRESH_TOKEN_ENV, self.refresh_token),
        ):
            value = secret.get_secret_value() if secret is not None else ""
            if value.strip():
                configured[name] = value
        return configured

    def env_file_token_names(self) -> tuple[str, ...]:
        """Name the configured local tokens that were read from the project ``.env`` file.

        A token is attributed to the file when the process environment does not define its
        variable and the file holds the configured value. Only names are returned.
        """
        from_settings = {
            name: value for name, value in self._local_tokens().items() if name not in os.environ
        }
        if not from_settings:
            return ()
        try:
            file_values = DotEnvSettingsSource(type(self))()
        except (OSError, ValueError):
            return ()
        return tuple(
            name for name, value in from_settings.items() if file_values.get(name) == value
        )

    def uses_cli_session(self) -> bool:
        """Whether local mode, with no token configured, asks a Main Sequence CLI for one."""
        return not self._local_tokens()

    def local_auth_source(self) -> LocalAuthSource:
        """Name where local mode takes its Main Sequence credentials from, never a value.

        ``cli`` means no token is configured and a Main Sequence CLI supplies the access
        token. ``env_file`` means a configured token was read from the project ``.env`` file.
        ``environment`` means the token pair was handed to the process.
        """
        if self.uses_cli_session():
            return "cli"
        return "env_file" if self.env_file_token_names() else "environment"

    def mainsequence_cli_path(self) -> Path:
        """Return the Main Sequence CLI local mode asks for a token, or say how to get one."""
        cli = find_mainsequence_cli(self.mainsequence_cli)
        if cli is None:
            raise ConfigurationError(
                "Local mode has no Main Sequence credentials. "
                f"{ACCESS_TOKEN_ENV} and {REFRESH_TOKEN_ENV} are not set, and no Main Sequence "
                "CLI was found beside the Python interpreter or on PATH. Use one of three "
                "ways: install a Main Sequence CLI that has `mainsequence auth token` and run "
                f"`mainsequence login`; set {MAINSEQUENCE_CLI_ENV} to the path of such a CLI; "
                f"or provide {ACCESS_TOKEN_ENV} and {REFRESH_TOKEN_ENV} in the environment."
            )
        return cli

    def validate_runtime_auth(self) -> None:
        if self.local_mode:
            tokens = self._local_tokens()
            # One token without the other is an incomplete pair. No token at all selects the
            # Main Sequence CLI, which must then be present.
            missing = (
                [name for name in (ACCESS_TOKEN_ENV, REFRESH_TOKEN_ENV) if name not in tokens]
                if tokens
                else []
            )
            # The provider and model are the model a new session starts on, and are optional as a
            # pair: without them each session runs only once a model is selected for it. Thinking
            # and the credential name qualify that model, so they need it.
            if self.local_provider and not self.local_model:
                missing.append("TAU_LOCAL_MODEL")
            elif self.local_model and not self.local_provider:
                missing.append("TAU_LOCAL_PROVIDER")
            elif not self.local_provider:
                qualifiers = [
                    name
                    for name, value in (
                        ("TAU_LOCAL_THINKING", self.local_thinking),
                        ("TAU_LOCAL_CUSTOM_ID", self.local_custom_id),
                    )
                    if value
                ]
                if qualifiers:
                    raise ConfigurationError(
                        "Local mode settings that need TAU_LOCAL_PROVIDER and TAU_LOCAL_MODEL: "
                        + ", ".join(qualifiers)
                    )
            if missing:
                raise ConfigurationError("Missing local mode settings: " + ", ".join(missing))
            if not tokens:
                self.mainsequence_cli_path()
            return
        missing = []
        if not self.runtime_credential_id:
            missing.append(RUNTIME_CREDENTIAL_ID_ENV)
        # The credential is proven only with the projected workload identity token. The file itself
        # is read, and a missing or empty file reported, by each exchange, because the token is
        # rotated.
        if self.runtime_identity_token_file is None:
            missing.append(RUNTIME_IDENTITY_TOKEN_FILE_ENV)
        if missing:
            raise ConfigurationError("Missing runtime credential settings: " + ", ".join(missing))

    @property
    def request_identity_mode(self) -> RequestIdentityMode:
        """Name how requests are authenticated: ``assertion`` when hosted, ``local`` otherwise.

        This is the platform launcher's rule. The runtime is hosted when
        ``MAINSEQUENCE_CALLER_AUTH_MODE=assertion`` or when any of ``APP_NAME``,
        ``FASTAPI_PUBLIC_BASE_URL``, ``MAINSEQUENCE_CALLER_ASSERTION_ISSUER`` or
        ``MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL`` is set. A hosted runtime verifies the
        platform's signed assertion on every request; ``local`` keeps the request handling of a
        runtime that is not hosted.
        """
        hosted = self.caller_auth_mode == "assertion" or any(
            (
                self.resource_release_uid,
                self.fastapi_public_base_url,
                self.caller_assertion_issuer,
                self.caller_assertion_jwks_url,
            )
        )
        return "assertion" if hosted else "local"

    @property
    def provider_credential_source(self) -> ProviderCredentialSource:
        """Name where provider credentials are hydrated from, never an address or a value.

        ``mainsequence`` is the platform backend. ``release`` is the FastAPI release
        ``TAU_PROVIDER_CREDENTIAL_HYDRATE_RELEASE_UID`` names. ``local_address`` is the
        loopback service ``TAU_LOCAL_PROVIDER_CREDENTIAL_HYDRATE_URL`` names, in local mode.
        """

        if self.provider_credential_hydrate_release_uid is not None:
            return "release"
        if self.local_provider_credential_hydrate_url is not None:
            return "local_address"
        return "mainsequence"

    @property
    def workspace_digest(self) -> str:
        return sha256(str(self.workspace).encode("utf-8")).hexdigest()[:12]

    @property
    def tau_state_home(self) -> Path:
        """Return the writable Tau home holding this workspace's runtime state.

        Tau keeps durable runtime data (built-in extension state, provider
        credentials, project trust, diagnostics) under one home directory. That
        home must never be the packaged resource directory: an installed wheel
        lives in site-packages, which is read-only on hardened installs and must
        not mutate itself at runtime.
        """
        return self.state_root / self.workspace_digest

    @property
    def local_state_path(self) -> Path:
        return self.local_state_root / self.workspace_digest / "runtime.sqlite3"

    @property
    def local_log_path(self) -> Path:
        return self.local_state_root / self.workspace_digest / "logs" / "tau.jsonl"

    @property
    def local_agent_uid(self) -> str:
        """The unregistered Agent identity local mode reports for this workspace."""
        return f"local-agent-{self.workspace_digest}"

    @property
    def loopback_bind(self) -> bool:
        return self.host.strip().lower() in {"127.0.0.1", "::1", "localhost"}

    def local_session_uid(self, requested: str | None) -> str:
        value = str(requested or "default").strip() or "default"
        prefix = f"local-{self.workspace_digest}-"
        if value.startswith(prefix):
            return value
        suffix = sha256(value.encode("utf-8")).hexdigest()[:16] if value != "default" else value
        return f"{prefix}{suffix}"


@lru_cache
def get_settings() -> TauSDKSettings:
    return TauSDKSettings()
