"""Run the online graph query migration phases against DATABASE_URL."""

import json
import os

from nora.infra.sql.migrations_runner import prepare_graph_query_schema


def main() -> None:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is required")
    expand, backfill, index, rows = prepare_graph_query_schema(url)
    print(json.dumps({
        "expand_seconds": expand, "backfill_seconds": backfill,
        "index_seconds": index, "routes_updated": rows,
    }))


if __name__ == "__main__":
    main()
