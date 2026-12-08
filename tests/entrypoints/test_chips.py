"""The status chip: one macro, one set of colour tokens, readable, and no raw role id on a page. The app is light only."""
import re

import pytest

from pokepod.bootstrap import Container
from pokepod.domain.execution.run_history import AgentRunRecord
from pokepod.domain.shared.roles import Role
from pokepod.entrypoints.web import activity
from pokepod.entrypoints.web import pipeline as p
from pokepod.entrypoints.web.rendering import HERE, templates
from pokepod.entrypoints.web.viewmodels.status import running_on
from tests.entrypoints.test_ticket_status import build

STATES = ("neutral", "active", "good", "warn", "bad")
OWNERS = ("pokepod", "jira", "none")  # GitHub shares Jira's external hues
PAGES = sorted((HERE / "templates").glob("*.html"))


def contrast(a, b):
    """The WCAG contrast ratio of two #rrggbb colors."""
    def luminance(hex_color):
        def lin(c):
            c /= 255
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
        return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _tokens():
    """Every custom property base.html defines, as (all of them, the chip block's own)."""
    css = (HERE / "templates" / "base.html").read_text()
    block = css.split("/* CHIPS */")[1].split("/* END */")[0]
    return dict(re.findall(r"(--[\w-]+):\s*([^;}]+)", css.split("* { box-sizing")[0] + block)), block


def _color(value, tokens):
    """A token's value as #rrggbb: a hex color, var(--x), or color-mix(in srgb, a P%, b)."""
    value = value.strip()
    if value.startswith("#"):
        return value if len(value) == 7 else "#" + "".join(c * 2 for c in value[1:])
    if value.startswith("var("):
        return _color(tokens[value[4:-1]], tokens)
    first, share, second = re.fullmatch(r"color-mix\(in srgb, (var\([\w-]+\)) (\d+)%, (var\([\w-]+\))\)", value).groups()
    a, b, k = _color(first, tokens), _color(second, tokens), int(share) / 100
    return "#" + "".join(f"{round(int(a[i:i + 2], 16) * k + int(b[i:i + 2], 16) * (1 - k)):02x}" for i in (1, 3, 5))


def test_every_chip_color_pair_passes_wcag_aa():
    tokens, _ = _tokens()
    for owner in OWNERS:
        for state in STATES:
            fg, bg = (_color(tokens[f"--chip-{owner}-{state}-{part}"], tokens) for part in ("fg", "bg"))
            assert contrast(fg, bg) >= 4.5, f"{owner} {state}: {contrast(fg, bg):.2f}:1"


def test_each_state_has_its_own_tone_and_internal_and_external_differ():
    tokens, block = _tokens()
    for owner in OWNERS:
        assert len({_color(tokens[f"--chip-{owner}-{s}-bg"], tokens) for s in STATES}) == len(STATES)
    for state in ("neutral", "active"):
        assert tokens[f"--chip-pokepod-{state}-bg"] != tokens[f"--chip-jira-{state}-bg"]
    assert tokens["--chip-pokepod-line"] != tokens["--chip-jira-line"]          # whose it is, in every state
    assert "--hero" not in block and "--lav" not in block                       # not the page header's lavender
    assert "prefers-color-scheme" not in block                                  # the app is light only


def test_a_chip_never_wraps_and_the_pulse_respects_reduced_motion():
    css = (HERE / "templates" / "base.html").read_text()
    assert "white-space:nowrap" in css.split("    .chip {")[1].split("}")[0]
    assert re.search(r"prefers-reduced-motion: reduce\) \{ \.chip\[data-state=\"active\"\] \.chip-dot \{ animation:none", css)


def test_only_base_styles_the_chip_and_only_the_macro_makes_one():
    for page in PAGES:
        text = page.read_text()
        if page.name != "base.html":
            assert not re.search(r"\.(chip|pill)(?![\w-])[^{}<>\n]*\{", text), f"{page.name} styles a chip"
        if page.name != "_macros.html":
            assert not re.search(r'class="(chip|pill|tag)[ "]', text), f"{page.name} builds a chip by hand"


