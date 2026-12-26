"""What her computer took and cost in each piece of work, read from her traces and from AWS's own
meter. It changes nothing:

    uv run python computer_times.py --region ap-southeast-1 --stack Nora --hours 1
"""

import argparse
import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3

#: Dollars an hour, from https://aws.amazon.com/bedrock/agentcore/pricing/ (December 2026), and the
#: most that one machine can use.
VCPU, GB = 0.0895, 0.00945
MOST_VCPU, MOST_GB = 2, 8


def by_trace(spans: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Each trace in which a computer was opened, its spans in order. AWS writes its own sums of
    them into the same log group, and those belong to no trace."""
    traces: dict[str, list[dict[str, Any]]] = {}
    for span in spans:
        if "traceId" in span:
            traces.setdefault(span["traceId"], []).append(span)
    return {trace: sorted(held, key=lambda span: int(span["startTimeUnixNano"]))
            for trace, held in traces.items()
            if any(span["name"] == "computer.open" for span in held)}


def summary(spans: list[dict[str, Any]], prices: tuple[float, float, float]) -> dict[str, Any]:
    """Seconds, tokens and cents. The machine's cents are the most it can have cost."""
    def named(name: str) -> list[dict[str, Any]]:
        return [span for span in spans if span["name"] == name]

    def seconds(span: dict[str, Any]) -> float:
        return round(int(span["durationNano"]) / 1e9, 2)

    def tokens(kind: str) -> int:
        return sum(int(span.get("attributes", {}).get(f"gen_ai.usage.{kind}", 0))
                   for span in named("chat"))

    begun = int(named("computer.open")[0]["startTimeUnixNano"])
    ended = max(int(span["startTimeUnixNano"]) + int(span["durationNano"]) for span in spans
                if span["name"].startswith("computer."))
    lived = (ended - begun) / 1e9
    taken, read_back, written = (
        tokens("input_tokens"), tokens("cache_read.input_tokens"), tokens("output_tokens"))
    fresh, back, out = prices
    return {
        "whole_seconds": max(map(seconds, spans)),
        "open_seconds": [seconds(span) for span in named("computer.open")],
        "calls": [f"{span['attributes']['computer.op']} {seconds(span)}"
                  for span in named("computer.call")],
        "machine_seconds": round(lived, 1),
        "machine_cents_at_most": round(
            100 * lived / 3600 * (MOST_VCPU * VCPU + MOST_GB * GB), 4),
        "model_calls": len(named("chat")),
        "tokens_in": taken, "of_them_read_back": read_back, "tokens_out": written,
        "model_cents": round(
            ((taken - read_back) * fresh + read_back * back + written * out) / 10_000, 4)}


def metered_cents(cloudwatch: Any, computer: str, since: datetime, until: datetime) -> float:
    """What all sessions of this computer used, by AWS's meter, which can be an hour late."""
    cents = 0.0
    for metric, price in (("CPUUsed-vCPUHours", VCPU), ("MemoryUsed-GBHours", GB)):
        for found in cloudwatch.get_paginator("list_metrics").paginate(MetricName=metric):
            for each in found["Metrics"]:
                named = {part["Name"]: part["Value"] for part in each["Dimensions"]}
                if set(named) != {"Service", "Resource"} or computer not in named["Resource"]:
                    continue
                points = cloudwatch.get_metric_statistics(
                    **each, StartTime=since, EndTime=until, Period=3600,
                    Statistics=["Sum"])["Datapoints"]
                cents += 100 * price * sum(point["Sum"] for point in points)
    return round(cents, 4)


def main() -> None:
    asked = argparse.ArgumentParser(description=__doc__)
    asked.add_argument("--region", required=True)
    asked.add_argument("--stack", default="Nora")
    asked.add_argument("--hours", type=float, default=1)
    asked.add_argument("--prices", default="0.30,0.30,2.50", help=(
        "dollars for a million tokens taken in, read back and written: Nova 2 Lite's, with what is "
        "read back at the full price unless you give its own"))
    given = asked.parse_args()
    session = boto3.Session(region_name=given.region)
    made = {each["LogicalResourceId"]: each["PhysicalResourceId"] for found in session.client(
        "cloudformation").get_paginator("list_stack_resources").paginate(StackName=given.stack)
        for each in found["StackResourceSummaries"]}
    [group] = [name for logical, name in made.items() if logical.startswith("Spans")]
    until = datetime.now(UTC)
    since = until - timedelta(hours=given.hours)
    spans = [json.loads(event["message"]) for found in session.client("logs").get_paginator(
        "filter_log_events").paginate(
            logGroupName=group, startTime=int(since.timestamp() * 1000),
            endTime=int(until.timestamp() * 1000)) for event in found["events"]]
    fresh, back, out = (float(price) for price in given.prices.split(","))
    for trace, held in by_trace(spans).items():
        print(trace, json.dumps(summary(held, (fresh, back, out)), indent=2))
    print("AWS's meter for all of them, in cents:",
          metered_cents(session.client("cloudwatch"), made["Computer"], since, until))


if __name__ == "__main__":
    main()
