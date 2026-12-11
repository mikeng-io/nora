import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_superseded_design_doc_is_gone():
    # `docs/design/appearance/README.md` names the visual system, so the file may exist; the v1 spec
    # must not come back as it.
    path = ROOT / "docs/design/appearance/README.md"
    if path.exists():
        text = path.read_text()
        assert "Ambient Signal Group Agent" not in text
        assert "max_per_group" not in text          # the v1 config key


def test_the_readme_describes_v2_not_v1():
    text = (ROOT / "README.md").read_text()
    assert "strands" in text.lower()
    assert "nora/doctrine/" in text
    assert "@Nora" not in text                  # the v1 trigger
    assert "max_per_group" not in text          # the v1 config key


def test_the_readme_documents_the_doctrine_edit_loop():
    text = (ROOT / "README.md").read_text()
    assert "no restart" in text.lower()
    assert "voice.md" in text


def test_the_readme_never_contains_a_secret_value():
    text = (ROOT / "README.md").read_text()
    assert "OMNIROUTE_API_KEY" in text
    assert "sk-" not in text


def test_the_runbook_covers_the_operator_scenarios():
    text = (ROOT / "docs" / "operations" / "runbook.md").read_text().lower()
    for topic in ("nora is silent", "rollback", "doctrine", "watchdog",
                  "silent failure rate", "restore"):
        assert topic in text


def _eval_sop_section(heading: str) -> str:
    text = (ROOT / "docs" / "operations" / "eval-sop.md").read_text()
    start = text.find(f"\n## {heading}\n")
    assert start != -1, f"eval-sop.md has no section {heading!r}"
    end = text.find("\n## ", start + 1)
    return text[start:end if end != -1 else len(text)]


def test_eval_sop_reflection_commands_in_order():
    section = _eval_sop_section("Reflection replay (L1)")
    code = "\n".join(re.findall(r"```bash\n(.*?)```", section, re.DOTALL))
    commands = re.sub(r"\\\n\s*", " ", code).splitlines()
    steps = ("reflection-sandbox", "graph_replay", "reflection-key days",
             "reflection-key propose", "reflection-key confirm", "reflection-key seal",
             "approve reflection-key", "plan reflection", "approve plan",
             "run reflection", "reflection-score rows", "reflection-score")
    found = []
    for command in filter(str.strip, commands):
        step = next(s for s in steps if s in command)
        found.append(step + "".join(re.findall(r" --(?:stage \w+|inspect)", command)))
    assert found == [
        "reflection-sandbox",
        "graph_replay --inspect", "reflection-key days", "reflection-key propose",
        "reflection-key confirm", "reflection-key seal", "approve reflection-key",
        "plan reflection", "approve plan",
        "run reflection --stage spike", "run reflection --stage stage",
        "run reflection --stage rest",
        "reflection-score rows", "reflection-score"]
