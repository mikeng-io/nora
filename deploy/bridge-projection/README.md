# bridge-projection

Standalone publisher for the bridge admission projection. One long-lived
process — independent of the `nora` app — loads `config.toml` + `policy.toml`
+ `identity.toml` through the **same** loaders the app composes (no second
authorization parser), and publishes `{platform}.json` into a shared volume
that every platform bridge mounts read-only. A bridge uses its file to
pre-filter capture: denied rooms drop no body/attachment traffic; granted
scopes admit capture without waiting for the app.

## Layout and contract

```
/bridge-projection/{platform}.json   # atomically written (tmp + fsync + rename + dir-fsync)
```

Files stay owner-only (`0600`). The publisher and all four bridge images use
UID 1000, so their read-only mounts remain readable. A poll also replaces an
existing permissive file even when its authorization content is unchanged.

File shape (the frozen `nora-bridge-wire` contract):

```json
{
  "enabled": true,
  "account_key": "opaque-stream-leg",
  "generated_ms": 1750000000000,
  "revision": 42,
  "rooms": ["conv-1", "conv-2"],
  "room_receipt_senders": {"conv-1": ["+85290000102"], "conv-2": ["*"]},
  "dm_allowed_senders": ["+85290000103"],
  "self_aliases": ["+85290000104"],
  "ack_emoji": "✅",
  "music_channels": {"guild-1": "chan-9"}
}
```

- `rooms` — admitted conversation ids, sorted. Absent = denied = no
  body/attachment capture. Discord guild-wide entries expand through the
  bridge's live list of a server's rooms (`rooms` of its `platform` contract).
- `room_receipt_senders` — per-room receipt grants: listed platform sender
  ids, or `["*"]` only when the policy grants the room a wildcard sender
  class. A room missing from this map grants no receipts — denied senders
  may still be *absorbed* (room content captured, no engage/receipt grant).
- `dm_allowed_senders` — explicit DM admission set (platform ids).
- `self_aliases` — live `own-accounts` ∪ configured account. Empty/degraded
  upstream identity fails closed for self-reply eligibility; room capture
  still publishes. Signal keeps the configured-account floor.
- `music_channels` — routing-only metadata for the Discord bridge's
  notification path (`Policy.music_channel_for` per guild). Never an
  admitted room; `{}` for every other platform.
- `revision` — content hash bounded to `[0, 2^53-1]` (JS-exact integers).
- `access_unknown` — only on a list the publisher withheld: `settings_unloaded`,
  `grants_unreadable`, `account_mismatch` or `server_unread` (a server allowed as a whole whose
  rooms its bridge has not told since the publisher started). It grants nothing, and it is not a denial: a bridge counts what
  it drops (`nora_bridge_access_unknown_drops_total`), and Telegram's holds it.
- `enabled:false` artifacts still carry the contract's deny shape; consumers
  treat the file as authoritative either way.

