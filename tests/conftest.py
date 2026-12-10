import pytest

from tests.builders import make_container, make_repo
from pokepod.adapters.persistence.sqlite.schema import connect, upgrade


@pytest.fixture(autouse=True)
def _never_touch_the_real_database(tmp_path, monkeypatch):
    """Every test runs in its own temp folder, with POKEPOD_DB pointing there. A default path such as ./pokepod.sqlite
    then resolves inside tmp_path, never to the user's database in the repository."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("POKEPOD_DB", str(tmp_path / "pokepod.sqlite"))
    for key in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN"):  # never the developer's real Jira
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("POKEPOD_JIRA_CREDENTIALS", str(tmp_path / "no-jira.env"))


@pytest.fixture(autouse=True)
def _started_apps_and_the_port_lock_stay_in_the_test(tmp_path, monkeypatch):
    """The record of started apps and the lock on fixed ports live in the temp folder. A test never reads the developer's
    own, so it can neither stop an app of theirs nor wait on their lock."""
    monkeypatch.setenv("POKEPOD_STARTED_DIR", str(tmp_path / "started"))
    monkeypatch.setenv("POKEPOD_APP_LOCK_DIR", str(tmp_path / "app-lock"))


@pytest.fixture(autouse=True)
def _the_environment_check_starts_no_process(monkeypatch):
    """`pokepod doctor` and the Apps page start the real gateway to see which names reach it. Tests of anything else get the
    answer "all arrived" instead of a process; the tests of the check itself use `Container.real_env_diagnostic`."""
    from pokepod.bootstrap import Container
    if "real_env_diagnostic" not in Container.__dict__:
        Container.real_env_diagnostic = Container.env_diagnostic
    monkeypatch.setattr(Container, "env_diagnostic", lambda self: [{"name": "PATH", "state": "arrived"}, {"name": "HOME", "state": "arrived"}])


class _EverythingIsThere:
    """The prerequisite checks of an app, answered with everything in place, so no test runs `aws` or `docker`."""
    def __init__(self, repo="", root=""):
        pass

    def profile(self):
        return "dev"

    def aws_session(self, profile):
        return "live"

    def docker_running(self):
        return True

    def containers_up(self):
        return {"postgres", "mysql", "redis", "mongo", "localstack", "dynamodb", "minio"}

    def env_names(self):
        class All(set):
            def __contains__(self, name):
                return True
        return All()


@pytest.fixture(autouse=True)
def _no_real_prerequisite_checks(monkeypatch):
    from pokepod.adapters.env import prereqs
    monkeypatch.setattr(prereqs, "Probe", _EverythingIsThere)


@pytest.fixture(autouse=True)
def _the_scout_never_runs_by_itself(monkeypatch):
    """The environment scout starts a background run on an upgrade or an attach, and a run starts apps. No test lets one begin
    unless it hands the desk its own spawn."""
    from pokepod.bootstrap import Container
    monkeypatch.setattr(Container, "_spawn_scout", lambda self, work: None)
    monkeypatch.setattr(Container, "scout_for_failure", lambda self, app: False)


@pytest.fixture
def conn(tmp_path):
    """A connection to a fresh board database, for tests of the SQLite adapters."""
    upgrade(tmp_path / "pokepod.sqlite")
    c = connect(tmp_path / "pokepod.sqlite")
    yield c
    c.close()


@pytest.fixture
def repo(tmp_path):
    """A git repository with one commit on main."""
    return make_repo(tmp_path / "internal")


@pytest.fixture
def container(tmp_path, repo):
    """A container over a fresh database, linked to `repo`, with no outside access faked."""
    return make_container(tmp_path, repo=repo)


# --- the use cases and adapters over `conn`, for tests that exercise them against SQLite ---------------

from tests.builders import clock  # noqa: E402
from pokepod.adapters.persistence.sqlite.board import SqliteBoardUnitOfWork  # noqa: E402
from pokepod.adapters.persistence.sqlite.board_queries import SqliteBoardQueries  # noqa: E402
from pokepod.adapters.persistence.sqlite.board_sync import SqliteBoardSync  # noqa: E402
from pokepod.application.board.tickets import TicketCommands  # noqa: E402
from pokepod.application.tracker.outbox import OutboxService  # noqa: E402
from pokepod.bootstrap import Session, build_event_bus  # noqa: E402


@pytest.fixture
def tickets(conn):
    return TicketCommands(lambda: SqliteBoardUnitOfWork(conn), clock, build_event_bus())


@pytest.fixture
def queries(conn):
    return SqliteBoardQueries(conn)


@pytest.fixture
def board_sync(conn):
    return SqliteBoardSync(conn)


@pytest.fixture
def outbox_service(conn):
    return OutboxService(lambda: SqliteBoardUnitOfWork(conn), clock, build_event_bus())


@pytest.fixture
def session(container, conn):
    """The container's use cases over the test's own connection."""
    return Session(container, conn)


@pytest.fixture
def settings(container):
    return container.settings()


@pytest.fixture(autouse=True)
def _claude_code_and_the_command_spelling_stay_out_of_other_tests(monkeypatch):
    """No test asks the real `claude` whether it is installed or signed in (a machine with it would turn access on by
    itself), and every test sees commands as the code wrote them. The tests of both turn them on: `claude_probe` is
    replaced with their own answer, and `pokepod_entry` with an entry."""
    from pokepod.bootstrap import Container
    from pokepod.domain.workspace.commands import Entry
    from pokepod.entrypoints import cli
    monkeypatch.setattr(Container, "claude_probe", lambda self: (False, False))
    monkeypatch.setattr(Container, "pokepod_entry", lambda self: Entry())
    monkeypatch.setattr(cli, "_spell_entry", lambda: Entry())
    monkeypatch.delenv("POKEPOD_DISALLOW_CLAUDE_CODE", raising=False)
