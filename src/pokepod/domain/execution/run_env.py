"""Which names of the person's environment an agent's tools and apps need to work, and which never travel. Pure.

A tool that needs the person's login or toolchain (`aws`, `pnpm` through Volta or fnm, a proxy at work) fails in a bare
environment with a message that says nothing about why. So the host writes an explicit allowlist into the gateway's own
environment (the MCP config), whatever Claude Code itself passes on to a server it starts. Only names on the list go, and
never one that looks like a secret; nothing here reads or prints a value except to hand it on.
"""

from __future__ import annotations

import re

# the machine's own: where programs are, whose home it is, how text is written
CORE = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TZ", "TMPDIR")
# the cloud login: which profile and region, and where its config lives (the SSO cache is under HOME)
CLOUD = ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_CONFIG_FILE",
         "AWS_SDK_LOAD_CONFIG", "AWS_PAGER", "DOCKER_HOST", "DOCKER_CONTEXT")
# network: a proxy and the certificates a company proxy needs
NETWORK = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "no_proxy", "all_proxy",
           "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "GIT_SSL_CAINFO")
# toolchain managers: where their shims and installs live
TOOLCHAIN = ("PNPM_HOME", "COREPACK_HOME", "BUN_INSTALL", "PYENV_ROOT", "RBENV_ROOT", "GOPATH", "GOROOT", "CARGO_HOME",
             "RUSTUP_HOME", "SDKMAN_DIR", "NPM_CONFIG_USERCONFIG", "NPM_CONFIG_PREFIX", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
             "XDG_CACHE_HOME", "XDG_STATE_HOME")
PREFIXES = ("LC_", "NVM_", "FNM_", "VOLTA_", "MISE_", "ASDF_")
NAMES = frozenset(CORE + CLOUD + NETWORK + TOOLCHAIN)

# a name that holds a secret is never passed on, whatever list or prefix it matched
_SECRET = re.compile(r"TOKEN|SECRET|PASSW|CREDENTIAL|PRIVATE|AUTH|COOKIE|APIKEY|API_KEY|ACCESS_KEY|SESSION", re.I)
_PROXY = re.compile(r"proxy", re.I)
_LOGIN_IN_URL = re.compile(r"://[^/@\s]*@")


def allowed(name: str, value: str = "") -> bool:
    """Whether this one variable may be passed on. A proxy address with a user and password in it is a secret."""
    if _SECRET.search(name):
        return False
    if not (name in NAMES or name.startswith(PREFIXES)):
        return False
    if _PROXY.search(name) and _LOGIN_IN_URL.search(value):
        return False
    return True


def without_pokepod(environ) -> dict[str, str]:
    """An environment with this install's own variables taken out. The app, the tests and the install of a checkout must not
    be told where Pokepod keeps its data: an app under test (Pokepod itself, above all) would write into the install that is
    testing it."""
    return {k: v for k, v in environ.items() if not k.startswith("POKEPOD_")}


def pick(environ: dict) -> dict[str, str]:
    """The allowlisted part of an environment."""
    return {k: v for k, v in environ.items() if isinstance(v, str) and v and allowed(k, v)}


def expected(environ: dict) -> list[str]:
    """The names an agent should have, because the person's own environment has them: always PATH and HOME."""
    return sorted(set(pick(environ)) | {"PATH", "HOME"})


def report(parent: dict, child: dict) -> list[dict]:
    """For each name the person's environment has on the list: did it arrive in the child (the gateway as an agent run
    starts it)? Names only. A name the child has with a different value is `changed`: arrived, but not as it was."""
    rows = []
    for name in expected(parent):
        if name not in child:
            state = "dropped"
        elif name in parent and child[name] != parent[name]:
            state = "changed"
        else:
            state = "arrived"
        rows.append({"name": name, "state": state})
    return rows


def dropped(rows: list[dict]) -> list[str]:
    return [r["name"] for r in rows if r["state"] == "dropped"]


# what an MCP server is given when its config says nothing: the protocol's own default, the worst case the check starts from
MCP_DEFAULT = ("HOME", "LOGNAME", "PATH", "SHELL", "TERM", "USER")


def mcp_default(environ: dict) -> dict[str, str]:
    return {k: environ[k] for k in MCP_DEFAULT if k in environ}


# `run_command` is stricter than the app: its own HOME and PATH are made by the host, and nothing that points into the
# person's own config (a cloud config file, an npm config that may hold a registry token, XDG folders) goes with it
_COMMAND_OWN = frozenset({"PATH", "HOME", "TMPDIR", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "AWS_CONFIG_FILE",
                          "NPM_CONFIG_USERCONFIG", "GIT_SSL_CAINFO"})


def for_command(environ: dict) -> dict[str, str]:
    """What an agent's `run_command` gets of the person's environment, on top of the scrubbed one the host builds: the
    toolchain managers (so `volta`, `fnm` or `mise` shims resolve), locale, a proxy without a login in it, certificates,
    the cloud profile and region by name. Not a path into the person's own config, and never a secret."""
    return {k: v for k, v in pick(environ).items()
            if k not in _COMMAND_OWN and not k.startswith("XDG_") and k not in ("LC_ALL",)}


RULE = ("Agents get the names on a short list from your environment: PATH and HOME, the cloud profile and region, toolchain "
        "managers (nvm, fnm, Volta, mise, asdf), locale, proxy and certificate settings. Names that look like a token, a "
        "password or a key never go, and neither does a proxy address with a login in it. The app and the install get all of "
        "that. An agent's run_command gets the same list without paths into your own config (a cloud config file, an npm "
        "config, XDG folders) and with its own HOME, so it can run your tools but cannot read your logins.")
