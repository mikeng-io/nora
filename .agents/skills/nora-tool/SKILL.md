---
name: nora-tool
description: Adds or changes one of Nora's model-facing tools (a NativeTool's name, docstring, level and result) to ADR 0015, with the tests that enforce it and the tool_selection routing measurement before and after. Load when a task adds, renames, splits or rewrites a tool, its description, arguments, statuses or note. Not for Nora's runtime skills (nora-runtime-skill) or the eval run itself (nora-eval).
---

# Adding or changing a tool

The source of truth is `docs/adr/0015-tool-surface-policy-v2.md` (read it in full
before writing a line), which extends `docs/adr/0004-tool-naming-is-measured.md`
and supersedes parts of `docs/adr/0007-tool-surface-policy.md`. Its §6 table says
which rule is a test and which is review. This skill is the order and the checks;
it does not restate the reasons. An area tool lives in its area's adapter
(`nora/<area>/adapters/tools.py` or `nora/<area>/adapters/tools/<module>.py`),
registered in that module's `build()` and reached through the area's
`wire.tool_specs`; the shared runtime tools are in `nora/agent/runtime_tools.py`.
The catalogue is `nora/agent/catalog/entries/`, and `build_tool_specs` in
`nora/agent/tools.py` assembles the whole surface (ADR 0037). The recipe below is
for an area tool; a runtime tool follows the same rules where its contract
applies (`clock_read` returns a string, not a status dict).

## 1. Before designing

1. **Is it a tool?** A capability is a tool; a rule about calling one tool goes
   in that tool's description; judgement across several tools belongs to
   [`nora-runtime-skill`](../nora-runtime-skill/SKILL.md).
2. **Search the published convention** before choosing a new shape (split or
   unify, a new verb, a new result form): vendor tool-use docs, the MCP tools
   spec, and 0015's Sources as the starting set. A good measurement of the
   problem is not evidence the structure is right.
3. **Read the siblings.** `grep -rn '"<domain>_' nora/*/adapters/` lists the
   same-domain tools; copy the shape of one written to 0015 (`x_search`,
   `x_read`, `linkedin_read`).

## 2. The name

1. `<domain>_<verb>`, `[a-z0-9_]`, at most 64 characters. The verb comes from
   `VERBS` in `tests/architecture/test_tool_names.py`; read it there. A new verb
   goes into that constant in a PR that says why none of the existing ones fits.
2. **Use the canonical naming rule in ADR 0042.** A rename changes every
   caller and surface together. Measure the change with `tool_selection`.
3. **A new same-domain pair** (`instagram_read` beside `instagram_search`) gets
   cases in `evals/corpora/tool_selection_v1.yaml`, with a `check: tools`
   expectation naming the tool in `any` and the sibling in `forbid`, so its routing
   is measured, not assumed. The planner reads only files with `schema_version: 1`;
   `tool_selection.yaml` is not planned.
4. Check: `uv run pytest -q tests/architecture/test_tool_names.py` passes.

## 3. The declaration

1. Add the `NativeTool(...)` entry to the `TOOLS` dict in the area's file
   under `nora/agent/catalog/entries/`: budget, `terminal`,
   `time_shiftable`, `source_tier`, `cacheable`, `read_only`,
   `side_effect_state`, `idempotency`, `retry` (0008), `output_contract`
   (`"three_state"` for a status-carrying result), and `level` (1, 2 or 3).
2. Add the name to `_KEY_ORDER` in `nora/agent/catalog/entries/__init__.py`:
   `NATIVE_TOOLS` keeps only listed keys, so an entry missing there is absent from
   the catalogue. A new entries file is also imported into `_ALL` there.
3. Register the closure with `_spec("<name>", <function>)` in the area
   module's `build()`. The docstring tests
   find tools by that call; a tool registered another way escapes them.
   A new area also joins `_AREAS` in `nora/agent/tools.py`.
4. Add the name to `_ORDER` in `nora/agent/tools.py`: assembly raises
   `tool surface drifted` when the built names and `_ORDER` differ.
5. Check, before the budgets: `uv run python -c "from nora.agent.catalog.entries import NATIVE_TOOLS; from nora.agent.tools import _ORDER; n='<name>'; print(n in NATIVE_TOOLS, n in _ORDER)"`
   prints `True True`, and the focused tests (§6), which build the surface, raise no drift.
6. Add its budget to `test_budgets_match_todays_table` in
   `tests/unit/test_tool_registry.py`, which pins the whole table.

## 4. The docstring (what the model reads on every call)

1. **First paragraph is the catalogue line**: what the tool does and when to
   call it, plus what it returns when that is not obvious. At most 40 cl100k
   tokens as `- <name> <separator> <paragraph>`. The when-clause must match one
   of `WHEN_TRIGGERS` in `tests/test_tool_surface_policy.py` ("Call this when",
   "when somebody", "use this when", ...).
