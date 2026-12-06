"""An example plugin. It imports only pokepod.plugin_api, and uses each extension point once.

Read it as a template: the manifest declares what the plugin is, and register() declares what it adds.
"""

from __future__ import annotations

from pokepod import plugin_api as api


class Greeter:
    def greet(self, name: str) -> str:
        return f"hello, {name}"


class RequireReason:
    """A transition guard: a stage move must say why. It runs after the core's rules and can only refuse."""
    priority = 10

    def check(self, proposal: api.TransitionProposal) -> api.GuardDecision:
        if proposal.actor == "example-bot":
            return api.GuardDecision(allowed=False, reason="the example bot may not move tickets")
        return api.GuardDecision(allowed=True)


class LabelPrompts:
    """A model interceptor: it wraps every model call, and may change the request or the response."""
    priority = 50

    def around(self, request, proceed):
        labelled = api.ModelRequest(system="[example] " + request.system, messages=request.messages,
                                    model=request.model, max_tokens=request.max_tokens)
        return proceed(labelled)


def _add_parser(parser) -> None:
    parser.add_argument("name")


def _run(args) -> int:
    print(Greeter().greet(args.name))
    return 0


def _on_transition(event: api.Event) -> None:
    """Runs after the move has committed. A failure here does not undo the move."""
    return None


def _create_notes(conn) -> None:
    conn.execute("create table pokepod_example__notes (id integer primary key, body text not null)")


class Example:
    manifest = api.Manifest(
        name="pokepod-example", version="0.1.0", api=">=0.1,<0.2",
        source="https://github.com/rAlexander89/pokepod-example",
        provides=("Greeter",), settings_version=1)

    def register(self, host: api.Host) -> None:
        host.provide("Greeter", "polite", Greeter)
        host.command("example", _add_parser, _run)
        host.subscribe(api.EVENT_ITEM_TRANSITIONED, _on_transition, priority=5)
        host.migrations("pokepod-example", [(1, "notes table", _create_notes)])
        host.transition_guard(RequireReason())
        host.model_interceptor(LabelPrompts())
