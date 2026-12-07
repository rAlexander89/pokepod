"""run_command's policy: what is refused (each case on its own) and what runs. Pure: no process is started here."""
import pytest

from pokepod.domain.execution import command_policy as cp
from pokepod.domain.execution.command_policy import Denied, Rule

WT = "/runs/worktrees/ABC-1"
LINKS = {"/runs/worktrees/ABC-1/out-link": "/etc", "/runs/worktrees/ABC-1/inside-link": "/runs/worktrees/ABC-1/src"}
PROTECTED = ("/data/pokepod.sqlite", "/home/me/pokepod/workflow.json")


def real(path):
    """realpath over a pretend file system: the symlinks in LINKS, resolved one segment at a time, a .. after a link undoing the link."""
    done = []
    for seg in path.split("/")[1:]:
        if seg in ("", "."):
            continue
        if seg == "..":
            done and done.pop()
            continue
        done.append(seg)
        here = "/" + "/".join(done)
        if here in LINKS:
            done = [p for p in LINKS[here].split("/") if p]
    return "/" + "/".join(done)


def plan(command, rules=(Rule("make *"), Rule("pnpm lint"), Rule("pnpm install --frozen-lockfile", network=True)), role="dev", **kw):
    return cp.plan(command, role=role, key="ABC-1", rules=rules, worktree=WT, realpath=real, protected=PROTECTED, **kw)


def denied(command, *, rules=(Rule("make *"), Rule("pnpm lint")), role="dev"):
    with pytest.raises(Denied) as e:
        plan(command, rules, role)
    return str(e.value)


# --- the allowed path ------------------------------------------------------------------------------------------

def test_an_allowed_command_becomes_its_argv():
    p = plan("pnpm lint")
    assert [s.argv for s in p.steps] == [("pnpm", "lint")] and p.steps[0].network is False


def test_a_star_takes_any_further_arguments_but_not_a_different_program():
    assert plan("make test -j4").steps[0].argv == ("make", "test", "-j4")
    assert plan("make").steps[0].argv == ("make",)
    assert "not on the allowlist" in denied("pnpm lint --fix")
    assert "not on the allowlist" in denied("makefoo test")


def test_quoting_is_parsed_not_matched_as_text():
    assert plan("make 'a b' \"c d\"").steps[0].argv == ("make", "a b", "c d")
    assert plan("make a#b").steps[0].argv == ("make", "a#b")  # # is not a comment: what is checked is what runs
    assert "could not be read" in denied("make 'unclosed")


def test_the_network_flag_comes_from_the_matching_entry():
    assert plan("pnpm install --frozen-lockfile").steps[0].network is True
    assert plan("pnpm lint").steps[0].network is False


def test_a_chain_is_allowed_when_every_part_is():
    p = plan("pnpm install --frozen-lockfile && pnpm lint && make build")
    assert [s.argv[0] for s in p.steps] == ["pnpm", "pnpm", "make"]
    assert [s.network for s in p.steps] == [True, False, False]


def test_a_chain_with_one_part_off_the_list_is_refused_whole():
    assert "not on the allowlist" in denied("pnpm lint && pnpm publish")


# --- off by default, and who can have it --------------------------------------------------------------------------

def test_with_no_entries_everything_is_refused_with_how_to_turn_it_on():
    for cmd in ("make test", "ls", "pnpm lint"):
        with pytest.raises(Denied) as e:
            plan(cmd, rules=(), role="dev")
        assert "Settings" in str(e.value) and "Agent commands" in str(e.value) and "dev" in str(e.value)


@pytest.mark.parametrize("role", ["product", "staff", "pr_review", "perf_review", "pr_agent", "triage", "oncall", "", "DEV "])
def test_a_role_that_may_not_have_a_shell_is_refused_even_with_entries(role):
    assert "never available" in denied("make test", role=role)


@pytest.mark.parametrize("role", ["dev", "performance", "qa"])
def test_the_roles_that_run_code_can_be_granted_it(role):
    assert plan("make test", role=role).steps


# --- chaining, substitution, redirection: each refused on its own -------------------------------------------------------

@pytest.mark.parametrize("command,why", [
    ("make a; make b", "';'"), ("make a || make b", "'||'"), ("make a | cat", "'|'"), ("make a &", "'&'"),
    ("make a > out.txt", "'>'"), ("make a >> out.txt", "'>>'"), ("make a < in.txt", "'<'"), ("make a 2>&1", "'>&'"),
    ("make a & make b", "'&'"), ("(make a)", "'('"), ("make a;make b", "';'"), ("make a&&make b;make c", "';'"),
])
def test_chaining_pipes_and_redirection_are_refused(command, why):
    assert why in denied(command)


