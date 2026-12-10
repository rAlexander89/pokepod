"""The app a project starts for QA did not come up. Carries what the person needs to fix it. Pure."""

from __future__ import annotations


class AppStartFailure(RuntimeError):
    """`state` is "exited", "asking" (it wanted an answer), "silent" (running, no output), "slow" (running, never listened),
    "reported" (running, and its log holds a real error), "other_port" (it listens, but not where it was told) or "install"
    (the install before the start failed) or "build" (a build the app needs first failed)."""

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
             "install": "Installing the repo's dependencies failed, so the app could not start.",
             "build": "A build the app needs before it starts failed, so the app could not start."}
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


class AppSessionNeeded(ValueError):
    """QA cannot sign in to the app by itself: it needs a session the person makes once in a real browser (single sign-on, a
    second factor, a token it cannot carry), or the one it has is missing or expired. Says exactly what to do; never holds a
    value. `why` is one of: missing, expired, sso, mfa, token_only."""

    WORDS = {
        "missing": "QA has no signed-in session for the {app} app.",
        "expired": "The saved sign-in session for the {app} app has expired.",
        "sso": "The {app} app signs in through another site ({host}), which only you can sign in to.",
        "mfa": "The {app} app asks for a second factor after the password, and Pokepod never enters a code.",
        "token_only": "The {app} app answers a sign-in with a token and no session cookie, which QA cannot carry yet.",
    }

    def __init__(self, app: str, why: str, host: str = ""):
        self.app, self.why, self.host = app, why, host
        super().__init__(self.summary + " " + self.fix)

    @property
    def summary(self) -> str:
        return self.WORDS.get(self.why, self.WORDS["missing"]).format(app=self.app, host=self.host or "the identity provider")

    @property
    def fix(self) -> str:
        return (f"Run `pokepod app signin {self.app}` in a terminal, sign in in the window that opens (your SSO and second factor "
                "work there; Pokepod never types your password or a code), then press Enter. Or give QA a test account that "
                "needs neither: set the names of its email and password variables on the Apps page.")


class AppsNotSetUp(RuntimeError):
    """The repo holds several apps and the person has set up none. Starting one would be a guess, so nothing starts."""

    def __init__(self, view: dict):
        super().__init__(view["reason"])
        self.view = view


class AppBusy(RuntimeError):
    """An app with a fixed address is in use by another run, and the wait for it ran out. Says who holds it and for how
    long, and where this run stood in the line, so it is not reported as a failed start."""

    def __init__(self, holder: dict | None, waited: float, position: int, waiting: int):
        self.holder, self.waited, self.position, self.waiting = holder, waited, position, waiting
        super().__init__(busy_words(holder, waited, position))


def _span(seconds: float) -> str:
    seconds = int(max(0, seconds))
    return f"{seconds // 60} min" if seconds >= 120 else f"{seconds} s"


def busy_words(holder: dict | None, waited: float, position: int, now: float = 0.0) -> str:
    who = f"{holder['who']}" if holder and holder.get("who") else "another run"
    held = f" for {_span(holder['for'])}" if holder and holder.get("for") is not None else ""
    line = f" This run is number {position} in the line." if position else ""
    return (f"The app starts on fixed ports that {who} is using{held}. This run waited {_span(waited)} and did not get them."
            f"{line} Nothing is wrong with the app; try again when that run finishes.")
