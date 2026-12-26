---
class: engineering
subject: security scan scope, the code behind each trust boundary and how findings are tagged
owns:
  - security scan scope: "the runtime code a security scan or finding triage judges, and the code behind each trust boundary"
links:
  - {to: docs/design/security/README.md, rel: uses}
---

# Security triage

Scans and finding triage start from the [threat model](../design/security/README.md).

Scope: runtime code only: `nora/`, `app/`, `portal/`, `plugins/`, `deploy/`, `docker-compose.yml`,
`Dockerfile`. Not `evals/`, `tests/`,
`voice-lab/`, `docs/`, `docs/design/`. Infrastructure is the in-repo
`docker-compose.yml`, `Dockerfile` and `deploy/`; there is no separate
infrastructure repository.

Related: `SECURITY.md` (reporting; experimental, best-effort, operator owns credentials/network/backups), ADR 0030 (content filters off by default), ADR 0019/0022/0025 (sandbox computer and browser).

## Components

| Component | Code it covers | Trust boundary |
|---|---|---|
| **Portal** | `app/` (Next.js, NextAuth: Discord OAuth + one-time code), `nora/web/` (`/app/v1/*` aiohttp routes on :9100), `nora/app/otp*` | Internet → portal (authenticated, roster allowlist from `identity.toml`); portal → `/app/v1` over the private `nora` network, which trusts the portal to supply `personId` |
| **Public API door** | `nora/web/v1/`, `nora/app/public_door*.py`, `nora/app/api.py`, `nora/people/`, `nora/infra/ory/`, `deploy/ory/`, `portal/` (a static caller that holds no secret) | Internet → public door: a person's session or an approved client sign-in, checked on every request; Kratos and Keto on a private network |
| **Messaging ingress** | `nora/platform/`, `nora/ingest/`, `nora/engagement/`, `nora/persons*.py`, `nora/policy.py`, `nora/tag.py`, `deploy/signal-bridge`, `deploy/discord-bridge`, `deploy/whatsapp-bridge`, `deploy/instagram-bridge`, `deploy/telegram-bridge`, `deploy/bridge-projection`, `deploy/voice-*`, `deploy/stt`, `nora/voice/adapters/utterances.py` | Chat-platform users (roster and non-roster) → Nora; bridges, the voice controller and the wake gate ↔ Nora with a credential for each caller (`nora/web/v1/services.py`) |
| **Agent runtime** | `nora/agent/`, `nora/app/`, `nora/language/`, `nora/doctrine/`, `nora/instructions/`, `nora/skills/`, `nora/prompts/reflection/`, `nora/subagent/`, `nora/subject/` | Untrusted message/web text → LLM → tool calls with side effects; egress/disclosure guards (`nora/agent/egress.py`, `security.py`, `guards.py`) |
| **Computer sandbox** | `deploy/computer/` (computerd, sbx microVM), `nora/infra/computer/`, `nora/agent/web_browse.py` | Nora → computerd at `172.17.0.1:18765` with `NORA_COMPUTER_TOKEN`; sandbox egress `**` with private ranges denied; no credential in it |
| **Own site accounts** | `nora/infra/social/`, `deploy/social-bridge/`, `deploy/session-probe/` | Nora → the social bridge → the signed-in browser of her X and LinkedIn accounts; the first folder also holds the social writer and the Instagram read and summons clients. On the host today, in a sandbox of its own by [the design](../design/social/accounts.md) (ADR 0052) |
| **Data stores** | `nora/infra/sql/` (+ Alembic), `nora/memory/`, `nora/infra/blobs/`, `nora/infra/embedder.py`, `nora/documents/`, `nora/infra/external_files/` | Postgres (:5435 loopback), RustFS, embedder |
| **Presence** | `nora/presence/`, `nora/analytics/`, `nora/infra/life360/`, `nora/infra/presence_refresh.py`, `nora/agent/whereis.py` | Life360 credentials → live GPS fixes → location history; `/refresh` on :9101 (loopback) |
| **Deployment** | `docker-compose.yml`, `Dockerfile`, `deploy/` (komodo, postgres, install.sh), `.github/workflows/`, `scripts/`; the observability backend is outside this tree ([observability](../operations/observability.md#accepted-direction-self-hosted-signoz)) | Host, Docker networks, CI/release pipeline, secrets in host `secret.toml` and `.env` |


## Finding tags for scans

- **CVE**: the CVE id, for dependency findings.
- **Platform**: `signal`, `discord`, `whatsapp`, `instagram`, `telegram` or `portal`, when a finding is specific to one surface.
