---
class: engineering
subject: "the isolated subject an evaluation runs against"
owns:
  - world response: "a non-model external response returned inside a trial's isolated dependency boundary"
  - evaluation settlement: "the positive end of a stimulus's work, proven by the appropriate close event and the actions bound to that work's owner"
  - sandboxed production subject: "Nora obtained through the production composition root and restored to the state she held at the case's moment"
  - semantic clock: "the one domain clock that starts at the restore cut and can advance explicitly or with elapsed time"
  - front door: "the production ingress paths through which every evaluation input enters Nora"
  - outage: "a declared world endpoint failure that exercises Nora's failure handling and can support PASS or FAIL"
  - unavailable world response: "a typed unavailable result for a declared response with unknown history or a URL fetch with no matching world response"
  - undeclared config-path dependency: "a configured dependency call without a case binding or a declared route, making the trial ERROR"
  - bridge stub: "the isolated implementation of a platform bridge's self, health, read and action endpoints, built from the case world's transports and handles"
  - case id pseudonym: "an opaque case identifier resolved to real production identity only on the host"
---

# Subject and sandbox

## Production owns the subject

The subject is a sandboxed production Nora obtained through the production
composition root and restored as of the case's moment. Her configuration,
policy, identities, instructions, feature flags, tool admission, context
builders, storage readers and completion hooks belong to that runtime.
Evaluation owns restoration, environmental isolation and measurement, not an
alternate assembly or control loop.

The baseline is the deployment's own subject. A model, prompt or feature change
is an explicit candidate variable, not an implicit sandbox default. For the same
occasion, state and stimulus, equivalence is checked at the actual model
boundary: instructions, rendered blocks, tool schemas and parameters, read
availability and tool-result semantics. No normalization hides a behavioural
change. The assembly contract is owned by
[context assembly](../design/agent/assembly.md).

Real data stays on the host. Repository fixtures are generated, and case ids
are pseudonyms resolved only on the host. Production storage and shared source
databases receive no evaluation writes. Disposable copies may be migrated
privately; teardown and cancellation run on every exit. For a
[Cognitive Graph subject](../design/cognition/storage.md), its tables are the truth;
third-party memory is neither fed nor read.

## Time

One moving semantic clock starts at the restore cut and progresses with elapsed
time. The eval subject adapter can accept that clock from a journey so a declared
advance moves the same clock forward. Production timers and graph readers still
decide when work is due. The subject's graph admissions, acts and intention
endings use that clock for their domain timestamps.

Leases and database-internal deadlines use operational time. Wake polling,
the participation gate and trigger, bridge queue timestamps, reminder
publication and envelope stamping receive the semantic clock through their
production collaborators. Production composition uses wall time and the
database's normal timestamp defaults.

`graph_read_timeout_seconds` is the allowance a content comparison grants her
graph read. It is a condition of that measurement, not her behaviour: opt-in,
`None` everywhere else, and set only by the snapshot block gate so a slow but
finishing offline read can be compared on content. Eval turns and journeys
never set it, because they measure her real budget.

## The front door and settlement

Every case enters through the front door. The admitted forms are a production
bridge message envelope on the platform's journaled stream, a scheduled wake
or timer that production itself fires, and the direct platform event stream
where production uses one, including Instagram SSE in direct mode. No
entry-specific driver, forced wake or copied production reply measures the
canonical suite.

A bridge stub serves the platform bridge boundary from the case world's
transports and handles: identity at `/v1/self`, liveness at `/v1/health`, reads
at `/v1/reads` and effects at `/v1/actions`. It replaces no part of admission
or Nora's tools; it stands at the transport they already use. Ingress beyond
the platforms a case needs is not built speculatively.

Evaluation settlement is positive and bound by owner. A message stimulus
settles when its settled event and the actions owned by that event are
observed. Participation settles
on its watermark, its fire work and the actions that work owns. A wake
settles when that wake closes. Zero actions never settle any of them.
Participation measurement requires the relevance gate to be enabled; dropping
the gate reopens the participation corpus rather than weakening its claims.

## The world boundary

The model gateway is the only live external dependency. When a run declares it,
subject and judge dispatches reach that single configured upstream unchanged,
are admitted on destination, method, route and declared model, are counted by
the [run budget](evaluation-measurement.md), and can reach the upstream only
while an admitted dispatch is in flight. The isolated world answers declared
config-path dependencies at their bindings. Other outbound HTTP uses one
egress point inside isolation, where the case can declare generated responses
by full URL (`world.urls`). The egress point records the attempted method and
URL after removing user information and query values. The socket boundary
admits declared dependencies and case-bound services. WebSocket handshakes
require an owned service origin. Browser navigation runs inside the computer
and belongs to its egress boundary.

World responses cross the real dependency boundary, never a prompt block
pretending to be a tool result. They are generated from what the case grounds:
its anchor instant, recorded source state, declared endpoints and each tool's
production result contract. They are private, reviewed with the case and never
invent history. A grounded response is answered as declared. When a response
fails or its evidence is missing, the boundary outcome is exactly one of three:

- an **outage** is a declared broken dependency. Signal bridge cases can
  declare `rejected` or `uncertain` per operation under `world.actions.signal`.
  The bridge records that outcome in the action ledger when the transport is
  up. These outages test Nora's failure handling, which can PASS or FAIL.
- an **unavailable world response** means the declared response has unknown
  history or a URL fetch has no matching world response. An incidental fetch
  in a case without a URL set receives typed unavailable and the trial rolls
  up UNKNOWN. A case that declares a URL set owns it. A fetch outside the set
  receives typed unavailable and fails the `fetched` check. The
  [trial roll-up](evaluation-measurement.md#three-axes-and-the-trial-roll-up) retains
  that failure when the same attempt caused the unavailable response.
- an **undeclared config-path dependency** is a configured call without a
  case binding or declared route. It makes the trial ERROR.

A case that declares `requires: [computer]` binds every computer call in the
trial to the run's [eval scope](../design/computer/README.md#scope), including
worker and deferred calls. The runner checks the scope and boot identity before
admitting its daemon endpoint for the trial. A missing or unready eval scope
makes the case ERROR before driving. Computer cases run serially. The run
operator provisions with `python -m evals computer-scope up`, passes the returned
scope to `python -m evals run --computer-scope`, and calls
`python -m evals computer-scope down` after the run, including after an error.

When a required dependency or history cannot be reproduced, execution refuses
or the affected claim is UNAVAILABLE. Declaring a divergence does not turn it
into production equivalence.

## Input and causal scope

An anchored case names a real room and instant. Restored canonical rows, source
content and derived indexes preserve their provenance and read scope.
Restoration uses production's producers and readers, not authored substitutes
for missing context. Different restoration strategies must preserve the same
required state.

World input is separate from Nora's effects. A case retains candidate state
between stimuli; it does not copy production's intervening replies or derived
state over candidate decisions. A counterfactual varies an explicitly named
input or experimental condition and is reported separately from anchored
reconstruction. Missing prerequisites remain unfinished work, never a reason
to omit a block or an active case quietly.
