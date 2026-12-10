"""#117 D5: untracked files other than env files (a registry login, certificates) carried into ticket checkouts only with a yes.
Real git in a temp folder; nothing here reads a value into anything that is shown, and nothing runs a registry."""
import subprocess

from pokepod.adapters.env import env_files
from pokepod.domain.workspace import credential_files as cf

SECRET = "npm_S3NTINEL_token_9f8e7d"
PRIVATE = "-----BEGIN PRIVATE KEY-----\nMIIBVQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE KEY-----\n"
CERT = "-----BEGIN CERTIFICATE-----\nMIIDdzCCAl+gAwIBAgIEAgAAuTANBgkqhkiG9w0B\n-----END CERTIFICATE-----\n"


def repo(tmp_path):
    root = tmp_path / "main"
    root.mkdir()
    run = lambda *a: subprocess.run(["git", *a], cwd=root, check=True, capture_output=True)
    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "t")
    (root / ".gitignore").write_text(".npmrc.local\n*.env\n")
    (root / "package.json").write_text("{}")
    (root / ".npmrc").write_text("registry=https://registry.npmjs.org/\n")  # tracked: a worktree already has it
    run("add", "-A")
    run("commit", "-q", "-m", "init")
    files = {
        "apps/link/.npmrc": f"@acme:registry=https://npm.acme.test/\n//npm.acme.test/:_authToken={SECRET}\n",
        "apps/link/.yarnrc.yml": f"npmRegistryServer: https://npm.acme.test\nnpmAuthToken: {SECRET}\n",
        "certs/corp-ca.pem": CERT,
        "certs/server.pem": PRIVATE,
        "certs/server.key": PRIVATE,
        ".env.local": "FOO=bar\n",
        ".env.production": "FOO=prod\n",
        "certs/prod-ca.pem": CERT,
        "node_modules/x/cert.pem": CERT,
    }
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    return root


def test_kinds_and_refusals_come_from_the_path_and_the_text():
    assert cf.kind(".npmrc") == cf.REGISTRY and cf.kind("a/.yarnrc.yml") == cf.REGISTRY
    assert cf.kind("certs/ca.pem") == cf.CERT and cf.kind(".env.local") == cf.ENV
    assert cf.kind(".npmrc.example") == "" and cf.kind("server.key") == "" and cf.kind("README.md") == ""
    assert cf.is_production(".env.production") and cf.is_production("certs/prd-ca.pem") and not cf.is_production("apps/product/.npmrc")
    assert cf.refusal("certs/server.pem", PRIVATE) and cf.refusal("a/b.pem", CERT) == ""


def test_untracked_lists_what_may_be_asked_for_and_keeps_the_rest_out(tmp_path):
    root = repo(tmp_path)
    assert env_files.untracked(str(root)) == [".env.local", "apps/link/.npmrc", "apps/link/.yarnrc.yml", "certs/corp-ca.pem"]
    refused = {r["path"]: r["why"] for r in env_files.refused(str(root))}
    assert set(refused) == {".env.production", "certs/prod-ca.pem", "certs/server.pem"}
    assert "private key" in refused["certs/server.pem"] and "production" in refused[".env.production"]


def test_names_are_the_keys_never_the_values(tmp_path):
    root = repo(tmp_path)
    npm = env_files.names(str(root), "apps/link/.npmrc")
    assert npm == ["//npm.acme.test/:_authToken", "@acme:registry"]
    assert env_files.names(str(root), "apps/link/.yarnrc.yml") == ["npmAuthToken", "npmRegistryServer"]
    assert env_files.names(str(root), "certs/corp-ca.pem") == []
    assert all(SECRET not in n for n in npm)
    assert SECRET in env_files.secret_values(str(root), ["apps/link/.npmrc", "apps/link/.yarnrc.yml"])


def test_only_an_approved_file_is_carried_and_a_link_is_the_default(tmp_path):
    root, tree = repo(tmp_path), tmp_path / "tree"
    tree.mkdir()
    done = env_files.carry(str(root), str(tree), {"apps/link/.npmrc": "link", "certs/corp-ca.pem": "copy", "apps/link/.yarnrc.yml": "no"})
    assert {d["path"]: d["how"] for d in done} == {"apps/link/.npmrc": "link", "certs/corp-ca.pem": "copy"}
    assert (tree / "apps/link/.npmrc").is_symlink() and not (tree / "certs/corp-ca.pem").is_symlink()
    assert not (tree / "apps/link/.yarnrc.yml").exists() and not (tree / ".env.local").exists()


def test_a_production_file_or_a_private_key_is_never_carried_even_when_a_yes_is_on_record(tmp_path):
    root, tree = repo(tmp_path), tmp_path / "tree"
    tree.mkdir()
    decided = {".env.production": "link", "certs/prod-ca.pem": "copy", "certs/server.pem": "link", "certs/server.key": "link"}
    assert env_files.carry(str(root), str(tree), decided) == []
    assert not any(tree.rglob("*"))


def test_a_file_outside_the_repo_or_in_node_modules_is_not_carried(tmp_path):
    root, tree = repo(tmp_path), tmp_path / "tree"
    tree.mkdir()
    assert env_files.carry(str(root), str(tree), {"../x/.npmrc": "link", "node_modules/x/cert.pem": "link"}) == []


# --- the asks -------------------------------------------------------------------------------------------------------------

def test_an_install_that_gets_a_401_asks_whether_to_carry_the_registry_login(tmp_path):
    from pokepod.adapters.runner import deps
    from pokepod.adapters.runner.toolbox import _install_failure
    from pokepod.domain.execution import install_error

    why = install_error.explain("ERR_PNPM_FETCH_401  GET https://npm.acme.test/@acme%2fui: Unauthorized - 401")
    e = deps.InstallFailed("install failed", command="pnpm install", tail="", why=why)
    asked = _install_failure(e, "pnpm dev", lambda: ["apps/link/.npmrc"])
    assert asked.ask.startswith("Registry login needed: carry `apps/link/.npmrc`")
    assert "Link it" in asked.ask and SECRET not in asked.ask
    plain = _install_failure(e, "pnpm dev", lambda: [])  # nothing to carry: the usual fix
    assert plain.ask == install_error.FIXES[install_error.REGISTRY_AUTH]
    assert _install_failure(e, "pnpm dev").ask == install_error.FIXES[install_error.REGISTRY_AUTH]


def test_a_login_files_lookup_that_fails_never_hides_the_install_failure():
    from pokepod.adapters.runner import deps
    from pokepod.adapters.runner.toolbox import _install_failure
    from pokepod.domain.execution import install_error

    why = install_error.explain("npm ERR! code E401")
    e = deps.InstallFailed("install failed", command="npm ci", tail="", why=why)

    def boom():
        raise RuntimeError("no config")

    assert _install_failure(e, "npm run dev", boom).ask == install_error.FIXES[install_error.REGISTRY_AUTH]
