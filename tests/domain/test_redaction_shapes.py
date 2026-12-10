"""One list of secret shapes (built from pieces, so no real-looking key sits in the source), run through every place text is written down: fix memory, the scout note, the dev note, flag text,
run records, browser reports and the problem report. A shape that gets through anywhere is a bug."""
import pytest

from pokepod.domain.board import fix_memory
from pokepod.domain.execution import browser_report, run_output
from pokepod.domain.shared import redaction, start_error
from pokepod.domain.workspace import problem_report, scout

A = "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"
SHAPES = {
    "jwt": ("the session was eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1gFWFOEjXk ok", "eyJhbGci"),
    "aws access key id": ("using AKIAIOSFODNN7EXAMPLE for the upload", "AKIAIOSFODNN7EXAMPLE"),
    "aws secret in env style": ("AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMI"),
    "aws secret in a config file": ("aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMI"),
    "aws session token": ("AWS_SESSION_TOKEN=IQoJb3JpZ2luX2VjEHoaCXVzLWVhc3QtMSJHMEUCIQD", "IQoJb3Jp"),
    "github token": ("remote set to ghp_" + A + "x", "ghp_"),
    "github fine grained": ("github_pat_11ABCDEFG0" + A + "_zzzzzzzzzz", "github_pat_"),
    "github oauth": ("gho_" + A, "gho_"),
    "authorization bearer": ("Authorization: Bearer " + A, A),
    "authorization basic": ("Authorization: Basic dXNlcjpwYXNzd29yZDEyMzQ1Ng==", "dXNlcjpwYXNz"),
    "authorization token": ("authorization: token " + A, A),
    "x-api-key": ("x-api-key: " + A, A),
    "cookie header": ("Cookie: session=" + A + "; theme=dark", A),
    "set-cookie": ("Set-Cookie: sid=" + A + "; HttpOnly", A),
    "url with credentials": ("cloning https://deploy:hunter2hunter2@github.com/acme/app.git", "hunter2hunter2"),
    "database url": ("DATABASE_URL=postgres://app:s3cretPassw0rd@db.internal:5432/app", "s3cretPassw0rd"),
    "env password": ("ENCOMPASS_PASSWORD=correct-horse-battery", "correct-horse-battery"),
    "env quoted token": ('API_TOKEN="abc123def456ghi789"', "abc123def456ghi789"),
    "env api key": ("STRIPE_API_KEY=" + A, A),
    "json secret": ('{"client_secret": "' + A + '"}', A),
    "pem block": ("-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEAxyz\nabcdefghijklmnop\n-----END RSA PRIVATE KEY-----", "MIIEowIBAAKC"),
    "openssh key": ("-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n-----END OPENSSH PRIVATE KEY-----", "b3BlbnNzaC1rZXk"),
    "slack token": ("xox" + "b-123456789012-abcdefghijklmnop", "xox" + "b-"),
    "stripe live key": ("sk_live_" + A, "sk_live_"),
    "stripe test key": ("sk_" + "test_" + "4eC39HqLyjWDarjtT1zdp7dc", "4eC39HqLyjWDarjtT1zdp7dc"),
    "openai style key": ("sk-proj-" + A + "xyz", "sk-proj-"),
    "google api key": ("key AIzaSyA-1234567890abcdefghijklmnopqrstu", "AIzaSyA"),
    "npm token": ("//registry.npmjs.org/:_authToken=npm_" + A + "xxxx", "npm_"),
    "npm token alone": ("npm_" + A + "xxxx", "npm_"),
    "query token": ("GET /api/me?access_token=" + A + "&x=1", A),
}


def stored_by_fix_memory(text):
    return fix_memory.make(kind="stuck", role="qa", stage="s", repo="r", summary=text, ask=text, evidence=text, run_id="", how="answered",
                           text=text, settings=[], ticket="ABC-1", at=1, extra=[])["summary"] + fix_memory.make(
        kind="stuck", role="qa", stage="s", repo="r", summary="x", ask=text, evidence=text, run_id="", how="answered", text=text,
        settings=[], ticket="ABC-1", at=1, extra=[])["text"]


WRITERS = {
    "shared redact": redaction.redact,
    "fix memory": stored_by_fix_memory,
    "scout note": lambda t: str(scout.clean({"line": t, "fix": t, "list": [t]})),
    "start error": start_error.clean,
    "run record": run_output.redact,
    "browser report": browser_report.scrub,
    "problem report": lambda t: problem_report.scrub(run_output.redact(t)),
}


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("shape", SHAPES)
def test_a_secret_shape_never_survives_a_writer(shape, writer):
    text, leaked = SHAPES[shape]
    assert leaked not in WRITERS[writer](text), f"{shape} got through {writer}"


def test_a_flag_card_never_keeps_a_credential_whoever_raised_it():
    from pokepod.domain.board import flag_card
    text, leaked = SHAPES["github token"]
    card = flag_card.make("question", text, text, [text, "no"], text)
    assert leaked not in str(card)
    pem, key = SHAPES["pem block"]
    assert key not in str(flag_card.make("stuck", "x", detail=pem))
    url, secret = SHAPES["url with credentials"]
    assert secret not in str(flag_card.make("stuck", url, url, detail=url))


def test_plain_words_in_a_flag_are_left_alone():
    from pokepod.domain.board import flag_card
    card = flag_card.make("question", "Which app should QA test for ABC-1?", "Pick one", ["link", "api"], "The Apps page lists both.")
    assert card["summary"] == "Which app should QA test for ABC-1?" and card["options"] == ["link", "api"]
    assert card["detail"] == "The Apps page lists both."