Beside the list stands `{platform}.first-account.json`, only while somebody waits for a [first
account](../../docs/design/identity/linking.md#the-first-account) or an account was claimed that way:
`{"link_until_ms": 1784000900000, "unlink_senders": ["+85290000105"]}`. Until `link_until_ms` a bridge takes a
private message that is exactly `!!!link` from anybody, and at any time one that is exactly `!!!unlink` from
`unlink_senders`. Neither lets anything else of that sender in, and neither grants a receipt. It is no key of the
list, because a bridge of an earlier release refuses a list with a key it does not know.

The publisher writes the file only when the semantic truth changes
(`generated_ms` is write-time provenance, not part of the comparison).

## Modes

```
# Fleet mode — one process hosts every platform's publisher (the deployment's
# shape: a single bridge-projection service feeding all four bridges).
entry.py --config /app/config.toml --all --projection-dir /bridge-projection --health-port 8091

# Single mode — the original one-platform shape, kept for compatibility.
entry.py --config /app/config.toml --platform signal \
    --projection-dir /bridge-projection --health-port 8091
```

`--all` degrades per platform: one platform's missing/mismatched leg,
unreachable bridge, or invalid projection denies **that platform only** —
its own `enabled:false`/stale file — while the others keep publishing.

## Environment

| Variable | Mode | Meaning |
|---|---|---|
| `SIGNAL_BRIDGE_ACCOUNT_KEY` etc. | `--all` | Per-platform opaque stream leg. Must equal `[platforms.<p>] account_key` in config.toml when that platform is enabled — a mismatch publishes a deny artifact and reports `key_mismatch` stale. A **disabled** platform needs no leg. |
| `NORA_BRIDGE_ACCOUNT_KEY` | both | Fallback leg when the per-platform env is unset (single mode: the primary source). Refuses rc=2 if missing/blank in `--platform` mode — a guessed leg is a guessed grant. |
| `<P>_BRIDGE_PROJECTION_CREDENTIAL` | both | Its own credential at that bridge, good for `own-accounts` and `rooms` alone; the bridge holds the recogniser. Without it that bridge is not asked, and what only it could tell is reported stale. |
| `<P>_BRIDGE_BASE_URL`, then `NORA_BRIDGE_BASE_URL` | both | The bridge's address; else `[platforms.<p>] base_url`. `--bridge-url` in single mode goes before all. |
| `NORA_ACCESS_DATABASE_URL` | both | Managed identity only: Postgres as `nora_access_reader`, which can only look at people, their accounts and the access statements. The release's Ory overlay sets it. |
| `NORA_BRIDGE_PROJECTION_DIR` | both | Output dir (default `/bridge-projection` in the image). |
| `NORA_BRIDGE_PROJECTION_PORT` | both | Health port (alternative to `--health-port`). |

Config/policy/identity are mounted **read-only**; the publisher never opens
`secret.toml` (`require_secrets=False`). Its only credentials are those above.

With `[identity] backend = "managed"` the people come from Nora's record in Postgres, each
tick, and the rooms still from the files ([Ory](../../docs/operations/ory.md#the-bridges-access-list)).

## Endpoints (`--health-port`)

| Route | Meaning |
|---|---|
| `GET /live` | Process liveness — always 200 while the process is up. |
| `GET /ready` | 503 until config, policy and identity have loaded and, with managed identity, until the grants have answered; again while they cannot be read. Docker's healthcheck uses this, so a release that cannot read them is refused; an unreachable bridge does not turn it. |
| `GET /health` | Authorization truth. Fleet mode: `{"ok": bool, "platforms": {p: status}}`, **200 only when every running publisher is fresh**. Single mode: that platform's status, 503 while stale. |
| `GET /metrics` | Shared Prometheus registry. Each platform's failures degrade only its own projection. |

Staleness is honest: an invalid reload keeps the last valid file on disk and
reports `stale`; a failed write marks write-staleness until a new truth is
verified on disk; a missing channel directory denies guild expansion rather
than pretending empty scope. A start whose settings do not load keeps the file
that `{platform}.last-good.json` confirms, for a day after the last confirmation
(`KEEP_LAST_GOOD_SECONDS`), and otherwise writes a withheld one. Nothing is kept
with `[identity] backend = "managed"`, neither then nor when the grants cannot be read.

A `policy.toml` that lists no conversation, for a platform that is on and whose
list once had rooms, is treated as settings that do not load: the publisher is
unready, says so on every tick and loads the file once it has rooms again.
`{platform}.had-rooms` remembers that there were rooms and is never removed. A
publisher that is already running keeps its rooms and reports `stale`, as after
any refused reload. To allow nothing there, switch the platform off.

## Deployed shape

Compose service `bridge-projection` (see root `docker-compose.yml`): private
`nora` network, no published ports, `/app/config.toml` +
`/app/policy.toml` + `/app/identity.toml` read-only, named volume
`bridge-projection` read-write here and `:ro` in all four bridge services.
No `depends_on` — it must outlive the app and publish while the app is
stopped. The `/app` mount targets mirror `nora`'s so the deploy wrapper's
config-reload reader detection already includes it.

Release: it runs from `ghcr.io/mikeng-io/nora-bridge`, the image of the Discord,
Telegram, WhatsApp and Instagram bridges too ([`../bridge/Dockerfile`](../bridge/Dockerfile)),
in a container of its own. The image's build input is what the Python entry points
import, the plugins and the two bridges that are not Python: an app-only source change
keeps its digest and leaves the containers running, and a change to one bridge
recreates all five.
