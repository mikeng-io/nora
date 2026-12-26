---
class: adr
subject: Nora runs in two deployment lanes, local self-hosted and serverless AWS, to scale elastically on demand over one cloud-agnostic cognitive core
owns: []
---

# 0046 · Nora runs in two deployment lanes: local self-hosted and serverless AWS

- **Status:** proposed (two-lane direction accepted by operator, 2026-12-21; AWS service bindings
  held `proposed` pending verification probes; amended 2026-12-22: the database is the
  deployer's choice, and where the lane lives and what its first version leaves out; amended
  2026-12-23: the operator agreed what starts Nora's work on AWS, how functions reach the two
  tasks, the first version's extent, models from any provider, and CDK
  in place of Terraform; amended 2026-12-24: Nora keeps no limit on what an installation costs, and one queue
  takes every kind of wake; amended 2026-12-25: what answers a message begins from a snapshot; amended
  2026-12-26: the public door too, two modes, brought up and down by one command, CloudFront in front
  of the web app, and what her computer is)
- **Date:** 2026-12-21
- **Extends:** [0044](0044-the-portal-is-a-static-app-over-noras-own-api-and-every-install-runs-ory.md),
  [0045](0045-nora-has-one-api-and-every-client-derives-from-it.md)
- **Partially reverses:** [0043](0043-trace-content-stays-owner-local-and-the-sdk-redaction-lever-stays-off.md)
  (extends trace custody from the operator's host to the operator's own cloud account in the AWS lane)
- **Index:** none until built

## Context

Nora's cognitive architecture is sessionless: every engagement or reflection pass assembles fresh
context from the Cognitive Graph in PostgreSQL, runs one bounded Strands agent, records its
outcome and debrief, and exits. Her modules follow hexagonal boundaries
([0037](0037-code-is-grouped-by-area-and-depends-inward.md)), her media custody speaks the S3 API,
and her traces are pure OpenTelemetry.

Today Nora runs as one always-on monolithic asyncio process on a single host with four in-process
pollers, an in-memory room-slot set (`nora/engagement/slots.py`), single-process boot recovery
(`nora/app/composition_fire.py`), a local GGUF embedder, and a local microVM sandbox whose eval
computers share one host port. That shape fits a single home host, but cannot scale elastically
when multi-room, multi-unit, or parallel eval concurrency rises.

The operator ruled on 2026-12-21 to split deployment into two first-class lanes — **local
self-hosted** and **serverless AWS** — over one cloud-agnostic codebase, holding implementation
until active API, debrief, and backfill work settles. The motivation for full serverless compute in
the AWS lane is **elastic scaling when demand rises**, not chasing a zero-dollar idle bill: a
minimal, low-cost always-on base holds persistent protocols and identity while the cognition plane
scales on demand.

## Decision

### Accepted direction

