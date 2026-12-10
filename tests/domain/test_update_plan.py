"""What `pokepod update` would do, written out before it does anything."""
from pokepod.domain.workspace import update_plan as plans


def info(kind=plans.EDITABLE, **kw):
    base = dict(kind=kind, root="/code/pokepod", python="/venv/bin/python", editable=True, ref="main", remote_ok=True)
    base.update(kw)
    return plans.InstallInfo(**base)


def test_the_steps_are_the_ones_a_person_does_by_hand_in_order_and_the_backup_is_first():
    plan = plans.build(info(), target="v0.1.0a2", current="0.1.0a1")
    assert plan.ok
    assert [s.label for s in plan.steps] == ["Back up the database and the config", "Fetch the release tags", "Move the checkout to v0.1.0a2",
                                              "Install the new code", "Check which version is installed", "Apply the database steps", "Run the checks"]
    assert plan.steps[0].kind == plans.BACKUP and plan.steps[0].argv == ()
    assert plan.steps[2].argv == ("git", "-C", "/code/pokepod", "checkout", "--detach", "v0.1.0a2")


def test_the_install_command_follows_the_tool_that_installed_it():
    assert plans.build(info(), target="v1", current="0").steps[3].argv == ("/venv/bin/python", "-m", "pip", "install", "-e", "/code/pokepod")
    assert plans.build(info(editable=False), target="v1", current="0").steps[3].argv == ("/venv/bin/python", "-m", "pip", "install", "/code/pokepod")
    assert plans.build(info(plans.PIPX), target="v1", current="0").steps[3].argv == ("pipx", "install", "--force", "--editable", "/code/pokepod")
    assert plans.build(info(plans.UV_TOOL, uv="/bin/uv"), target="v1", current="0").steps[3].argv == (
        "/bin/uv", "tool", "install", "--force", "--editable", "/code/pokepod")


def test_the_fetch_the_version_check_and_the_final_checks_do_not_end_the_update_when_they_fail():
    steps = {s.label: s for s in plans.build(info(), target="v1", current="0").steps}
    assert not steps["Fetch the release tags"].fatal and not steps["Run the checks"].fatal and not steps["Check which version is installed"].fatal
    assert steps["Move the checkout to v1"].fatal and steps["Install the new code"].fatal and steps["Apply the database steps"].fatal


def test_an_unsupported_install_is_refused_with_the_reason_and_has_no_steps():
    plan = plans.build(plans.InstallInfo(why="it was installed from a wheel"), target="v1", current="0")
    assert not plan.ok and plan.steps == [] and "installed from a wheel" in plan.refusals[0]


def test_uncommitted_changes_refuse_the_update_unless_forced():
    dirty = info(dirty=True)
    assert not plans.build(dirty, target="v1", current="0").ok
    assert plans.build(dirty, target="v1", current="0", force=True).ok


def test_another_origin_is_a_note_not_a_refusal():
    plan = plans.build(info(remote_ok=False), target="v1", current="0")
    assert plan.ok and "origin" in plan.notes[0]


def test_the_lines_show_every_command_before_anything_runs():
    plan = plans.build(info(), target="v0.1.0a2", current="0.1.0a1")
    text = "\n".join(plans.lines(plan, info()))
    assert "0.1.0a1 -> v0.1.0a2" in text and "`git -C /code/pokepod checkout --detach v0.1.0a2`" in text
    assert "`pokepod upgrade`" in text and "Your repositories are not touched" in text
    refused = plans.build(info(dirty=True), target="v1", current="0")
    assert "Cannot go ahead" in "\n".join(plans.lines(refused, info(dirty=True))) and "It will:" not in "\n".join(plans.lines(refused, info(dirty=True)))


def test_the_way_back_names_the_previous_ref_the_install_command_and_the_backup():
    back = "\n".join(plans.rollback_lines(info(), previous="main", backup="/data/backups/pokepod-1.tar.gz"))
    assert "git -C /code/pokepod checkout main" in back and "pip install -e /code/pokepod" in back
    assert "pokepod reinstall --restore /data/backups/pokepod-1.tar.gz" in back
    assert plans.rollback_lines(info(), previous="", backup="")[0].startswith("To go back")