@pytest.mark.parametrize("command", ["make $(whoami)", "make `whoami`", "make $HOME", "make ${HOME}", "make \"$(id)\"",
                                     "make '$(id)'", "make a\\$b"])
def test_substitution_and_variables_are_refused(command):
    assert "substitution" in denied(command)


@pytest.mark.parametrize("command", ["make a\nmake b", "make a\rmake b", "make a\x00b"])
def test_newlines_and_nul_are_refused(command):
    assert "newline" in denied(command)


@pytest.mark.parametrize("command", ["", "   ", "&& make a", "make a &&", "make a && && make b"])
def test_empty_commands_and_empty_chain_parts_are_refused(command):
    assert denied(command)


def test_a_chain_cannot_be_long():
    assert "at most" in denied(" && ".join(["make a"] * 20))


# --- always denied, even when a person allows exactly this -------------------------------------------------------------------

GIT_NEVER = [
    "git push", "git push origin main", "git push --force", "git remote add x y", "git remote -v", "git remote set-url origin x",
    "git config user.name x", "git config --global x y", "git fetch", "git fetch origin", "git pull", "git pull origin main",
    "git branch -D other", "git branch -d other", "git branch --delete other", "git branch -m new", "git branch newbranch",
    "git checkout main", "git checkout -b x", "git checkout pp-ABC-2", "git checkout pp-ABC-1 -- file", "git checkout -- file",
    "git switch main", "git switch -c x", "git switch pp-OTHER-9", "git worktree add ../x", "git worktree remove x",
    "git filter-branch --all", "git clone https://x/y", "git ls-remote origin", "git submodule update", "git update-ref -d HEAD",
    "git symbolic-ref HEAD x", "git gc", "git prune", "git reflog expire", "git reset --hard", "git rebase main",
    "git commit -m x", "git tag v1", "git stash", "git clean -fdx", "git merge main", "git am x", "git cherry-pick x",
    "git -c core.pager=x log", "git -C ../other log", "git --git-dir=/x log", "git --work-tree=/x status",
    "git diff --output=/tmp/x", "git log --output=x", "git grep -O less x", "git grep --open-files-in-pager=sh x",
    "git diff --ext-diff", "git diff --no-index /etc/passwd x", "git show --exec=x",
]


@pytest.mark.parametrize("command", GIT_NEVER)
def test_each_forbidden_git_command_is_refused(command):
    assert "git" in denied(command, rules=(Rule("git *"),))  # the message names what was refused


@pytest.mark.parametrize("command", GIT_NEVER)
def test_each_forbidden_git_command_is_refused_even_with_its_exact_pattern(command):
    with pytest.raises(Denied):
        plan(command, rules=(Rule(command), Rule("git *")))


def test_git_push_says_why():
    assert denied("git push", rules=(Rule("git *"),)) == "git push is never allowed: only the dispatch service pushes, and a person presses the button"


@pytest.mark.parametrize("command", ["git status", "git log --oneline -5", "git diff", "git diff HEAD~1 -- src/a.py", "git show HEAD",
                                     "git branch", "git branch --show-current", "git branch --list 'pp-*'", "git branch -a",
                                     "git checkout pp-ABC-1", "git switch pp-ABC-1", "git --no-pager log", "git ls-files",
                                     "git rev-parse HEAD", "git blame src/a.py", "git grep -n foo"])
def test_read_only_git_and_the_tickets_own_branch_pass_when_a_person_allows_git(command):
    assert plan(command, rules=(Rule("git *"),)).steps


def test_git_is_off_unless_a_person_adds_it():
    assert "not on the allowlist" in denied("git status")


@pytest.mark.parametrize("command", ["curl https://x.example", "wget http://x", "ssh host", "scp a host:b", "nc -l 80", "ncat x 1",
                                     "netcat x 1", "sftp h", "rsync -a a h:b", "telnet h", "socat - tcp:h:1",
                                     "/usr/bin/curl x", "pnpm exec curl x", "make curl", "pnpm lint curl"])
def test_the_network_tools_are_refused_anywhere_in_the_command(command):
    assert "never allowed" in denied(command, rules=(Rule("curl *"), Rule("make *"), Rule("pnpm *")))


@pytest.mark.parametrize("command", ["sudo make", "sudo -u x ls", "su root", "doas ls", "chown me file", "chgrp x file",
                                     "make sudo", "chmod -R 777 .", "chmod -Rf 777 .", "chmod --recursive 777 .", "chmod -fR a+x ."])
def test_elevation_owners_and_recursive_chmod_are_refused(command):
    assert "never allowed" in denied(command, rules=(Rule("sudo *"), Rule("su *"), Rule("doas *"), Rule("chown *"),
                                                    Rule("chgrp *"), Rule("chmod *"), Rule("make *")))


