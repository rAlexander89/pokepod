"""Versions, releases and the changelog: what counts as newer, which release is offered, what an update brings."""
import pytest

from pokepod.domain.workspace import release as rel

V = rel.parse


def test_a_version_is_read_from_the_package_form_and_from_a_tag():
    assert V("0.1.0a1") == V("v0.1.0a1") == V("0.1.0-alpha.1") == V("v0.1.0_alpha_1")
    assert V("0.1.0a1").text == "0.1.0a1" and V("v0.1.0-alpha.1").tag == "v0.1.0a1"
    assert V("1.2.3").text == "1.2.3" and not V("1.2.3").is_pre and V("1.2.3rc2").is_pre


@pytest.mark.parametrize("bad", ["", "main", "v1", "1.2", "2026-12-10", "v1.2.3.4", "1.2.3-final", None])
def test_what_is_not_a_version_is_none(bad):
    assert V(bad) is None


def test_the_order_is_alpha_beta_candidate_then_the_release_and_higher_numbers_are_later():
    order = ["0.1.0a1", "0.1.0a2", "0.1.0a10", "0.1.0b1", "0.1.0rc1", "0.1.0", "0.1.1a1", "0.1.1", "0.2.0a1", "1.0.0"]
    versions = [V(v) for v in order]
    assert versions == sorted(versions)
    assert V("0.1.0a10") > V("0.1.0a9")  # numbers, not text


def test_compare_says_what_the_target_is_next_to_what_is_installed():
    assert rel.compare(V("0.1.0a1"), V("0.1.0a2")) == rel.NEWER
    assert rel.compare(V("0.1.0a1"), V("0.1.0a1")) == rel.SAME
    assert rel.compare(V("0.1.0"), V("0.1.0rc3")) == rel.OLDER


def row(tag, **kw):
    return {"tag_name": tag, "html_url": f"https://example/{tag}", "published_at": "2026-12-10T10:00:00Z", "body": "- x", **kw}


def test_releases_leave_out_drafts_and_tags_that_are_not_versions_and_come_newest_first():
    found = rel.releases([row("v0.1.0a1", prerelease=True), row("v0.1.0a2", prerelease=True), row("nightly"),
                          row("v9.9.9", draft=True), "junk", {"no": "tag"}])
    assert [r.tag for r in found] == ["v0.1.0a2", "v0.1.0a1"]
    assert found[0].prerelease and found[0].published == "2026-12-10" and found[0].url.endswith("v0.1.0a2")


def test_a_version_with_an_alpha_part_is_a_prerelease_even_if_github_did_not_say_so():
    assert rel.releases([row("v0.1.0a1")])[0].prerelease


def test_pick_offers_the_newest_stable_release_unless_prereleases_are_asked_for():
    found = rel.releases([row("v0.2.0a1", prerelease=True), row("v0.1.0"), row("v0.1.1a1", prerelease=True)])
    assert rel.pick(found).tag == "v0.1.0"
    assert rel.pick(found, pre=True).tag == "v0.2.0a1"


def test_with_only_prereleases_published_pick_offers_the_newest_of_them():
    found = rel.releases([row("v0.1.0a1", prerelease=True), row("v0.1.0a2", prerelease=True)])
    assert rel.pick(found).tag == "v0.1.0a2"
    assert rel.pick([]) is None


CHANGELOG = """# Changelog

Intro text that is not a section.

## [Unreleased]
- not shipped yet

## [0.1.0a2] - 2026-12-20

### Area
- second alpha thing (#10)
- another (#11)

## [0.1.0a1] - 2026-12-10
- first thing (#1)
"""


def test_sections_are_read_in_the_order_written_with_their_versions_and_dates():
    found = rel.sections(CHANGELOG)
    assert [s.name for s in found] == ["Unreleased", "0.1.0a2", "0.1.0a1"]
    assert found[0].version is None and found[1].version == V("0.1.0a2") and found[1].date == "2026-12-20"
    assert "second alpha thing" in found[1].body and "first thing" not in found[1].body


def test_what_an_update_brings_is_every_released_section_after_the_installed_version_up_to_the_target():
    brought = rel.entries_between(CHANGELOG, V("0.1.0a1"), V("0.1.0a2"))
    assert [s.name for s in brought] == ["0.1.0a2"]  # Unreleased is never part of an update
    assert [s.name for s in rel.entries_between(CHANGELOG, None, V("0.1.0a2"))] == ["0.1.0a2", "0.1.0a1"]
    assert rel.entries_between(CHANGELOG, V("0.1.0a2"), V("0.1.0a2")) == []


def test_the_summary_is_the_bullet_lines_without_headings_and_says_how_many_were_left_out():
    text = rel.summary(rel.sections(CHANGELOG)[1:2])
    assert text.splitlines() == ["second alpha thing (#10)", "another (#11)"]
    many = [rel.Section(V("1.0.0"), "1.0.0", "", "\n".join(f"- item {i}" for i in range(20)))]
    out = rel.summary(many, limit=3).splitlines()
    assert out[:3] == ["item 0", "item 1", "item 2"] and out[3] == "...and 17 more"


PYPROJECT = '[project]\nname = "pokepod"\nversion = "0.0.1"\ndescription = "x"\n[tool]\nversion = "9"\n'


def test_the_version_in_pyproject_is_read_and_set_in_the_project_table_only():
    assert rel.pyproject_version(PYPROJECT) == "0.0.1"
    bumped = rel.bump_pyproject(PYPROJECT, "v0.1.0-alpha.1")
    assert 'version = "0.1.0a1"' in bumped and 'version = "9"' in bumped  # written in the PEP 440 form; the other table is left alone
    with pytest.raises(ValueError):
        rel.bump_pyproject(PYPROJECT, "soon")
    with pytest.raises(ValueError):
        rel.bump_pyproject("[project]\nname = 'x'\n", "1.0.0")


def test_the_summary_drops_backticks_so_notes_are_not_rewritten_as_commands():
    section = rel.Section(V("1.0.0"), "1.0.0", "", "- `pokepod serve` starts it")
    assert rel.summary([section]) == "pokepod serve starts it"
