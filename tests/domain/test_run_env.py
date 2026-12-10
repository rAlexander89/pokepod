"""Which names of the person's environment reach the gateway, the app and an agent's commands, and which never do."""
from pokepod.domain.execution import run_env

ENV = {"PATH": "/usr/bin:/opt/homebrew/bin", "HOME": "/Users/p", "AWS_PROFILE": "dev", "AWS_REGION": "us-east-1",
       "VOLTA_HOME": "/Users/p/.volta", "FNM_DIR": "/Users/p/.fnm", "MISE_DATA_DIR": "/Users/p/.mise", "ASDF_DIR": "/a",
       "NVM_DIR": "/Users/p/.nvm", "LC_CTYPE": "en_US.UTF-8", "HTTPS_PROXY": "http://proxy.corp:3128",
       "NODE_EXTRA_CA_CERTS": "/etc/corp.pem", "AWS_CONFIG_FILE": "/Users/p/.aws/config", "XDG_CONFIG_HOME": "/Users/p/.config",
       "NPM_CONFIG_USERCONFIG": "/Users/p/.npmrc",
       # never
       "AWS_SECRET_ACCESS_KEY": "SENTINEL-SECRET", "AWS_SESSION_TOKEN": "SENTINEL-TOKEN", "GITHUB_TOKEN": "SENTINEL-GH",
       "MISE_GITHUB_TOKEN": "SENTINEL-MISE", "NPM_TOKEN": "SENTINEL-NPM", "ANTHROPIC_API_KEY": "SENTINEL-API",
       "DATABASE_URL": "postgres://u:SENTINEL-DB@h/db", "OPENAI_API_KEY": "SENTINEL-OA"}


def test_the_list_carries_path_home_the_cloud_profile_toolchains_locale_proxy_and_certificates():
    got = run_env.pick(ENV)
    for name in ("PATH", "HOME", "AWS_PROFILE", "AWS_REGION", "VOLTA_HOME", "FNM_DIR", "MISE_DATA_DIR", "ASDF_DIR", "NVM_DIR",
                 "LC_CTYPE", "HTTPS_PROXY", "NODE_EXTRA_CA_CERTS"):
        assert got[name] == ENV[name]


def test_a_name_that_holds_a_secret_never_goes_whatever_it_matched():
    got = run_env.pick(ENV)
    assert "SENTINEL" not in " ".join(got.values()) and "SENTINEL" not in " ".join(got)
    assert not {"AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "GITHUB_TOKEN", "MISE_GITHUB_TOKEN", "NPM_TOKEN", "DATABASE_URL",
                "ANTHROPIC_API_KEY"} & set(got)


def test_a_proxy_address_with_a_login_in_it_is_a_secret():
    assert run_env.pick({"HTTPS_PROXY": "http://user:SENTINEL@proxy:3128", "NO_PROXY": "localhost"}) == {"NO_PROXY": "localhost"}


def test_an_empty_value_and_a_non_string_are_left_out():
    assert run_env.pick({"PATH": "", "HOME": None, "AWS_PROFILE": "dev"}) == {"AWS_PROFILE": "dev"}


def test_run_command_gets_the_tools_but_not_a_path_into_the_persons_own_config():
    got = run_env.for_command(ENV)
    assert got["VOLTA_HOME"] and got["AWS_PROFILE"] == "dev" and got["HTTPS_PROXY"] and got["LC_CTYPE"]
    assert not {"PATH", "HOME", "AWS_CONFIG_FILE", "XDG_CONFIG_HOME", "NPM_CONFIG_USERCONFIG"} & set(got)
    assert "SENTINEL" not in " ".join(got.values())


def test_a_report_names_what_arrived_what_changed_and_what_was_dropped():
    parent = {"PATH": "a", "HOME": "h", "AWS_PROFILE": "dev", "VOLTA_HOME": "v"}
    child = {"PATH": "b", "HOME": "h"}
    rows = {r["name"]: r["state"] for r in run_env.report(parent, child)}
    assert rows == {"AWS_PROFILE": "dropped", "HOME": "arrived", "PATH": "changed", "VOLTA_HOME": "dropped"}
    assert run_env.dropped(run_env.report(parent, child)) == ["AWS_PROFILE", "VOLTA_HOME"]


def test_path_and_home_are_always_expected_even_when_the_parent_lacks_them():
    assert run_env.expected({}) == ["HOME", "PATH"]


def test_an_mcp_server_with_nothing_in_its_config_starts_with_only_the_protocols_default():
    assert run_env.mcp_default(ENV) == {"HOME": "/Users/p", "PATH": ENV["PATH"]}
