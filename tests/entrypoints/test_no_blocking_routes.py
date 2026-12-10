"""No page or button runs on the server's event loop. An `async def` handler there stops every other request while it works,
and the headless browser refuses to start in it (#152). Read what was posted with `Depends(posted_form)` and write a plain
`def`; only a handler that does nothing but wait or flip a flag belongs in the list below."""
import ast
import inspect
import threading
from pathlib import Path

from fastapi.routing import APIRoute

from pokepod.adapters.config import workspace as cfgmod
from pokepod.bootstrap import Container
from pokepod.entrypoints.web.app import create_app
from tests.builders import migrated

ON_THE_LOOP = {"/events",  # a stream: it waits, and looks in a worker thread
               "/webhooks/jira/{token}", "/webhooks/github/{token}", "/webhooks/github"}  # check a secret and wake the loop


def test_every_route_is_a_plain_function(tmp_path):
    path = tmp_path / "workflow.json"
    cfgmod.save(cfgmod.Config(), path)
    app = create_app(config_path=path, db_path=migrated(tmp_path), webhook_token="t")
    routes = [r for r in app.routes if isinstance(r, APIRoute)]
    blocking = sorted({r.path for r in routes if inspect.iscoroutinefunction(r.endpoint)} - ON_THE_LOOP)
    assert blocking == [], f"async handlers: {blocking}"


def test_no_plugin_adds_an_async_handler():
    """Read from the source, so a plugin that is not installed or not turned on here is covered too."""
    plugins = Path(__file__).resolve().parents[2] / "plugins"
    found = {(f.name, p.parent.name) for p in plugins.rglob("*.py") if "tests" not in p.parts
             for f in ast.walk(ast.parse(p.read_text())) if isinstance(f, ast.AsyncFunctionDef)}
    allowed = {("_posted", "pokepod_agents"), ("_posted", "pokepod_pr_review"), ("github_hook", "pokepod_github")}
    assert found == allowed, found ^ allowed


def test_settings_saved_at_the_same_moment_are_all_kept(tmp_path):
    path = tmp_path / "workflow.json"
    cfgmod.save(cfgmod.Config(), path)
    container = Container(migrated(tmp_path), path)
    changes = [lambda: container.set_stale_after(7), lambda: container.set_intake(True),
               lambda: container.set_work_checks(True, True)] * 15
    failed = []

    def run(change):
        try:
            change()
        except Exception as e:
            failed.append(e)
    threads = [threading.Thread(target=run, args=(c,)) for c in changes]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert failed == []
    kept = cfgmod.load(path).agents
    assert (kept.stale_after_hours, kept.intake, kept.qa_planner, kept.work_review) == (7, True, True, True)
    assert not list(tmp_path.glob("*.tmp"))
