"""The folder picker's looking: names only, inside the home folder, and clones of one repo told apart (#156)."""
import subprocess

import pytest

from pokepod.adapters.workspace import folders
from tests.builders import make_repo


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "code").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    return home


def clone(path, remote="git@github.com:acme/shop.git"):
    make_repo(path)
    git(path, "remote", "add", "origin", remote)
    return path


def test_listing_marks_git_repos_hides_hidden_folders_and_returns_no_files(home):
    clone(home / "code" / "shop")
    (home / "code" / "notes").mkdir()
    (home / "code" / ".secret").mkdir()
    (home / "code" / "todo.txt").write_text("x")
    got = folders.listing("~/code")
    assert [(f["name"], f["git"]) for f in got["folders"]] == [("notes", False), ("shop", True)]
    assert [c["name"] for c in got["crumbs"]] == ["Home", "code"]
    assert [f["name"] for f in folders.listing("")["folders"]] == ["code"]


@pytest.mark.parametrize("asked", ["/", "/etc", "~/..", "~/code/../..", "~/away", "~/away/inner"])
def test_listing_refuses_anything_outside_home(home, tmp_path, asked):
    (tmp_path / "elsewhere" / "inner").mkdir(parents=True)
    (home / "away").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(folders.Outside):
        folders.listing(asked)
    assert "outside your home folder" in folders.check(asked)["message"]


def test_a_symlink_leading_out_is_neither_listed_nor_searched(home, tmp_path):
    clone(tmp_path / "elsewhere" / "shop-away")
    (home / "code" / "away").symlink_to(tmp_path / "elsewhere")
    assert folders.listing("~/code")["folders"] == []
    assert folders.search("shop")["groups"] == []


def test_search_matches_name_or_remote_and_groups_clones_with_the_clean_default_one_suggested(home):
    clone(home / "code" / "shop")
    busy = clone(home / "code" / "shop-hack")
    git(busy, "switch", "-c", "experiment")
    dirty = clone(home / "projects" / "old-copy")
    (dirty / "README.md").write_text("changed")
    git(dirty, "add", "README.md")
    clone(home / "runs" / "trees" / "shop", "git@github.com:acme/shop.git")  # Pokepod's own
    make_repo(home / "code" / "unrelated")
    got = folders.search("SHOP", excluded=["~/runs"])
    group, = got["groups"]
    assert group["remote"] == "acme/shop"
    rows = {r["path"].removeprefix(str(home) + "/"): r for r in group["repos"]}
    assert set(rows) == {"code/shop", "code/shop-hack", "projects/old-copy"}
    assert rows["code/shop"]["suggested"] and rows["code/shop"]["clean"] and group["repos"][0] is not None
    assert "on branch experiment" in rows["code/shop-hack"]["why"] and "uncommitted" in rows["projects/old-copy"]["why"]
    assert folders.search("acme")["groups"][0]["remote"] == "acme/shop"
    assert "two letters" in folders.search("s")["message"]


def test_search_looks_beside_linked_repos(home):
    clone(home / "work" / "client" / "deep" / "api", "https://github.com/acme/api")
    assert folders.search("api")["groups"] == []
    assert folders.search("api", linked=[str(home / "work" / "client" / "deep" / "web")])["groups"]


def test_check_says_what_the_folder_is_and_offers_the_repo_above_it(home):
    repo = clone(home / "code" / "shop")
    (repo / "src").mkdir()
    got = folders.check("~/code/shop")
    assert got["ok"] and got["repo"]["name"] == "shop" and got["repo"]["remote"] == "acme/shop"
    assert got["message"].startswith("Git repo: yes. Remote: github.com/acme/shop. Default branch:") and "Clean: yes." in got["message"]
    inside = folders.check("~/code/shop/src")
    assert not inside["ok"] and inside["parent"] == str(repo.resolve())
    assert "is not a git repository" in folders.check("~/code")["message"]
    assert "does not exist" in folders.check("~/nope")["message"]


def test_a_found_folder_runs_nothing_from_its_own_config(home):
    repo = clone(home / "code" / "shop")
    mark = home / "ran"
    git(repo, "config", "core.fsmonitor", f"touch {mark}")
    folders.search("shop")
    folders.check(str(repo))
    assert not mark.exists()
