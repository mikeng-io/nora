---
class: adr
subject: Every tool name is canonical; the whole catalog cuts over at once, with no exemptions or aliases
owns: []
---

# 0042 · Every tool name is canonical; the whole catalog cuts over at once

- **Status:** accepted (operator, 2026-12-09)
- **Date:** 2026-12-09
- **Supersedes, in part:** ADR 0015 §1 "Existing names stay" and the exempt
  snapshot it froze; ADR 0004's one-rename-at-a-time measurement
- **Index:** no new ID

## Context

ADR 0015 named new tools `<domain>_<verb>` but froze every older name. By the
Cognitive Graph cutover, the catalog's 80 tools used both conventions:
- the graph's own tools were spread over four prefixes: `memory_search`,
  `intention_commit`, `profile_dispute`, `graph_propose`;
- the readers kept the name of the legacy memory subject that phase 6 removes;
- 35 names were exempt from the rule.

The E6 graph reads made the cost visible. A reader of a trajectory could not
tell from the names which tools touched the graph. And every later eval would
have measured Nora against names the cutover was meant to retire.

## Decision

- **One canonical table, below; no exemptions, no aliases.** The exempt
  snapshot in `tests/architecture/test_tool_names.py` is deleted, and every
  name must match `<domain>_<verb>`.
- **The domain is the subject the tool works on.** Every tool that reads or
  writes graph rows has the domain `graph`, whichever pass offers it.
- **Cut over at once.** Code, doctrine, skills, tests, eval corpora and docs
  move in one change. A retired name is not kept as an alias. The rename is
  measured as one `tool_selection` arm before and after.
- **Verbs added:** `load` (makes catalog tools callable this turn; it returns
  nothing to reason over) and `play` (starts a track).
- **Unify where two tools did one job:**
  - `room_read` (another room's messages) becomes `transcript_read` with a
    room;
  - `place_info` and `reverse_geocode` become `place_read`, by name or by
    coordinate;
  - the six music controls become four;
  - `rollup_read` and `record_query`'s message search fold into `graph_search`
    with the graph read rewrite (cognition [retrieval](../design/cognition/retrieval.md)).

| today | canonical |
|---|---|
| `memory_search` | `graph_search` |
| `memory_read` | `graph_read` |
| `graph_propose` | `graph_propose` |
| `intention_commit` | `graph_commit` |
| `profile_dispute` | `graph_dispute` |
| `rollup_read` | `graph_search` (aggregates) |
| `record_query` | `graph_search` (messages); object history stays in `room_read` and `poll_read` |
| `send_reply` | `reply_send` |
| `send_to` | `message_send` |
| `send_gif` | `gif_send` |
| `search_gifs` | `gif_search` |
| `load_transcript` | `transcript_read` |
| `room_read` | `transcript_read` (with a room) |
| `who_said` | `transcript_search` |
| `room_state_read` | `room_read` |
| `load_tools` | `tool_load` |
| `skills` | `skill_read` |
| `now` | `clock_read` |
| `calculate` | `math_run` |
| `lookup_person` | `member_search` |
| `group_members` | `member_list` |
| `online_now` | `presence_read` |
| `where_is` | `location_read` |
| `where_been` | `location_query` |
| `saved_places` | `place_list` |
| `place_info` | `place_read` |
| `reverse_geocode` | `place_read` (by coordinate) |
| `route` | `route_search` |
| `transit` | `transit_read` |
| `weather` | `weather_read` |
| `parking_status` | `parking_read` |
| `find_parking` | `parking_search` |
| `generate_image` | `image_create` |
| `play_music` | `music_play` |
| `music_status` | `music_read` |
| `top_music`, `set_music_volume` | `music_update` (position, volume) |
| `skip_music`, `stop_music` | `music_cancel` (the track, or the queue) |

Unchanged names already match the rule:
- the `computer_*`, `document_*`, `subagent_*`, `poll_*`, `x_*`, `linkedin_*`
  and `instagram_*` families;
- `web_search`, `web_fetch`, `web_browse`, `file_fetch`;
- `media_fetch`, `media_search`, `media_send`, `video_create`, `reaction_send`;
- `room_list`, `social_read`, `routine_read`, `member_update`;
- `checkpoint_update`, `version_list`, `version_read`.

## Consequences

- One `tool_selection` arm measures the cutover. A misroute it shows is
  repaired in the tool's description, not by restoring an old name.
- Recorded traces and receipts from before the cutover keep the names they
  were recorded with. A report reads them as history.
- A new tool joins the table in the PR that adds it.

**The reading that would reopen this:** a `tool_selection` arm where a renamed
tool routes measurably worse, and its description cannot repair it.
