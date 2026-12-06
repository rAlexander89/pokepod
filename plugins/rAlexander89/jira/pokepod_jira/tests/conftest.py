import pytest


@pytest.fixture(autouse=True)
def no_real_jira_credentials(monkeypatch, tmp_path):
    """A test never reads the developer's saved Jira credentials, so nothing here can reach a real Jira."""
    for key in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("POKEPOD_JIRA_CREDENTIALS", str(tmp_path / "no-jira.env"))
