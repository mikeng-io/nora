---
class: engineering
subject: what changed source comments and docstrings may contain
owns:
  - "comment and docstring standard: limits and content rules for comments and docstrings a change adds or edits"
links:
  - {to: scripts/check_comments.py, rel: governs}
---

# Comments and docstrings

A comment can explain a unit, a bound, an external constraint such as an API quirk
or a library defect with its version, or an invariant the types cannot express.
Use one line of “X, because Y” for a surprising choice. Give a reason for a lint
suppression. A docstring describes the purpose or contract of its subject.

## Length

Count non-blank lines of text. A line with only a comment or docstring delimiter
counts as blank. A blank source line ends a block of full-line comments.

| Kind | Limit |
| --- | ---: |
| Consecutive full-line comments | 3 |
| Private function or method docstring (leading underscore, excluding dunders) | 1 |
| Public function or method docstring | 3 |
| Class docstring | 3 |
| Module docstring | 5 |
| Model-facing tool docstring | Exempt from length. The model reads it as behaviour. |

The tool exemption follows the callable exposed by a registration against the
[native tool catalog](../../nora/agent/catalog/entries/__init__.py). The
[nora-tool procedure](../../.agents/skills/nora-tool/SKILL.md) owns the model's
description budget and structure. The content rules still apply.

## Content

| Keep out of comments and docstrings | Put it in |
| --- | --- |
| Calendar dates, issue or PR numbers, and decision citations | Commit or ADR |
| History such as “used to”, “previously”, “formerly”, or “was renamed/moved/removed” | Commit body |
| Review or incident stories such as “the reviewer found”, “found in review”, “the fix”, “regression”, or “incident” | PR or commit body |
| Measurement narratives such as “measured”, “we saw”, or “benchmarked” | PR or eval record |
| Named tests and test paths, such as a Python path under the tests directory or a pytest node selector | The test's name |
| TODO, FIXME, XXX, or HACK markers | A work issue |

Use units and bounds such as “30 s” and “at most 3 lines”. A comparison such
as “no longer than three lines” states a bound.

## Enforcement

- The [changed-comment check](../../scripts/check_comments.py) enforces the length
  table and detects unambiguous cases of each banned kind. For log markers it
  uses the [repository's pattern](../../scripts/log_markers.py). Review decides
  whether the text explains a permitted subject and catches wording that needs
  context.
- The check reads tracked Python and full-line comments in Go, TypeScript,
  JavaScript, and TOML. Python inline comments are checked for content. The
  first-line Python interpreter directive is exempt. Non-Python coverage
  recognizes comment tokens and string delimiters. Language build and test
  checks own grammar validation for Go, TypeScript, and JavaScript.
- A changed file under `nora/`, other than `nora/infra/sql/migrations/`, carries
  nothing: every violation in it fails, even unchanged text. Elsewhere, the
  carry rules below apply.
- A length violation with the same text, ignoring leading indentation, carries
  from the previous version of a file the change modifies, deletes, or renames.
  Content violations carry one line at a time. Each old occurrence can carry
  one matching occurrence, including a rename or a move across files. New files
  contribute no previous occurrences from the base. A matching occurrence in
  the same path on the incoming side also carries once, using `MERGE_HEAD` for
  a staged merge and `origin/master` for a base comparison when the ref resolves.
- Run `python -m scripts.check_comments --staged` for the Git index or
  `python -m scripts.check_comments --base REV` to check changes since the common
  ancestor. The installed pre-commit hook enforces it on every branch when `uv`
  and the checker are present, and skips it otherwise. On every pull request
  the `contracts` job runs it against the PR base; it gates
  `master` and reports violations as annotations and job-summary warnings on
  other targets passed via `--base-ref NAME`. Without that option, or when the
  name's last segment is `master`, the check enforces. A blank name is an error.
  Exit 2 always marks an unreadable, unparseable, or unresolved input.
- Add `--report` for measurement only. With no revision or index argument it
  compares the current commit with its first parent. The report counts non-blank
  inserted and replacement lines per language, including full-line comments
  and docstrings, and expresses their share of the added lines. Inline comments
  on code lines count as code. In a GitHub job the check also appends density
  to the job summary. Density has no passing threshold.
- [Named architecture tests](../../tests/architecture/test_changed_comments_meet_the_standard.py)
  hold the changed-line rules, language coverage, check wiring and report.

## Bulk trims and pinned owners

- **Bulk trims.** For a bulk trim of comments or docs, check every removed
  reason against the code that exists now and keep it once, with its condition
  and direction. Check every restored claim on the final tree. Sampling, or
  comparing the code with comments stripped, does not establish this.
- **Pinned owners.** Editing the docstring of an owner pinned by a graph-reader
  proof changes its fingerprint, which hashes the whole definition. Check the
  proof against the PR base (`NORA_GRAPH_QUERY_BASE_REF=<base> uv run python -m
  scripts.pytest_gate tests/architecture/test_graph_query_reader_allowlist.py`),
  and refresh a pin only after showing the owner's body and read are unchanged
  apart from the docstring, never just to clear a failure.
