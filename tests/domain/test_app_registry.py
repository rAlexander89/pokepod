"""Which app a ticket is about, from a fake repo shaped like a monorepo (idp/web listed before apps/link)."""
import json

import pytest

from pokepod.domain.workspace import app_registry as reg
from pokepod.domain.workspace import app_render

FILES = {
    "package.json": json.dumps({"name": "root", "workspaces": ["idp/*", "apps/*", "packages/*"]}),
    "idp/web/package.json": json.dumps({"name": "refi-idp-web", "dependencies": {"@x/ui": "1"}}),
    "idp/api/package.json": json.dumps({"name": "refi-idp-api"}),
    "apps/link/package.json": json.dumps({"name": "@x/link", "dependencies": {"@x/ui": "1", "@x/shared": "1"}}),
    "packages/ui/package.json": json.dumps({"name": "@x/ui", "dependencies": {"@x/tokens": "1"}}),
    "packages/tokens/package.json": json.dumps({"name": "@x/tokens"}),
    "packages/shared/package.json": json.dumps({"name": "@x/shared"}),
}
FOLDERS = {"idp": ["web", "api"], "apps": ["link"], "packages": ["ui", "tokens", "shared"]}
PKGS = reg.packages(["package.json"], lambda path: FILES.get(path, ""), lambda d: FOLDERS.get(d, []))
APPS = [reg.app("idp-web", root="idp/web", command="pnpm --filter refi-idp-web run dev"),
        reg.app("link", root="apps/link", command="pnpm --filter @x/link run start")]


def pick(changed, answers=None, text="", apps=APPS):
    return reg.select(apps, changed, PKGS, answers, text)


def test_the_workspace_graph_is_read_from_the_packages():
    assert PKGS["apps/link"]["deps"] == ["@x/shared", "@x/ui"] and PKGS["packages/tokens"]["name"] == "@x/tokens"


def test_a_change_under_an_app_selects_it_whatever_order_the_workspace_lists_them():
    link = pick(["apps/link/src/pages/calculators.astro"])
    assert link["app"]["name"] == "link" and "apps/link" in link["reason"] and not link["ask"]
    assert pick(["idp/web/src/main.ts"])["app"]["name"] == "idp-web"


def test_the_deepest_folder_wins():
    nested = APPS + [reg.app("admin", root="apps/link/admin", command="x")]
    assert pick(["apps/link/admin/a.ts"], apps=nested)["app"]["name"] == "admin"
    assert pick(["apps/link/b.ts"], apps=nested)["app"]["name"] == "link"


def test_a_shared_package_selects_the_apps_that_use_it_and_asks_once():
    out = pick(["packages/ui/button.tsx"])
    assert out["app"] is None and out["ask"] and sorted(out["candidates"]) == ["idp-web", "link"]
    assert out["package"] == "@x/ui"


def test_the_answer_is_remembered_for_the_package():
    out = pick(["packages/ui/button.tsx"], answers={"@x/ui": "link"})
    assert out["app"]["name"] == "link" and not out["ask"] and "earlier" in out["reason"]


def test_a_dependency_of_a_dependency_reaches_the_app():
    only_link = pick(["packages/tokens/colors.ts"], apps=APPS)
    assert sorted(only_link["candidates"]) == ["idp-web", "link"]  # tokens is used by ui, which both use
    assert pick(["packages/shared/x.ts"])["app"]["name"] == "link"  # only link uses shared


def test_the_ticket_text_can_name_the_app():
    out = pick(["packages/ui/button.tsx"], text="Restyle the buttons in the link app")
    assert out["app"]["name"] == "link" and "names" in out["reason"]


def test_a_backend_only_change_selects_no_app_and_says_why():
    out = pick(["idp/api/src/handler.ts", "scripts/deploy.sh"])
    assert out["app"] is None and out["skip"] and "no app is affected" in out["reason"]


def test_a_single_default_app_is_selected_by_every_change_as_before():
    only = reg.legacy("npm run dev -- --port {port}", "")
    assert pick(["anything/at/all.py"], apps=only)["app"]["name"] == "default"
    assert pick([], apps=only)["app"]["name"] == "default"


def test_an_old_none_becomes_a_default_app_that_cannot_be_tested_locally():
    [off] = reg.legacy("none", "")
    assert off["untestable"] and off["name"] == "default" and reg.legacy("", "") == []


