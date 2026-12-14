---
name: nora-readback
description: Reads back the evidence that a Nora turn, background pass, deploy or fix did what is claimed, from the active trace and metric store, Postgres rows and container logs on nora-host. Load when a task says read back, verify it ran, check the trace, is it live, did it write, count tool calls, or measure tokens, cache or cost. Not for building, recreating or rolling back containers (nora-deploy).
---

# nora-readback

For the [first real run](../../../docs/engineering/orchestration.md#run-the-real-thing-first),
verify the input and output at the actual revision before summarizing them.

For database contention, record held election sessions separately from active queries, compare a normal background tick with foreground progress, and inspect executed work on generated history locally. LIMIT and EXPLAIN cost alone do not measure execution. PostgreSQL internal recovery needs logs or backend continuity; postmaster start time and Docker restart count can remain unchanged.

`docs/operations/observability.md` is the map (the three signals, Reading it back, When
a span is missing). This skill is the procedure and the traps. Before reading
anything, write down what a positive result would look like; a null from an
instrument that cannot see the thing is not evidence
([measurement and failure](../../../docs/engineering/code-standards.md#measurement-and-failure)).

- Credentials are named by env var only; never print, copy or paste a value.
  Run authenticated reads ON nora-host so the key never leaves it.
- Write each response to a fresh owner-only directory (`D=$(mktemp -d)`), check
  the transport and response status, parse only that new file, then remove the
  directory. A shared fixed path can hold someone else's or an older response.
- Report each claim as: store, query, window, reading, VERIFIED / UNVERIFIED /
  FAILED.

## 1. Pick the store by the question

Read the active deployment's tracing endpoint and route by it; a merged migration
does not prove the host has switched. On SigNoz, use its official MCP with a
read-only API key for traces, logs and metrics. §2 and §3 are the
Langfuse/Prometheus recipes, for a deployment still on them and retained history.

For a SigNoz investigation, first record the time window, service and deployed
version. Find the error/log, follow its trace ID to the complete root and
children, and compare model-leaf usage with trace totals (agent summaries must
not add a second charge). Missing usage or model pricing is unknown. Compare
Sentry's error trace ID to that same root; never infer correlation from a
matching timestamp. Query retained logs across the recreation time, not just
the current container's stdout. An empty result needs a positive control for
that service and signal before it can support a conclusion. Backend setup and
the cutover sequence live in `docs/operations/observability.md`; do not operate a second
alert stack from this skill.

| question | store | what it cannot tell you |
|---|---|---|
| what happened in THIS turn, in what order, at what cost | trace store | in Langfuse, anything that is not a model call (plumbing is dropped) |
| did a path run, how often, with what outcome | metric counter | in Prometheus, anything before the last restart |
| what was written, and is it still there | Postgres row | why it was written |
| what one line of code saw | container log | counts (a log line is not a metric) |
| is the process on the new image or config | `nora-deploy` step 2 by deployment mode (Komodo receipt and stamp; checkout `verify-deploy.py`), `/health` | behaviour |

A write verb is measured by fetching the thing back, never by the response: an
HTTP 200 is a claim about the request, and a write can report success and never
arrive. Record `accepted` as UNVERIFIED.

## 2. Langfuse (one turn, one pass)

Langfuse runs as its own compose project on nora-host, port 3100. The key is
`LANGFUSE_OTLP_HEADERS`, resolved through the deployment's credential source —
`scripts/secret_delivery.py`'s `source()`, process env > `.env` > `secret.toml`
— shaped `Authorization=Basic%20<base64>`; its `=` padding is URL-encoded, and
without decoding `%3D` every call is 401. Decode and send
inside one Python process: the value never reaches argv, a log or stdout, and
missing/empty fails closed. (`--compose-exec` is exec-only, not a curl wrapper.)

```bash
ssh nora-host bash -s > lf.log 2>&1 <<'EOF'
set -eo pipefail
cd ~/workspace/nora || exit 1
D=$(mktemp -d); trap 'rm -rf "$D"' EXIT
D="$D" python3 - <<'PY'
import os, sys, urllib.parse, urllib.request
from pathlib import Path
from scripts.secret_delivery import source

header = source(Path.cwd()).get("LANGFUSE_OTLP_HEADERS", "")
name, _, encoded = header.partition("=")
if not name or not encoded:
    sys.exit("LANGFUSE_OTLP_HEADERS missing or empty in the deployment's credentials")
req = urllib.request.Request(
    "http://127.0.0.1:3100/api/public/traces?name=engagement&limit=50&page=1",
    headers={name: urllib.parse.unquote(encoded)})
with urllib.request.urlopen(req) as r:  # raises on a non-2xx status
    Path(os.environ["D"], "lf.json").write_bytes(r.read())
    print(f"HTTP={r.status}")
PY
jq -r '.meta, (.data[] | [.id, .timestamp, .name] | @tsv)' "$D/lf.json"
EOF
```

Check: `HTTP=200` and a `meta.totalItems`. Other reads, same header:

- one trace: `/api/public/traces/<full-id>`
- a tool's calls: `/api/public/observations?name=<tool>&fromStartTime=<ISO>&limit=100&page=<n>`
  (`type` is `TOOL`; group by caller through each `traceId`'s trace `name`)
- model calls: `/api/public/observations?type=GENERATION&limit=100`
- health, no key, also from the dev machine: `/api/public/health`

Traps, one line each:

- A short window reads a rare tool as dead. Page to 2,000 or more rows and print
  the `startTime` min and max beside every count.
- A token split that sums to `input_tokens` proves nothing. Cross-check it
  against `cache_read_input_tokens` (in `usageDetails` and
  `metadata.attributes["gen_ai.usage.cache_read_input_tokens"]`). Tool schemas
  are not in the trace input; build them locally. The field is absent on some
  generations: absent is not 0.
- Tokens are not cost under a prefix cache: fewer input tokens can cost more
  when the uncached share grows. Price the cached and uncached split per turn.
- Not in Jaeger is not dropped: generations go to Langfuse only, and Jaeger
  holds the rest (`docs/operations/observability.md`).

Readback ends at captured evidence. A replay of recorded turns is a new run:
route it through `nora-eval` and the [eval SOP](../../../docs/operations/eval-sop.md)
(isolation, authority, cost) before dispatch. An authorized replay uses each
`engagement` trace's first GENERATION `input` and tool schemas from `ToolRegistry`,
checks the unchanged render is byte-identical, varies one thing per arm beside an
as-recorded arm, and reads rates over 80 or more samples at temperature 0.7.

## 3. Prometheus (did it run)

Two sources, both on nora-host only (the dev machine gets no answer from 9190):

```bash
ssh nora-host 'curl -s localhost:9100/metrics | grep ^nora_dream_'       # nora; presence :9101, analytics :9103
ssh nora-host 'docker inspect nora --format "{{.State.StartedAt}} restarts={{.RestartCount}}"'
ssh nora-host bash -s > prom.log 2>&1 <<'EOF'
D=$(mktemp -d); trap 'rm -rf "$D"' EXIT
H=$(curl -sG 127.0.0.1:9190/api/v1/query_range -o "$D/q.json" -w '%{http_code}' \
  --data-urlencode 'query=<metric>' --data-urlencode "start=$(date -d '-14 days' +%s)" \
  --data-urlencode "end=$(date +%s)" --data-urlencode step=300); CURL_RC=$?; echo "CURL_RC=$CURL_RC HTTP=$H"
[ "$CURL_RC" = 0 ] && [ "$H" = 200 ] && jq -e '.status == "success"' "$D/q.json" >/dev/null || { echo QUERY_FAILED; exit 1; }
jq -r '.data.result[] | [(.metric|tostring), (.values|length)] | @tsv' "$D/q.json"
EOF
```

- An absent series is UNKNOWN until a positive control shows the series can
  appear; even then it means at most "nothing since the last restart", never
  "never happened": labels are created lazily and restarts are frequent.
- A rare counter reads empty almost always; never close an issue on one. Ask a durable row or a trace instead.
- "Ever / how often": `query_range` over the retention, sum positive deltas and
  treat a drop as a reset. `increase()` extrapolates to non-integers.
- Retention: the configured flag is not the reach. Measure it with
  `count_over_time(up[30d])` before quoting a window.
- A query with `[...]` goes through `curl -G --data-urlencode` (or `-g`); curl
  otherwise treats the brackets as a glob and fetches nothing.
- A zero needs a positive control: a crashed stage also reads 0.

## 4. Postgres rows (what was written)

```bash
ssh nora-host 'python3 ~/workspace/nora/scripts/secret_delivery.py --runtime-root ~/workspace/nora --compose-exec -T db psql -U nora -d nora -Atc "select count(*) from note"'
```

- Use the installed helper's `--compose-exec -T db` mode, never a container
  found by grepping `docker ps`: other stacks' databases on the host match.
- A standing population ("how many duplicates exist") survives restarts; ask
  it instead of an arrival counter.
- Rows are private: never paste them into a fixture, an issue, a PR or a
  commit ([tests](../../../docs/engineering/code-standards.md#tests): fixtures are
  generated, never production rows).

## 5. Container logs (what a line saw)

```bash
ssh nora-host bash -s > log.txt 2>&1 <<'EOF'
D=$(mktemp -d); trap 'rm -rf "$D"' EXIT
docker logs --since 1h nora > "$D/log.json"; RC=$?; echo "LOGS_RC=$RC"; [ "$RC" = 0 ] || exit 1
jq -c 'select(.severity_number >= 13) | {ts, level, logger, message}' "$D/log.json"
EOF
```

- `docker logs` reads the installed `nora` container without Compose interpolation
  or a Compose service-name prefix.
- An idle process logs nothing at INFO, so the log alone does not separate
  idle from dead; read `/health` or a counter.
- A recreate discards the old container's log: capture it before recreating.
- `data/nora.log` is stale; logs go to stdout.

## 6. Inside the container

```bash
ssh nora-host 'python3 ~/workspace/nora/scripts/secret_delivery.py --runtime-root ~/workspace/nora --compose-exec -T nora /app/.venv/bin/python -c "from pathlib import Path; from nora.config import load; print(load(Path(\"config.toml\"), require_secrets=False).<section>.<non-secret key>)"'
```

- Plain `python` lacks the dependencies, and `uv run` installs dev packages into
  the live venv. Use `/app/.venv/bin/python` only. Print a non-secret value only.
- This reads the FILE, not the running process. For a loaded-once file it is the
  process's value only when the container's `StartedAt` is after the edit. For
  `identity.toml` / `policy.toml`, `/health`'s `config.<file>` must also show a
  non-null `disk_mtime` with `"stale": false`, and `nora_config_reloads_total` the
  `applied` outcome: a
  null `disk_mtime` means the file was unreadable, and its `stale: false` proves nothing.

## Tool notes

- Runtime quirks (output-compressing hooks, background notices, sandboxed git): `.agents/runtimes/`.
- Credential delivery and the installed helper follow
  [configuration](../../../docs/operations/configuration.md#host-migration-and-installed-files).
  `source()` reads `.env` too, so the recipes work on a legacy `.env`-only
  deployment. Never print values or copy rotating OAuth state into the bootstrap source.
