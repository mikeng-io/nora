"""`nora.instructions.dreamer.DreamerInstructions` — the Dreamer's own store.

The `tmp_path` half pins the mechanism; `test_the_shipped_*` reads the real
`nora/prompts/reflection/` tree for structure only, never wording.
"""

import pytest

from nora.instructions.dreamer import PROMPT_NAME, DreamerInstructions
from nora.instructions.frontmatter import InstructionError
from nora.obs.metrics import Metrics
from tests.objectives import SHIPPED_DREAMER as SHIPPED
from tests.objectives import shipped_objectives

OBJECTIVE_FM = """\
---
name: {name}
kind: {kind}
version: {version}
applies_to: [{applies}]
description: {desc}
change_policy: {change_policy}
---
{body}"""


def _touch_newer(path, text):
    import os
    import time

    path.write_text(text, encoding="utf-8")
    future = time.time() + 2
    os.utime(path, (future, future))


def write_objective(root, *, name="room-language", version=1, body="Objective body.\n",
                    desc="d", kind="objective", applies="room_language_adaptor",
                    change_policy="operator-only", filename=None):
    d = root / "passes"
    d.mkdir(exist_ok=True)
    path = d / (filename or f"{name}.md")
    path.write_text(
        OBJECTIVE_FM.format(name=name, kind=kind, version=version, applies=applies,
                            desc=desc, change_policy=change_policy, body=body),
        encoding="utf-8",
    )
    return path


def write_shared(root, prefix, name):
    path = root / f"{prefix}_{name}.md"
    path.write_text(OBJECTIVE_FM.format(
        name=name, kind="shared", version=1, applies="wake", desc="d",
        change_policy="operator-only", body=f"{name}.\n",
    ))
    return path


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "dreamer"
    root.mkdir()
    for prefix, name in (("00", "role"), ("10", "evidence"), ("90", "ground-rules")):
        write_shared(root, prefix, name)
    write_objective(root)
    write_objective(root, name="room-exchange", body="Second objective.\n")
    return root


def _store(root, **kw) -> DreamerInstructions:
    return DreamerInstructions(root, metrics=Metrics(), **kw)


# --- assembly -------------------------------------------------------------


def test_the_pass_is_inserted_once_at_50_among_numbered_files(tree):
    write_shared(tree, "51", "after")
    write_shared(tree, "49", "before")
    assert _store(tree).for_objective("room-language").text == (
        '<objective name="room-language">\nrole.\n\nevidence.\n\nbefore.\n\n'
        'Objective body.\n\nafter.\n\nground-rules.\n</objective>'
    )


@pytest.mark.parametrize("prefix", ["50", "10", "wrong"])
def test_an_ambiguous_or_invalid_shared_position_is_refused(tree, prefix):
    write_shared(tree, prefix, "extra")
    with pytest.raises(InstructionError, match="position"):
        _store(tree).objective_names()


def test_shared_edits_rehash_all_passes_and_missing_rules_keep_last_good(tree):
    store = _store(tree)
    before = {n: store.for_objective(n) for n in store.objective_names()}
    path = tree / "10_evidence.md"
    _touch_newer(path, path.read_text().replace("version: 1", "version: 2") + "New.\n")
    after = {n: store.for_objective(n) for n in before}
    for name, instruction in after.items():
        assert instruction.sha256 != before[name].sha256
        assert instruction.versions["evidence"] == 2
        assert "New." in instruction.text
    (tree / "90_ground-rules.md").unlink()
    assert store.for_objective("room-language") == after["room-language"]
    assert store.reload_failures == 1
    with pytest.raises(InstructionError, match="ground-rules"):
        _store(tree, strict=False).objective_names()


def test_the_objective_is_wrapped_in_its_own_tag(tree):
    """The authored text is tagged, so the model sees where it ends and the
    XML-framed input begins."""
    text = _store(tree).for_objective("room-language").text
    assert text.startswith('<objective name="room-language">\n')
    assert text.endswith("\n</objective>")
    assert text.count("<objective") == 1


def test_the_digest_covers_the_envelope_and_not_only_the_bodies(tree):
    """A digest taken over the bodies would name LESS than the prompt does, so an
    operator who renamed an objective would move the served text and leave every
    row's `instruction_sha256` unchanged."""
    import hashlib

    instructions = _store(tree).for_objective("room-language")
    bodies_only = hashlib.sha256(b"Objective body.\n").hexdigest()
    assert instructions.sha256 != bodies_only


