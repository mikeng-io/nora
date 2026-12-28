<p align="center">
  <img src="assets/cinematic/mini-nora-social-banner.png" alt="Mini Nora overlooking a misty Lingnan mountain-and-sea landscape." width="100%">
</p>

<p align="center">
  <img src="assets/nora-emblem.svg" alt="Nora's emblem: a Bauhinia flower in one colour, its stamens cut out of it" width="112">
</p>

<h1 align="center">Nora</h1>

<p align="center"><strong>A personal AI assistant with social intelligence.</strong><br>
She works with you and the people around you, follows through, and learns from what actually happened.</p>

<p align="center">
  <a href="https://heynora.bot">heynora.bot</a> ·
  <a href="docs/guide/README.md">Guide</a> ·
  <a href="#how-she-works">How she works</a> ·
  <a href="docs/design/system/README.md">Architecture</a> ·
  <a href="#run-your-own">Run your own</a>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-48587A?labelColor=5E5351" alt="License: MIT"></a>
  <a href="#development"><img src="https://img.shields.io/badge/python-3.12-48587A?labelColor=5E5351" alt="Development: Python 3.12"></a>
  <a href="#project-status"><img src="https://img.shields.io/badge/status-experimental-835E0E?labelColor=5E5351" alt="Status: experimental"></a>
  <a href="https://www.aikido.dev/"><img src="https://img.shields.io/badge/security-scanned_with_Aikido-48587A?labelColor=5E5351" alt="Security: scanned with Aikido"></a>
</p>

Nora is a personal AI assistant that understands people. Talk to her
one-on-one, or bring her into the chats where you already deal with others, on
Signal, Discord, WhatsApp, Instagram and Telegram, or in a Discord voice
channel. She keeps track of who is who, what each conversation is working on
and what she has promised, across all of them.

Ask her something and she answers. In a shared chat she also follows along when
nobody asks: if there is something worth saying, she says it; most of the time
there isn't, and she stays quiet on purpose. Knowing when to speak, what each
person needs, and what may be said in front of whom is her **social
intelligence**.

She is built to stay for months, not to finish a task and leave. What she
promises is checked against what actually happened, and that is how she learns
what works for you and for each group she is in. She is open source and
self-hosted.

## What it's like

In a shared chat:

> **Miles:** dinner fri? the dim sum place
> **Jo:** they're closed for renovation 😩
> **Kai:** the noodle place on the corner then
> **Kai:** i'll book it
>
> *The chat moves on. Nora notes that Kai's booking is still open.*
>
> *Thursday afternoon she looks again. Nothing says it is booked, so she speaks:*
>
> **Nora:** kai, still on for booking friday? the noodle place fills up
> **Kai:** oops. done, 7pm for four
>
> *Kai's confirmation closes it. If Kai had confirmed earlier, she would have
> said nothing at all.*

One-on-one it works the same way. If the reminders she sends you in the morning
get ignored and the ones after lunch get done, she keeps that as a lesson about
you, and her next reminder goes out after lunch.

This is an illustration with made-up names. What she may do depends on the
rooms and features each installation allows.

## What she can do

| | |
|---|---|
| **Remember people** | Who is who, what they like, what they have said about themselves. |
| **Follow through** | Reminders, plans and follow-ups. Each stays open until something real closes it, so nothing is "done" because she said so. |
| **Join in, or not** | She reads a conversation she was not called into and decides whether to speak. |
| **Look things up** | The web, public posts on X, Instagram, Threads and LinkedIn, and what was said in the room before. |
| **Get around** | Places, routes, and where people are, for those who share it. |
| **Make things** | Images, short videos, documents and polls. |
| **Do real work** | A computer workspace of her own, a browser, and helper agents for longer jobs. |
| **Talk and play music** | In a Discord voice channel: she answers aloud and runs the music queue. |

[What she can do](docs/guide/capabilities.md) has the rest. Region-specific
abilities, such as Hong Kong transit and weather, are optional
[plugins](docs/design/agent/plugins.md).

## How she works

Everything Nora knows, believes, has promised and has learned lives in one
place, the **Cognitive Graph**. Two loops work on it.

```mermaid
flowchart LR
    accTitle: How Nora works
    accDescr: Chats feed what happened into the Cognitive Graph. The engagement loop reads the graph to reply, join in or follow up, and its results flow back in. The reflection loop works between conversations: it revises beliefs and lessons, checks how promises turned out, and schedules follow-ups. It never speaks.

    Chats["Chats, voice and the portal"] -->|"what happened"| Graph[("Cognitive Graph<br>what happened · what she believes<br>what she promised · what she learned")]
    Graph --> Engage["Engagement loop<br>in the room: reply, join in,<br>follow up, or stay quiet"]
    Engage -->|"speaks"| Chats
    Engage -->|"what she did and promised"| Graph
    Graph <--> Reflect["Reflection loop<br>between conversations: revise beliefs,<br>check outcomes, learn lessons"]
```

- **Sessionless.** No chat session is resumed. Each turn starts fresh from the
  graph, decides whether to reply, act or stay silent, and ends.
