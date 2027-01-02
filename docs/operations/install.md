---
class: operations
subject: how Nora is installed on a computer of one's own, and what is still missing before everybody can
owns:
  - "self-hosted installation: the two ways to run Nora's published images on a computer of one's own, what each needs, and what is still missing before everybody can"
links:
  - {to: docs/design/system/README.md, rel: uses}
  - {to: docs/operations/backup-and-upgrade.md, rel: uses}
  - {to: docs/operations/configuration.md, rel: uses}
  - {to: docs/operations/exposure.md, rel: uses}
  - {to: docs/operations/mcp-and-cli.md, rel: uses}
  - {to: docs/operations/platforms.md, rel: uses}
  - {to: docs/operations/work-door.md, rel: uses}
---

# Install Nora

Nora runs on a computer of your own from her published images, with Docker Compose. There are two ways to
the same containers: the `nora` command writes every file and runs Compose for you, or you use the Compose file
by itself. PostgreSQL comes with her and holds all she knows.

**This is young.** We walked it once from what a release publishes, on a Mac with the web app and a local model: from the
install to an answer, a restart, an upgrade and a restore. [Some of it nobody has walked yet](#what-is-still-missing).

## What you need

- **macOS or Linux, with Docker Engine 24 and Compose 2.23.1**, or later. The extra `firecrawl` runs on Engine 28 or
  later alone. Take 28 as well where you share the network with others: before it, another machine there [could
  reach her two ports](../../deploy/public/README.md#what-is-reachable).
- **Python 3.11** or later for the `nora` command, which Homebrew, `pipx` and `uv` see to.
- **A model**, and a second one that checks what she learns ([below](#the-models)).
- **An account for each chat platform** you want her on. None is needed: she can also run with the web app alone.

**amd64 or arm64.** Nora, the web app and most bridges are built for both. `signal-bridge`, `face-recogniser` and
the image of `voice` are for amd64 alone: an Apple computer emulates them, slowly, and an arm64 Linux
server needs QEMU.

## With the `nora` command

```bash
brew install mikeng-io/tap/nora     # or: pipx install nora-cli, or: uv tool install nora-cli
nora init                           # asks what you want, and makes every password and key
nora up                             # starts her, and waits until she answers
nora doctor                         # says what is wrong, if anything is
```

To try it without installing it, write `uvx --from nora-cli nora` in place of `nora`. To install the command of a
checkout of this repository instead: `uv tool install ./packages/nora-cli`.

`nora init` makes the folder `~/.nora/instances/default` with `.env`, `config.toml`, `identity.toml`, `policy.toml` and
`compose.yaml`, and ends with the steps that only you can do. With the web app, `nora up` then prints a link that
works once. Whoever opens it first looks after this Nora, so give it to nobody; the web app leads on from there.

| command | does |
|---|---|
| `nora init --platforms telegram,discord --portal` | the same without those questions; `--non-interactive` asks none at all |
| `nora platform add whatsapp`, `nora platform remove whatsapp` | adds a platform, or takes one away and keeps its session |
| `nora status`, `nora logs nora --follow` | what runs, and what it writes |
| `nora upgrade --tag vX.Y.Z` | saves the database and the settings, then takes that release up |
| `nora down` | stops her; what she knows stays in Docker's volumes |

After a change to a file in that folder run `nora up`. `--instance <name>` makes and means another Nora on the same
computer. The two publish the same ports, so give the second others: `NORA_HEALTH_PORT` in `.env`, and for a web app the port
in `--origin http://localhost:<port>`, or `NORA_PORTAL_PORT` where its address is https.

## With Compose alone

[deploy/public](../../deploy/public/README.md) has the [Compose file](../../deploy/public/compose.yaml) and every step:
you fill in `.env` and the three settings files yourself. It is the file that `nora init` brings, so all below holds
for both.

## The chat platforms

Any of them, or none. No platform needs another, and one without its account waits, healthy, and hears nothing.

| platform | how she gets her account |
|---|---|
| Discord, Telegram | paste the bot's token in the web app, under Connections in the control panel. Without the web app it goes into `.env`, and so does Discord's with the extra `voice` |
| WhatsApp | scan a code with the phone of an account that is hers alone, under Connections in the control panel, or [in a terminal](../../deploy/public/README.md#whatsapp-and-signal) |
| Signal | link her to the Signal app of a phone whose account is hers alone, [in a terminal](../../deploy/public/README.md#whatsapp-and-signal). `nora init` and `nora platform add signal` print the commands for your instance |
| Instagram | a signed-in session, [put into its bridge's volume](platforms.md#instagram) |

What each bot has to be allowed at its platform is in [Connect a platform](platforms.md).

**Who may talk to her.** She answers only where it is allowed.

- **Groups and rooms are in `policy.toml`,** with the web app and without it. A group is some people and their rooms.
  `nora init` makes the first, `default`, and shows there how a room is added to it; then run `nora up`. Setting
  up by hand, write `[units.default]` with `primary = true`.
- **With the web app, people and what each may do are decided there,** under People. Whoever opens the link of the first
  start may talk with her in that group and in private from then on.
- **Without it,** they stand in `identity.toml` and `policy.toml` too.

## The models

- **With the web app,** give her a provider's key under Connections and choose the models under Behaviour. `openai`,
  `openrouter`, `gemini` and `anthropic` are there [with their addresses](configuration.md#model-endpoints).
- **Without it,** write them in `config.toml` before `nora up`, and the key in `.env` as `OMNIROUTE_API_KEY`:

  ```toml
  [llm]
  base_url = "https://api.example.com/v1"
  model = "…"                # answers people

  [judge]
  model = "…"                # the second model, below

  [media]
  vision_model = "…"         # describes pictures; the first one again, if it can see
  ```

  Put each line into the table that is there already. **`nora up` refuses a model without one for pictures.** Where none of
  yours can see, add `[media.describe.image]` with `enabled = false` instead. Any OpenAI-compatible address will do, those of
  the four included. The Compose file hands her no `OPENAI_API_KEY` or the like, so a provider chosen by its name finds its
  key only in the web app.
- **A model on this computer,** with Ollama or vLLM: the same, with `base_url = "http://host.docker.internal:<port>/v1"`, for
  `localhost` would be her container. It has to listen on more than `127.0.0.1` on Linux. **If it takes no key, set
  `OMNIROUTE_API_KEY` to any word**, such as `none`: without it `nora up` stops, or she starts and every answer fails.
- **Amazon Bedrock** takes [a table of its own](configuration.md#amazon-bedrock) and AWS's own sign-in. Hand her its
  variables in a `compose.override.yaml` beside `compose.yaml`, under `services.nora.environment`.
- **The second model** checks what she learns and has to be another than the one she reflects with. It is `model` under
  `[judge]`, or a choice in the web app. Until it answers, nothing that has to be checked is kept.

- **How strong it has to be.** She works by calling tools with exact fields. On our own walk `qwen3:8b` under Ollama answered
  in the web app and could not set a reminder. Take a stronger one where she is to keep promises.

Without a model she runs and answers nobody.

## Where the web app is

Sign-in is by passkey, and a passkey belongs to one address for good. So choose it before the first `nora init`:

- **On this computer alone,** to try her: `http://localhost:3401`, which is what `nora init` offers.
- **On a server, for others too:** `nora init --portal --origin https://nora.example`, and a tunnel or a reverse proxy of
  yours that sends that name, over https, to `127.0.0.1:3401`. A plain `http://` address or a number is refused, since no
  browser makes a passkey there.

Nothing else has to be reachable. [Exposure](exposure.md) has every way in and who can use it.

[The command line and MCP clients](mcp-and-cli.md) sign in at the same address.

## Keep a copy

`nora upgrade` saves the database and the settings in `~/.nora/backups/` first. Three things are not in that copy:

- **the master key**, which opens the credentials given in the web app. `nora up` says how to copy it, once;
- **her files**, in the volume of the extra `rustfs`;
- **the linked sessions** of WhatsApp, Signal and Instagram, each in a volume of its bridge.

**To bring her back,** begin where she has no volumes: on another computer, or after `docker compose down -v`, which deletes
all of them, the linked sessions and her files too. Each copy is a folder `~/.nora/backups/<project>/<time>`.

1. Copy everything in it, `.env` and `nora.sql` included, into the instance's folder, and go there:

   ```bash
   mkdir -p -m 700 ~/.nora/instances/default
   cp -R ~/.nora/backups/<project>/<time>/. ~/.nora/instances/default/
   cd ~/.nora/instances/default
   chmod 644 config.toml identity.toml policy.toml
   ```

   The last line is needed: a copy is readable by you alone, and she reads these three as user 1000 inside her container. The
   folder stays closed to others, and `.env` stays `0600`.

2. Bring the database back. It complains that the role and the database `nora` exist already, which is right:

   ```bash
   docker compose up -d --wait db
   docker compose exec -T db psql -U nora -d postgres < nora.sql
   ```

3. Put the master key back, here from `~/nora-master-key`. This writes it as her own user, for her alone:

   ```bash
   docker compose run --rm --no-deps -T --entrypoint sh nora \
     -c 'umask 077 && cat > /app/state/master-key' < ~/nora-master-key
   ```

   **If you kept no copy,** take the whole table `[custody]` out of `config.toml` instead. `nora up` then makes a new key,
   and every credential that was given in the web app has to be given there again. With the table and without its key she does
   not start, and `nora init --force` does not change that.
4. Run `nora up`, then delete `nora.sql` from that folder: it holds everything she knows.

`NORA_TAG` in `.env` has to name the release that made the copy, which `release.json` tells, or a later one: **an older
release does not start on a database that a newer one has changed.** What belongs together, and why, is in
[backup](backup-and-upgrade.md#what-belongs-to-the-set).

## Extras

`nora init --capabilities`, or `COMPOSE_PROFILES`, takes `rustfs`, `voice`, `presence`, `analytics`, `embedder`,
`face-recogniser` and `firecrawl`. [What each is for](../../deploy/public/README.md#what-you-can-choose). Three need more:

- **`embedder`** needs two model files that do not come with her, in `models/embedder` of the instance's folder:
  `Qwen3-VL-Embedding-2B.Q4_K_M.gguf` and `Qwen3-VL-Embedding-2B.mmproj-f16.gguf`.
- **`firecrawl`** needs Engine 28, and `[search]` enabled with a provider and its key.
- **`voice`** needs Discord. She hears with it; to speak she also takes [`[speech.tts]`](platforms.md#discord-voice).

## What is still missing

**The rest of the walk:** a clean Linux and a clean macOS, a chat platform with an answer in an allowed room and silence in
any other, and an upgrade from one release to a later one
([mikeng-io/nora#368](https://github.com/mikeng-io/nora/issues/368)).

Two checks help meanwhile:

- `nora doctor` looks at Docker, the files and who may read them, the passwords, a start that stopped halfway, and, while she
  runs, whether she has a model and each platform its account.
- `docker compose exec nora uv run --no-sync python -m nora config validate` checks the keys and values of `config.toml` alone.

## Other ways to run her

| way | for | guide |
|---|---|---|
| a release host with Komodo | taking up each release by itself, on a host that runs her already; not a first install | [deploy/komodo](../../deploy/komodo/README.md) |
| the root `docker-compose.yml` | building her from source, with settings kept as in [configuration](configuration.md); needs Engine 28 | [deploy](../../deploy/README.md) |
| an AWS account | her files, sign-in, web app and work on AWS | [deploy/aws](../../deploy/aws/README.md) |
| without clocks | work only when something calls her | [work door](work-door.md) |

**A fork publishes images of its own** with the repository variables `RELEASE_IMAGES_ENABLED` and `NORA_IMAGE_REGISTRY`,
the beginning of their names, such as `ghcr.io/<owner>/nora-`. Run them with `nora init --registry`, or the same variable
in `.env`. The Komodo wrapper takes upstream's images alone.