def test_renaming_an_objective_changes_the_digest_with_its_body_untouched(tree):
    """The direct consequence of the line above, and the one an operator can
    actually trip: `name` is rendered into the served tag, so it is part of the
    instruction set's identity even though no body moved."""
    before = _store(tree).for_objective("room-language").sha256
    (tree / "passes" / "room-language.md").unlink()
    write_objective(tree, name="room-idiom", body="Objective body.\n")
    after = _store(tree).for_objective("room-idiom").sha256
    assert after != before


def test_the_digest_is_over_the_text_that_is_actually_assembled(tree):
    """Assembling one way and hashing another is how a digest stops naming what
    was sent. Pinned so the two can never drift apart."""
    import hashlib

    instructions = _store(tree).for_objective("room-language")
    assert instructions.sha256 == hashlib.sha256(
        instructions.text.encode("utf-8")
    ).hexdigest()


def test_editing_the_objective_changes_the_digest(tree):
    before = _store(tree).for_objective("room-language").sha256
    _touch_newer(
        tree / "passes" / "room-language.md",
        OBJECTIVE_FM.format(name="room-language", kind="objective", version=2,
                            applies="room_language_adaptor", desc="d",
                            change_policy="operator-only", body="Retuned.\n"),
    )
    assert _store(tree).for_objective("room-language").sha256 != before


def test_two_objectives_get_different_digests(tree):
    store = _store(tree)
    assert store.for_objective("room-language").sha256 != \
        store.for_objective("room-exchange").sha256


def test_versions_names_the_objective(tree):
    write_objective(tree, name="room-language", version=3)
    assert _store(tree).for_objective("room-language").versions == {
        "role": 1, "evidence": 1, "room-language": 3, "ground-rules": 1,
    }


def test_an_unknown_objective_raises(tree):
    """A run with no objective has no instruction at all: a loud failure beats
    output that looks ordinary and answers nothing."""
    with pytest.raises(InstructionError, match="unknown Dreamer objective 'facts'"):
        _store(tree).for_objective("facts")


def test_the_refusal_names_the_objectives_that_do_exist(tree):
    with pytest.raises(InstructionError, match="room-exchange, room-language"):
        _store(tree).for_objective("facts")


def test_objective_body_is_the_file_body_untouched(tree):
    assert _store(tree).objective_body("room-language") == "Objective body.\n"


# --- corpus rules ---------------------------------------------------------


def test_a_left_over_doctrine_directory_changes_nothing(tree):
    """A bind mount from an older tree can still hold `doctrine/`; nothing reads
    it, so the served prompt and its digest stay the objective's own."""
    before = _store(tree).for_objective("room-language")
    (tree / "doctrine").mkdir()
    (tree / "doctrine" / "dreamer.md").write_text("Old shared text.\n", encoding="utf-8")
    after = _store(tree).for_objective("room-language")
    assert after == before
    assert "Old shared text." not in after.text


SKILL_FM = """\
---
name: {name}
kind: skill
version: {version}
applies_to: [cognition_session]
description: d
change_policy: operator-only
---
{body}"""


def write_skill(root, *, name="plans", version=1, body="\nSkill body.\n\n", filename=None):
    d = root / "skills"
    d.mkdir(exist_ok=True)
    path = d / (filename or f"{name}.md")
    path.write_text(SKILL_FM.format(name=name, version=version, body=body), encoding="utf-8")
    return path


def test_a_skill_is_served_as_its_body_with_a_digest_over_exactly_that(tree):
    import hashlib

    write_skill(tree)
    skill = _store(tree).skill("plans")
    assert skill is not None
    assert skill.instructions == "Skill body."
    assert skill.sha256 == hashlib.sha256(b"Skill body.").hexdigest()
    assert skill.version == 1
    assert _store(tree).skill("absent") is None


def test_a_skill_edit_is_picked_up_without_reconstruction(tree):
    path = write_skill(tree)
    store = _store(tree)
    assert store.skill("plans").instructions == "Skill body."
    _touch_newer(path, SKILL_FM.format(name="plans", version=2, body="Edited.\n"))
    got = store.skill("plans")
    assert got is not None and (got.instructions, got.version) == ("Edited.", 2)


