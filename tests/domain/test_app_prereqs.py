"""Issue 105: each prerequisite is checked and reported with the exact fix. Fake probe: no AWS, no Docker."""
from pokepod.domain.workspace import app_prereqs as pr


class Probe:
    def __init__(self, aws="live", docker=True, up=("postgres",), names=(), profile="rcc-dev"):
        self._aws, self._docker, self._up, self._names, self._profile = aws, docker, set(up), set(names), profile
        self.asked = []

    def profile(self):
        return self._profile

    def aws_session(self, profile):
        self.asked.append(profile)
        return self._aws

    def docker_running(self):
        return self._docker

    def containers_up(self):
        return self._up

    def env_names(self):
        return self._names


NEEDS = [{"kind": "aws", "why": "binds the dev stage", "source": "apps/link/README.md"},
         {"kind": "docker", "containers": ["postgres"], "why": "", "source": ""},
         {"kind": "env", "name": "LINK_DB_URL"}]


def test_an_expired_sso_session_says_the_login_command_with_the_profile_and_the_person_fixes_it():
    rows = pr.evaluate(NEEDS, Probe(aws="expired", names={"LINK_DB_URL"}), "pnpm run dev")
    aws = rows[0]
    assert aws["state"] == pr.MISSING and aws["fixer"] == "person" and aws["profile"] == "rcc-dev"
    assert aws["fix"] == "Your AWS SSO session has expired. Run `aws sso login --profile rcc-dev`."


def test_everything_in_place_is_met():
    rows = pr.evaluate(NEEDS, Probe(names={"LINK_DB_URL"}), "pnpm run dev")
    assert {r["state"] for r in rows} == {pr.MET} and pr.ask(rows) == ""


def test_docker_down_a_stopped_container_and_a_missing_variable_each_say_what_to_run_by_name():
    rows = pr.evaluate(NEEDS, Probe(docker=False), "pnpm run dev")
    assert "Start Docker" in pr.ask(rows) and "Set `LINK_DB_URL`" in pr.ask(rows)
    rows = pr.evaluate(NEEDS, Probe(up=(), names={"LINK_DB_URL"}), "pnpm run dev")
    assert "Start the postgres container" in pr.ask(rows)


def test_a_production_looking_profile_asks_for_a_confirm_and_is_not_even_checked():
    probe = Probe(profile="rcc-prd")
    [aws, *_] = pr.evaluate(NEEDS, probe, "pnpm run dev")
    assert aws["state"] == pr.CONFIRM and probe.asked == [] and aws["profile"] == "rcc-prd"
    [ok, *_] = pr.evaluate(NEEDS, probe, "pnpm run dev", confirmed="rcc-prd")
    assert ok["state"] == pr.MET and probe.asked == ["rcc-prd"]


def test_production_names():
    assert all(pr.looks_like_production(n) for n in ("prd", "rcc-prod", "production-admin", "acme_prd_ro"))
    assert not any(pr.looks_like_production(n) for n in ("rcc-dev", "product-dev", "approd", "staging"))


def test_a_profile_in_the_command_wins_over_the_environment_and_no_profile_is_a_missing_choice():
    probe = Probe(profile="other")
    pr.evaluate(NEEDS[:1], probe, "sst bind --profile rcc-dev astro dev")
    assert probe.asked == ["rcc-dev"]
    [row] = pr.evaluate(NEEDS[:1], Probe(profile=""), "pnpm run dev")
    assert row["state"] == pr.MISSING and "AWS_PROFILE" in row["fix"]
