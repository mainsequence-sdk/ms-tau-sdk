from __future__ import annotations

import mainsequence_runtime
import pytest
from fastapi import FastAPI
from mainsequence_runtime import DeploymentHealthMiddleware, DeploymentHealthRouteCollisionError

from ms_tau_sdk.runtime import deployment_health


def test_the_readiness_check_is_published_where_the_runtime_health_answer_reads_it() -> None:
    assert (
        deployment_health.DEPLOYMENT_READINESS_CHECK_STATE_ATTRIBUTE
        == mainsequence_runtime.READINESS_CHECK_STATE_ATTRIBUTE
    )
    assert deployment_health.RUNTIME_HEALTH_ABI_VERSION == (
        mainsequence_runtime.RUNTIME_HEALTH_ABI_VERSION
    )


def test_create_app_puts_the_runtime_health_answer_outside_the_whole_stack(
    sdk_app: FastAPI,
) -> None:
    assert sdk_app.state.mainsequence_runtime_health_abi_version == "1"

    stack = sdk_app.build_middleware_stack()

    assert isinstance(stack, DeploymentHealthMiddleware)
    assert stack.readiness_owner is sdk_app


def test_an_application_that_declares_the_health_path_is_refused_when_it_is_built(
    sdk_app: FastAPI,
) -> None:
    @sdk_app.get("/ms-health-deployment")
    async def own_health() -> dict[str, str]:
        return {"status": "mine"}

    with pytest.raises(DeploymentHealthRouteCollisionError):
        sdk_app.build_middleware_stack()