def test_an_account_is_kept_by_the_name_of_its_variable_never_the_value():
    assert reg.app("link", email_env="LINK_EMAIL", password_env="LINK_PASSWORD")["email_env"] == "LINK_EMAIL"
    with pytest.raises(ValueError, match="NAME of an environment variable"):
        reg.app("link", password_env="hunter2 is my password")


def test_a_hand_edited_entry_that_cannot_work_is_left_out():
    kept = reg.parse([{"name": "ok", "root": "apps/ok"}, {"name": "bad name!"}, {"name": "up", "root": "../x"}, "junk",
                      {"name": "ok", "root": "dup"}])
    assert [a["name"] for a in kept] == ["ok"]


def test_the_task_lists_each_app_and_the_notes_people_saved():
    text = reg.brief([reg.app("link", root="apps/link", notes="Scenarios is under a loan", route="/loans")],
                     {"link": ["use the staging stage"]})
    assert "describe_app" in text and "Scenarios is under a loan" in text and "use the staging stage" in text
    assert reg.brief(reg.legacy("npm run dev", ""), {}) == ""


def test_a_cloud_bound_500_is_classified_as_needing_credentials_and_says_so():
    out = app_render.classify(500, body='Cannot access bound resources ... "sst/node"')
    assert not out["ok"] and out["cause"] == "cloud" and out["needs"] == "cloud" and "cloud credentials" in out["ask"]


@pytest.mark.parametrize("status,body,log,location,exited,cause", [
    (500, "", "EADDRINUSE :::3000", "", False, "port"),
    (500, "", "error TS2304: Cannot find name", "", False, "build"),
    (302, "", "", "/login?next=/", False, "login"),
    (401, "", "", "", False, "login"),
    (500, "oops", "", "", False, "error"),
    (0, "", "segfault", "", True, "crashed"),
])
def test_other_causes_are_named(status, body, log, location, exited, cause):
    assert app_render.classify(status, body, log, location, exited)["cause"] == cause


def test_a_page_that_came_back_is_ok():
    assert app_render.classify(200, "<h1>hi</h1>")["ok"] and app_render.classify(302, location="/home")["ok"]


# --- a repo with several apps and none set up (issue 100) ---

RCC = [reg.app("refi-idp-web", root="idp/web", command="pnpm --filter @loanpal/refi-idp-web run dev"),
       reg.app("link", root="apps/link", command="pnpm --filter @loanpal/link run start --port {port}"),
       reg.app("idp-api", root="idp/api", command="pnpm --filter idp-api run dev")]


def test_unset_view_says_the_apps_are_guesses_and_marks_the_one_the_changes_point_at():
    view = reg.unset_view(RCC, ["apps/link/src/calculators.tsx"])
    assert view["configured"] is False and view["ask"] is True and view["app"] is None and view["skip"] is False
    assert view["pointed"] == "link" and "guesses" in view["guesses"]
    assert [(c["name"], c["points_here"]) for c in view["candidates"]] == [("refi-idp-web", False), ("link", True), ("idp-api", False)]
    assert "the changes point at link" in view["reason"]


def test_unset_view_with_changes_in_no_app_points_at_nothing_and_still_asks():
    view = reg.unset_view(RCC, ["docs/readme.md"])
    assert view["pointed"] is None and view["ask"] is True and not any(c["points_here"] for c in view["candidates"])


def test_a_check_on_another_app_than_the_changes_point_at_is_called_that():
    used = reg.app("default", command="pnpm --filter @loanpal/refi-idp-web run dev --port {port}")
    wrong = reg.wrong_app(used, RCC, ["apps/link/src/x.tsx"])
    assert wrong == {"tested": "refi-idp-web", "pointed": ["link"]}
    right = reg.app("default", command="pnpm --filter @loanpal/link run start")
    assert reg.wrong_app(right, RCC, ["apps/link/src/x.tsx"]) is None
    by_folder = reg.app("idp", root="idp/web", command="anything")
    assert reg.wrong_app(by_folder, RCC, ["apps/link/src/x.tsx"])["tested"] == "refi-idp-web"


def test_no_claim_when_the_app_is_not_one_of_the_candidates_or_no_app_is_affected():
    unknown = reg.app("default", command="make serve")
    assert reg.wrong_app(unknown, RCC, ["apps/link/src/x.tsx"]) is None
    used = reg.app("default", command="pnpm --filter @loanpal/refi-idp-web run dev")
    assert reg.wrong_app(used, RCC, ["docs/readme.md"]) is None
