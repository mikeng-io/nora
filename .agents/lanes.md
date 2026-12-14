# Lanes and standing authorities

Mike edits this file; agents read it before every launch and never ask again
for what it already grants. [docs/engineering/orchestration.md](../docs/engineering/orchestration.md) holds the
invariants: the reviewer is its own session, separate from the builder, kept
across the brief's re-checks, whose vendor differs from every
author's (an orchestrator that commits is an author), and a fallback meets the
same bar as the lane it replaces.

## Lanes

| role | lane | fallback, in order |
|---|---|---|
| orchestrator | Claude Opus 5.5 (Claude Code), effort medium | Claude Sonnet 5.5 high |
| builder of a small change: a few dozen lines or fewer, no migration, no new mechanism | GPT-6.2 Sol medium (`codex`); a few-line edit stays with the orchestrator | Claude Sonnet 5.5 high |
| builder of any other change | GPT-6.2 Sol high (`codex`); xhigh only after a high build fails review twice on the same point | Claude Sonnet 5.5 high |
| reviewer of a small change (light) | Devin SWE-2.1 (`acpRegistry_devin`, `swe-2-1-medium`) | Gemini 4 Neon medium (`antigravity`, `gemini-4-neon`); Kimi K3.1 Pro (`kimi-code/k3.1-pro`) |
| reviewer of any other change (heavy) | Gemini 4 Neon high (`antigravity`, `gemini-4-neon`); a re-check stays in the same reviewer conversation at its setting, and medium applies only when a re-check needs a new reviewer anyway | Kimi K3.1 Pro (`kimi-code/k3.1-pro`); Devin SWE-2.1 (`acpRegistry_devin`, `swe-2-1-medium`) |
| security reviewer of a change: a separate fresh session from the code reviewer | Gemini 4 Neon high (`antigravity`, `gemini-4-neon`) | Kimi K3.1 Pro (`kimi-code/k3.1-pro`); GPT-6.2 Sol high (`codex`) |
| reviewer of a brief and plan | Gemini 4 Neon high (`antigravity`, `gemini-4-neon`) | Kimi K3.1 Pro (`kimi-code/k3.1-pro`); GPT-6.2 Sol high (`codex`) |
| devil's advocate on a brief, design or architecture verdict (advisory; may share an author's vendor) | Claude Sonnet 5.5 high (fresh session) | Gemini 4 Neon high (`antigravity`, `gemini-4-neon`) |
| adversarial review of a prompt or doctrine | DeepSeek V4.1 Flash (Nora's production model) | — |

- A fallback replaces a lane that is out of quota, errors twice, or returns no
  verdict, without asking. Skip any fallback that shares a vendor with an
  author of the work; Blocked only when the chain is exhausted.
- GPT Sol is 6.2, never 6.1. Devin runs SWE-2.1 only. Never MiniMax M3;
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
and an architecture verdict («Escalation» in
[the lifecycle](skills/nora-work/references/lifecycle.md#escalation)).