1. **One cognitive core, two deployment lanes, no fork.** Both lanes run the same `domain/` and
   `app/` packages and satisfy the same behavioral and contract suites. Cloud bindings live
   strictly in optional adapters, slim runtime entrypoints, and deployment infrastructure (with
   operational topology documented under `docs/operations/` when built). AWS is a deployment
   option in this repository, and its CDK app lives here, under `deploy/aws/` (operator,
   2026-12-22; CDK in place of Terraform 2026-12-23, because the operator wants a one-click deploy:
   AWS's button starts a CloudFormation template, which CDK writes and Terraform does not). The operator's own
   running Nora never moves to AWS (operator, 2026-12-22).
2. **Multi-process safety becomes a core prerequisite.** Before any horizontal AWS lane runs:
   - The room conversation slot (`docs/design/cognition/execution.md`) moves from process memory
     into PostgreSQL, as a lease with an owner and an expiry time, because a frozen function keeps
     no session lock. It is shared by engagement, proactive, relay, compute-result delivery,
     and reflection's room-busy check.
   - Executor startup never fails live `PENDING` work owned by peer processes; only expired leases
     enter recovery, and schema migrations run as an explicit deploy step rather than on cold boot.
3. **Planned partial reversal of ADR 0043 for cloud installs (takes effect on acceptance).** Local
   installations keep exporting traces only to their host-local sink. When this ADR is accepted and
   R-73 is amended alongside it, cloud installations may export unredacted traces to a sink the
   operator owns and controls access to (including IAM principals) inside the operator's own cloud
   account, preserving the custody invariant that trace content never reaches a third-party SaaS
   outside operator control.

### Proposed AWS lane bindings (gated on verification probes)

4. **Low-cost always-on base: two minimal ECS Fargate tasks.**
   - **One minimal Fargate task for persistent platform bridges** (Signal, Discord Gateway,
     Telegram, WhatsApp, Instagram) with durable storage for bridge journals and Signal device
     state, and zero model logic.
   - **One minimal Fargate task for the self-hosted Ory stack** (Kratos, Keto and, once client
     sign-in ships, Hydra; VPC-local on AWS), keeping the services themselves in AWS. Ory uses the
     same database server as Nora (a Neon project or an Aurora cluster), each service with its own
     database and role. Nothing in the installed settings polls it, because no Kratos courier runs,
     but the services' health check must ask whether they are alive and not whether they are ready:
     the readiness check queries the database every few seconds and would keep it awake. **Ory
     Network** remains an optional cloud-portable alternative for operators willing to accept its
     non-AWS hosting and non-SLA tier trade-offs.
   - **Functions stay outside the private network** and reach the two tasks through an API Gateway
     HTTP API with a private link, which lets only calls signed by the right AWS role through. The
     tasks have no port open to the internet. Only the functions that need Kratos's admin or Keto's
     write routes may call them. The bridge task has a database role that sees only its own tables.
   - **An installation is `live` or `test`, chosen when it is made** (operator, 2026-12-26). A test runs
     the sign-in task on Fargate Spot, which AWS may take back, and taking it down leaves nothing
     behind. All else is the same, because what is tested must be what is shipped. The mode never
     changes: ECS cannot put a service that was made on Spot back on the plain launch type, and
     taking down a `live` one must never delete her files or the key that opens them unasked.
     One command brings either up or down, over the same one template.
5. **Direct per-room intake, one SQS FIFO queue for every kind of work, and event-driven waking.**
   - Because each platform bridge in Fargate Task #1 already drains its per-room durable journal in
     order, it posts normalized events sequentially per room to **`intake`** on the private door
     ([0045](0045-nora-has-one-api-and-every-client-derives-from-it.md)). Intake commits the event
     and the work it owes to PostgreSQL (~50 ms), sends the wake and returns — preserving strict
     per-room arrival order without an Ingest SQS queue or a second cold-start hop, while never
     waiting on an in-flight model turn (`docs/design/platform/README.md`).
   - Work is recorded in PostgreSQL first. After the commit, and before any answer leaves, a
     **wake** is sent: "there is work of this kind under this key, due then". It carries no content
     and decides nothing, so a wake too many finds nothing and ends. Each wake has an id of its own,
     so the queue never takes a second one for a repeat. At home it nudges the loop that exists.
   - Every wake goes onto **one SQS FIFO queue**, whatever its kind
     (`MessageGroupId = kind:key`), so one room keeps its order, two rooms do not wait for each
     other, and there is one queue, one function and one cap. Every intake event sends one, because
     intake cannot know yet whether a reply is needed. The durable rows remain the authority for
     retry and outage waiting, so SQS receive-count DLQs never drop human input during an outage. A
     wake for later is a one-time schedule that puts the same message on the same queue.
   - One invocation does one piece of work, at most one turn with its ingest, and ends. It frees
     expired leases first. It never reports success while its key has unfinished work, unless it has
     set a wake for the earliest time that work can be taken. It renews its message's visibility
     beside the room's hold, so that a killed turn is taken up again within minutes; this is to be
     proven on AWS. Work that kills its process again and again is retired when it is claimed. A
     finishing reflection wakes the units that wait for a place.
   - The change feed (`nora/infra/sql/changes.py`) holds a `LISTEN` connection, which keeps the
     database awake and is lost when a function freezes. This ADR proposes no live stream on AWS:
     a client that cannot hold a connection asks at intervals
     ([conventions](../design/api/conventions.md)).
   - The Signal, Discord and Telegram bridges can hand events over through `intake`
     ([contracts](../design/api/contracts.md)); it is a setting, and at home Redis stays the
     default. The WhatsApp and Instagram bridges speak only Redis, and must move to `intake`
     before this lane can run them.
   - **EventBridge Scheduler** drives mutable due intentions, reminders, and scheduled reviews
     (which may be revised or dropped in PostgreSQL before due time), with a schedule for each kind,
     key and minute due. None is changed or taken back: one too many finds nothing. It replaces every in-process
     polling loop, because a loop would keep the database awake; cross-loop exclusion between
     room-keyed engagement and unit-keyed reflection is enforced by the PostgreSQL
     room-slot lease (Decision 2). A sweep, hourly unless the installer says otherwise, finds what
     a lost wake left behind and does the upkeep.
6. **Full serverless cognition and API compute on AWS Lambda.**
   - **Unified API:** The unmodified `aiohttp` v1 API runs on **Standard AWS Lambda** via **AWS
     Lambda Web Adapter** (API Gateway / Function URLs act strictly as HTTP transport; Nora's doors
     decide access per [0045](0045-nora-has-one-api-and-every-client-derives-from-it.md)). The
     private door that takes the bridges' events is a function of its own, which only the bridge's
     role may call; people's own `intake` operations stay on the public door.
   - **CloudFront stands in front of the public door** (operator, 2026-12-26), because one page asks for
     six files at once and woke six copies of the function. Pages and API stay on one address,
     CloudFront's. Two folders of the web app's files may be kept there, as the file server's own settings
     name them, and are asked for without anything of who asks; everything else is passed on and never kept.
     The function learns that address from a parameter the stack writes, because the address leads to it.
     Its own address stays open: CloudFront could sign for it only if each browser hashed what it sends.
     So it is no boundary, and the door decides there as it does behind CloudFront.
   - **What answers a message begins from a snapshot of itself already started** (Lambda SnapStart).
     Nora is large, and AWS's processor for one function takes 8 to 10 seconds to start her. A start
     from the snapshot takes about one, also after a quiet time, and nothing is kept running for it.
     AWS makes many copies of one snapshot, so nothing made at the start may count as unique or as
     recent, and a changed setting needs a new snapshot. The public door begins from one that holds
     her code alone, and is started by its first call: it must know the web app's address, which is
     made after the snapshot.
   - **Engagement, reflection and sub-agent jobs are ordinary functions**, which may run for 30
     minutes. Nora's rows already are the checkpoints, and a due time with a wake is the
     pause. A reflection or a job gets 25 minutes. What a reflection has not finished stays
     claimed work for the next pass; a job that does not finish ends there, and the person is
     told. Of 1,357 reflections logged during the backfill, on another model, the longest took
     14.7 minutes; passes that failed or were cut off were not logged, and how long jobs take is
     not known.
   - **A result is recorded before it is delivered.** A finished job writes its result on its own
     row; delivering it is separate, ordinary work. An uncertain send is read back, never replayed.
   - **Lambda Durable Functions are not used at first.** Started from a queue they last 30 minutes
     in all (started asynchronously, up to a year), and splitting a pass into replayable steps means
     rewriting it. They stay an option for passes that prove longer. If used, their history is
     transient checkpoint state, never Nora's memory.
7. **The computer's untrusted work runs apart, in Amazon Bedrock AgentCore Code Interpreter**
   (operator, 2026-12-26), which takes the place of Lambda MicroVMs for commands and files.
   - Sub-agent jobs hold model and database access and run in ordinary functions (Decision 6).
   - **It is a second implementation of the port that the computer at home stands behind**
     ([0019](0019-noras-computer-runs-in-an-sbx-microvm.md)), under the same tools and rules. What it
     does not offer (terminals that last, long jobs, a browser) is unavailable and says so.
   - **A machine is rented for one piece of work and ends with it.** Her functions keep nothing
     between runs, so which machine serves a scope is a hold in PostgreSQL, and only its holder uses
     that machine. A run that breaks off leaves the hold behind: it expires, and the next to take
     the scope ends the machine it names. A time limit of 15 minutes ends what nobody else did.
     Nothing in it is synchronised: a file that must last goes out through Nora into her own bucket.
   - **It has no IAM role, holds no credential of Nora's and reaches no network.** It is attached to
     a private network of its own, with no gateway, route or endpoint, and not to the one the two
     tasks are in. One name service of AWS's answers there: it gives every name an empty answer, and
     passes no question on (measured 2026-12-26: of six names asked inside, none reached the name
     server of their zone, which logs every question). AWS's `SANDBOX` mode is less to set up, but
     leaves Amazon S3 within reach, where a stranger's program could put what it read into a bucket
     of its own. Only the function that does her work may open, use and end a machine, and only on
     this interpreter.
   - **Lambda MicroVMs remain the later way to a whole computer,** with a browser and a workspace
     that lasts. They would need deny-by-default egress over their public-internet default and
     storage outside their 8-hour life, and would never share an image, an IAM role or a network
     connector with trusted work (`docs/design/security/README.md`).
8. **Neon or Aurora PostgreSQL Serverless v2, with direct `asyncpg` connections (no pooler, no RDS
   Proxy).**
   - The operator is considering Neon because it is free at small scale, and wants Aurora offered as
     an option (2026-12-22). This ADR proposes that whoever deploys Nora chooses. On Neon, Nora
     receives an ordinary PostgreSQL address. Functions outside the private network reach Aurora
     through its internet gateway, which accepts short-lived AWS sign-ins and no password, so Aurora
     needs a change in how Nora connects, kept in an adapter. The gateway takes the place of private
     access for the whole cluster, so Kratos, Keto and the bridges would need AWS sign-ins too.
     Whether Ory can use them is not established; Probe 2 settles it before Aurora is offered.
   - On Neon she uses the direct address: its transaction pooler carries neither `LISTEN` nor
     session locks. Neon also suspends an idle database and drops its connections, so nothing
     may depend on a connection staying open.
   - Nora connects directly over wire-protocol `asyncpg`, closes a connection after use, and
     verifies the server's certificate, because the database is reached over the internet.
     Concurrency is capped **where the queue starts functions**, sized to the database's connection
     limit (Aurora's for its ACU range, or the Neon compute's), so a burst of turns cannot exhaust
     connections and nothing is throttled into a long wait. `intake` and the public door start
     outside that queue and need a cap of their own. An ingest needs two connections at once.
   - The operator's trial starts on Neon, with made-up data (2026-12-23).
   - Dropping RDS Proxy removes its fixed hourly floor, enables Aurora `0 ACU` auto-pause (when
     nothing polls the cluster or keeps a connection to it open), preserves
     `default_transaction_read_only` startup enforcement, and avoids proxy session pinning on
     advisory locks and `nextval`.
9. **Models from any provider; Bedrock is one of them** (operator, 2026-12-23). An installation on
   AWS chooses its models as one at home does. With another provider its key is kept as a secret and
   what the models are given goes to that provider: turns, what a reflection reads, and the text
   to be embedded. What follows holds where Bedrock is chosen.
   - A native Strands `BedrockModel` (Converse API) adapter behind `nora/agent/factory.py` replaces
     static API keys with IAM/SigV4 auth (`Nova 2 Lite` lacks OpenAI Chat Completions, and
     `Ergo-1.0` rejects `reasoning_effort="none"`).
   - Because `Ergo-1.0` is text-only and cross-Region only, multimodal rooms route visual/audio
     comprehension to **Nova** while deep reasoning/coding uses **Ergo**.
   - **Amazon Nova Multimodal Embeddings** (`3072/1024/384/256` MRL dimensions, currently
     `us-east-1` / GovCloud) requires configurable stored vector width per installation (replacing
     the fixed `2048` column assumption) while preserving the `256`-dimension indexed prefix and
     strict model-fingerprint isolation. An install outside those Regions calls it across Regions
     or uses Cohere Embed 4, which Bedrock's global profile lists for `ap-southeast-1`; Probe 3
     measures both.
10. **CloudWatch GenAI Observability / Omni and remaining runtime surfaces.**
    - The AWS lane exports OTLP traces to CloudWatch / X-Ray using per-request SigV4 signing with
      an explicit pre-freeze flush before Lambda returns, and emits OTLP metrics
      instead of Prometheus scraping. Metrics are never sent one by one as custom CloudWatch
      metrics, which are billed for each.
    - Remaining surfaces — voice, social and presence pollers, embedding worker, retention sweeps,
      and the computer job queue — are mapped under `docs/operations/` before the AWS lane moves out
      of `proposed`. The first version has conversation, memory, reminders, reflection, web search
      and the web app, and since 2026-12-26 a computer for commands and files (Decision 7). It
      leaves out voice, location, presence, the social pollers, group music, game and music
      activity, face recognition, and reading pictures, sound and video (operator, 2026-12-23). The operator's trial starts with Telegram, where Nora cannot see who
      is in a group.

## Consequences

- Nora scales elastically across concurrent rooms, units, and parallel computer/eval runs without
  forking her codebase or leaking AWS dependencies into `domain/` or `app/`.
- Moving the room slot to a PostgreSQL lease and making boot recovery peer-safe strengthens correctness
  even for local upgrades and multi-worker testing.
- Dropping RDS Proxy and running Ory on a minimal VPC-local Fargate task cuts fixed monthly floor
  costs while letting the database pause when idle.

**Worse**

- **On Neon, Nora's memory leaves the operator's cloud account.** Every message, claim and profile,
  and the sign-in identities and permissions Ory keeps, are then held by a company other than AWS, a
  wider step than the trace custody in Decision 3. Whoever chooses Neon accepts that; Aurora avoids
  it.
- **Not a zero-dollar idle floor, and direct connections have a price.** Two
  minimal Fargate tasks (bridges + Ory) and their addresses cost about $25 a month when nobody
  talks (list prices, December 2026). Scaling the database to `0 ACU` trades its floor for
  ~15-second cold resumes
  and evicted `pgvector` HNSW / `pg_trgm` GIN shared buffers, while direct connections require
  a cap on how many functions run at once.
- **On Neon, a stolen database password opens all of Nora's memory from anywhere.** Neon limits
  the addresses that may connect only on its larger plans.
- **The inner doors have public addresses.** AWS refuses every caller it cannot verify, so a
  mistake in those permissions exposes them where a private network would not.
- **Long work is cut shorter.** A reflection or a job gets 25 minutes, against 60 at home. A job
  that needs more ends unfinished.
- **Some things come later than at home.** Work whose wake was lost waits for the sweep, up to an
  hour. A reply on the web app can show up to 15 seconds late, and an open page keeps the database
  awake.
- **Prerequisite core work before serverless passes.** Slim composition entrypoints (splitting
  `nora/app/composition.py`), a Postgres room-slot lease, peer-safe boot recovery, connections that
  close after use and verify the server, migrations as a deploy step, a narrow database role for the
  bridges, health checks that leave the database asleep, the wake after each commit, a sign-in
  request recorded before its answer, and configurable vector widths where the
  chosen embedder needs them.
- **Regional and language constraints on Bedrock.** Nova Multimodal Embeddings currently pins the
  embedding Region to `us-east-1` (or GovCloud), and Nova/Ergo quality on Traditional Chinese and
  Cantonese mixed chats is unverified until replay evals run.
- **Two adapter and IaC surfaces to keep honest.** Every AWS adapter must pass Nora's shared
  contract suites alongside its local counterpart.
- **Her computer on AWS keeps nothing between turns and cannot fetch anything.** A task that goes on
  tomorrow begins on an empty one, and a second room of a unit waits while the first uses it.
- **No cross-lane vector mixing.** Moving an install between local GGUF embeddings and Bedrock
  Nova Multimodal Embeddings requires a full vector re-index.

## Rejected

- **A spending limit inside Nora.** What an account may cost is its owner's to govern, with the
  account's own tools, and no part of deploying Nora (operator, 2026-12-24).
- **Double-SQS ingest (Ingest SQS FIFO + separate Ingest Lambda before Engagement SQS FIFO).**
  Adds an avoidable cold-start hop on the chat hot path when each platform bridge already drains
  its per-room journal sequentially and can call `intake` directly.
- **AWS Step Functions (ASL JSON) for pass orchestration.** Leaks Python cognitive loop wiring into
  external AWS-only JSON and charges per state transition ($25/M on Standard workflows) where
  ordinary functions over Nora's own rows keep orchestration in Python and locally testable.
- **AWS Lambda Managed Instances (LMI) for reflection.** Requires provisioned EC2 capacity (an
  always-on compute floor), and measured reflections fit an ordinary function.
- **A container started for each long pass.** Measured reflections fit a function; a second kind
  of compute would earn nothing.
- **A NAT gateway or IPv6 alone for the way out.** The gateway costs about $47 a month against $8
  for the private link, and Bedrock's model endpoint, Discord and Tavily had no IPv6 address when
  this was checked (2026-12-23).
- **Amazon RDS Proxy.** Disables Aurora Serverless v2 `0 ACU` auto-pause, adds a ~$88/month minimum
  floor (8 ACU proxy floor), drops unrecognized `default_transaction_read_only` startup parameters,
  and still pins sessions on Nora's advisory locks and `nextval` usage.
- **Amazon RDS Data API.** HTTP JSON SQL breaks Nora's `SQLAlchemy`/`asyncpg` layer and
  transaction-scoped settings, is writer-only, and imposes 1 MiB response and 64 KB row caps.
- **Amazon Bedrock AgentCore Memory.** Violates Nora's invariant that the Cognitive Graph is her
  only memory (`docs/design/cognition/storage.md`).
- **Live mid-flight Lambda-to-MicroVM migration.** Fragile and risks replaying side effects.
- **API Gateway as a second authorization authority.** Violates
  [0045](0045-nora-has-one-api-and-every-client-derives-from-it.md).
- **A separate AWS fork of Nora.** Doubles governance and evaluation cost and risks cognitive drift.

## Open comparisons and verification probes (required before accepting bindings)

Two comparisons stay open for measurement rather than premature rejection:
- **Amazon Bedrock AgentCore Runtime vs. ordinary functions:** Using a unique session ID per
  pass makes AgentCore Runtime effectively sessionless, with 8-hour lifespans and zero CPU billing
  during LLM I/O wait, which competes with a function's price on model-bound passes.
- **Single Fargate core + MicroVM computer** as the low-churn operational baseline against full
  serverless passes. The lane itself is serverless; this is only what it is measured against.

Nothing is created on AWS without a cost estimate and the operator's yes (operator, 2026-12-23).
Three bounded probes gate moving the AWS bindings from `proposed` to `accepted`:
1. **Local two-process probe (zero AWS cost):** hold a room slot in process A while running a
   reflection write, proactive pass, and peer cold boot in process B to verify the lease and
   peer-safe recovery.
2. **Direct Aurora Serverless v2 probe:** run Nora's SQL store suite directly via `asyncpg` (no
   proxy), verify `default_transaction_read_only` refusal, confirm connection-limit behavior under
   concurrent Lambda bursts under the queue's cap, and measure `0 ACU` wake + `pgvector` /
   `pg_trgm` warm-up latency (with Ory on the same cluster) vs. a `0.5 ACU` floor.
   Repeat the store suite on a Neon direct address: a suspend drops the connections, the pool
   reconnects, and a lease taken before the suspend still stands.
3. **Bedrock model and recall replay (eval budget required), for an installation that chooses it:**
   replay recorded Cantonese / Traditional Chinese and multimodal cases on `Nova` + `Ergo` + `Nova
   Multimodal Embeddings` against Nora's current baseline (with Cohere Embed 4 as fallback if CJK
   recall lags).
