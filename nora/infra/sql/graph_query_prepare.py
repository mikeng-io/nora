"""Install graph storage and prepare the query indexes against DATABASE_URL.

Stop writers for the initial cutover. Subsequent repairs can run online."""

import argparse
import json
import os
import tomllib
from pathlib import Path

from pydantic import ValidationError

from nora.config_wake import WakeConfig
from nora.domain.graph_stimuli import EmissionPolicy
from nora.infra.sql.migrations_runner import prepare_claim_revocations, prepare_graph_query_schema


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    phases = parser.add_mutually_exclusive_group()
    phases.add_argument("--claim-revocations", action="store_true")
    phases.add_argument("--reader-indexes", action="store_true")
    parser.add_argument("--config", type=Path, default=Path("config.toml"),
                        help="the deployment config whose emission policy the replay inputs follow")
    args = parser.parse_args()
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is required")
    if args.claim_revocations:
        prepare_claim_revocations(url)
        return
    try:
        config = tomllib.loads(args.config.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        raise SystemExit(f"{args.config} is unreadable; pass --config") from None
    try:
        wake = WakeConfig.model_validate(config.get("cognition", {}).get("wake", {}))
    except (AttributeError, ValidationError) as exc:
        raise SystemExit(f"{args.config} has an invalid [cognition.wake]: {exc}") from None
    emission = EmissionPolicy(wake.emission)
    expand, backfill, index, analyze, rows = prepare_graph_query_schema(
        url, reader_indexes=args.reader_indexes, emission=emission,
    )
    print(json.dumps({
        "expand_seconds": expand, "backfill_seconds": backfill,
        "index_seconds": index, "analyze_seconds": analyze, "routes_updated": rows,
    }))


if __name__ == "__main__":
    main()
