"""Claude Code access as a service (issue 130): the five states, turning on by default only where it is meant to, a person's
choice kept, the operator's gate, and the Enable button. A fake machine and a fake store; nothing runs."""
import pytest

from pokepod.application.workspace.claude_access import ClaudeAccess, NotAllowed
from pokepod.domain.workspace import claude_access as words
from pokepod.domain.workspace.config import Config


def service(cfg=None, *, installed=True, signed_in=True, environ=None):
    held = {"cfg": cfg or Config()}
    probes = []
    svc = ClaudeAccess(load=lambda: held["cfg"], save=lambda c: held.update(cfg=c),
                       probe=lambda: probes.append(1) or (installed, signed_in), environ=lambda: environ or {})
    svc.held, svc.probes = held, probes
    return svc


def used_config():
    cfg = Config()
    cfg.add_board("jira", "12")  # an install in use
    return cfg


@pytest.mark.parametrize("kwargs, state", [
    (dict(installed=False, signed_in=False), words.NOT_INSTALLED),
    (dict(installed=True, signed_in=False), words.NOT_SIGNED_IN),
    (dict(installed=True, signed_in=True), words.OFF),
])
def test_where_it_stands_when_it_is_off(kwargs, state):
    assert service(**kwargs).state() == state


def test_on_is_on_without_asking_the_machine():
    cfg = Config()
    cfg.set_claude_code_access(True)
    svc = service(cfg)
    assert svc.state() == words.ENABLED and svc.probes == []


def test_the_operator_gate_is_said_first_by_the_environment_or_the_config():
    assert service(environ={"POKEPOD_DISALLOW_CLAUDE_CODE": "1"}).state() == words.DISALLOWED
    cfg = Config()
    cfg.model = cfg.model.__class__(claude_code_disallowed=True)
    assert service(cfg, installed=False, signed_in=False).state() == words.DISALLOWED
    assert service(environ={"POKEPOD_DISALLOW_CLAUDE_CODE": "0"}).state() == words.OFF


def test_a_new_install_that_can_run_it_turns_it_on_and_follows_with_its_model():
    svc = service()
    assert svc.apply_default() is True
    m = svc.held["cfg"].model
    assert m.claude_code_access and m.claude_code_auto and not m.claude_code_chosen
    assert (m.provider, m.model) == ("claude-code", svc.held["cfg"].agents.model)
    assert svc.apply_default() is False  # once


def test_a_provider_or_model_a_person_set_is_left_alone():
    cfg = Config()
    cfg.model = cfg.model.__class__(provider="anthropic-api", model="claude-opus-5-5")
    svc = service(cfg)
    assert svc.apply_default() is True
    assert (svc.held["cfg"].model.provider, svc.held["cfg"].model.model) == ("anthropic-api", "claude-opus-5-5")


@pytest.mark.parametrize("make, kwargs", [
    ("chosen_off", {}),                                   # a person said no: never turned on over it
    ("used", {}),                                         # an install in use is never flipped silently
    ("new", dict(installed=False, signed_in=False)),      # nothing to run it with
    ("new", dict(installed=True, signed_in=False)),
    ("new", dict(environ={"POKEPOD_DISALLOW_CLAUDE_CODE": "1"})),
])
def test_the_default_never_turns_it_on_over_a_choice_a_used_install_or_a_closed_gate(make, kwargs):
    cfg = {"chosen_off": lambda: (lambda c: (c.set_claude_code_access(False), c)[1])(Config()),
           "used": used_config, "new": Config}[make]()
    svc = service(cfg, **kwargs)
    assert svc.apply_default() is False and svc.held["cfg"].model.claude_code_access is False


def test_a_reinstall_is_a_new_install_again_so_the_default_applies_again():
    svc = service()
    svc.apply_default()
    svc.held["cfg"] = Config()  # what a reinstall leaves
    assert svc.apply_default() is True


def test_the_enable_button_is_a_persons_choice_and_works_only_where_it_can():
    svc = service(used_config())
    assert svc.enable() == words.ENABLED
    assert svc.held["cfg"].model.claude_code_access and svc.held["cfg"].model.claude_code_chosen
    for kwargs, said in [(dict(installed=False, signed_in=False), "not installed"),
                         (dict(signed_in=False), "not signed in"),
                         (dict(environ={"POKEPOD_DISALLOW_CLAUDE_CODE": "1"}), "turned off by whoever runs this machine")]:
        other = service(used_config(), **kwargs)
        with pytest.raises(NotAllowed, match=said):
            other.enable()
        assert other.held["cfg"].model.claude_code_access is False


def test_turning_it_off_is_always_a_persons_to_do_and_turning_it_on_is_refused_where_disallowed():
    svc = service(environ={"POKEPOD_DISALLOW_CLAUDE_CODE": "1"})
    with pytest.raises(NotAllowed):
        svc.set(True)
    svc.set(False)
    assert svc.held["cfg"].model.claude_code_chosen is True


def test_an_install_in_use_with_it_off_while_claude_is_ready_gets_the_offer_and_nothing_else_changes():
    svc = service(used_config())
    assert svc.offer_to_existing() is True and svc.held["cfg"].model.claude_code_access is False
    assert service(Config()).offer_to_existing() is False                    # a new install turns it on instead
    chosen = used_config()
    chosen.set_claude_code_access(False)
    assert service(chosen).offer_to_existing() is False                      # they said no
    assert service(used_config(), installed=False, signed_in=False).offer_to_existing() is False


def test_the_view_says_it_in_words_and_carries_a_request_only_where_it_is_disallowed():
    v = service(environ={"POKEPOD_DISALLOW_CLAUDE_CODE": "1"}).view()
    assert v["state"] == words.DISALLOWED and not v["can_enable"] and "Please allow Claude Code" in v["request"]
    assert "operator-provisioned" not in str(v)
    v = service(used_config()).view()
    assert v["can_enable"] and v["request"] == ""
