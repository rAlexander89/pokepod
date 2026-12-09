"""The app a project starts for QA did not come up. Carries what the person needs to fix it. Pure."""

from __future__ import annotations


class AppStartFailure(RuntimeError):
    """`state` is "exited", "asking" (it wanted an answer), "silent" (running, no output) or "slow"."""

    def __init__(self, message: str, *, command: str, state: str, exit_code: int | None, tail: str):
        super().__init__(message)
        self.command, self.state, self.exit_code, self.tail = command, state, exit_code, tail


SUMMARIES = {"asking": "The app's start command is asking a question, so it could not start.",
             "exited": "The app's start command exited, so QA could not open the app.",
             "silent": "The app's start command ran but printed nothing and never listened.",
             "slow": "The app's start command ran but never answered in time."}
ASK = "Set the app command and URL for this repo"