def _chip(**kw):
    return str(templates.env.get_template("_macros.html").module.chip(**kw))


def test_a_standalone_chip_labels_its_owner_and_a_table_chip_leaves_it_to_the_header():
    alone = _chip(text="Internal review", owner="pokepod", state="active")
    assert '<b class="chip-own">Pod</b>' in alone and "Pokepod:" not in re.sub(r'title="[^"]*"', "", alone)
    assert 'title="Pokepod: Internal review"' in alone and 'data-state="active"' in alone
    compact = _chip(text="In review", owner="jira", compact=True)
    assert "chip-own" not in compact and 'title="Jira: In review"' in compact
    assert "&lt;b&gt;" in _chip(text="<b>")


@pytest.mark.parametrize("role", [str(r) for r in Role])
def test_every_role_has_a_human_name(role):
    assert p.role_name(role) != role and "_" not in p.agent_name(role)


def test_role_ids_are_said_as_names_in_the_lines_pokepod_writes():
    assert p.role_words("ABC-1 pr_review: done; the perf_review run; pr_agent") == \
        "ABC-1 PR review: done; the Performance review run; PR agent"
    assert p.role_words("prompts/pr_review.md and pr_review@bots.example") == "prompts/pr_review.md and pr_review@bots.example"
    assert p.agent_name("pr_agent") == "PR agent" and p.agent_name("qa") == "QA agent"


def test_no_page_shows_a_raw_role_id(tmp_path, monkeypatch):
    client, db, cfg = build(tmp_path, stage="pr_open")
    with Container(db, cfg).session() as s:
        for at, role in enumerate(("pr_review", "perf_review", "pr_agent")):
            s.agent_runs.record(AgentRunRecord("ABC-1", "pr_open", role, 10 + at, 1, False, "/o"))
            s.tickets.add_comment("ABC-1", role, "looked at it")
        s.tickets.set_flag("ABC-1", "needs-human", "pr_review", "pr_review failed three times")
    for name, value in (("running", "ABC-1 perf_review"), ("last", "ABC-1 pr_review: done"), ("log", ["started: ABC-1 pr_agent"])):
        monkeypatch.setitem(activity._state, name, value)
    for url in ("/agents", "/sprints/ticket/ABC-1", "/board/item/ABC-1", "/board/backlog", "/board/sprints/101", "/usage",
                "/usage/ABC-1", "/usage/sprint/101", "/settings", "/notifications", "/board/outbox", "/agents-admin"):
        page = client.get(url)
        assert page.status_code == 200, url
        shown = re.sub(r"<[^>]+>", " ", re.sub(r"(?s)<(script|style|textarea)\b.*?</\1>", " ", page.text))
        assert not re.search(r"pr_review|perf_review|pr_agent", shown), url


def test_a_ticket_counts_as_running_when_any_job_in_flight_is_on_it():
    assert running_on({"running": "ABC-1 dev"}, "ABC-1") and not running_on({"running": None}, "ABC-1")
    several = {"running": "ABC-1 dev", "jobs": [{"label": "ABC-1 dev"}, {"label": "ABC-12 qa"}]}
    assert running_on(several, "ABC-12") and not running_on(several, "ABC-2")


@pytest.mark.parametrize("words, decision, state", [
    ("merged", "", "good"), ("ready to merge: waiting for the org", "", "good"), ("approved, 2 approvals", "APPROVED", "good"),
    ("changes requested, 1 approval", "", "bad"), ("not mergeable yet", "CHANGES_REQUESTED", "bad"), ("closed", "", "bad"),
    ("not mergeable yet: needs 2 approvals", "", "neutral"), ("open", "", "neutral")])
def test_a_pull_request_chip_takes_its_tone_from_what_is_said(words, decision, state):
    assert p.pr_state(words, decision) == state
