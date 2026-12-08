"""No test may start the real `claude`: it spends the developer's tokens.

A stand-in is put first on PATH for the whole run, before any app or background thread starts, so subprocesses and
loops that outlive their test get it too. It only fails.
"""

import os
import tempfile
from pathlib import Path

_BIN = Path(tempfile.mkdtemp(prefix="pokepod-no-claude-"))
(_BIN / "claude").write_text("#!/bin/sh\necho 'tests may not start the real claude' >&2\nexit 97\n")
(_BIN / "claude").chmod(0o755)
os.environ["PATH"] = f"{_BIN}{os.pathsep}{os.environ.get('PATH', '')}"
