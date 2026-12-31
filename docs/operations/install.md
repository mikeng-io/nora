---
class: operations
subject: what works for installing Nora today and what blocks a clean-host first install
owns:
  - "installation readiness: what paths exist to run Nora today and the exact gaps that block a stranger's clean-host first install"
links:
  - {to: docs/design/system/README.md, rel: uses}
  - {to: docs/operations/configuration.md, rel: uses}
  - {to: docs/operations/exposure.md, rel: uses}
  - {to: docs/operations/work-door.md, rel: uses}
---

# Install Nora

A stranger cannot yet follow one clean-host guide from zero to a working Nora ([mikeng-io/nora#368](https://github.com/mikeng-io/nora/issues/368)). This page lists what works today and the exact code and Compose gaps that block a minimal first install, including a Telegram-only install.

## What exists today

| path | what it does | where it lives |
|---|---|---|
| Published images with Compose (`deploy/public/compose.yaml`) | runs PostgreSQL and Nora, and each platform or extra that you name by its profile | [deploy/public/README.md](../../deploy/public/README.md) |
| Local Compose (`docker-compose.yml`) | runs PostgreSQL, RustFS, bridges, Nora, portal, voice, and optional `embedder`, `face-recogniser`, and `firecrawl-*` profiles once all required variables and account sessions exist | [deploy/README.md](../../deploy/README.md) |
| Release deployment with Komodo *(optional)* | deploys published `deployments` bundles onto an **already-installed** runtime root; Komodo is one deployment option, not required to run Compose | [deploy/komodo/README.md](../../deploy/komodo/README.md) |
| AWS CDK lane | provisions Nora's files, Ory sign-in, and web API (`nora public-door`, `nora work-door`) in your own AWS account | [deploy/aws/README.md](../../deploy/aws/README.md) |
| Clockless mode (`nora work-door`) | runs Nora without background clocks for webhook / queue triggers | [work-door.md](work-door.md) |

Memory and the Cognitive Graph live inside PostgreSQL (`db`), so no separate memory backend is needed.

## What blocks a clean-host first install

These blockers are verified against the repository's code and `docker-compose.yml`:

1. **Per-service bridge credentials are not enforced by Compose.** Each enabled bridge needs three pairs from `nora auth service`: `<PLATFORM>_BRIDGE_CREDENTIAL` and `<PLATFORM>_BRIDGE_RECOGNISER`, `<PLATFORM>_BRIDGE_PROJECTION_CREDENTIAL` and `<PLATFORM>_BRIDGE_PROJECTION_RECOGNISER`, plus `<PLATFORM>_BRIDGE_INTAKE_CREDENTIAL` and `<PLATFORM>_BRIDGE_INTAKE_RECOGNISER` ([configuration](configuration.md#consumer-and-delivery-map)), and `[api] private_host = "0.0.0.0"` for containerized bridges. `docker compose config --quiet` passes without them, yet Nora raises `StartupError` if her own `<PLATFORM>_BRIDGE_CREDENTIAL` or `<PLATFORM>_BRIDGE_INTAKE_RECOGNISER` is missing. `.env.example` ships placeholder values only.
2. **Example config paths and endpoint do not match Compose.** `config.example.toml` sets `data_dir = "~/workspace/nora/data"`, which resolves to `/home/nora/workspace/nora/data` inside the container instead of the `/app/data` mount; with `[media.rustfs] enabled = false` (the default), media lands there and is lost on container recreation. In Compose, set `[store] data_dir = "/app/data"`, and set `[llm] base_url` to an address reachable from the container (`localhost` in the example points to the container itself).
3. **Signal onboarding is incomplete.** The repository has no verified procedure for registering or linking a new Signal account into `./state/signal-cli` or for reading Signal group IDs in bridge mode.
4. **Telegram is outside the root Compose file.** `telegram-bridge` is in the overlay [deploy/telegram-bridge/compose.yaml](../../deploy/telegram-bridge/compose.yaml), and in the [public Compose file](../../deploy/public/README.md) behind the profile `telegram`. Every release publishes its image, but a Komodo host's Compose model does not carry the service. The `nora work-door` webhook path ([work-door.md](work-door.md), [deploy/aws/README.md](../../deploy/aws/README.md)) does not need Signal or a bridge.
5. **Optional `embedder` needs external model files.** `embedder` sits behind `profiles: [embedder]` in `docker-compose.yml` and expects two model files not supplied by the repository under `./models/embedder` (or `EMBEDDER_MODELS_DIR`): `Qwen3-VL-Embedding-2B.Q4_K_M.gguf` and `Qwen3-VL-Embedding-2B.mmproj-f16.gguf`.
6. **A fork's release needs settings of its own.** The repository variables `NORA_IMAGE_REGISTRY` (the beginning of its images' names, such as `ghcr.io/<owner>/nora-`) and `RELEASE_IMAGES_ENABLED` let it publish images. `scripts/komodo_deploy.py` still accepts upstream's images alone, so a fork runs its own with the [public Compose file](../../deploy/public/README.md).
7. **`deploy/komodo/README.md` assumes an existing host.** It describes adopting and operating an existing runtime root and server, not provisioning Komodo Core, Periphery, PostgreSQL, or account sessions from scratch.
8. **`deploy/install.sh` and `deploy/nora.service` are legacy.** They install a bare-process systemd unit without Compose, PostgreSQL, bridges, or the settings files. Do not use them as an installer.
9. **Preflight validation covers schema only.** `uv run nora config validate --config <path>` checks `config.toml` syntax and fields; it exits `0` with no `identity.toml` and no `policy.toml`, and does not test model reachability, database readiness, platform accounts, or bind-mount ownership (`Dockerfile` runs as UID/GID `1000`).
10. **Docker Engine 28 or later is required.** `docker-compose.yml` declares `gateway_mode_ipv4: isolated` on two networks (`deploy/README.md`).

## Requirements for the runtime root

Plain Compose needs four private, gitignored files beside `docker-compose.yml` ([configuration](configuration.md)):

- `config.toml` (from [config.example.toml](../../config.example.toml)) — endpoints, models, limits, platform switches (set `[store] data_dir = "/app/data"` and a container-reachable `[llm] base_url`)
- `identity.toml` (from [identity.example.toml](../../identity.example.toml)) — people and platform accounts
- `policy.toml` (from [policy.example.toml](../../policy.example.toml)) — deny-by-default rooms and grants (where nothing is allowed, Nora answers nobody)
- `.env` — environment variables for Compose interpolation

`secret.toml` (from [secret.example.toml](../../secret.example.toml), mode `0600`) is **not** mounted by `docker-compose.yml`; it is used by installations running `scripts/secret_delivery.py` and when running Nora from source.

You also need an OpenAI-compatible model endpoint and an account for each platform you enable. Keep the platform session folders under `./state`.

Bind-mounted state directories (`./data` or `NORA_DATA_HOST_ROOT`, `./state`, and per-bridge folders under `./state/bridge/`) must be writable by UID/GID `1000` (`Dockerfile`). Entry points and network exposure are in [exposure](exposure.md).

## Checks that work today

Run these before starting services:

```bash
# 1. Validate config.toml schema (does not check identity.toml, policy.toml or live services)
uv run nora config validate --config config.toml

# 2. Validate Compose variable interpolation
docker compose --env-file .env config --quiet
```

Once Nora is running, `curl -fsS http://127.0.0.1:9100/health` reports health and dependency status on loopback port `9100`. For platform operations and troubleshooting, see [runbook.md](runbook.md).

## What a supported Telegram-only install needs first

Before promising a clean-host Telegram-only install ([mikeng-io/nora#368](https://github.com/mikeng-io/nora/issues/368)):

1. Make the published images pullable by everybody: the [public Compose file](../../deploy/public/README.md) has `telegram-bridge`, and pulls from GitHub's registry without signing in.
2. Keep `.env.example` valid for `docker compose --env-file .env.example config --quiet` (or supply a minimal example env file).
3. Retire or mark `deploy/install.sh` and `deploy/nora.service` so readers have one clear entry point.
4. Walk and record a clean-Linux install end to end (migrate, allowed-room reply, denied-room silence, restart persistence, upgrade, and isolated restore).
