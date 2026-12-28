from __future__ import annotations

import re
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
MARKDOWN_LINK = re.compile(r"\[[^]]+\]\(([^)]+)\)")


def _active_documents() -> list[Path]:
    documents = [REPOSITORY_ROOT / "README.md", REPOSITORY_ROOT / "CHANGELOG.md"]
    documents.extend((REPOSITORY_ROOT / "docs").rglob("*.md"))
    return documents


def test_active_documentation_local_links_resolve() -> None:
    missing: list[str] = []
    for document in _active_documents():
        for target in MARKDOWN_LINK.findall(document.read_text(encoding="utf-8")):
            path_text = target.split("#", 1)[0]
            if not path_text or "://" in path_text:
                continue
            target_path = (document.parent / path_text).resolve()
            if not target_path.exists():
                missing.append(f"{document.relative_to(REPOSITORY_ROOT)} -> {target}")

    assert missing == []


def test_active_adr_index_lists_the_complete_sdk_decision_set() -> None:
    active_adrs = {
        path.name for path in (REPOSITORY_ROOT / "docs/adrs").glob("[0-9][0-9][0-9][0-9]-*.md")
    }

    assert active_adrs == {
        "0001-workspace-bound-python-sdk.md",
        "0002-runtime-and-protocol-contracts.md",
        "0003-tau-native-project-configuration.md",
        "0004-minimal-bundled-tool-boundary.md",
        "0005-authenticated-local-development-mode.md",
        "0006-sdk-owned-agent-development-skills.md",
        "0007-retire-agent-targeted-sessionless-responses.md",
        "0008-tau-board-local-development-companion.md",
        "0009-tau-board-session-model-and-task-timeline.md",
        "0010-bundle-tau-board-in-sdk-distribution.md",
        "0011-independent-base-tool-and-main-sequence-mcp-exclusion.md",
        "0012-tau-board-agent-inspection-and-project-tool-workbench.md",
        "0013-guaranteed-a2a-task-terminalization-and-failure-observability.md",
        "0014-human-readable-a2a-task-history-and-execution-narratives.md",
        "0015-job-hosted-batch-execution.md",
        "0016-version-locked-tau-provider-error-compatibility.md",
        "0017-local-direct-a2a-conversation-discovery.md",
        "0018-reload-safe-local-chat-sessions.md",
        "0019-verified-request-identity-and-session-ownership.md",
        "0021-mcp-connections-on-the-persons-identity.md",
        "0022-mcp-application-tool-call-limits-and-failures.md",
        "0023-skills-and-resources-of-declared-applications.md",
        "0024-chat-attachments-and-authorized-content-delivery.md",
        "0025-runtime-resources-only-from-tau.md",
        "0026-per-agent-runtime-resources-from-the-workflow-declaration.md",
        "0027-custom-provider-credential-hydrate-endpoints.md",
        "0028-session-subowners-in-the-runtime.md",
        "0029-models-tau-does-not-list-run-from-the-provider-control.md",
        "0030-hosted-model-calls-go-through-a-relay.md",
        "0031-the-agents-hops-in-a-platform-trace.md",
        "0032-local-applications-in-local-mode.md",
        "0033-deployment-health-from-the-shared-runtime-library.md",
    }
