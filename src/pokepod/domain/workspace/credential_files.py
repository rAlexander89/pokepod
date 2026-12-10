"""The untracked files a checkout may need that are not env files: a registry login (`.npmrc`, `.yarnrc.yml`) and certificates.

A ticket's checkout is made from git, so it has none of them. An install against a private registry then fails with "401" and
an app behind a corporate proxy fails on a certificate. A person can let Pokepod carry one of these files into ticket checkouts,
one file at a time, the same way as an env file (a link by default). What this module settles, purely from a path and a
file's text, is which files are candidates, what they may be called, and which are never carried at all:

- a file with a private key in it (`BEGIN PRIVATE KEY`, `.key`, `.p12`, `.pfx`, `.jks`) is never carried;
- a file whose path says production (`prod`, `prd`, `production`) is never carried, whatever its kind.

`names` returns the setting names in a file (the part before `=` or `:`), never a value. `values` returns the values only so a
caller can take them out of a log before it is shown or kept; they are never returned to a person or an agent.
"""

from __future__ import annotations

import re

ENV, REGISTRY, CERT = "env", "registry", "cert"
KINDS = (ENV, REGISTRY, CERT)

_ENV = re.compile(r"^\.env(?:\.[\w.-]+)?$")
_SAMPLE = re.compile(r"\.(?:example|sample|template|dist|defaults?)$", re.I)
_REGISTRY = ("npmrc", "yarnrc", "yarnrc.yml", "yarnrc.yaml", "pnpmrc")
_CERT = re.compile(r"\.(?:pem|crt|cer|ca-bundle)$", re.I)
_KEYFILE = re.compile(r"\.(?:key|p12|pfx|jks|keystore)$", re.I)
_PRIVATE = re.compile(r"-----BEGIN (?:[A-Z0-9 ]*)PRIVATE KEY-----")
_PRODUCTION = re.compile(r"(?:^|[\W_])(?:prod|prd|production)(?:$|[\W_])", re.I)

# `registry=...`, `//host/:_authToken=...`, `@scope:registry=...`; and yarn's `npmAuthToken: ...`
_NPM_LINE = re.compile(r"^\s*([^#;=\s][^=]*?)\s*=\s*(.*?)\s*$", re.M)
_YAML_LINE = re.compile(r"^\s*([A-Za-z_][\w.\-/@:]*)\s*:\s*(.*?)\s*$", re.M)
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$", re.M)

WORDS = {
    ENV: "It holds {n} variable name{s}. Agents running in a checkout that has it can read the values.",
    REGISTRY: "It is a package registry login file. Agents running in a checkout that has it can read the token in it and act "
              "as you on the registry.",
    CERT: "It is a certificate file. Agents running in a checkout that has it can read it; a certificate holds no login.",
}


def is_env_name(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return bool(_ENV.match(name)) and not _SAMPLE.search(name)


def kind(path: str) -> str:
    """env, registry or cert for a file Pokepod may be asked to carry; "" for anything else."""
    name = path.rsplit("/", 1)[-1]
    low = name.lower()
    if is_env_name(path):
        return ENV
    if low.lstrip(".") in _REGISTRY and low.startswith(".") and not _SAMPLE.search(low):
        return REGISTRY
    if _CERT.search(low) and not _KEYFILE.search(low):
        return CERT
    return ""


def is_production(path: str) -> bool:
    """A path that says it is for production (`.env.production`, `certs/prd-ca.pem`): never carried into a ticket checkout."""
    return bool(_PRODUCTION.search(path))


def has_private_key(path: str, text: str = "") -> bool:
    return bool(_KEYFILE.search(path) or _PRIVATE.search(text or ""))


def refusal(path: str, text: str = "") -> str:
    """Why this file is never carried, or "" when it may be offered to the person."""
    if is_production(path):
        return f"{path} looks like it is for production: Pokepod never carries production files into ticket checkouts."
    if has_private_key(path, text):
        return f"{path} holds a private key: Pokepod never carries a private key into ticket checkouts."
    return ""


def _pairs(path: str, text: str) -> list[tuple[str, str]]:
    k = kind(path)
    if k == ENV:
        return _ENV_LINE.findall(text or "")
    if k == REGISTRY:
        low = path.rsplit("/", 1)[-1].lower()
        if low.endswith((".yml", ".yaml")):
            return [(a, b) for a, b in _YAML_LINE.findall(text or "") if not a.startswith("#")]
        return _NPM_LINE.findall(text or "")
    return []


def names(path: str, text: str) -> list[str]:
    """The setting names in a file, sorted, no values. A certificate has none."""
    return sorted({a.strip() for a, _ in _pairs(path, text) if a.strip()})


def values(path: str, text: str) -> set[str]:
    """What the file keeps secret, to be taken out of text before it is shown or stored. Never shown itself."""
    out: set[str] = set()
    for _, raw in _pairs(path, text):
        value = raw.strip().strip("'\"")
        if len(value) < 4:
            continue
        out.add(value)
        # a token inside a longer value (`Bearer abc123`, a URL with a user and password) is just as much a secret
        out.update(p for p in re.split(r"[:/@?&=,;\s'\"]+", value) if len(p) >= 6 and any(c.isdigit() for c in p))
    return out


def describe(path: str, held: list[str]) -> str:
    k = kind(path)
    if not k:
        return ""
    n = len(held)
    return WORDS[k].format(n=n, s="" if n == 1 else "s")


def fix_for_registry(paths: list[str]) -> str:
    """What an install that wants a registry login says when a registry file exists untracked and the person has not decided."""
    first = paths[0]
    return (f"Registry login needed: carry `{first}` into ticket checkouts? Agents running there will be able to read the token "
            "in it. Decide on the Apps page (Link it, Copy it or Do not carry it).")
