---
class: design
subject: the threat model, who attacks Nora, what they want and which risks the operator accepts
owns:
  - threat model: "the attackers, the critical assets and the accepted risks, as the operator set them"
  - attacker profiles: "A1 an unauthenticated internet user, A2 a non-roster person in a room or DM, A3 a signed-in roster member, A4 malicious web or tool content, A5 a compromised co-networked container"
  - accepted risk: "a risk the operator has ruled out of scope, so a finding that only restates it is not a defect"
area: security
links:
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/operations/exposure.md, rel: uses}
  - {to: docs/engineering/security-triage.md, rel: uses}
---

# Security model

Nora is a self-hosted, single-operator social agent. This is the model of one
[instance](../system/README.md#instances); another on the same host is a neighbour that cannot reach
her; the helpers they share are the one place where both are seen. People reach her through
chat platforms and a portal; she reads untrusted text and web content, calls
tools with side effects, and holds what people have said and where they have
been. This file is the threat model: who the attackers are, what they want, and
what the operator has chosen not to defend. The operator sets attackers,
critical assets and accepted risk; the controls belong to the bundles that own
the parts they protect. Scans and finding triage start from here, and
vulnerability reporting is in the repository's security policy.

## Trust boundaries

| part | boundary |
|---|---|
| **portal** | the internet reaches the public door of Nora's API and the sign-in steps it exposes; that door accepts only a person's session or a client sign-in they approved, checked on every request, and serves only what each may call ([callers](../api/callers.md#two-doors-one-api)) |
| **messaging ingress** | any member of a room Nora is in, and any DM sender, reaches her: roster or not. Admission decides whether a turn runs, and recording is wider than answering. Each bridge proves itself to her with a credential of its own ([platform](../platform/README.md), [identity](../identity/README.md)) |
| **agent runtime** | untrusted message and web text reaches a model that makes tool calls with side effects; what may leave is bounded by [boundaries](../cognition/boundaries.md) |
| **computer sandbox** | Nora reaches a sandbox host with a token; the sandbox's own egress to private ranges is denied and it holds no credential; one rented on AWS has no role or credential, and a network with no way out: only a clock and a name service of its host answer there. That service gives every name an empty answer and passes no question on, as the log of a zone's own name server showed ([computer](../computer/README.md)). Trusted sub-agent runners and the untrusted computer sandbox never share an execution environment, role or credentials |
| **accounts sandbox** | Nora's signed-in site browser runs in a virtual machine of its own, reaches only the listed sites and takes calls from the social bridge alone, which holds the credentials, and shows its screen to the operator alone; a page that breaks out reaches the site sessions there and neither the host nor Nora ([own site accounts](../social/accounts.md)) |
| **data stores** | the record, the graph, held media and the embedder are reachable only from the host and the private network; each instance's database opens for its own users alone |
| **credentials** | given through the public door (which seals one and can open none) or by the operator on the private door (sealed before anything is stored, logged or traced); the main process alone opens them, with a key the database does not hold ([connections](../system/connections.md#credentials)) |
| **set-up** | an instance nobody looks after lets in whoever holds its [set-up link](../system/connections.md#set-up-from-nothing), once |
| **presence** | a live position source feeds location history ([location](../location/README.md)), and digital activity sources feed an operational live head, bounded session history and operational coverage ([presence](../presence/README.md), [digital activity](../presence/digital-activity.md)) |
| **social writer** | an authenticated, isolated write boundary independently verifies per-action authorisation, a frozen write allowlist, rate limits and durable account-wide halt state; platforms sharing one session across messaging, reads and writes do not isolate credentials by endpoint alone ([social actions](../social/actions.md)) |
| **deployment** | the host, its networks, the release pipeline and the secrets they hold |

Which ports and networks make each boundary real is in
[exposure](../../operations/exposure.md).

## Assets

The operator names three as critical:

1. the roster, which decides who is who, and portal access;
2. chat records and memory, the graph and the media it points at;
3. platform sessions and keys, which let an attacker read, send and execute permitted social writes as Nora.

Also protected, and not named critical: live location, digital activity and
their histories; the secrets (model, bridge, computer, location, search
and site account credentials); and the host and sandbox
themselves.

## Attackers

The operator rules all five in scope, none out.

- **A1, an unauthenticated internet user** against the portal: sign-in bypass,
  code guessing and enumeration, request forgery, reaching a sign-in step or an
  operation the portal does not expose, and trust in forwarded headers.
- **A2, a non-roster person in a room or DM:** prompt injection to make Nora
  disclose another person's data or location, run tools, or get past admission
  and grants.
- **A3, a signed-in roster member:** reading another person's, room's or unit's
  data through the portal's person handling, or through Nora across units.
- **A4, malicious web or tool content:** indirect prompt injection from search
  results, fetched or browsed pages, files and tool servers, including into a
  [card](../web/cards.md) that asks for a careless tap; reaching private
  ranges from the sandbox or a server-side fetch.
- **A5, a compromised co-networked container or bridge:** using its own
  credential on the private door of Nora's API, within that service's scope
  ([callers](../api/callers.md)), the chat transport's unauthenticated
  control interface, and anything else that trusts the private network.

## Controls, by owner

| control | owner |
|---|---|
| unit as the read boundary, origin scope, exposure, location consent, credential and doctrine leak protection that always runs | [boundaries](../cognition/boundaries.md) |
| the three-state tool result | [agent](../agent/tools.md) |
| deny by default, also when nothing is allowed yet: who may talk to her, and where | [identity](../identity/README.md) |
| sign-in, the identity check on every request, sign-in codes, fresh proof | [sign-in](../web/sign-in.md) |
| client sign-in by OAuth, issued by each Nora's own Hydra, each token bound to her and asked about on every request | [callers](../api/callers.md#client-sign-in) |
| what a card may name and do | [cards](../web/cards.md) |
| sandbox egress rules, and no credential in the computer | [computer](../computer/README.md) |
| Nora's own site accounts: their sandbox, their credentials and one sign-in at most | [own site accounts](../social/accounts.md) |
| mutative social target provenance, risk-tiered occasion permits, isolated bridge write allowlist and anti-ban circuit breakers | [social actions](../social/actions.md) |

## Accepted risk

- **Disabled content checks.** A finding that only reports a content check that is
  off by default ([boundaries](../cognition/boundaries.md)) is accepted. The
  protections that always run are not accepted away.
- **Host, operator and container-daemon compromise**, and the operator's own
  configuration files.
- **Development-only paths**, unless they are reachable in the production image.
- **A caller's voice and camera leaving the house** in a [live
  call](../voice/live-call.md#what-leaves-the-house) they started, with the names of members its
  camera sees, and which face is whose, where that is switched on, and the first words of a leak
  being heard by that caller, and by whoever is in earshot, before the sound stops.
- **The model provider misbehaving**: a provider returning malicious or wrong
  output. Prompt injection from room members or web content stays in scope
  (A2, A4).
- **The project is experimental:** fixes are best-effort on the default branch.
