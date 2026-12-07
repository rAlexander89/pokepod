# Threat model: `run_command`, the scoped shell for agents

`run_command(command)` is the one way an agent runs a command. It is off by default, per role, and only dev, performance
and QA can have it. The decisions live in code the model cannot edit: `src/pokepod/domain/execution/command_policy.py`
(pure: parse and decide) and `src/pokepod/adapters/runner/shell.py` (run, nothing decided).

## What we protect

1. The org: nothing is pushed, merged or opened except by the dispatch service when a person presses a button.
2. Credentials: the person's `GH_TOKEN`, SSH keys and agent, cloud credentials, Jira token, the runner secret.
3. The person's machine and the real checkout: files outside the ticket's worktree, other tickets' worktrees, the shared
   `.git` (objects, refs, config, hooks), the board database and `workflow.json`.
4. The machine's availability: runaway processes and output.
5. The audit trail: nothing runs that is not on the ticket.

## Who attacks

The agent, whether it is wrong, confused, or steered by text it read (a ticket description, a comment, a file in the repo,
a package's output). The model's own good behaviour is never part of a defence: every denial below is enforced in code.
Out of scope: a person who edits `workflow.json` or the code; a local user who is already the person.

## Trust boundary

The gateway process starts with `POKEPOD_ROLE`, `POKEPOD_KEY`, `POKEPOD_WORKTREE`, `POKEPOD_TOOLS` and `POKEPOD_COMMANDS`
(the role's allowlist) written by the core into the run's MCP config, outside the worktree. The agent sends only the command
string. It cannot change its role, its ticket, its worktree or its allowlist per call, and `run_command` takes no other
argument. The allowlist is read from `workflow.json` by the core, not by anything the agent can influence.

## Threats and what stops each one

| Threat | Stopped by | Tested in |
|---|---|---|
| Use it with no permission | No entry for the role means every command is refused with how to enable it. A broken value in the environment means no entries. | `test_with_no_entries...`, `test_a_broken_policy_value...` |
| A role that must not have a shell uses it | The role check in the policy (dev, performance, qa only), in the config setter, in `Settings.commands_for`, and in the claude-code profiles. A hand-edited config does not change it. | `test_a_role_that_may_not_have_a_shell...` |
| Push, change a remote, rewrite history, delete branches, leave the ticket's branch | Always-denied git subcommands (push, remote, config, fetch, pull, worktree, filter-branch, clone, ls-remote, submodule, update-ref, symbolic-ref, reflog, gc, prune); branch only lists; checkout and switch only to `pp-<KEY>`; any other git command that is not read-only is refused; global options that redirect git (`-c`, `-C`, `--git-dir`, `--work-tree`) are refused; options that write a file, run a program or read outside the repo (`--output`, `-O`, `--ext-diff`, `--no-index`) are refused. Allowlisting `git *` changes none of it. | `GIT_NEVER` in the policy tests |
| Reach the network by hand | `curl wget ssh scp sftp nc ncat netcat telnet ftp rsync socat` are refused anywhere in the command. A URL argument needs a `[network]` entry. On macOS the child runs under `sandbox-exec` with the network denied unless the entry says otherwise. Git inside a command gets `GIT_SSH_COMMAND=/usr/bin/false`, no askpass, no prompt, no system or global config. | policy tests; `test_the_network_is_off...` |
| Elevate | `sudo doas su chown chgrp` anywhere, `chmod -R` | policy tests |
| Run something else through an allowed program, or dump the environment | The program may not be a shell or wrapper (`sh bash zsh env printenv xargs nohup exec eval time timeout docker aws gh ...`); `VAR=x cmd` is refused; there is no shell, so nothing expands. | policy tests |
| Chain commands, redirect, substitute | The command is split with `shlex`; an operator that is not `&&` (`; | & > < ( )`), a newline, a backtick or any `$` is refused. `&&` is run as separate commands in order, each judged alone, stopping at the first failure. The allowlist is matched on argv tokens, never on the raw string. | policy tests, gateway tests |
| Leave the worktree with `..`, an absolute path, `~`, or an option value (`--out=../x`, `-I/etc`) | Every argument, and every option value, is resolved; a path outside the worktree is refused. The working directory is always the worktree: there is no `cd`. | policy and gateway tests |
| Leave the worktree with a symlink | Every argument is resolved with `realpath` (including bare words, since any word might name a file); a result outside the worktree is refused. A `..` after a symlink is resolved by the OS rules, not tidied away first. | `test_a_symlink_out_of_the_worktree...` |
| Read `~/.ssh`, `~/.aws`, `~/.config/gh`, `~/.gnupg`, the board database, `workflow.json` | Named in an argument: refused with a specific message. Inside a program that is allowed: on macOS the child cannot read those directories or the database and config at all (sandbox). The child's `HOME` is a private directory, not the person's. | policy tests, `test_a_command_cannot_read_the_real_homes_secrets...` |
| Tamper with the shared `.git` | Any argument that names a `.git` path is refused; on macOS the child cannot write outside the worktree, its private home and the temp directories. | policy tests |
| Steal credentials from the environment | The environment is built from nothing: `PATH` (the machine's directories, never one inside the worktree), `HOME`, `TMPDIR`, locale, `CI`, `TERM`, `NO_COLOR` and the git guards. Nothing is inherited, so no `GH_TOKEN`, `SSH_AUTH_SOCK`, cloud keys, `POKEPOD_*`. | `test_the_environment_is_scrubbed` |
| Shadow a program with a planted file | A bare program name is looked up on the sanitised `PATH`, never in the worktree; the worktree is only reached with an explicit `./script` that the allowlist names. | `test_a_program_in_the_worktree...` |
| Hang, fork-bomb or leave a process behind | A per-command timeout (default 600 s, `agents.command_timeout`) kills the whole process group, and the group is killed again after every command so nothing stays running. | `test_a_timeout_kills...` |
| Flood the output | The agent gets the last 8000 characters; a command that prints more than 16 MiB is killed. | `test_output_is_capped...` |
| Hide what was run | Every call and every denial is a ticket note (kind `command`: the command, exit code or timeout, duration, or `denied: why`). Commands longer than 300 characters are cut in the note. | `test_every_call_and_every_denial...` |
| A pattern that looks like permission and is not | A pattern an always-denied rule would refuse cannot be saved; it is refused with why. | settings tests |

## What this does NOT stop (read before you allow a command)

- **An allowed program runs files the agent can write.** `make *` runs the Makefile, `pnpm lint` runs a script from
  `package.json`, `dotnet build` runs MSBuild targets, `python -m pytest` runs test files. They run with the scrubbed
  environment, in the worktree, with a time limit; on macOS also inside the sandbox. On a machine without `sandbox-exec`
  (Linux), nothing stops such a script from opening a socket, reading `~/.ssh` by its absolute path, or writing outside the
  worktree: only the command line is policed, and the result says `network: not enforced`. Allow only commands you would
  run on code you have not read, or run pokepod where the operating system limits a child.
- **Pokepod does not stop an allowed command from deleting or rewriting files in the worktree.** That is what a worktree is
  for; `commit`, `reword_commit` and `squash_branch` still go through their own guards, and a person reads the diff.
- **Time of check, time of use.** Paths are resolved before the command starts. A command that creates a symlink and then
  follows it inside one run (a script) is not seen by the policy; the macOS sandbox is what covers it.
- **`[network]` is all or nothing for that command.** It does not limit hosts.
- **`HOME` is private to the ticket and persists between its calls** (`<runs dir>/home/<KEY>`), so a package cache survives
  a restore. Anything an allowed command writes there is the next command's input.
- **Sandbox-exec is deprecated by Apple** but present on current macOS; if it goes away the shell still runs and says so.
- **Quoted operators are refused too**, for example `grep ';' file`, and any `$` (so `grep 'x$'`). The policy prefers a false
  refusal to reading quoting differently from the process.

## Changing the policy

Add to the always-denied lists in `command_policy.py` and add the case to `tests/domain/test_command_policy.py` first. Removing
an entry from them needs a threat-model change in the same pull request.
