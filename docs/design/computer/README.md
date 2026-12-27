---
class: design
subject: the computer, Nora's untrusted place for commands, files and a browser, owned by a scope
owns:
  - computer: "the machine where model-influenced commands, files and browser actions run, outside Nora's trust"
  - computer scope: "the binding that owns one computer's workspace, sessions and browser"
  - eval scope: "a disposable computer scope reserved for one evaluation run"
area: computer
links:
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/cognition/acts.md, rel: uses}
  - {to: docs/design/agent/tools.md, rel: uses}
---

# Computer

Nora's control plane stays outside the computer. What a model's commands, a link, an attachment, a
web page or a generated script does runs inside a virtual machine that holds no Nora credential and has no
route to her graph, transport bridges, gateway or control sockets. Nora calls the computer; the
computer calls nothing of hers. The party that is untrusted is the content, never the person asking.

## Parts

| part | is | defined in |
|---|---|---|
| **runtime** | commands, files, sessions, audit and custody, through one port with two computers behind it: one that lasts, at home, and one [rented for a piece of work](sandbox.md#rented-for-a-piece-of-work), on AWS | [sandbox](sandbox.md) |
| **browser** | an anonymous headed browser in the scope's computer | [browser](browser.md) |
| **linked files** | a shared provider file opened by handle, read-only | [external files](external-files.md) |

The computer is where untrusted code runs, and a computer task is the only kind of
[delegated work](../cognition/acts.md#delegated-work) that enters it. Documents are
[documents](../documents/README.md)'s, work whose next step a model chooses is a
[sub-agent](../subagents/README.md) job, and a render or a provider call is a service job; none
becomes a method of the shell runtime.

## Scope

- **A group's computer belongs to its unit.** Two units never share one, even when their members
  overlap. What was made on it keeps the room it was made for as its
  [source](../principles.md#one-check): work started in one room is found, resumed and read from
  another only where everybody there is among the first room's people.
- **Each room has its own folder, and the computer enforces it.** A command, a session or a job
  runs with those folders alone whose work may be used where it was asked for, and it cannot open
  another, so what it prints has no source but those. What it writes carries every room whose
  folder it had open, and is kept apart from what carries fewer: a copy opens no further than
  what it was copied from. A pass over the unit writes with all of the unit's rooms for its source.
  What is open in the browser belongs to the room it was opened for in the same way.
- **A private DM has its own scope,** bound by its [direct room](../identity/direct-messages.md), and is never reachable
  from a group's computer.
- **An eval scope belongs to one evaluation run.** It uses the reserved eight-hex prefix
  `e7a1c0de`, which production scope derivation excludes. The eval host provisions it for
  the run and destroys it afterward. Eval computers share one host port, so only one exists
  at a time. The production lifecycle controller refuses eval scopes.
- **Scope is resolved once, by code, from the admitted turn or job,** and carried through every
  call, handle, file path, tab and process. The model never names a scope, an owner or an endpoint.
  An unknown, conflicting or revoked scope is unavailable, with no shared fallback.
- **Sessions and files keep the room, actor and tag that started them.** The room is their source;
  the actor and the tag are provenance and grant nothing.
- **Reassigning a room to another unit moves no workspace.** That is an explicit operator data move.

## Invariants

- The computer is the security boundary against Nora's side; a directory is not. Between rooms of
  one unit it is the system's own accounts that keep their folders apart: what a command opens is
  bounded, and code that breaks out of its account is outside the claim. A kernel or root
  escape is outside the claim, which is why the VM, not the path check, is the boundary.
- A computer call is an effect: it passes the [act envelope](../cognition/acts.md), and an uncertain
  outcome is read back by identity, never replayed.
- A rented computer has no egress at all. At home it is denied except an admitted public path through one shared HTTP gateway that checks
  the destination when it connects; private ranges and Nora's services are refused, and a hostname
  that resolves to a private address does not get through.
- No credential for a third party sits in the computer; the host substitutes one for an intended
  destination only.
- Exports are checked on Nora's side by size, content type and digest, never by the computer's
  claim. A missing file is unavailable, never an empty artifact.
- A command that exits non-zero is a completed result with its exit code. One that began and was not
  heard of again, as after a timeout, is uncertain. An unreachable daemon is unavailable, and a
  refused operation is denied or rejected.
- Every effect is audited by Nora, because the computer is the less-trusted writer.

## Why

- **Unit-owned work** because a job must continue across a unit's transports, and the unit is
  already where Nora's understanding is shared.
- **A VM boundary, not a path check,** because content from the web or a member is hostile by
  default and Nora's stores must be out of its reach.
- **A host-controlled lifecycle** so no model path can create, destroy or reshape a computer. A
  rented one is begun by code on a scope's first call and ended by code with the work.
