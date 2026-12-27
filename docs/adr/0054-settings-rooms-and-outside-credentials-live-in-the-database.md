---
class: adr
subject: Settings, rooms and outside credentials live in Nora's database and are changed while she runs
owns: []
---

# 0054 · Settings, rooms and outside credentials live in the database

- **Status:** accepted (operator, 2026-12-28)
- **Date:** 2026-12-28
- **Amends:** [0033](0033-private-secrets-and-model-endpoints.md): `secret.toml` keeps only what her own
  processes use with each other, the secrets of her sign-in page at Discord and Telegram, and her own site accounts. Finishes [0044](0044-the-portal-is-a-static-app-over-noras-own-api-and-every-install-runs-ory.md)'s
  fourth decision.
- **Index:** none until built

## Context

Setting Nora up takes a shell and four files. The operator wants somebody who is not technical to deploy her
with nothing connected and do the rest in a browser, or the same from the command line.

- She refuses to start without Signal, and a bridge without its token ends with an error.
- Nobody can sign in before a bridge works, because the first way in is a code sent to a known account.
- `policy.toml` says which rooms exist. Five tables name a room in four ways, a sixth names a nickname's place in
  another, and none can check that it exists.
- `identity.toml` no longer decides who anybody is where Ory runs, and is still read and required at every start.
- Of 294 values in the live `config.toml`, one kind can be changed from the web app.

ADR 0033 rejected a vault and named what would reopen it: several hosts that need authorization or rotation. That
has not come. What has come is people without a shell who must give credentials.

How others do it: Grafana [seals the secrets in its database](https://grafana.com/docs/grafana/latest/whatsnew/whats-new-in-v9-0/)
under data keys, which one key from outside the database seals. n8n seals them in its database too, under a
key kept outside it. Home Assistant [keeps them in a plain file](https://github.com/home-assistant/core/pull/199958).
A vault beside the application on one host keeps its own
unsealing key on that host.

## Decision

1. **Each fact has one home**: host facts, inside secrets and sign-in secrets in files at the host; settings, resources and
   sealed credentials in the database.
2. **The resource registry is tables**, with one table that every reference points at by a foreign key, a table
   for each kind of resource and one row for each pair where many meet many. No JSON and no lists in a column.
   `policy.toml` and `identity.toml` go.
3. **Credentials are sealed by envelope encryption.** The master key is a file only the main process reads, or a key
   service. The public door seals and cannot open.
4. **She starts with nothing connected**, and a bridge without an account waits.
5. **A chat platform's account stays the one it was** unless it is changed at the host, because sign-in codes go out
   through it.
6. **The first person comes in by a set-up link** that the host prints.
7. **Two management actions are added**, *manage settings* and *manage credentials*, on the instance alone.
8. **The page and the command line are callers of the same operations.**

## Consequences

- A person with a browser can set her up, and every change says who made it.
- A reference to a room that does not exist is refused by the database.
- A copy of the database alone opens no credential.

**Worse**

- **The web app becomes a way to her credentials.** Whoever takes over a session with a strong proof can replace a
  provider's key, and whoever takes over the door can also read what is typed. In files that took the host. Whose chat
  account she has cannot be changed there.
- **Losing the master key loses every credential**, so it needs a backup of its own.
- **A bridge that starts while the main process is away has no credential** and waits for it.
- **Settings are no longer in a file somebody can read and compare.** Writing them out gives a copy.
- **An empty Nora runs.** That she refuses to start when nobody is allowed no longer catches a lost configuration;
  a registry that cannot be read must be told from one that is empty.
- **The move is one step that cannot be half done**: for a room the file and the table must not both count.

## Rejected

- **A vault** such as OpenBao beside her. Another server to run, unseal and upgrade, with its key on the same host.
- **Files that the web app writes.** Two writers of one file, no record of who, and the door could write what every
  process trusts.
- **Credentials sealed in the browser.** It protects a value from a door that is already taken over, which also
  serves the page that would seal it. It can come later without changing what is stored.
- **Resources as one JSON document.** Nothing could point at a room and be refused when it is gone.
- **Ory as the home of rooms and settings.** Keto knows a room as a name in a rule and is rebuilt from Nora's
  record.

Reopen the vault if one Nora runs on several hosts, or if a credential must be shared with something that is not
hers.
