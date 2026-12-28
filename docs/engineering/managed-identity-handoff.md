---
class: engineering
subject: "how managed identity is handed over to a new operator"
owns: []
---

# Managed identity handoff — admitting `identity.toml`/`policy.toml`

`scripts/managed_identity_handoff.py` is the installation-only initial
import described by `docs/design/identity/access.md` «One contract, two
stores»: when the managed backend is *selected*, the operator admits one
validated mapping of the existing people and grants.
This command performs that admission into an **empty managed target**. It
does not select the backend, edit configuration, or activate anything —
`backend = "file"` keeps working exactly as before, with or without this
command having run.

It is reachable only as a local command — never through HTTP, a model, or
a room. Private account mappings, the source files, and credentials stay
where they already live; the command prints counts and digests only.

## What it does

`plan` runs the real loaders (`load_persons`, `load_policy`) and computes
the exact intended effect: every person (stable `person_id`s, including
policy-listed people with no account yet), every account with all its
typed identifiers and its non-matchable `label`, former-person aliases,
descriptive names, explicit social opt-outs, room membership rows, and the
authored access statements expanded from `policy.toml` (`policy.statements`).
Both files' SHA-256 digests and the effect digest bind a durable import
identity (`file-admission:<digest>`); the same bytes always name the same
import. The loaders parse private temporary copies of those exact bytes. The
import's private journal retains the original source text, including authored
metadata and unit declarations.

`apply` then, under the shared mutation gate (`bindings.mutation()`):

1. **Claims the target** — a direct read of every managed table, not the
   active-only `persons()` view. Anything managed already present —
   suspended people, revoked accounts, aliases, memberships, access
   statements, holds, authority blocks, link rows, or any foreign journal —
   refuses the claim, as does an existing Kratos identity already correlated
   to an imported person. Keto is not read before the import because
   publishing replaces whatever tuples Keto holds.
2. **Journals the effect** before any write (`file_admission` operation
   row), then runs journaled steps: people → identity holds → Kratos
   identities + correlation → aliases → memberships → access statements in
   `access_statement` → `GrantStore.rebuild` → read-back. Each person
   commits WITH this import's identity hold in one transaction — never
   readable unprotected — and holds keep every imported person `unavailable`
   to dependent managed access until the read-back proves bindings, Kratos,
   memberships, stored statements, and the full
   `(person | retired id | unknown id | unresolved sender) × registered resource × Action`
   verdict matrix agree with the file's own `evaluate`. The `complete`
   journal outcome and the release of all and only this import's holds then
   commit together: an outside reader sees complete-plus-unheld or keeps
   incomplete-plus-held, never one without the other.
3. **Reports** `complete` only after that read-back. A crash or outage
   leaves an `incomplete` journal and re-running the *same* command with
   the *same* files resumes the exact journaled steps — no new people or
   accounts, no duplicated grants. Changed files derive a different
   import identity and are refused (`different-import`), so a successful
   import is never overwritten.

One invocation reads the files **once**: the printed plan, the target
policy wiring and the applied import all bind that single captured
effect — a file changed during setup cannot swap the effect behind the
plan it reported. A durable journal row under the same import identity
is bound by operation kind and the full effect snapshot; a mismatch
refuses as a conflict (`effect-conflict`), it is never read as the old
import's outcome. An **exact completed retry** returns the recorded
historical receipt as-is: it asserts that this import completed, never
that current state still equals the original file — so it succeeds after
later legitimate management changes and unrelated journals, writes
nothing, and does not restore initial traits or grants.

## Usage

```
uv run python scripts/managed_identity_handoff.py plan \
    --identity identity.toml --policy policy.toml

uv run python scripts/managed_identity_handoff.py apply \
    --identity identity.toml --policy policy.toml \
    --database-url postgresql+asyncpg://… \
    --kratos-admin-url http://127.0.0.1:4434 \
    --keto-read-url http://127.0.0.1:4466 \
    --keto-write-url http://127.0.0.1:4467
```

