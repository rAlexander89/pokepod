import shutil
import subprocess


def test_a_test_that_starts_claude_gets_the_stand_in():
    assert "pokepod-no-claude-" in shutil.which("claude")
    proc = subprocess.run(["claude", "-p", "hello"], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 97 and "may not start the real claude" in proc.stderr
