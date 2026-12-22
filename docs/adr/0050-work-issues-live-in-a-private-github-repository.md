---
class: adr
subject: work issues live in a private GitHub repository, not in Linear or a self-hosted tracker
owns: []
---

# 0050 · Work issues live in a private GitHub repository

- **Status:** accepted
- **Date:** 2026-12-23
- **Index:** none: this governs how the repository is worked on, not how Nora behaves

## Context

Execution work lived in Linear. Its free plan holds 250 issues that are not archived, and the
workspace passed that, so no new issue could be opened. The effort opens about 90 issues a week,
and Linear archives only closed issues left untouched for a set period, so a shorter period gives
back a few days, not a home. The repository is public and a brief quotes the operator, so briefs
cannot be issues here.

## Decision

A work issue is an issue in the private repository `mikeng-io/nora-work`, cited in a pull request as
`mikeng-io/nora-work#n`. A Linear issue opened earlier keeps its number and meaning, and the pull
request check accepts either. Only open issues move; closed ones stay in Linear as history.
[The conventions](../engineering/conventions.md#work-issues) hold the rules.

GitHub's issue statuses, sub-issues, blocked-by relations and milestones cover what the Linear
convention used, and every runtime already works through `gh`.

## Consequences

**What this buys.** No issue cap, no new service, no new credential, and a merge can close the issue
it finishes, across repositories.

**What got worse.** Priority, type and area become plain labels with no enforced groups. An issue has
one milestone, where a Linear project had its own milestones. Issue statuses are a GitHub public
preview and may change. Work and code now share one outage and one account. Two number series
exist: `NOR-n` for old work and `nora-work#n` for new. An agent account needs an invitation to
the private repository. A command that forgets to name the repository writes to the public one.

## Rejected

- **Plane, self-hosted.** The free editions have no GitHub integration: linking a pull request and
  moving work on merge need the paid Pro plan, and GitHub's webhooks must reach the server, which a
  tracker kept on a private network does not allow without a public door. The free Community
  Edition also lacks the Linear importer, and its public API lacks routes that the official MCP
  server calls. It adds about a dozen containers with a 4 GB memory floor, plus backups and
  upgrades, to a host with no memory to spare.
- **Linear, paid.** Basic removes the cap for $10 per user per month, billed yearly, with nothing to
  move. It is the fallback if the private repository proves too thin.
- **Notion.** Its pull request link needs the Business plan, and a brief kept as a page is
  harder for an agent to read and change than an issue.
