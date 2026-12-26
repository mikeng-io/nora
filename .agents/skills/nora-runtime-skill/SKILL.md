---
name: nora-runtime-skill
description: Adds, changes or retires one of Nora's own runtime skills in nora/skills/ under ADR 0016, covering placement, the reach and cost tests from traces, description and body limits, the enforcing tests, and automatic image deployment. Load when a task touches a SKILL.md under nora/skills or asks why her skill did not load. Not for the agents' skills in .agents/skills, or tools (nora-tool).
---

# Adding or changing one of Nora's runtime skills

This is about the skills NORA loads at runtime (`nora/skills/<name>/SKILL.md`,
served to the live agent by Strands `AgentSkills` through the `skills` tool), not
the agent skills in `.agents/skills/`. `nora/skills/loader.py`'s `SkillStore` is
the strict check in tests and the portal's listing (§5). The source of truth is
`docs/adr/0016-skill-policy.md` (status: proposed; read it in full), which
extends `docs/design/agent/doctrine.md`. Its §9 table says which
rule is a test and which is review. This skill is the order and the checks.

## 1. If a skill "does not load", read her input first

Before changing a description, the loader or the routing, open the failing turn's
trace (`nora-readback`) and read what the model was given: is the skills block in
the prompt, did she call `skills`, and what else in the prompt answers the same
question. Do not hardwire loading (a skill loaded because its tool was, or because
a message names it): that replaces the description, which is what triggers
loading (0016), with deterministic routing. R-29 is a separate boundary: a message
can name a shipped skill but never introduce a skill source.
(an image skill "not loading" was a stale memory card in her input,
not routing.)

## 2. Placement: is it a skill at all?

Decide in this order (0016 §1) and write the answer in the PR:
1. Needed on every turn: doctrine (`nora/doctrine/`).
2. A capability: a tool (`nora-tool`).
3. A rule about calling one tool: that tool's description (`nora-tool`).
4. Judgement other domains also need: doctrine. A skill cannot rely on another
   skill being loaded in the same turn.
5. Only then: judgement for a domain most turns do not touch, too large for one
   tool description.

## 3. Measure before (never carry a number over)

Read these from the active trace store for THIS decision, with the window and n
(`nora-readback` picks the store and the query; 0016's Sources section names the
endpoints it used). The numbers in 0016's own table are dated and are never an input:

| symbol | what | read as |
|---|---|---|
| loads | `skills` tool observations for this skill | count in the window |
| domain turns | tag turns that called this skill's tools | count, and how many of them loaded it |
| k | mean model calls per tag turn | over a stated sample of traces |
| r | fraction of eligible tag turns that load the skill | distinct eligible tag turns loading it / eligible tag turns; never loads / turns, which counts a turn twice |
| C | input tokens of one load call | from the load's model call |
| B | body tokens (cl100k) | the command in step 5 |

1. **Reach test.** The skill SHOULD load in the should-load cases of the v1
   corpus `evals/corpora/tool_selection_v1.yaml` (`check: tools` with
   `any: [skills]` and `args_include: {skills: ['<name>']}`), and not in its
   should-not-load cases (`args_exclude: {skills: ['<name>']}`). The planner reads
   only `schema_version: 1` files. The starting bar is 80% of the should-load
   cases; nothing is decided on fewer than 20 labelled turns. If there are fewer
   eligible cases or no authorized results, add cases, and state in the PR that
   reach is unmeasured. Adding cases and running the corpus is `nora-eval`. The
   trace-store domain count is a monitor, not the verdict.
2. **Cost test.** Doctrine is cheaper when B × k < r × C.
3. **When reach fails,** fix the description first (it is what triggers loading)
   and re-measure. If it still fails, reach outranks cost: the rule that must
   always hold moves to doctrine; the rest stays a skill only if it passes the
   cost test.

## 4. Write it

Copy the frontmatter of an existing skill (`nora/skills/navigation/SKILL.md`):
`name` and `description` only. `authority_above`, `authority_below` and
`change_policy` FAIL THE GATE (`nora/skills/loader.py::parse_skill` raises
`SkillError`) — nothing reads any of the three for a
skill the way `nora/doctrine/loader.py` reads the first two for a doctrine
section, and nothing reads a skill's `change_policy` anywhere either. A
skill still ranks below doctrine and above message content, may add
procedure, and never relaxes a rule above it (0016 §6) — by convention and
review now, not by a frontmatter key.

1. **Name**: a noun phrase for the domain, lowercase words and single hyphens,
   at most 64 characters, equal to its directory (the loader refuses a mismatch).
2. **Description**, in this order: what the skill covers, when to load it, what
   it is not for. At most 80 cl100k tokens. It speaks to Nora in the SECOND
   person (0016 §3 departs from the third-person advice on purpose). It must
   contain "Not for" or "not for" and be longer than 40 characters.
