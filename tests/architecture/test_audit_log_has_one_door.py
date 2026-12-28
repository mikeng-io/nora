"""The audit log is written in one module and read in one, where who may see an entry is asked."""

from __future__ import annotations

import re
from pathlib import Path

from nora.agent.ports import OUTPUT_STATUSES
from nora.memory.domain.audit_kinds import TOOL_ENDS

ROOT = Path(__file__).resolve().parents[2]
_NAMES_A_TABLE = re.compile(
    r"\bAUDIT_LOG(_[A-Z]+)?\b|\bSERVICE_INSTANCE\b"
    r"|\b(?i:from|into|update|join)\s+(public\.)?(audit_log|service_instance)\b(?! import)")
_DOORS = {
    "nora/infra/sql/audit_log.py", "nora/infra/sql/audit_log_reads.py",
    # This says which entries go with a unit that is erased.
    "nora/infra/sql/unit_tables.py",
    # These make the tables, and say which login may do what with them.
    "nora/infra/sql/schema_audit_log.py", "nora/infra/sql/schema.py",
}


def test_no_other_module_reads_or_writes_the_tables() -> None:
    found = {
        path.relative_to(ROOT).as_posix() for path in (ROOT / "nora").rglob("*.py")
        if "migrations" not in path.parts and _NAMES_A_TABLE.search(path.read_text("utf-8"))}
    assert found == _DOORS


def test_the_log_knows_every_word_a_tool_may_end_with() -> None:
    assert not OUTPUT_STATUSES - TOOL_ENDS.keys()