- **Every belief cites its evidence.** You can dispute what you can see of her
  beliefs about you, and it is hidden at once.
- **Every promise names what would close it.** If time runs out it counts as
  missed; if a source was down it counts as unknown.
- **She learns from outcomes, not applause**, and from people correcting her.
  Learning changes what she knows, never the model.
- **The model judges, code checks.** Code decides what is admitted and who may
  see it, and a lookup that failed is "unknown", never "nothing".

Around that core, a bridge per chat platform holds her accounts, a separate
public door serves the web app and the command line, and PostgreSQL holds
everything. The [system overview](docs/design/system/README.md) shows every
process and store and how they connect.

## Privacy by design

- **Self-hosted.** The runtime and every store run where you install them.
  Models and connected services can be external.
- **Circles stay apart.** Rooms are grouped into circles, such as family and
  work, and nothing she learns in one is read in another.
- **Each room decides.** Policy sets who she listens to, what may be said where
  and whether she may speak unasked. Where it allows nothing, she answers nobody.

[Trust and privacy](docs/guide/trust-and-privacy.md) says what is guaranteed by
code and what is not.

## Project status

Nora is an experimental personal project, developed in the open as a study of
assistants that live with people over time. It is not a product. Interfaces and
deployment requirements change between releases.

The repository is ahead of what an installation runs:

- **There is no supported first install yet.** The
  [deployment guide](deploy/README.md) describes running an existing
  installation. Today Signal must be set up even if you want another platform,
  and Compose asks for settings of platforms you do not use.
- **The web app** in `portal/` runs only where `[api.public]` is switched on, with
  Ory beside it; [its guide](deploy/portal/README.md) says how.
- **Telegram** runs from a Compose overlay and is not part of a release.
- **Managed sign-in and access** (Ory) is optional; the default keeps people
  and rooms in files.
- **AWS** is a [proposed](docs/adr/0046-nora-runs-in-two-deployment-lanes-local-and-serverless-aws.md)
  second way to run her, not a working one.

## Run your own

Expect to bring a Linux host with Docker Compose, a model endpoint that speaks
the OpenAI-compatible interface or Amazon Bedrock, and messaging accounts for
her. PostgreSQL comes with Compose; one of your own must be version 18 or newer.
Read the
[deployment guide](deploy/README.md) first, then fill in your own copies of:

| example | says |
|---|---|
| [config.example.toml](config.example.toml) | services, models and optional features |
| [identity.example.toml](identity.example.toml) | which accounts belong to which people |
| [policy.example.toml](policy.example.toml) | which rooms she may join, their circles and what each may do |
| [secret.example.toml](secret.example.toml) | credential values |

The real `config.toml`, `identity.toml`, `policy.toml`, `secret.toml` and `.env`
stay out of version control. A credential such as `OMNIROUTE_API_KEY` lives in
`secret.toml` or the environment, never in a file you share; the
[configuration guide](docs/operations/configuration.md) owns their precedence.
The [runbook](docs/operations/runbook.md) covers health checks and rollback.

**Her personality** is plain text in `nora/doctrine/`, including
`rooms/voice.md` for how she talks aloud. With `doctrine.reload = "mtime"` and
the folder mounted, an edit takes effect on her next turn with **no restart**,
and a broken edit keeps the last good version. People write it; she never
rewrites it.

## Development

Nora is Python 3.12 on the [Strands Agents SDK](https://strandsagents.com).
Use [uv](https://docs.astral.sh/uv/) 0.13.4 or newer:

```bash
uv sync --frozen --extra evals
make lint typecheck imports
make test        # the tests your change can affect
```

Database and object-store tests need Docker. Live model evaluations are
separate and need the operator's own services; contributors do not need them.
[Contributing](CONTRIBUTING.md) has the full workflow and
[AGENTS.md](AGENTS.md) the rules for coding agents. To go deeper:

| read | for |
|---|---|
| [Guide](docs/guide/README.md) | why Nora exists and the ideas behind her, in plain words |
| [System](docs/design/system/README.md) | the processes, the stores and how they connect |
| [Cognition](docs/design/cognition/README.md) | the Cognitive Graph and both loops, in full |
| [All documents](docs/README.md) and the [glossary](docs/glossary.md) | the map of everything, and words that mean something specific here |
| [Code map](docs/engineering/code-map.md) | where each area lives |
| [Decisions that hold](docs/design/decisions.md) and [why](docs/adr/README.md) | the rules in force, and the reasoning at the time |

## Help and contributions

Use [GitHub issues](https://github.com/mikeng-io/nora/issues) for reproducible
bugs and focused proposals, with the revision and a minimal made-up example.
Keep credentials, personal conversations, account identifiers and locations out
of issues, logs and screenshots. Security reports go through
[Security](SECURITY.md). Follow the [Code of Conduct](CODE_OF_CONDUCT.md).
Maintenance is best-effort.

## License

Code: [MIT](LICENSE). Her art listed in `LICENSE` is all rights reserved, for
building and running Nora only. Third-party components keep their licenses.
