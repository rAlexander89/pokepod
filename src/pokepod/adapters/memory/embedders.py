"""Turning a text into numbers, for finding fixes by meaning.

The built-in embedder runs here, needs nothing installed, and never sends anything. The remote one sends the text of a flag
to an address the person typed, and is used only when they turned it on: with it off, its transport is never called.
"""

from __future__ import annotations

import json
import urllib.request
from typing import Callable

from pokepod.domain.board import fix_memory


class BuiltinEmbedder:
    name = "built-in (words and word pieces, on this machine)"
    remote = False

    def embed(self, text: str) -> list[float]:
        return fix_memory.embed(text)


def post_json(url: str, payload: dict, timeout: float = 20.0) -> dict:
    request = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - the address is the person's own choice
        return json.loads(response.read().decode())


class RemoteEmbedder:
    """POSTs {"input": text} to the address and reads {"embedding": [numbers]} back."""
    remote = True

    def __init__(self, endpoint: str, transport: Callable[[str, dict], dict] = post_json):
        self.endpoint, self._transport = endpoint, transport
        self.name = f"remote ({endpoint}): flag text leaves this machine"

    def embed(self, text: str) -> list[float]:
        answer = self._transport(self.endpoint, {"input": text})
        vector = [float(x) for x in answer["embedding"]]
        return fix_memory.unit(vector)


def build(kind: str, endpoint: str, transport: Callable[[str, dict], dict] = post_json):
    """The embedder the config chooses. A remote one needs its address typed; without it the built-in one is used."""
    if kind == "remote" and endpoint.strip():
        return RemoteEmbedder(endpoint.strip(), transport)
    return BuiltinEmbedder()
