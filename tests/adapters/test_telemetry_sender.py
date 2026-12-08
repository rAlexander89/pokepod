"""The token and the record travel over the wire as the server expects."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from pokepod.adapters.system.telemetry import fetch_token, post_json, register
from pokepod.domain.execution.prediction import TelemetryRejected


@pytest.fixture
def server():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.path, self.headers.get("X-Pokepod-Instance"), self.headers.get("X-Pokepod-Token"), json.loads(body)))
            if self.path.endswith("/instance"):
                answer, code = json.dumps({"instance": "i" * 64}).encode(), 200
            elif self.path.endswith("/token") and self.headers.get("X-Pokepod-Instance") != "i" * 64:
                answer, code = b"", 400
            elif self.path.endswith("/token"):
                answer, code = json.dumps({"token": "a" * 64}).encode(), 200
            else:
                answer, code = b"", 204 if self.headers.get("X-Pokepod-Token") else 400
            self.send_response(code)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}/v1/telemetry", seen
    httpd.shutdown()


def test_the_id_and_token_are_fetched_beside_the_endpoint_and_sent_in_headers(server):
    endpoint, seen = server
    instance = register(endpoint)
    token = fetch_token(endpoint, instance)
    post_json(endpoint, {"schema": 1}, token, instance)
    assert seen == [("/v1/telemetry/instance", None, None, {}), ("/v1/telemetry/token", "i" * 64, None, {}),
                    ("/v1/telemetry", "i" * 64, "a" * 64, {"schema": 1})]
    with pytest.raises(TelemetryRejected):
        post_json(endpoint, {"schema": 1})
    with pytest.raises(TelemetryRejected):
        fetch_token(endpoint, "unknown")


def test_a_token_is_never_asked_for_over_plain_http_from_elsewhere():
    with pytest.raises(ValueError):
        register("http://example.com/v1/telemetry")