def test_chmod_without_r_is_not_a_recursive_chmod():
    assert plan("chmod +x scripts/run.sh", rules=(Rule("chmod *"),)).steps


@pytest.mark.parametrize("command", ["env", "printenv", "printenv PATH", "env FOO=1 make", "sh -c 'make'", "bash -c ls", "zsh -c x",
                                     "xargs rm", "nohup make", "exec make", "eval make", "FOO=1 make test", "time make",
                                     "timeout 5 make", "docker run x", "aws s3 ls", "gh pr list", "osascript -e x", "/bin/sh x"])
def test_environment_dumps_shells_and_wrappers_are_refused(command):
    rules = tuple(Rule(c.split()[0] + " *") for c in ("env x", "printenv x", "sh x", "bash x", "zsh x", "xargs x", "nohup x",
                                                       "exec x", "eval x", "FOO=1 x", "time x", "timeout x", "docker x", "aws x",
                                                       "gh x", "osascript x", "/bin/sh x"))
    with pytest.raises(Denied):
        plan(command, rules=rules)


@pytest.mark.parametrize("command", [
    "make ~/.ssh/id_rsa", "make /home/me/.ssh/id_rsa", "make ../.ssh/x", "make --key=~/.ssh/x", "make --key=/root/.aws/credentials",
    "make -I/home/me/.aws/x", "make .aws/credentials", "make ~/.config/gh/hosts.yml", "make /home/me/.config/gh/hosts.yml",
    "make ~/.gnupg", "make .ssh", "make workflow.json", "make /anywhere/workflow.json", "make /data/pokepod.sqlite",
    "make --db=/data/pokepod.sqlite", "make /home/me/pokepod/workflow.json", "make .git/config", "make .git", "make src/.git/hooks/x",
])
def test_secrets_the_database_the_config_and_git_metadata_are_refused(command):
    assert "never allowed" in denied(command) or "outside the worktree" in denied(command) or "home-directory" in denied(command)


@pytest.mark.parametrize("command", [
    "make ../x", "make ..", "make src/../../x", "make /etc/passwd", "make /", "make --out=../x", "make --out=/tmp/x", "make -C/etc",
    "make -I../x", "make ~", "make ~/x", "make ~root/x", "make ../ABC-2/file", "make ./../x", "make src/../..",
    "make /runs/worktrees/ABC-10/x", "make /runs/worktrees/ABC-1/../ABC-2/x",
])
def test_a_path_that_leaves_the_worktree_is_refused(command):
    msg = denied(command)
    assert "outside the worktree" in msg or "home-directory" in msg


@pytest.mark.parametrize("command", ["make out-link", "make out-link/passwd", "make --file=out-link/x", "make ./out-link/../x"])
def test_a_symlink_out_of_the_worktree_is_refused(command):
    msg = denied(command)
    assert "symlink" in msg or "outside the worktree" in msg


def test_a_symlink_that_stays_inside_is_fine():
    assert plan("make inside-link/a.txt").steps


@pytest.mark.parametrize("command", ["make src/a.py", "make ./scripts/x.sh", "make .", "make -C src", "make --file=build/Makefile",
                                     "make /runs/worktrees/ABC-1/src/a", "make @scope/pkg", "make a/b/../c", "make .gitignore"])
def test_paths_inside_the_worktree_are_fine(command):
    assert plan(command).steps


@pytest.mark.parametrize("command", ["rm -rf /", "rm -rf ~", "rm -rf ..", "rm -rf ../ABC-2", "rm -rf /runs", "rm -rf /etc",
                                     "rm -rf .", "rm -rf /runs/worktrees/ABC-1", "rm -rf out-link", "rm -rf ./"])
def test_rm_cannot_reach_outside_or_remove_the_worktree_itself(command):
    with pytest.raises(Denied):
        plan(command, rules=(Rule("rm *"),))


def test_rm_inside_the_worktree_is_allowed_when_a_person_allows_rm():
    assert plan("rm -rf build dist/cache", rules=(Rule("rm *"),)).steps


def test_a_url_needs_a_pattern_that_says_it_uses_the_network():
    assert "network" in denied("make --registry=https://x.example")
    assert "network" in denied("make https://x.example/a")
    assert "network" in denied("make git@github.com:o/r.git")
    assert plan("make --registry=https://x.example", rules=(Rule("make *", network=True),)).steps


def test_the_network_flag_of_one_pattern_does_not_widen_another():
    rules = (Rule("pnpm install"), Rule("pnpm *", network=False), Rule("make deps", network=True))
    assert plan("pnpm install", rules).steps[0].network is False
    assert plan("make deps", rules).steps[0].network is True


