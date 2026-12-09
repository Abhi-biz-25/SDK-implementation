import pytest
from agent import skills
from config import settings


@pytest.fixture
def library():
    root = settings.AGENT_SKILLS_DIR
    (root / "python-style" / "references").mkdir(parents=True)
    (root / "python-style" / "SKILL.md").write_text("---\nname: python-style\ndescription: d\n---\n\nUse type hints.\n")
    (root / "python-style" / "references" / "rules.md").write_text("rule 1")
    (root / "plain").mkdir()
    (root / "plain" / "SKILL.md").write_text("No frontmatter here.\n")
    return root


def test_inject_drops_the_frontmatter_and_labels_each_skill(library):
    text = skills.inject(["python-style", "plain"])
    assert text == "\n\n## Skill: python-style\nUse type hints.\n\n## Skill: plain\nNo frontmatter here."
    assert skills.inject([]) == ""


def test_native_install_copies_the_whole_skill_folder(library, tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    skills.install_native(run, ["python-style", "python-style"])  # duplicates are harmless
    assert (run / ".claude/skills/python-style/SKILL.md").is_file()
    assert (run / ".claude/skills/python-style/references/rules.md").read_text() == "rule 1"
    assert not (run / ".claude/skills/plain").exists()  # only the chosen skills


@pytest.mark.parametrize("name", ["missing", "../etc", "a/b", ".hidden", ""])
def test_unknown_or_unsafe_names_are_refused(library, name):
    with pytest.raises(skills.SkillError):
        skills.inject([name])


def test_all_agent_skills_merges_analyst_and_coder_lists(monkeypatch):
    monkeypatch.setattr(settings, "AGENT_ANALYST_SKILLS", ["a", "b"])
    monkeypatch.setattr(settings, "AGENT_CODER_SKILLS", ["b", "c"])
    assert skills.all_agent_skills() == ["a", "b", "c"]
