from tests.builders import migrated
from pokepod.entrypoints import cli


def run(tmp_path, *args):
    return cli.main(["--config", str(tmp_path / "workflow.json"), *args])


def test_link_list_unlink(tmp_path, capsys):
    migrated(tmp_path)
    assert run(tmp_path, "link", "repo", "api", "/srv/pokepod/api.git") == 0
    assert run(tmp_path, "link", "board", "jira", "12", "--label", "Platform") == 0
    capsys.readouterr()
    assert run(tmp_path, "list") == 0
    out = capsys.readouterr().out
    assert "repo   api" in out and "/srv/pokepod/api.git" in out
    assert "board  jira   12  (Platform)" in out

    assert run(tmp_path, "unlink", "jira", "12") == 0
    assert run(tmp_path, "unlink", "jira", "12") == 1


def test_bad_input_returns_error_code(tmp_path, capsys):
    migrated(tmp_path)
    assert run(tmp_path, "link", "repo", "Bad Name", "/srv/x") == 2
    assert "lowercase" in capsys.readouterr().err


def test_relinking_is_idempotent(tmp_path, capsys):
    migrated(tmp_path)
    run(tmp_path, "link", "repo", "api", "/srv/pokepod/api.git")
    capsys.readouterr()
    assert run(tmp_path, "link", "repo", "api", "/srv/pokepod/api.git") == 0
    assert "already linked" in capsys.readouterr().out


def test_run_and_resume_through_cli(tmp_path, capsys):
    db = str(migrated(tmp_path, "runs.sqlite"))
    assert cli.main(["run", "add search", "--thread", "t1", "--db", db]) == 0
    assert "waiting_for_approval" in capsys.readouterr().out
    assert cli.main(["resume", "t1", "--db", db, "--approve"]) == 0
    out = capsys.readouterr().out
    assert "steps: product -> staff -> gate -> dev -> qa" in out
    assert "status: done" in out


def test_a_linked_repo_keeps_its_forge_and_host_when_the_config_is_read_again(tmp_path):
    from pokepod.adapters.config import workspace as cfgmod
    path = tmp_path / "workflow.json"
    cfg = cfgmod.Config()
    cfg.add_repo("a", "/x", "g/a", forge="gitlab", host="git.example.com")
    cfg.add_repo("b", "/y", forge="local")
    cfgmod.save(cfg, path)
    again = cfgmod.load(path)
    assert [(r.name, r.forge, r.host, r.remote) for r in again.repos] == [
        ("a", "gitlab", "git.example.com", "g/a"), ("b", "local", "", "")]


def test_plugins_enable_turns_on_installed_plugins_and_refuses_unknown_ones(tmp_path, capsys):
    from pokepod.adapters.config import workspace as cfgio
    assert run(tmp_path, "plugins", "enable") == 1
    assert run(tmp_path, "plugins", "enable", "nobody/nothing") == 1
    assert run(tmp_path, "plugins", "enable", "--all") == 0
    cfg = cfgio.load(tmp_path / "workflow.json")
    assert "rAlexander89/jira" in cfg.enabled_plugins() and "rAlexander89/agents" in cfg.enabled_plugins()


def test_link_board_takes_an_address_and_says_sync_is_now_scoped(tmp_path, capsys):
    migrated(tmp_path)
    assert run(tmp_path, "link", "board", "jira", "https://t.atlassian.net/jira/software/projects/A/boards/12") == 0
    assert "Sync now reads only the sprints on linked boards" in capsys.readouterr().out
    assert run(tmp_path, "list") == 0 and "board  jira   12" in capsys.readouterr().out
    assert run(tmp_path, "link", "board", "jira", "not-a-board") == 2
