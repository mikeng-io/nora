"""Say which tests need real Ory services, and run one CI job's half of them.

A new `tests/integration/test_*_ory.py` joins the `ory-journey` job by its name. An
API change then edits no workflow, planner or list, so it neither conflicts with the
next one nor selects the full suite. These lists are the only copy; the complete suite
runs every file here as well.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

GATE = (
    "tests/contract/test_binding_store_contract.py",
    "tests/contract/test_statement_record_contract.py",
    "tests/contract/test_grant_store_across_processes.py",
    "tests/contract/test_grant_store_contract.py",
    "tests/contract/test_admission_identity_contract.py",
    "tests/contract/test_admission_probe_contract.py",
    "tests/infra/test_managed_admission_sql.py",
    "tests/integration/test_managed_admission_ory.py",
    "tests/integration/test_statement_record_ory.py",
    "tests/integration/test_managed_operator_bootstrap_ory.py",
    "tests/integration/test_managed_identity_journey.py",
    "tests/integration/test_managed_runtime_recovery.py",
    "tests/integration/test_managed_community_cost.py",
    "tests/integration/test_managed_circle_cost.py",
    "tests/integration/test_managed_lineage.py",
    "tests/integration/test_managed_presence.py",
    "tests/integration/test_managed_routes.py",
    "tests/contract/test_binding_store_scoped_contract.py",
    "tests/infra/test_account_link_requests.py",
    "tests/infra/test_link_publication_sql.py",
    "tests/infra/test_managed_otp.py",
    "tests/infra/test_managed_mutation_gate.py",
    "tests/infra/test_kratos_identity_contract.py",
    "tests/infra/test_roster_provisioning_sql.py",
    "tests/infra/test_otp.py",
    "tests/architecture/test_port_fakes_live_in_nora_testing.py",
    "tests/architecture/test_ory_ci.py",
    # Journeys, and among the longest: here so that both jobs take about as long.
    "tests/integration/test_app_sign_in_ory.py",
    "tests/integration/test_client_sign_in_ory.py",
    "tests/integration/test_device_notices_ory.py",
    "tests/integration/test_fresh_proof_ory.py",
)
# Journey tests whose name does not already say `_ory`.
JOURNEY = (
    "tests/integration/test_managed_identity_restore.py",
    "tests/integration/test_managed_analytics.py",
    "tests/contract/test_session_authority_contract.py",
    "tests/contract/test_session_opener_contract.py",
    "tests/integration/test_managed_ingest_authority.py",
    "tests/integration/test_platform_observation_ingest.py",
    "tests/web/test_management_bootstrap.py",
    "tests/web/test_management_auth_bootstrap.py",
    "tests/web/test_management_sessions.py",
    "tests/web/test_management_operator.py",
    "tests/web/test_managed_viewer.py",
    "tests/web/test_managed_otp_flow.py",
    "tests/web/test_managed_ory_credentials.py",
    "tests/web/test_roster_provisioning.py",
    "tests/web/test_holder_links.py",
    "tests/web/test_otp.py",
    "tests/web/test_management_api.py",
    "tests/unit/test_roster_sources.py",
    "tests/unit/test_managed_authority.py",
    "tests/unit/test_managed_identity_handoff.py",
    "tests/unit/test_managed_registration.py",
    "tests/unit/test_account_linking_state.py",
    "tests/unit/test_holder_link.py",
    "tests/unit/test_grouped_account_observation.py",
    "tests/unit/test_link_publication.py",
    "tests/unit/test_management_request.py",
    "tests/unit/test_management_authentication.py",
    "tests/domain/test_management.py",
)
SUPPORT = frozenset({"tests/integration/managed_ory.py"})


def modules(half: str, repo: Path = ROOT) -> list[str]:
    if half == "gate":
        return list(GATE)
    if half != "journey":
        raise ValueError(f"unknown Ory job: {half}")
    named = {
        path.relative_to(repo).as_posix()
        for path in (repo / "tests/integration").glob("test_*_ory.py")
    }
    return [*JOURNEY, *sorted(named - {*GATE, *JOURNEY})]


def needs_ory(path: str) -> bool:
    """Whether a changed test file belongs to an Ory job; a deleted one still counts."""
    return path in SUPPORT or path in GATE or path in JOURNEY or (
        path.startswith("tests/integration/test_") and path.endswith("_ory.py")
    )


def main(args: list[str]) -> int:
    [half] = args
    targets = modules(half)
    if not targets:
        # pytest_gate reads no target as the whole suite.
        raise SystemExit(f"no Ory test modules for {half}")
    os.execv(sys.executable, [  # noqa: S606 -- this interpreter, listed test paths
        sys.executable, "-m", "scripts.pytest_gate", "--junit-dir", "backend-results",
        *targets,
    ])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
