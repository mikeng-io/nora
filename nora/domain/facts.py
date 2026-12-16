"""Share length ceilings with schema and migrations because duplicated literals can agree while
both are wrong.
"""

from __future__ import annotations

# Both limits below apply to CHECK constraints on fact and fact_candidate.

#: `subject_id` and `object_literal` on the `fact` table.
FACT_TERM_CEILING_CHARS = 800

#: `predicate` on the `fact` table.
FACT_PREDICATE_CEILING_CHARS = 200
