"""Issue 105: the repo's own instructions decide how an app is run, not only a ranking of script names. A fake repo shaped
like rcc: nothing here starts an app."""
import json

from pokepod.domain.workspace import app_candidates as ac
from pokepod.domain.workspace import app_docs, app_review

LINK_README = """# Link

## Prerequisites
- AWS credentials: `pnpm run dev` binds the `dev` stage. Run `aws sso login` first.
- Docker: `pnpm run dev` and the Playwright suites run against local Postgres.

## Running locally
`pnpm start` runs `astro dev` on its own, without SST bindings: most of the app will not function.

`pnpm run dev` sets `LOCAL_DB=true`, so the app uses a local Postgres container that has to be running first. Put these in `.env.local`:

```
LINK_DB_URL=
LINK_SESSION_KEY=
```
"""


def pkg(name="", **scripts):
    return json.dumps({"name": name, "scripts": scripts})


def repo(files):
    names = sorted({p.split("/")[0] for p in files})
    return (names, lambda p: files.get(p, ""),
            lambda d: sorted({p.split("/")[1] for p in files if p.startswith(d + "/") and p.count("/") >= 2}))


def rcc(readme=LINK_README, extra=None):
    return repo({
        "package.json": pkg("rcc", start="pnpm build:shared-dotnet && sst dev"),
        "pnpm-lock.yaml": "",
        "apps/link/package.json": pkg("@loanpal/link", start="astro dev",
                                      dev="cross-env TEST_MODE=true LOCAL_DB=true sst bind astro dev --stage dev"),
        "apps/link/README.md": readme, **(extra or {})})


def by_script(found):
    return {c["name"]: c for c in found if c["source"] == "apps/link/package.json"}


def test_the_docs_put_dev_first_and_start_last_with_the_sentence_quoted():
    found = ac.candidates(*rcc())
    link = [c for c in found if c["source"] == "apps/link/package.json"]
    assert [c["name"] for c in link] == ["dev", "start"]
    dev, start = link
    assert dev["docs"]["source"] == "apps/link/README.md" and "binds the `dev` stage" in dev["docs"]["sentence"]
    assert "most of the app will not function" in start["docs_broken"]["sentence"]
    assert found[-1] is start  # the one the docs say fails is last of all


def test_a_script_that_binds_cloud_resources_is_a_candidate_with_prerequisites_not_a_demoted_guess():
    dev = by_script(ac.candidates(*rcc()))["dev"]
    kinds = [p["kind"] for p in dev["prereqs"]]
    assert "aws" in kinds and "docker" in kinds
    assert {p["name"] for p in dev["prereqs"] if p["kind"] == "env"} == {"LINK_DB_URL", "LINK_SESSION_KEY"}
    assert next(p for p in dev["prereqs"] if p["kind"] == "docker")["containers"] == ["postgres"]
    assert ac.pick(ac.candidates(*rcc()))["name"] == "dev"


def test_with_no_docs_the_existing_ranking_is_used_and_sst_stays_a_candidate_with_a_prerequisite():
    found = ac.candidates(*rcc(readme=""))
    link = [c for c in found if c["source"] == "apps/link/package.json"]
    assert [c["name"] for c in link] == ["start", "dev"]
    assert link[1]["concerns"] and any(p["kind"] == "aws" for p in link[1]["prereqs"])
    assert all(c["docs"] is None and c["docs_broken"] is None for c in found)
    assert ac.pick(found)["name"] == "start"


def test_a_command_written_in_a_readme_that_matches_no_script_is_ignored_and_never_becomes_a_command():
    found = ac.candidates(*rcc(readme="Run `pnpm run serve` or `rm -rf / && pnpm run dev` to start.\n"
                                       "`pnpm run storybook` shows the components."))
    commands = {c["command"] for c in found}
    assert not any("rm -rf" in c or "storybook" in c or "serve" in c for c in commands)
    assert all(c["command"].startswith(("pnpm --filter @loanpal/link run", "pnpm --filter @loanpal/link exec", "pnpm run start"))
               for c in found)


def test_the_app_readme_is_believed_over_the_repo_readme():
    found = ac.candidates(*rcc(extra={"README.md": "Run `pnpm start` to boot everything.\n"}))
    start = by_script(found)["start"]
    assert start["docs_broken"] and not start["docs"]