2. **The level's ceiling** over what Strands sends (the docstring minus `Args:`):
   Level 1 is 80 tokens, Level 2 160 (one MUST or SHOULD), Level 3 320 (a status
   contract, one line per status). Measure it:
   ```bash
   uv run python -c "
   import tiktoken; from nora.agent.registry import ToolRegistry; from nora.agent.catalog.entries import NATIVE_TOOLS
   e=tiktoken.get_encoding('cl100k_base'); d=dict(ToolRegistry()._descriptions()); n='<name>'
   print(n, 'level', NATIVE_TOOLS[n].level, 'tokens', len(e.encode(d[n])))"
   ```
3. **Everything the model must read goes above `Args:`**; Strands drops unindented
   text after it that is not a section header.
4. **Register (RFC 2119):** MUST only for turn correctness; style guidance after
   the opening, labelled SHOULD; nothing in the opening that reads as a reason not
   to call.
5. **Fixed options are types.** An argument with a fixed set of values is a
   `Literal` or enum in the signature, not a list in prose (review, not a test).
6. **English.** At most one non-English string in the whole spec, arguments
   included, and only a trigger the tool fires on, inside 「」 or «». Example
   utterances and example argument values are removed.
7. **No em or en dash** anywhere in the spec, argument descriptions included.
8. **Run the humanizer skill** over the first paragraph and the content, where
   the session has it. The tests cover its mechanical checks either way.

## 5. The result

1. A three-state tool returns a dict whose `status` is `ok`, `nothing_found` or `unavailable` (R-27),
   plus a declared extension such as `refused` where the tool needs one. A wiring
   gap, a bad input, a missing backend or an exception is `unavailable`, never
   `nothing_found`: «I couldn't check» is not «there is nothing».
2. **Interpretation lives in the result.** How to read or report a status goes in
   that result's `note` (`_with_note` and a notes mapping, as `x_search` does),
   so it is paid only when the status fires. The description names the statuses;
   the result explains them. Keep a `note` short.
3. Record the outcome on the tool's metric for every return path, the way
   `x_search` calls `_record` before each return.

## 6. Focused tests

```bash
uv run pytest -q tests/test_tool_surface_policy.py tests/architecture/test_tool_names.py \
  tests/unit/test_tool_registry.py tests/test_tool_contract_metadata.py \
  <the tool's own tests> > "${TMPDIR:-/tmp}/tool-tests.log" 2>&1; RC=$?
echo "RC=$RC"; grep -E 'passed|failed|error' "${TMPDIR:-/tmp}/tool-tests.log"
```
PASS is `RC=0` and a passed count. Follow the [workflow](../../../docs/engineering/orchestration.md) for CI.

What the tests enforce:
- **Enforced:** charset and `<domain>_<verb>` (`tests/architecture/test_tool_names.py`);
  the 40-token opening with a when-clause, a level on every tool, the level
  ceiling, no dashes and at most one non-English string over the whole sent
  spec, nothing lost after `Args:`, MUST/SHOULD register (all in
  `tests/test_tool_surface_policy.py`); side effects declared
  (`tests/test_tool_contract_metadata.py`) and the read/act partition
  (`tests/unit/test_tool_registry.py`).
  A Level 3 three-state tool's listed statuses each return a `note`
  (`test_every_listed_status_returns_a_note` in `tests/test_tool_surface_policy.py`),
  and every non-ok status dict in a listed module carries one
  (`tests/architecture/test_every_status_carries_a_note.py`).
- **Review only:** the opening says what it returns, `Literal` for fixed
  options, humanized, and a dynamic result the static checks cannot read: every
  status the description names has a return path carrying a `note`.

## 7. Measure, before and after

1. **Routing.** For changes to a name, first paragraph or level, use the v1
   `tool_selection` corpus. Cover the cases that name the tool, sibling
   negatives and a control that routes elsewhere. Use the same selection and
   binding in both arms.
2. **Reporting.** When interpretation moves into a result, use the v1
   `tool_reporting` corpus. Check the case supplies the production result shape
   the next tool depends on.
3. **Run it through [nora-eval](../nora-eval/SKILL.md).** Before running, check
   each selected case ID and version appears in both arms' plans. Report the arm
   SHAs, trial counts, cases that moved and humanizer evidence in the PR.

## 8. After deploy: one real call

The release pipeline deploys a merged tool (`nora-deploy`); do not rebuild by hand.
When acceptance requires live evidence, read back the deployed version through
`nora-deploy`, then through `nora-readback` in the active trace store:
1. A turn on that version offered the tool: its name is in the turn's tool list.
   A catalogue import in a new container interpreter is image evidence only, not
   what the resident agent offered.
2. A real call's input and result: the live result has the status and shape your
   eval cases assumed. If it differs, the eval number does not stand; say so on the PR.
