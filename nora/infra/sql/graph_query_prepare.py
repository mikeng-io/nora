"""Install graph storage and prepare the query indexes against DATABASE_URL.

Stop writers for the initial cutover. Subsequent repairs can run online."""

import argparse
import json
import os

from nora.infra.sql.migrations_runner import prepare_claim_revocations, prepare_graph_query_schema


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    phases = parser.add_mutually_exclusive_group()
    phases.add_argument("--claim-revocations", action="store_true")
    phases.add_argument("--reader-indexes", action="store_true")
    args = parser.parse_args()
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is required")
    if args.claim_revocations:
        prepare_claim_revocations(url)
        return
    expand, backfill, index, analyze, rows = prepare_graph_query_schema(
        url, reader_indexes=args.reader_indexes,
    )
    print(json.dumps({
        "expand_seconds": expand, "backfill_seconds": backfill,
        "index_seconds": index, "analyze_seconds": analyze, "routes_updated": rows,
    }))


if __name__ == "__main__":
    main()