`--database-url` also accepts `DATABASE_URL`. Optional:
`--kratos-admin-key-env`, `--keto-key-env`, `--timeout-seconds`, and `--region`
when the addresses are the ones an [AWS stack](../operations/ory.md#on-aws) gives:
each call is then signed as the role of the machine the command runs on. Without a
role the command says so and changes nothing.
With all four target flags, `plan` additionally runs the same non-mutating
preflight apply runs — the durable attribution, the empty-or-owned reads
and the Kratos absence/collision check — and prints `target: fresh`,
`target: resume`, the completed import's recorded receipt or the refusal —
without writing.
`fresh` is reported only on an explicit absence answer for every imported
person: a held external_id refuses, and a target that cannot answer is
unavailable, never fresh.

Exit codes: `0` complete/ok · `2` refused · `3` incomplete or unavailable
(retry the same command).

## Bootstrap the first admin

After the handoff completes, use `managed_operator_bootstrap` locally with the
same prepared managed target and policy. Supply the approved canonical person ID
and the instance or unit that person will administer.

```bash
uv run python -m scripts.managed_operator_bootstrap plan \
    --policy policy.toml --scope-kind unit --scope-id "$BOOTSTRAP_SCOPE" \
    --delegatee "$BOOTSTRAP_PERSON" \
    --kratos-admin-url http://127.0.0.1:4434 \
    --keto-read-url http://127.0.0.1:4466 \
    --keto-write-url http://127.0.0.1:4467
```

Set `BOOTSTRAP_SCOPE` and `BOOTSTRAP_PERSON` to the approved IDs. Set
`DATABASE_URL` through the installation's private environment or supply
`--database-url`. For protected Ory listeners, pass the key variable names
using `--kratos-admin-key-env` and `--keto-key-env`. On AWS, pass `--region`
instead, as for the handoff.

Review the read-only plan, then repeat the invocation with `apply` in place of
`plan`. It delegates `manage_members`, `manage_grants`, and `delegate` at that
scope, and no `manage_rooms`: the policy file holds the rooms, and nobody changes them
elsewhere. With `--scope-kind instance`, which needs no `--scope-id`, it also delegates
`manage_settings` and `manage_credentials`. Exit `0` confirms the plan or the completed delegation, `2` means
refused, and `3` means unavailable or incomplete. Repeat the same `apply`
after an interruption to resume its journal. A completed retry returns the
recorded result.

On a release host there is no checkout. Give the script to the running Nora, which has the
database's address and Ory's networks, from the tag of the release that runs:

```bash
PERSON="<the approved person ID>"
VERSION=$(docker exec nora /app/.venv/bin/python -c \
    'import json; print(json.load(open("/app/nora/version.json"))["version"])')
curl -fsSL -o /tmp/bootstrap.py \
    "https://raw.githubusercontent.com/mikeng-io/nora/$VERSION/scripts/managed_operator_bootstrap.py"
bootstrap() { docker exec -i nora /app/.venv/bin/python - "$1" --policy /app/policy.toml \
    --scope-kind instance --delegatee "$PERSON" --kratos-admin-url http://kratos:4434 \
    --keto-read-url http://keto:4466 --keto-write-url http://keto:4467 < /tmp/bootstrap.py; }
bootstrap plan     # changes nothing
bootstrap apply
docker exec nora-db-1 psql -U nora -d nora -c "SELECT subject_id, action, effect
    FROM access_statement WHERE resource_kind = 'instance' ORDER BY 1, 2"
```

**Read the table, not the word `complete`.** It must show five actions for that person. The
command keeps one record for each person and place, so where a right was taken back later,
`apply` answers `complete: replayed` with exit `0` and gives nothing; `plan` says
`recorded-delegation` beforehand. Somebody who may delegate then gives it again in the web app.

With a Discord server in the policy, `apply` answers `incomplete: rooms-unknown`: this
command cannot list the server's channels, so it records the delegation and the running
Nora publishes it, at her start or within `retry_seconds`.

## What is preserved — and what is refused

Preserved exactly: stable `person_id`s, multiple same-platform accounts
per person, all typed identifiers per account, account `label`s,
`former_person_ids` aliases, descriptive names, and the per-person social
opt-out (Kratos trait `social`). Descriptive metadata with no managed
home — `aliases` names, Instagram/Life360 metadata, Honcho workspace
bindings — remains in the journal's private source snapshot; it is
never treated as ownership evidence.

Published: every authored access statement expanded from `policy.toml` —
room listings (explicit lists and open rooms with `persons = "*"`), server
(`guild`) space listings, private-chat `[dm]` `direct` statements on the
primary unit, and `[admin]` statements — recorded in `access_statement` with
`authored` provenance and published to Keto via `GrantStore.rebuild` alongside
the current resource registry's containment.

Refused before any write — the whole plan fails, naming the limit:

- any file the loaders reject (invalid shapes, ambiguous identifier
  ownership), or a changed source on retry (`different-import`),
- a durable journal under the same import id with a different operation
  kind or effect snapshot (`effect-conflict`),
- a managed target (PostgreSQL tables including `access_statement`, or
  Kratos `external_id`s) that holds anything the import does not own.

Additional out-of-band administrative delegation can still be granted with
`scripts/managed_operator_bootstrap.py`.

## Bring the registry in

While `policy.toml` holds the groups, servers and rooms, the running Nora keeps the tables of the
[resource registry](../design/identity/resources.md) as the file says, at each start and each
reload, so that an entry of the audit log can name its group and room. Nothing is answered from
them. `nora registry import` hands them over, with their ids, once everything has been checked
that has to hold when Nora answers from them. Run it after the handoff, which asks for a database
no other operation has touched, and right before Nora is switched to read the tables: until then
the file goes on winning.

```bash
nora registry import            # checks everything, writes nothing
nora registry import --apply
nora registry compare           # every difference, by id; exit 1 if there is one
```

The import is one operation and writes nothing where the tables would answer otherwise
than the file. Running it again changes nothing.

What it brings along, and what is not the same afterwards:

- **Channels under `ignore` and `ambient` become ids**, those of the channels Nora last
  saw. A channel that is called so later is not among them.
- **A server the file does not name, but whose channels it lists, takes only the channels it is
  given.** An access statement that stands on such a server refuses the import: it counted for
  nobody so far, and would from then on. Put it on the rooms or on the unit.
- **Rooms come in another order**: by unit and label, not as the file lists them. So the room
  lines of her prompt change their order, and the prompts before and after the switch
  are not byte for byte equal. A server's member list may also be read through another
  of its channels. What is answered is the same, and `compare` does not report the order.
