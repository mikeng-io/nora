"""Share fact and candidate length ceilings between schema and migration because repeated
literals can agree while both are wrong.
"""

from __future__ import annotations

# These bounds are enforced by database constraints.

#: `subject_id` and `object_literal` on the `fact` table.
FACT_TERM_CEILING_CHARS = 800

#: `predicate` on the `fact` table.
FACT_PREDICATE_CEILING_CHARS = 200
