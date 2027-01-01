---
class: design
subject: "what each part can and cannot do with a sealed credential, and on what that rests"
owns:
  - custody roles: "the two sets of database rights over credentials, one for the public door and one for the main process, that a process's own database user is a member of"
area: security
links:
  - {to: docs/design/system/connections.md, rel: uses}
  - {to: docs/design/security/README.md, rel: uses}
---

# Custody of credentials

[Connections](../system/connections.md#credentials) says how a credential is given, used and removed. This page says
who could do what with one, and where the protection ends.

## The seal

A value is sealed with AES-256-GCM under a data key made for it alone. The master key locks the data key by HPKE (RFC
9180: X25519, HKDF-SHA256, AES-256-GCM), the standard way to seal to a public key, which is what lets the door seal and
not open. Both seals are bound to the instance, the service, the name and the version, which is the operation that gave
the value. The library is `cryptography`; the parts are `nora/infra/credentials/` and `nora/infra/sql/credentials.py`.

## Who can do what

| part | can | cannot |
|---|---|---|
| **public door** | seal, add a candidate, ask for a connection, read the record | open or read a sealed row, change or remove one, put one in use, say whose account a service has, record what became of what it asked |
| **main process** | open, seal and add a candidate, put a candidate in use, remove, lock anew under another master key | change a sealed value where it stands, change or remove a line of the record |
| **a bridge or another process** | be handed its own value by the main process | reach any of the tables |
| **a copy of the database** | show which services there are, who changed what, and how long each value is | open a value |
| **a copy of the database and the master key of its time** | open every value in it | |

## On what it rests

- **A process has its rights only through a database user of its own** that is a member of its custody role. A superuser, or
  the user that owns the tables, passes every right. So the tables belong to the user that migrates, and no running
  process may log in as that user or as a superuser. Where one does, the seal still holds and the table above does not;
  the record then refuses an ordinary change and not one that first switches the refusal off.
- **An instance's own logins are the only ones that may connect to its database.** The custody roles belong to the server,
  so a member of one has its rights in every database of that server it can connect to. Adding an instance therefore
  takes the right to connect from everybody and gives it to that instance's logins.
- **The door asks and records no end.** It keeps the operations on people itself, so it may write in that journal. One on a
  connection it can only add as asked, by a function with that one right, and the database refuses it every other change
  there. No other process may write in the journal at all. The main process takes from the row what is wanted, and whose account it is from the service alone.
- **The main process is trusted with every credential.** It opens them all, and by adding one, putting it in use and removing
  the other it can also put a value of its own in the place of any. Its rights do not prevent that: they only make what
  is added a candidate first and refuse a change to a sealed value where it stands. The line in the record for each
  step is written by Nora's code, and no right forces it. It adds one because it serves the private door, where the
  operator gives it. That stays inside the same boundary: whoever holds the main process already has every value and
  decides which one each process is handed.
- **Nobody else writes in the operator's name.** What the operator asks at the private door is carried out on the
  strength of the name in its row, and other processes may write in some of the same tables: the public door, and
  where a memory is corrected every other process too. The database refuses every login but the main process's and the
  owner's a row that names the operator, and any change to one.
- **The main process alone writes a setting.** The door may ask for a change of one and switch a feature of the web app,
  and changes neither afterwards, nor says what became of it or when it was: a request that waited too long it ends by a function with that one right. No other
  process may do any of it. The door does say who asks, so one that is taken over can ask as anybody but the operator,
  and the main process checks only whether that person may; a feature it switches without being checked at all.
- **Who changed a setting is the main process's line too.** It stands in the journal of the operations on people, where the
  door may write, and the database refuses every login but the main process's and the owner's a line of that kind and any change to one.
  A price is not held so. The door writes that line itself and may leave out who, which is told as done at the host. Every
  process may change a price and which line says who set it, the operator's too. Nor is the name shown held: every process
  may write a person's name, and which person a former one became.
- **That one value goes to one process** is the main process's own decision. The seal does not know who asks.
- **That a chat platform keeps its account** is too: it compares what the platform answered before it puts a candidate in use.
  The door can add a candidate for any service.
- **The file of the master key** is refused where its group or others may touch it. Whoever is that user, or root, on
  the host reads it.

## Changing the master key

1. The main process holds both keys, the new one as the present.
2. The door gets the new public half, and none that holds the old half is still running.
3. The main process locks every data key anew.
4. The old key goes.

A value given under the old half after the third step would never open once the old key is gone.

## What it does not hold off

- **A false line in the record.** The door and the main process each say for whom they act, though the door never for the operator. The database adds the
  time and its own user, which neither can write, so a line shows which of the two wrote it.
- **An old row put back whole** by the tables' owner or a superuser. It is bound to its version and opens again.
- **A change of a setting that is told as done and was not.** The main process takes a request as done once the journal holds its id,
  and a door that is taken over can write a line of another kind under that id first. The setting stays as it was.
- **A blocked place.** One candidate waits at a time, so a door that is taken over can fill the place until the main process
  removes it.
- **A master key that leaked.** Locking anew keeps the data keys, so an old copy of the database still opens with the
  old key. The credentials themselves are then renewed at their services.
- **What was removed.** It stays, sealed, in backups and for a while in the database's files.
- **The value in memory.** The door has it while it is typed and the main process while it hands it over; Python cannot
  wipe it. A value never shows itself in text, and whoever reads it out can still write it somewhere.