# --- a program can't be named by a path out of the worktree; the worktree's own scripts can be -------------------------------

def test_a_program_by_absolute_path_is_refused_but_a_script_in_the_worktree_is_not():
    with pytest.raises(Denied):
        plan("/usr/local/bin/pnpm lint", rules=(Rule("/usr/local/bin/pnpm *"),))
    assert plan("./gradlew build", rules=(Rule("./gradlew *"),)).steps[0].argv == ("./gradlew", "build")


# --- patterns --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("pattern", ["git push", "git push *", "curl *", "wget x", "ssh *", "sudo make", "env", "printenv *", "bash -c x",
                                     "git remote *", "git config *", "git fetch", "git pull *", "git worktree *", "git filter-branch *",
                                     "make a; make b", "make a | b", "make $(x)", "* x", "?ake", "", "   ", "make a && make b",
                                     "chmod -R x", "chown x"])
def test_a_pattern_that_could_never_run_is_not_accepted(pattern):
    with pytest.raises(ValueError):
        cp.validate_pattern(pattern)


@pytest.mark.parametrize("pattern", ["make *", "pnpm lint", "dotnet build", "pnpm install --frozen-lockfile", "git status", "git log *",
                                     "git *", "git checkout pp-*", "./gradlew *", "python -m pytest *"])
def test_a_plain_pattern_is_accepted(pattern):
    assert cp.validate_pattern(pattern)


def test_a_pattern_is_stored_the_way_it_is_matched():
    assert cp.validate_pattern("  make    'a b'  * ") == "make 'a b' *"


def test_a_pattern_that_cannot_be_read_never_matches():
    assert "not on the allowlist" in denied("make a", rules=(Rule("make 'unclosed"), Rule("pnpm lint")))


def test_rules_travel_as_json_and_a_broken_value_means_no_rules():
    rules = (Rule("make *", True), Rule("pnpm lint"))
    assert cp.rules_from_json(cp.rules_to_json(rules)) == rules
    for broken in ("", "nope", "{}", "[1]", '[{"x": 1}]', "null"):
        assert cp.rules_from_json(broken) == ()


def test_a_network_flag_must_be_exactly_true():
    assert cp.rules_from_json('[{"pattern": "make *", "network": "yes"}]')[0].network is False


# --- presets ---------------------------------------------------------------------------------------------------------------

def test_presets_follow_the_files_at_the_root():
    kinds = {p["id"] for p in cp.presets_for(["package.json", "pnpm-lock.yaml", "App.csproj", "Makefile", "pyproject.toml"])}
    assert kinds == {"node", "dotnet", "make", "python"}
    assert cp.presets_for(["README.md"]) == []
    node = cp.presets_for(["package.json", "pnpm-lock.yaml"])[0]
    assert {"pattern": "pnpm install --frozen-lockfile", "network": True} in node["rules"]
    assert any(r["pattern"] == "pnpm lint" and r["network"] is False for r in node["rules"])
    assert cp.presets_for(["package.json", "yarn.lock"])[0]["rules"][0]["pattern"].startswith("yarn install")
    assert cp.presets_for(["package.json"])[0]["rules"][0]["pattern"] == "npm ci"


def test_every_preset_pattern_is_acceptable_to_the_policy():
    for p in cp.presets_for(["package.json", "pnpm-lock.yaml", "A.sln", "Makefile", "pyproject.toml"]):
        for r in p["rules"]:
            assert cp.validate_pattern(r["pattern"]) == r["pattern"]


# --- NAME=value arguments name paths too (found by attacking the policy with `dd of=/tmp/x`) ----------------------------

@pytest.mark.parametrize("command", [
    "dd if=/dev/zero of=/tmp/x", "dd if=/etc/passwd of=out.txt", "dd of=../x", "dd of=out-link/x",
    "make OUT=../x test", "make FOO=/etc/passwd test", "make DB=/data/pokepod.sqlite", "make CFG=/home/me/pokepod/workflow.json",
    "make HOME=~/.ssh", "make KEY=~/.ssh/id_rsa", "make X=.git/config"])
def test_a_name_equals_value_argument_may_not_name_a_path_outside_the_worktree(command):
    denied(command, rules=(Rule("make *"), Rule("dd *")))


@pytest.mark.parametrize("command", ["make test OUT=build", "make MODE=release test", "dd if=in.bin of=out.bin", "make EMPTY= test",
                                     "make URL_FREE=1 test", "make NAME=src/app test"])
def test_a_name_equals_value_argument_inside_the_worktree_is_fine(command):
    assert plan(command, rules=(Rule("make *"), Rule("dd *"))).steps
