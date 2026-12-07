"""Finding Claude Code skills on this machine: a read-only listing of name and one-line description."""

from pokepod import plugin_api as api


def skill(root, folder, text):
    d = root / folder
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(text)


def test_user_skills_are_listed_by_name_and_description(tmp_path):
    skill(tmp_path / "skills", "review", "---\nname: pr-review\ndescription: Review a pull request\n---\nbody\n")
    skill(tmp_path / "skills", "plain", "---\ndescription: \"Quoted text\"\n---\n")  # the folder is the name
    found = {s.name: s for s in api.find_skills(config_dir=tmp_path)}
    assert found["pr-review"].description == "Review a pull request" and found["pr-review"].source == "user"
    assert found["plain"].description == "Quoted text"


def test_a_folded_description_is_its_first_line(tmp_path):
    skill(tmp_path / "skills", "folded", "---\nname: folded\ndescription: >\n  First line here\n  second line\n---\n")
    assert api.find_skills(config_dir=tmp_path)[0].description == "First line here"


def test_project_skills_come_from_the_workdir_and_the_persons_own_win_a_clash(tmp_path):
    skill(tmp_path / "home" / "skills", "shared", "---\nname: shared\ndescription: mine\n---\n")
    skill(tmp_path / "repo" / ".claude" / "skills", "shared", "---\nname: shared\ndescription: theirs\n---\n")
    skill(tmp_path / "repo" / ".claude" / "skills", "only-here", "---\nname: only-here\ndescription: repo\n---\n")
    found = {s.name: s for s in api.find_skills(tmp_path / "repo", tmp_path / "home")}
    assert found["shared"].source == "user" and found["only-here"].source == "project"
    assert [s.name for s in api.find_skills(config_dir=tmp_path / "home")] == ["shared"]  # no workdir, no project skills


def test_a_missing_folder_and_a_folder_with_no_skill_file_are_not_skills(tmp_path):
    assert api.find_skills(tmp_path / "nowhere", tmp_path / "nowhere") == []
    (tmp_path / "skills" / "empty").mkdir(parents=True)
    assert api.find_skills(config_dir=tmp_path) == []


def test_by_default_the_persons_skills_are_in_their_home_claude_folder(tmp_path, monkeypatch):
    skill(tmp_path / ".claude" / "skills", "mine", "---\nname: mine\ndescription: d\n---\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert [s.name for s in api.find_skills()] == ["mine"]
