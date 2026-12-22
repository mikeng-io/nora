# Lanes and standing authorities

Mike edits this file; agents read it before every launch and never ask again
for what it already grants. [docs/engineering/orchestration.md](../docs/engineering/orchestration.md) holds the
invariants: the reviewer is its own session, separate from the builder, kept
across the brief's re-checks, whose vendor differs from every
author's (an orchestrator that commits is an author), and a fallback meets the
same bar as the lane it replaces. The one exception is the same-vendor last
resort below, for routine review only, and wider while «Claude only» holds.

## Lanes

| role | lane | fallback, in order |
|---|---|---|
| orchestrator | Claude Opus 5.6 (Claude Code), effort high | Claude Sonnet 5.6 high |
| builder of mechanical work: renames, moves, wording, config, a few dozen lines or fewer, no migration, no new mechanism | Claude Sonnet 5.6 (Claude Code, `claude-sonnet-5-6`); a few-line edit stays with the orchestrator | Gemini 4 Neon medium (`antigravity`, `gemini-4-neon`) |
| builder of any other change (general implementation) | Claude Opus 5.6 high (Claude Code); Claude Sonnet 5.6 high for a bounded change with no migration and no new mechanism | Gemini 4 Neon medium (`antigravity`, `gemini-4-neon`) |
| reviewer of a small change (light) | Kimi K3.1 Pro (`kimi-code/k3.1-pro`) or Devin SWE-2.1 (`acpRegistry_devin`, `swe-2-1-medium`) | Gemini 4 Neon medium |
| reviewer of any other change (heavy) | Gemini 4 Neon medium when only Claude models are authors; Claude Opus 5.6 high (Claude Code) when only Gemini is; Kimi K3.1 Pro when both are; a re-check stays in the same reviewer conversation at its setting | Kimi K3.1 Pro; Devin SWE-2.1 |
| security reviewer of a change: a separate session from the code reviewer | Kimi K3.1 Pro (`kimi-code/k3.1-pro`), thinking max | Gemini 4 Neon medium; Claude Opus 5.6 high |
| reviewer of a brief and plan | Gemini 4 Neon medium (`antigravity`, `gemini-4-neon`) | Kimi K3.1 Pro |
| architecture review on a tripped circuit breaker (independent, not advisory) | the heavy-review row's choice for the effort's authors, at its highest effort, in a fresh session that was none of the effort's reviewers | that row's fallbacks; never the same-vendor last resort: with no other vendor available, the tally goes straight to Mike |
| devil's advocate on a brief, design or architecture verdict (advisory; may share an author's vendor) | Claude Sonnet 5.6 high (fresh session) | Gemini 4 Neon medium (`antigravity`, `gemini-4-neon`) |
| adversarial review of a prompt or doctrine | DeepSeek V4.1 Flash (Nora's production model) | — |

- **Claude only, until Mike lifts it.** Antigravity's quota is nearly gone and is shared by
  every session. Launch nothing on it, and fill every role in this table with Claude Sonnet or
  Claude Opus, except the adversarial review, which needs Nora's production model. While this
  holds, no other vendor's lane counts as available, so the same-vendor last resort applies to
  every other review, security included, except a circuit breaker's architecture review, which goes
  straight to Mike. This overrides the table's lanes, their fallbacks and the spend split
  below. A review runs in a fresh Claude session that authored nothing, on the other model where
  there is one, and its reviewer row and the tally say "same vendor".
- **Spend by plan.** Claude carries the most work, Antigravity less than
  Claude and Kimi light work. Codex fills no lane, as builder, reviewer or
  fallback: its quota is kept for Nora's image generation and Mike's own use.
- A fallback replaces a lane that is out of quota, errors twice, or returns no
  verdict, without asking. Skip any fallback that shares a vendor with an
  author of the work. When the chain is exhausted, the last resort is a
  model of an author's vendor that authored nothing in the effort, in a
  fresh session; its reviewer row and the tally say "same vendor". It never
  fills a circuit breaker's architecture review.
- Devin runs SWE-2.1 only. Never MiniMax M3;
  M3.1-Flash only when Mike names it.
- A Done-when item, a brief or a running delegate keeps the lane it launched
  with; a changed lane is a new, linked launch.

## Standing authorities

Granted without asking:

| action | condition |
|---|---|
| merge a PR | its route's required review passed with no BLOCKER and its scanner findings are triaged; required checks then must pass before the merge happens (enable auto-merge, or end the turn and resume on the checks, never wait); report the merge, which releases and deploys |
| paid eval, replay, judge-only calibration or spike | inside the scenario budget the brief or issue states ("unbounded" is a budget); a goal-driven rerun needs both it and the convergence budget left; each receipt records its effective cutoff (`docs/operations/eval-sop.md`). On the eval-pipeline outcome every real run, smoke or calibration needs Mike's fresh approval |
| re-run after the agent's own fix | same cases, inside the same budget, criteria unchanged; rescoring is not a re-run |
| switch to the next fallback lane | as above |
| retire merged or archived artifacts | `make gc APPLY=1` |

Mike is asked for: intent (a disputed or new Done-when item), spend beyond the
scenario budget, a hand deploy or host config change, live accounts and
signal-cli, destructive operations on host data, changing grading criteria,
and the ruling on a tripped
[circuit breaker](../docs/engineering/orchestration.md#circuit-breaker).