def test_scan_reads_variables_by_name_only_and_skips_the_cloud_ones():
    facts = app_docs.scan([("README.md", "Set these in `.env.local`:\n\nAWS_PROFILE=x\nFOO_TOKEN=secret-value\n")])
    assert facts["variables"] == ["FOO_TOKEN"] and "secret-value" not in json.dumps(facts)


def test_review_names_a_saved_start_when_the_docs_name_dev_and_nothing_when_they_agree():
    found = ac.candidates(*rcc())
    start = {"name": "link", "root": "apps/link", "command": "pnpm --filter @loanpal/link run start --port {port} --host 127.0.0.1"}
    [one] = app_review.review([start], found)
    assert one["old"] == start["command"] and one["new"].startswith("pnpm --filter @loanpal/link exec")
    assert 'sst bind --stage dev "astro dev --port {port}' in one["new"]
    assert "will not function" in one["why"] and one["source"] == "apps/link/README.md"
    agreed = {**start, "command": one["new"]}
    assert app_review.review([agreed], found) == []
    assert app_review.review([start], ac.candidates(*rcc(readme=""))) == []  # no docs: nothing to compare


def test_a_dev_saved_before_the_quoted_shape_gets_one_review_that_explains_the_port_and_changes_nothing():
    found = ac.candidates(*rcc())
    old = {"name": "link", "root": "apps/link", "command": "pnpm --filter @loanpal/link run dev --port {port} --host 127.0.0.1"}
    [one] = app_review.review([old], found)
    assert one["old"] == old["command"] and 'sst bind --stage dev "astro dev --port {port}' in one["new"]
    assert "inside the quoted command" in one["why"] and old["command"].endswith("127.0.0.1")
    assert app_review.review([{**old, "command": one["new"]}], found) == []  # the quoted shape needs no review


def test_only_docs_that_are_about_running_the_project_are_read_from_a_docs_folder():
    files = {"package.json": "{}", "README.md": "# App\n",
             "docs/TODO.md": "Set POKEPOD_JIRA_WEBHOOK_TOKEN in the environment variables.",
             "docs/app-run-catalog.md": "An AWS SSO login and Docker are needed. Run `aws sso login --profile x`.",
             "docs/architecture.md": "The container holds the use cases.",
             "docs/development.md": "Run `pnpm run dev` to start the app.",
             "docs/Getting-Started.md": "Install the packages first."}
    def read(p):
        return files.get(p, "")

    def listdir(d):
        return sorted({p[len(d) + 1:].split("/")[0] for p in files if p.startswith(d + "/")})
    paths = [p for p, _ in app_docs.gather("", read, listdir)]
    assert sorted(paths) == sorted(["README.md", "docs/development.md", "docs/Getting-Started.md"])
    facts = app_docs.scan(app_docs.gather("", read, listdir))
    assert facts["aws"] is None and facts["docker"] is None and facts["variables"] == []


def test_a_docs_file_name_is_judged_by_its_words_not_by_a_letter_run():
    for yes in ("development.md", "local-setup.md", "Getting-Started.md", "install.md", "running_locally.md"):
        assert app_docs.is_run_doc(yes), yes
    for no in ("app-run-catalog.md", "architecture.md", "TODO.md", "plan.md", "outbox.md", "threat-model-run-command.md"):
        assert not app_docs.is_run_doc(no), no


def test_a_sentence_that_only_mentions_migrations_or_a_seed_is_not_a_step():
    texts = [("README.md", "Migrations: can never leave it half-migrated.\nThe random seed is fixed for tests.\n"
                           "Migrations must be reversible.\n")]
    assert app_docs.scan(texts)["steps"] == []


def test_a_sentence_that_tells_you_to_seed_or_migrate_is_a_step():
    texts = [("README.md", "Seed the database first with `pnpm run db:seed`.\nRun the migrations before you start.\n"
                           "Then `pnpm db:migrate` applies them.\n")]
    kinds = sorted(s["kind"] for s in app_docs.scan(texts)["steps"])
    assert kinds == ["migrate", "migrate", "seed"]


def test_the_word_container_alone_is_not_docker_but_a_named_container_or_docker_is():
    assert app_docs.scan([("README.md", "A command asks the container for use cases.\n")])["docker"] is None
    assert app_docs.scan([("README.md", "`pnpm run dev` uses a local Postgres container.\n")])["docker"]
    assert app_docs.scan([("README.md", "Start Docker before you run the tests.\n")])["docker"]
    assert app_docs.scan([("README.md", "The containers must be running first.\n")])["docker"]
