"""An install that failed says why, from its own output: the cause and the fix, never a value."""
import pytest

from pokepod.domain.execution import install_error as ie


@pytest.mark.parametrize("output, kind", [
    (" ERR_PNPM_UNSUPPORTED_ENGINE  Unsupported environment (bad pnpm and/or Node.js version)", ie.NODE_ENGINE),
    ("npm warn EBADENGINE Unsupported engine { package: 'x', required: { node: '>=20' } }", ie.NODE_ENGINE),
    ("npm error code E401\nnpm error Unable to authenticate, your authentication token seems to be invalid.", ie.REGISTRY_AUTH),
    (" ERR_PNPM_FETCH_403  GET https://registry.example.com/@co%2Fpkg: Forbidden - 403", ie.REGISTRY_AUTH),
    ("npm error code ENOTFOUND\nnpm error getaddrinfo ENOTFOUND registry.npmjs.org", ie.REGISTRY_DOWN),
    (" ERR_PNPM_OUTDATED_LOCKFILE  Cannot install with \"frozen-lockfile\" because pnpm-lock.yaml is not up to date with package.json",
     ie.LOCKFILE),
    ("npm error `npm ci` can only install packages when your package.json and package-lock.json are in sync", ie.LOCKFILE),
    ("Internal Error: Cannot find matching keyid: {\"signatures\":[]}\n at corepack signature check", ie.PM_VERSION),
    ("sh: pnpm: command not found", ie.NO_TOOL),
    ("npm error code ENOSPC\nnpm error nospace: no space left on device", ie.DISK),
])
def test_the_cause_is_named_from_the_output(output, kind):
    why = ie.explain(output)
    assert why and why.kind == kind and why.fix and why.line


def test_an_unrecognised_failure_gives_its_last_error_line_and_no_fix():
    why = ie.explain("added 10 packages\nerror: something odd happened in postinstall\nnpm notice done")
    assert why.kind == ie.OTHER and "postinstall" in why.line and why.fix == ""


def test_nothing_recognisable_gives_none():
    assert ie.explain("") is None and ie.explain("added 10 packages in 3s") is None


def test_a_credential_in_the_line_is_redacted():
    why = ie.explain("npm error 401 Unauthorized //registry.example.com/:_authToken=npm_abcdefghijklmnopqrstuvwxyz0123456789")
    assert "npm_abcdefghijklmnopqrstuvwxyz0123456789" not in why.line
