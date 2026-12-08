"""The handoffs at the end of the line: QA's approval, and what an agent reads of a long ticket."""
import re

from pokepod.adapters.plugins.discovery import load_installed
from pokepod.application.execution.gateway import RunTools


def test_the_seeded_qa_prompt_names_no_particular_product():
    from pathlib import Path
    seed = (Path(__file__).resolve().parents[2] / "plugins/rAlexander89/agents/pokepod_agents/seeds/qa.md").read_text()
    assert not re.search(r"listing|deal calculator|dynamo|/search", seed, re.I)
    assert "write regression tests" not in seed.lower()


def test_a_long_history_keeps_the_newest_entries():
    events = [{"n": i} for i in range(40)]

    class Queries:
        def ticket_detail(self, key):
            return {"events": list(events), "comments": list(events)}

    tools = RunTools.__new__(RunTools)
    tools._queries, tools.key = Queries(), "ABC-1"
    out = tools.get_ticket()
    assert [e["n"] for e in out["events"]] == [e["n"] for e in out["comments"]] == list(range(28, 40))
    assert out["events_omitted"] == 28
