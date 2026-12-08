"""A tiny git repo with a web app in it, for the browser check: `main` is quiet, the branch can break things."""

import sys
from pathlib import Path

from tests.builders import git

SERVER = '''import http.server, logging, sys
from pathlib import Path

HERE = Path(__file__).parent


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/data" and (HERE / "broken").exists():
            try:
                raise RuntimeError("database exploded password=hunter2hunter2")
            except Exception:
                logging.exception("request failed Authorization: Bearer FAKESECRET1234567890")
            return self.send(500, "no")
        if path == "/api/data":
            return self.send(200, "{}")
        file = HERE / ("index.html" if path == "/" else path.lstrip("/"))
        if file.is_file():
            return self.send(200, file.read_text(), cookie=True)
        self.send(404, "not found")

    def send(self, status, body, cookie=False):
        self.send_response(status)
        self.send_header("Content-Type", "text/html")
        if cookie:
            self.send_header("Set-Cookie", "sid=COOKIEVALUE-abcdef123456")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *a):
        pass


http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
'''

PAGE = """<!doctype html><html><head><meta name="viewport" content="width=device-width"><link rel="icon" href="data:,">
<style>body{{font:16px sans-serif;margin:24px;background:#fff}} .box{{width:240px;height:{height}px;background:{colour};border-radius:12px}}
#dialog{{display:none}} #dialog.open{{display:block;padding:12px;border:2px solid #333}}</style></head>
<body><h1>{title}</h1><div class="box"></div><p><button id="open" onclick="document.getElementById('dialog').classList.add('open')">Open</button></p>
<div id="dialog">The dialog</div>{extra}<script>fetch('/api/data'){script}</script></body></html>
"""

CLEAN = {"title": "Listings", "colour": "#2f6b4d", "height": 120, "extra": "", "script": ""}
BROKEN = {**CLEAN, "colour": "#7c68ad", "height": 360, "extra": '<img src="/nope.png" alt="">',
          "script": ";console.error('price missing token=FAKESECRET1234567890 cookie ' + document.cookie);"
                    "setTimeout(function(){ throw new Error('cannot read price') }, 0)"}


def command() -> str:
    return f"{sys.executable} server.py {{port}}"


def make(path: Path, branch: dict | None = None, *, broken_api: bool = False, key: str = "ABC-1") -> Path:
    """A repo checked out on pp-<key>, one commit ahead of main."""
    path.mkdir(parents=True)
    git(["init", "-q", "-b", "main"], path)
    (path / "server.py").write_text(SERVER)
    (path / "index.html").write_text(PAGE.format(**CLEAN))
    git(["add", "-A"], path)
    git(["commit", "-q", "-m", "base"], path)
    git(["checkout", "-q", "-b", f"pp-{key}"], path)
    (path / "index.html").write_text(PAGE.format(**(branch or CLEAN)))
    (path / "notes.txt").write_text("a back-end change\n")
    if broken_api:
        (path / "broken").write_text("1")
    git(["add", "-A"], path)
    git(["commit", "-q", "-m", f"{key}: change"], path)
    return path
