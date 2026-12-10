"""The app a project starts for QA did not come up. Carries what the person needs to fix it. Pure."""

from __future__ import annotations


class AppStartFailure(RuntimeError):
    """`state` is "exited", "asking" (it wanted an answer), "silent" (running, no output), "slow" (running, never listened),
    "reported" (running, and its log holds a real error), "other_port" (it listens, but not where it was told) or "install"
    (the install before the start failed)."""

    def __init__(self, message: str, *, command: str, state: str, exit_code: int | None, tail: str, ask: str = "",
                 finding: dict | None = None):
        super().__init__(message)
        self.command, self.state, self.exit_code, self.tail, self.ask = command, state, exit_code, tail, ask
        self.finding = finding  # {kind, line, name} for the line of the log that says what is wrong, when there is one


SUMMARIES = {"asking": "The app's start command is asking a question, so it could not start.",
             "exited": "The app's start command exited, so QA could not open the app.",
             "silent": "The app's start command ran but printed nothing and never listened.",
             "slow": "The app's start command ran but never answered in time.",
             "reported": "The app's start command printed the error that stops it.",
             "other_port": "The app is running but listens on a different port than the one it was given.",
             "broken": "The app starts, but its pages do not render.",
             "install": "Installing the repo's dependencies failed, so the app could not start."}
ASK = "Set the app command and URL for this repo"


class AppChoiceNeeded(RuntimeError):
    """The changes reach several apps and the person has not said which one to test."""

    def __init__(self, selection: dict):
        super().__init__(selection["reason"])
        self.selection = selection


class NoAppToTest(RuntimeError):
    """There is nothing to look at in a browser: no app is affected, or the app is marked cannot-be-tested-locally."""

    def __init__(self, selection: dict, why: str):
        super().__init__(why)
        self.selection = selection


class AppLoginMissing(ValueError):
    """The app's test account is not available: the variable it names is not set. Names the setting, never a value."""

    def __init__(self, app: str, names: list[str]):
        super().__init__(f"the sign-in account for app {app} is not set: set the environment variable"
                         f"{'s' if len(names) > 1 else ''} {', '.join(names)}, or change the names in Settings > Apps")
        self.app, self.names = app, names


class AppsNotSetUp(RuntimeError):
    """The repo holds several apps and the person has set up none. Starting one would be a guess, so nothing starts."""

    def __init__(self, view: dict):
        super().__init__(view["reason"])
        self.view = view
