# Runtime notes

The [workflow](../../docs/engineering/orchestration.md) and skills name no coding agent or session host: they say
what to do. How one runtime does it, and where it misbehaves, lives here, one
file per runtime. Model choices live in [lanes.md](../lanes.md).

| runtime | notes |
|---|---|
| Claude Code | [claude-code.md](claude-code.md) |
| Codex | [codex.md](codex.md) |
| T3 Code (session host) | [t3.md](t3.md) |

A runtime with no file follows the skills as written. Add a note only for a
measured quirk, with the command that works.