def test_a_skill_leaves_every_objectives_text_alone_when_unused(tree):
    before = {n: _store(tree).for_objective(n) for n in ("room-language", "room-exchange")}
    write_skill(tree)
    after = _store(tree)
    assert {n: after.for_objective(n) for n in before} == before


def test_an_unknown_kind_is_refused(tree):
    write_objective(tree, name="room-language", kind="constraint")
    with pytest.raises(InstructionError, match="kind 'constraint' is not one of"):
        _store(tree).for_objective("room-language")


def test_an_unknown_change_policy_is_refused(tree):
    write_objective(tree, name="room-language", change_policy="anyone-may-edit")
    with pytest.raises(InstructionError, match="change_policy 'anyone-may-edit'"):
        _store(tree).for_objective("room-language")


def test_a_missing_required_key_names_it(tree):
    (tree / "passes" / "room-language.md").write_text(
        "---\nname: room-language\nkind: objective\nversion: 1\n---\nBody.\n",
        encoding="utf-8",
    )
    with pytest.raises(InstructionError, match=r"key\(s\): 'applies_to'"):
        _store(tree).for_objective("room-language")


def test_the_doctrines_own_frontmatter_keys_are_not_required(tree):
    """`order`, `authority_above`/`authority_below` and `not_here` are read by
    the doctrine's gates, and those gates do not run here. Requiring a
    field no gate reads and no assembly renders is how frontmatter becomes
    ceremony."""
    assert _store(tree).for_objective("room-language").versions


def test_two_objectives_claiming_one_name_is_a_startup_failure(tree):
    write_objective(tree, name="room-language", filename="duplicate.md")
    with pytest.raises(InstructionError, match="duplicate objective name"):
        _store(tree).for_objective("room-language")


# --- reload ---------------------------------------------------------------


def test_an_edit_is_picked_up_without_reconstruction(tree):
    store = _store(tree)
    assert "Objective body." in store.for_objective("room-language").text
    _touch_newer(
        tree / "passes" / "room-language.md",
        OBJECTIVE_FM.format(name="room-language", kind="objective", version=2,
                            applies="x", desc="d", change_policy="operator-only",
                            body="Edited on the bind mount.\n"),
    )
    assert "Edited on the bind mount." in store.for_objective("room-language").text


def test_startup_mode_ignores_later_edits(tree):
    store = _store(tree, reload="startup")
    store.for_objective("room-language")
    _touch_newer(
        tree / "passes" / "room-language.md",
        OBJECTIVE_FM.format(name="room-language", kind="objective", version=2,
                            applies="x", desc="d", change_policy="operator-only",
                            body="Edited.\n"),
    )
    assert "Objective body." in store.for_objective("room-language").text


def test_a_broken_edit_keeps_the_last_good_set_and_counts_it(tree):
    metrics = Metrics()
    store = DreamerInstructions(tree, metrics=metrics)
    good = store.for_objective("room-language")

    _touch_newer(tree / "passes" / "room-language.md", "totally broken")
    after = store.for_objective("room-language")

    assert after.sha256 == good.sha256
    assert store.reload_failures == 1
    assert metrics.get("nora_dreamer_instruction_reload_failures_total") == 1


def test_a_broken_corpus_at_startup_raises_instead_of_running_on_nothing(tree):
    root = tree
    (root / "passes" / "room-language.md").write_text("broken", encoding="utf-8")
    with pytest.raises(InstructionError, match="missing YAML"):
        _store(root).for_objective("room-language")


def test_lenient_mode_skips_a_broken_objective_and_the_adaptor_still_fails_loudly(tree):
    """Skipping is not silent tolerance. A skipped objective is simply absent,
    and `for_objective` refuses an unknown name — so the adaptor that wanted it
    fails, rather than running with no instruction."""
    (tree / "passes" / "room-language.md").write_text("broken", encoding="utf-8")
    store = _store(tree, strict=False)
    assert store.objective_names() == ("room-exchange",)
    with pytest.raises(InstructionError, match="unknown Dreamer objective"):
        store.for_objective("room-language")


