---
class: adr
subject: Access is answered from Nora's own record by one evaluator; Ory Keto is removed, Kratos and Hydra stay
owns: []
---

# 0056 · Nora answers who may do what from her own record, and Keto goes

- **Status:** accepted (operator, 2026-12-31)
- **Date:** 2026-12-31
- **Supersedes, in part:** [0044](0044-the-portal-is-a-static-app-over-noras-own-api-and-every-install-runs-ory.md),
  Decision 4, for Keto alone. Every installation still signs in through Kratos.
- **Index:** none until built

## Context

[0044](0044-the-portal-is-a-static-app-over-noras-own-api-and-every-install-runs-ory.md) gave the grants to Ory Keto. Keto answers
from relations in a database of its own, and what Nora allows hangs on things Keto does not know: her people and their
accounts, the tree of rooms, who is on a member list, and where each statement came from. So Nora's database stayed the record, and Keto
became a copy of it that can be rebuilt.

A copy costs what keeps it true: every change is published and read back, people are blocked until that is done, a
stamp tells an answer read across two versions, a repair runs in the background, and an outage of the copy closes rooms Nora
could judge herself. Suspension and names were kept twice for the same reason, once with the login. The operator asked for one owner for
each fact, no synchroniser and no second copy.

The [access contract](../design/identity/access.md) is one closed table with a deny that wins, and Nora already holds code that
evaluates all of it from the record. It serves the tests and the file backend.

## Decision

1. **One evaluator, in Nora, reading her own record.** It answers every question of who may do what from the statements, the
   tree and the suspensions as they stood at one moment.
2. **Keto is removed** once both have been asked the same questions on a copy of a real installation and answered alike.
3. **Kratos keeps what only it can do**: passkeys, the second factor and sessions. Name, suspension and consent live with
   Nora. **Hydra keeps** the apps and their tokens. They and Nora share a person's id.
4. **Who may know what is no part of this.** That is Clearance
   ([0055](0055-everything-is-read-on-one-path-with-clearance-in-front.md)), and it comes first.

## Consequences

- What is taken away is refused at the next question. There is nothing to publish, block or repair.
- One service, one database and one kind of outage fewer.
- Access, people, rooms and member lists change in one transaction.

**Worse**

- **The evaluator is ours.** A fault in it is a fault in who may do what, with no second product behind it. The
  conformance set, asked of every version, is what stands in its place.
- **Every access question reads Nora's database**, on the path of every message. It has to stay fast there.
- **An installation has to be moved once**: names, suspensions and consent out of Kratos, the bridges' admission copy onto the
  evaluator, and Keto out of every way Nora is installed and backed up. Until then both are kept.
- **Other applications cannot ask Keto about Nora's permissions.** They ask Nora.

## Rejected

- **Keto as the only store.** It could not change together with a member list or a suspension, and it keeps no source for a
  statement, so a record beside it would come back.
- **OpenFGA or SpiceDB in its place.** The same shape, and the same copy.
- **Cedar or another policy language inside Nora.** It earns its place where others write policies. This contract is one
  table, and changes with the code.
- **Leave it as it is.** It answers rightly today, at the price of machinery that only keeps two stores the same.

Reopen this if several applications have to share these permissions, or if the evaluator is measured too slow at the size an
installation has.
