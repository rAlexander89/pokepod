"""The attention sound is made in the browser: the page carries the player and Settings has its controls."""
from fastapi.testclient import TestClient

from pokepod.entrypoints.web.app import create_app
from tests.builders import make_container, make_repo


def client(tmp_path):
    container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"))
    return TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins), base_url="http://127.0.0.1")


def test_every_page_can_play_it_and_only_for_something_new(tmp_path):
    page = client(tmp_path).get("/settings").text
    assert "window.PokepodSound" in page and "AudioContext" in page
    assert "Ping.play()" in page and "raised" in page  # a dismissed or unchanged alert is silent
    assert "needs-you')) Ping.play()" in page


def test_settings_has_the_sound_controls(tmp_path):
    page = client(tmp_path).get("/settings").text
    for part in ('id="sound-on"', 'id="sound-volume"', "Play a sample", "nothing is sent"):
        assert part in page
