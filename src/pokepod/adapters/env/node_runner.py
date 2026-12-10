"""Run an app under the Node version the repo asks for, when a version manager has it.

The Node an app gets is the one on the PATH of whatever started Pokepod. A repo that asks for Node 22 (`.nvmrc`,
`.node-version`, `.tool-versions`, `volta.node`, `engines.node`) on a machine whose shell has Node 18 fails with errors that
look like anything but a version problem. When the machine's Node does not meet what the repo asks for, and fnm, Volta, mise,
asdf or nvm has that version, the start command is wrapped in the manager's own "run under this version" command, in a fixed
shape (`domain/workspace/node_version.run_under`). Nothing is installed and nothing is switched for the person: a version the
manager does not have is the prerequisite's fix ("Install it with `fnm install 22`"), never an action.
"""

from __future__ import annotations

from pathlib import Path

from pokepod.adapters.env.prereqs import Probe
from pokepod.domain.workspace import node_version


def _reader(repo: Path):
    base = repo.resolve()

    def read(rel: str) -> str:
        try:
            target = (base / rel).resolve()
            if base != target and base not in target.parents:
                return ""
            return target.read_text(encoding="utf-8", errors="replace")[:200_000]
        except OSError:
            return ""
    return read


def wrap(command: str, repo, root: str = "", *, probe=None) -> str:
    """The command to run: unchanged unless it is a Node program, the repo names a Node version, this machine's Node does not
    meet it, and a version manager has a version that does."""
    if not node_version.uses_node(command):
        return command
    repo = Path(str(repo))
    wanted = node_version.wanted(root.strip("/"), _reader(repo))
    if not wanted:
        return command
    probe = probe or Probe(str(repo), root.strip("/"))
    actual = node_version.parse_actual(probe.node_version())
    if actual is None or node_version.satisfies(actual, wanted["spec"]) is not False:
        return command  # it meets the version, or neither side can be told exactly
    plan = probe.node_plan(wanted["spec"], wanted["source"])
    if not plan or not plan["installed"]:
        return command  # the prerequisite says what to install; nothing is installed here
    return node_version.run_under(plan["manager"], plan["version"], command, plan.get("script", ""))
