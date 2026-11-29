"""Test only: put pending approvals in a runtime's database for the dashboard end-to-end tests.

    SYRION_DATA_DIR=... uv run python -m tests.seed_approvals

It stands in for an agent through the test tools in tests/gateway/support.py. The runtime itself has
no tools registered yet (Phase 2d), so nothing outside the tests can propose an operation. It never
approves anything: that needs the owner's passkey in the dashboard.
"""

from __future__ import annotations

from syrion_runtime.gateway import PermissionGateway, ToolRegistry
from syrion_runtime.settings import get_settings
from syrion_runtime.storage.database import create_db_engine, upgrade_to_head
from tests.gateway.support import DELETE_TOOL, READ_TOOL, make_proposal


def main() -> None:
    settings = get_settings()
    upgrade_to_head(settings.database_url)
    engine = create_db_engine(settings.database_url)
    try:
        agent = PermissionGateway(engine, registry=ToolRegistry([READ_TOOL, DELETE_TOOL]))
        for name in ("roadmap", "budget", "reading-list"):
            agent.propose(make_proposal(target=f"C:\\Vault\\{name}.md"))
        agent.propose(
            make_proposal(
                tool="test.delete",
                target="C:\\Vault\\old-draft.md",
                params={},
                scope="delete: a single file",
                data_read="None",
                data_written_or_sent="The file is removed",
                expected_result="old-draft.md no longer exists",
                risks="The note is gone for good",
            )
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
