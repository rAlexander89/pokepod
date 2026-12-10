"""Issue 111: how long to wait for an app to answer: the person's number, then what the app's own start took, then the kind
of command. A slow boot is not a failure."""
from pokepod.domain.workspace import app_boot as boot, app_registry as reg


def test_a_plain_dev_server_waits_a_minute_and_a_slow_command_waits_longer():
    assert boot.budget("pnpm run dev --port 4412") == 60
    for slow in ('pnpm exec sst bind --stage dev "astro dev --port 1"', "docker compose up web", "make go", "cdk watch"):
        assert boot.budget(slow) == boot.SLOW, slow
    assert boot.budget("make go", fixed=True) == boot.FIXED


def test_what_the_person_saved_wins_over_everything():
    assert boot.budget("sst bind x", saved=45, recorded=100) == 45


def test_the_wait_follows_how_long_the_last_start_took_with_room_to_be_slower():
    assert boot.budget("pnpm run dev", recorded=40) == 95  # twice, and a margin
    assert boot.budget("sst bind x", recorded=40) == boot.SLOW  # never less than the command's own kind of wait
    assert boot.budget("sst bind x", recorded=120) == 255
    assert boot.budget("pnpm run dev", recorded=2) == 60


def test_no_wait_is_longer_than_the_ceiling_and_nonsense_is_ignored():
    assert boot.budget("x", recorded=boot.CEILING) == boot.CEILING
    for junk in (None, "", "abc", -5, 0, 10**6):
        assert boot.seconds(junk) == 0
    assert boot.budget("pnpm run dev", saved="abc", recorded=None) == 60


def test_the_first_start_is_kept_and_a_slower_one_replaces_it_but_a_faster_one_never_shortens_it():
    assert boot.remembered(0, 31.4) == 31
    assert boot.remembered(31, 12) == 31
    assert boot.remembered(31, 50) == 50
    assert boot.remembered(31, None) == 31 and boot.remembered(0, 0.2) == 1


def test_an_app_keeps_its_saved_wait_and_recorded_start_and_junk_is_dropped():
    a = reg.app("link", command="x", timeout="90", boot_seconds=31)
    assert a["timeout"] == 90 and a["boot_seconds"] == 31
    assert reg.app("link", command="x", timeout="soon")["timeout"] == 0
    [again] = reg.parse([a])
    assert again["timeout"] == 90 and again["boot_seconds"] == 31