# --- the shipped tree -----------------------------------------------------


def test_the_shipped_tree_parses_in_strict_mode():
    """The bind mount is a deploy: `nora/prompts/reflection/` on master is what the running
    container reads, and a file that does not parse there costs a Dreamer tick
    rather than a test run. This is the check that keeps that from reaching it."""
    store = DreamerInstructions(SHIPPED, reload="startup", strict=True, metrics=Metrics())
    # `objective_names()` is what forces the scan: strict mode raises on any
    # malformed file in the tree.
    assert isinstance(store.objective_names(), tuple)


def test_the_independent_check_reads_its_body_without_shared_pass_rules():
    store = shipped_objectives()
    check = SHIPPED / "checks" / "doctrine-check.md"
    assert store.objective_body("doctrine-check") == check.read_text().split("---\n", 2)[2]
    with pytest.raises(InstructionError, match="unknown Dreamer objective"):
        store.for_objective("doctrine-check")
    assert not (SHIPPED / "doctrine").exists()


def test_every_shipped_objective_assembles_inside_its_tag():
    """Over the real tree rather than a fixture: an objective whose body happens
    to open a tag it never closes would leave the seam unreadable for that one
    adaptor only, and nothing in the tmp_path half would see it."""
    store = shipped_objectives()
    for name in store.objective_names():
        text = store.for_objective(name).text
        assert text.startswith(f'<objective name="{name}">\n'), name
        bodies = [
            p.read_text().split("---\n", 2)[2].strip()
            for p in (SHIPPED / "00_role.md", SHIPPED / "10_evidence.md",
                      SHIPPED / "passes" / f"{name}.md", SHIPPED / "90_ground_rules.md")
        ]
        assert text.split("\n", 1)[1].rsplit("\n", 1)[0] == "\n\n".join(bodies)
        assert text.endswith("\n</objective>"), name
        assert text.count(f'<objective name="{name}">') == 1, name
        assert text.count("</objective>") == 1, name


def test_no_shipped_description_reaches_the_model():
    """`render_part` promotes `name` and stops: descriptions are repo metadata,
    checked ABSENT from what is served."""
    from nora.instructions.frontmatter import parse_document

    store = shipped_objectives()
    for name in store.objective_names():
        text = store.for_objective(name).text
        desc = str(parse_document(
            SHIPPED / "passes" / f"{name}.md", required=("name", "description"),
            name_re=PROMPT_NAME,
        ).meta["description"])
        assert desc not in text, name


# --- every shipped objective is accounted for ------------------------------
# The list is explicit rather than derived, and that is the whole guard. A set
# difference alone cannot tell an accidental file apart from an honest new one;
# naming each objective here makes adding one a deliberate act.
NATIVELY_AUTHORED = {
    "review",
    "wake",
}


def test_every_shipped_objective_is_declared_native():
    """An objective appearing with no entry in `NATIVELY_AUTHORED` is a file
    nobody meant to ship, or one somebody added without deciding it belonged
    on the bind mount. Both are worth a red test.

    The positive control is the assertion under it: an empty
    `objective_names()` would satisfy the difference vacuously, and an empty
    Dreamer directory is exactly the failure this cannot be allowed to miss."""
    store = DreamerInstructions(SHIPPED, reload="startup", strict=True, metrics=Metrics())
    shipped = set(store.objective_names())
    unaccounted = shipped - NATIVELY_AUTHORED
    assert unaccounted == set(), (
        "objective(s) with no NATIVELY_AUTHORED entry: "
        f"{', '.join(sorted(unaccounted))}"
    )
    assert shipped == NATIVELY_AUTHORED, (
        "an objective was declared here and is not on disk — a stale entry "
        "makes the check above pass over a file that no longer ships"
    )


def test_the_wake_learns_how_each_shared_room_talks_and_never_from_a_private_chat():
    """Nothing but these words makes her hold it, or keeps a room's manner to that room's words."""
    wake = DreamerInstructions(SHIPPED, strict=True, metrics=Metrics()).for_objective("wake").text
    [rule] = [line for line in wake.splitlines() if line.startswith("- **How people talk.**")]
    for part in ("one trait about each shared room", "Link it to the room and to the unit",
                 "only on what was said in that room, never on a private chat"):
        assert part in rule
