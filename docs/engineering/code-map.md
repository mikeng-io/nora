---
class: engineering
subject: how the code is grouped by area and layer, and where each package lives
owns: []
links:
  - {to: docs/design/cognition/README.md, rel: uses}
---

# Code map

Code is grouped by **area**, one package per subject designed under `docs/design/`
([ADR 0037](../adr/0037-code-is-grouped-by-area-and-depends-inward.md)), in three layers
importing inward ([rules](../../nora/AGENTS.md), enforced in `pyproject.toml`). The design
bundles say what each area does and why, and [the system](../design/system/README.md) how its
processes connect; this file says where the code is.

| layer | holds | may import |
|---|---|---|
| `domain/` | models, rules, the ports the area needs | stdlib, `nora.domain` |
| `app/` | the area's use cases | its domain |
| `adapters/` | stores, clients, tools and context blocks | its app and domain, frameworks, `nora.infra` |

`wire.py` builds an area's adapters and the composition root assembles areas; an area reaches
another only through its root. New code goes to its area.

## Areas

| area | subject |
|---|---|
| `conversation/` | rooms, the record, messages, threads, edits, reactions, polls, replies |
| `memory/` | what Nora remembers and recalls, held as the Cognitive Graph |
| `people/` | identity, policy, access statements, units, who is online |
| `location/` | presence, places, movement, routes, transit, parking, weather |
| `music/` | a group's music: its list, its songs and their sound |
| `media/` | images and video: custody, comprehension, generation |
| `social/` | web search and fetch, the social networks |
| `computer/` | the computer unit, its sessions, the browser, artifacts |
| `documents/` | structured documents the portal renders |
| `agenda/` | empty: reminders, triggers and watches are in `memory/`, and `app/` fires them |
| `voice/` | voice channels, speech, music |
| `calls/` | live calls: the public door's part, the call host and the line to the live pass |
| `subagents/` | delegated agent work |

## Shared runtime

`platform/`, `ingest/`, `engagement/`, `agent/` (Strands, tool registry, context assembly),
`app/` (dispatch, lifecycle, composition root), `language/`, `doctrine/`, `instructions/`,
`skills/`, `prompts/` (reflection instructions), `subagent/`, `web/` (portal API and `web/v1/` API transport), `clients/` (standalone API clients, stdlib only), `obs/`, `infra/`, `presence/`,
`analytics/`, `subject/`, `testing/`, and `domain/`, the shared kernel. The top-level modules
are `config.py`, `config_api.py`, `config_custody.py`, `config_google_cloud.py`, `config_identity.py`, `config_live_call.py`, `config_models.py`, `config_wake.py`,
`config_reload.py`, `config_plugins.py`, `config_recognition.py`, `config_search.py`, `config_settings.py`, `config_settings_words.py`, `config_skills.py`, `config_social_actions.py`, `config_cards.py`,
`config_telegram.py`, `config_tracing.py`, `config_work_queue.py`,
`secret.py`,
`access.py` (the identity and access facade), `tag.py`, `persons.py`, `persons_file.py`
and `policy.py`. `persons.py`, `persons_file.py` and `policy.py` (`people`) are area code still
to move.

Outside `nora/`: the portal in `portal/`, a static app ([ADR 0044](../adr/0044-the-portal-is-a-static-app-over-noras-own-api-and-every-install-runs-ory.md));
and the services in `deploy/`.

`tests/test_architecture_doc.py` keeps this map connected to the tree in one direction: every
package and top-level module under `nora/` appears here. A name this map lists that no longer
exists is not caught; remove it when its code goes.