3. **No named scenario** (a particular trip, meal or occasion) in the description
   or the body. The test only checks the words listed for that skill in
   `_SCENARIOS` in `tests/test_skill_content.py`; a skill with no entry there is
   checked against nothing, so give a new skill its own entry.
4. **Body**: judgement only. It does not describe how a tool works (that is the
   tool's description) and does not restate doctrine (it may point to it). One
   rule per section, and the heading states the rule.
5. **Body ceiling**: at most 1,500 cl100k tokens (the test is inclusive), measured on the body with
   whitespace collapsed to single spaces before encoding (a raw count is not
   reflow-invariant; see `_body_tokens` in
   `tests/test_skill_content.py`). A skill above that gets its own number and
   reason in `_TOKEN_CEILINGS` there; 5,000 is the hard limit. Argue a raise
   there; never bump it silently.
6. **Writing**: RFC 2119 words only for what is required, plain prose for
   judgement; English except quoted speech and at most one non-English trigger;
   no em or en dash.
7. **Humanize, then audit.** Run the humanizer skill where the session has it.
   Check the rewrite for lost or softened rules during final review.

## 5. Check it

```bash
uv run python -c "
import tiktoken; from pathlib import Path; from nora.skills.loader import SkillStore
e=tiktoken.get_encoding('cl100k_base')
for s in SkillStore(Path('nora/skills')).available():
    body = ' '.join(s.instructions.split())  # the ceiling's own measure
    print(s.name, 'description', len(e.encode(s.description)), 'body', len(e.encode(body)))"
uv run pytest -q tests/test_skill_content.py tests/test_skill_loader.py > "${TMPDIR:-/tmp}/skill-tests.log" 2>&1; RC=$?
echo "RC=$RC"; grep -E 'passed|failed|error' "${TMPDIR:-/tmp}/skill-tests.log"
```

PASS is `RC=0` and a passed count. Follow the [workflow](../../../docs/engineering/orchestration.md) for CI.

What is enforced today: the name matches the directory, and no
`authority_above`/`authority_below`/`change_policy` survives load
(`nora/skills/loader.py`) — a GATE refusal, live wherever `SkillStore` runs
strict in tests. The live agent loads skills through Strands' own
`AgentSkills(strict=False)`
(`nora/agent/factory.py`), which never calls this loader, and the web app's
`SkillStore(strict=False)` (`nora/app/herself_api.py`) drops a keyed skill from
its listing silently rather than raising. The not-for half, the 80-token
description, no listed scenario, the body ceiling, no dashes
(`tests/test_skill_content.py`); a message can name a skill but never load
one (`tests/test_skill_loader.py`). Review only: the description says what
the skill covers, second person, judgement only, RFC 2119 register.

## 6. Measure after, and write the PR

1. Re-read the same trace-store numbers, and run the reach cases plus the
   behaviour cases the skill exists for (`nora-eval`), or keep reach unmeasured
   as in §3.
2. The PR states the placement answer, B, k, r, C and the reach result (or
   «unmeasured» and why), each with its window and n; whether the humanizer was
   available and ran; and that the lost-rule audit ran. A load adds one model
   round trip; say so when latency matters.

## 7. Deploy: the image, not the file

`nora/skills` is copied into the image (`COPY nora/` in the `Dockerfile`), and
`docker-compose.yml` bind-mounts only `nora/doctrine` and `nora/prompts/reflection`. A skill
edit becomes live through the release/image/Komodo pipeline. Do not manually
rebuild or recreate after merge; editing the file on the host deploys nothing.
When acceptance requires live evidence, read back the automatic deployment
(`nora-deploy` step 2) and take `SRC`, the source SHA its receipt and Nora's live
stamp agree on. Compare the skill at that source with the running image:

```bash
F=$(mktemp); trap 'rm -f "$F"' EXIT
git fetch -q origin && git cat-file blob "$SRC:nora/skills/<name>/SKILL.md" > "$F"; RC=$?
echo "RC=$RC"; [ "$RC" = 0 ] && shasum -a 256 "$F"
ssh nora-host 'cd ~/workspace/nora && python3 ~/workspace/nora/scripts/secret_delivery.py --runtime-root ~/workspace/nora --compose-exec -T nora sha256sum /app/nora/skills/<name>/SKILL.md'
```

Check: `RC=0` and the two hashes are equal. A nonzero `RC` means the source read
failed, which is not a comparison. Different hashes mean the running image does
not hold the skill at that source; check `SRC` contains your merge. An error on
the host means the container or path is wrong, which is not a pass.

## Tool notes

- Runtime quirks (output-compressing hooks, background notices, sandboxed git): `.agents/runtimes/`.
  Read the log file as written above when a count matters.

Host exec requires the [installed secret-delivery helper](../../../docs/operations/configuration.md#host-migration-and-installed-files).
