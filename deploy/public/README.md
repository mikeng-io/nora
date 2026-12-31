# Run Nora on a computer of your own

One [Compose file](compose.yaml) that runs Nora from her published images, with the chat platforms and
the extras that you choose. For a host that Komodo deploys to, this is the wrong page: see
[deployment](../README.md).

You need:

- **Docker Engine 24 and Compose 2.23.1**, or later. The `firecrawl` profile alone needs Engine 28.
- **A model** behind an OpenAI-compatible address, and its key.
- **An account for each platform** you want her on.

## What you can choose

`db` and `nora` always run. The rest is named in `COMPOSE_PROFILES` of `.env`, by commas.

| profile | adds |
|---|---|
| `discord`, `telegram`, `whatsapp`, `signal`, `instagram` | that platform's bridge, and `bridge-projection`, which tells the bridges what `policy.toml` allows |
| `portal` | the web app, its API, and sign-in with Ory Kratos and Hydra |
| `rustfs` | a store for pictures and files |
| `voice` | hearing and speaking in Discord's voice channels; add `discord` |
| `presence` | where people who share a Life360 circle with her are |
| `analytics` | daily sums |
| `embedder` | finding memories by meaning; needs two model files of your own |
| `face-recogniser` | finding faces in pictures |
| `firecrawl` | reading web pages with a browser of its own |

A profile starts containers. Most features also have a switch in `config.toml`, and both have to be on. A
platform that is on in `config.toml` without its profile leaves Nora waiting for a bridge that is not there.

Besides `enabled = true`, these need an address in `config.toml`:

| profile | in `config.toml` |
|---|---|
| `rustfs` | `[media.rustfs]` `endpoint = "http://rustfs:9000"`, and `MEDIA_ENCRYPTION_KEY` in `.env` |
| `firecrawl` | `[search.firecrawl]` `url = "http://firecrawl-relay:3002"`, and `[search]` itself with its provider's key |
| `embedder` | `[memory.index]` `embedder_url = "http://embedder:8080"`, as in the example, and `embed = true` |
| `face-recogniser` | `[media.recognition]` `url = "http://face-recogniser:8000"`, as in the example |

## Set it up

1. **Get the files.** Clone the repository, and work in this folder:

   ```bash
   git clone https://github.com/mikeng-io/nora.git && cd nora/deploy/public
   cp .env.example .env && chmod 600 .env
   for f in config identity policy; do cp ../../$f.example.toml ../../$f.toml; done
   ```

   The three settings files stay at the top of the repository, where Git ignores them. To keep them elsewhere,
   set `NORA_CONFIG_DIR`. The containers read them as user 1000, so they must be readable by it.

2. **Fill in the first part of `.env`**: the profiles, a release in `NORA_TAG`, your time zone in `TZ`, the
   generated values and your model's key. While a needed value is empty, Compose names it and starts nothing.

3. **Change these in `config.toml`.** The example is for another layout:

   ```toml
   [store]
   data_dir = "/app/data"            # the volume; anything else is lost with the container

   [llm]
   base_url = "https://…/v1"         # `localhost` would be the container: for a model on this
   model = "…"                       # computer write http://host.docker.internal:<port>/v1

   [api]
   private_host = "0.0.0.0"          # so that the bridges reach her; the port is not published

   [platforms.signal]
   enabled = false                   # it is on in the example
   ```

   Then say who is who in `identity.toml`, and who may talk to her where in `policy.toml`. Whatever is not
   allowed there she does not answer.

4. **Connect a platform.** For each one:

   - Set `enabled = true`, `mode = "bridge"` and an `account_key` under `[platforms.<name>]`.
   - Run this three times, for the three pairs that `.env.example` lists, and put them in `.env`:

     ```bash
     docker compose run --rm --no-deps nora auth service
     ```

   - Give it what the platform knows her by, as [that platform's page](../../docs/operations/platforms.md)
     says. The commands there are for a release host; the settings are the same.

5. **Start it, and look:**

   ```bash
   docker compose up -d --wait
   curl -fsS http://127.0.0.1:9100/health
   ```

   A platform without its token or session waits, healthy, and hears nothing.

### WhatsApp and Signal

**WhatsApp** is linked by a QR code, once. It is as good as a password, so this keeps it out of Docker's logs:

```bash
docker compose stop whatsapp-bridge
docker run --rm -it --log-driver none -v nora-public_whatsapp-session:/app/session \
  "$(docker compose config --images whatsapp-bridge | grep -m1 whatsapp)" node bridge.js --pair
docker compose up -d whatsapp-bridge
```

**Signal** needs an account that is already registered in the volume `nora-public_signal-account`. There is no
tested way here to register or link one.

### The web app

It is more work than the rest, since people sign in to it:

1. Set `NORA_PORTAL_HOST` and the `ORY_` values in `.env`. Passkeys belong to that host, so choose it for good.
2. Start once with the `portal` profile, so that Nora makes her tables, and run `docker compose up -d` once more,
   so that the list of who is allowed may read them. `public-door` restarts until the next step is done.
3. In `config.toml`:

   ```toml
   [api.public]
   enabled = true
   portal_origin = "https://nora.example"   # https:// and NORA_PORTAL_HOST
   url = "https://nora.example"

   [identity]
   backend = "managed"

   [identity.managed]
   kratos_admin_url = "http://kratos:4434"
   kratos_public_url = "http://kratos:4433"
   hydra_admin_url = "http://hydra:4445"
   ```

   With `managed`, people and rights come from her database and no longer from `identity.toml` and `policy.toml`.
   Bring them over and make the first admin [as described here](../../docs/engineering/managed-identity-handoff.md).
4. Send that host, over https, to `127.0.0.1:3401` with a tunnel or a proxy of yours.

## Which computers

The images of `nora`, the web app, `http-egress`, `bridge-projection` and every bridge but Signal's are for amd64
and arm64. `signal-bridge`, `stt`, `voice-sidecar`, `voice-wake` and `face-recogniser` are for amd64 alone. Docker
Desktop runs those on an Apple computer by emulation, slowly; an arm64 Linux server needs QEMU for it.

## Afterwards

- **To update,** back up, write the new release in `NORA_TAG`, and run `docker compose pull` and
  `docker compose up -d --wait`. **There is no way back** past a release that changed the database: an older one
  does not start on it.
- **To back up,** save the volumes, `.env` and the three settings files. The database by itself, to a folder
  that is outside the repository and only yours, since the file holds everything she knows:

  ```bash
  (umask 077; mkdir -p ~/nora-backups; docker compose exec -T db pg_dumpall -U nora > ~/nora-backups/nora.sql)
  ```

- **After a change to a settings file,** `docker compose restart nora`, and `bridge-projection` as well where you run
  one.
- **To drop a profile,** stop its services by name first: `docker compose --profile <name> stop <service>`.
- **`docker compose down -v` deletes everything she knows**, and the linked sessions with it.

## What is reachable

Two ports, on this computer alone: `9100` for her health and `3401` for the web app. No other port is published,
and the bridges ask the platforms rather than being asked.

**On a network you share with others, use Docker Engine 28 or later.** Before it, another machine on the same local
network could reach a port that is published on `127.0.0.1`
([Docker says how](https://docs.docker.com/engine/network/port-publishing/)).

`firecrawl` runs strangers' pages, so it is on a network that Engine 28 can cut off from this computer's own
address. An older engine does not know that setting: do not run that profile on one. The web app's file server is on
an ordinary internal network here. It has no way out to the internet, but it can reach what this computer serves
on all its addresses. A [release host](../portal/README.md#what-is-kept-apart) cuts that off too.
