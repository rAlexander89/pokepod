"""What a plugin is given when it loads. A plugin declares what it adds, through the host, and nothing else."""

from __future__ import annotations

from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable

from .hooks import ModelInterceptor, TransitionGuard
from .manifest import Manifest
from .records import ModelRequest, ModelResponse, SettingField  # noqa: F401  (named in signatures)


class Host(Protocol):
    """The registration surface. One host is handed to one plugin; registrations are recorded under its name."""

    def provide(self, port: str, name: str, factory: Callable[[], Any]) -> None:
        """Offer an implementation of a port under a name. Config picks which name serves the port."""
        ...

    def command(self, name: str, add_parser: Callable[[Any], None], run: Callable[[Any], int]) -> None:
        """Add `pokepod <name>`. `add_parser` receives the subparser; `run` receives the parsed arguments."""
        ...

    def subscribe(self, event_name: str, handler: Callable[[Any], None], priority: int = 0) -> None:
        """React to an event after it commits. Lower priority runs first; ties break by plugin name."""
        ...

    def migrations(self, namespace: str, steps: Sequence[tuple[int, str, Callable[[Any], None]]]) -> None:
        """Numbered steps for this plugin's own tables: (version, name, apply)."""
        ...

    def route(self, path: str, handler: Callable[..., Any], methods: Sequence[str] = ("GET",)) -> None:
        """Serve a path from the web app. The path must not be one the core already serves."""
        ...

    def screen(self, path: str, handler: Callable[..., Any], tab: str,
               badge: Callable[[], int] | None = None) -> None:
        """A page of its own, with a tab in the navigation. The handler returns the page's HTML. `badge` counts what
        waits for the person there: the tab shows the number when it is above zero."""
        ...

    def store(self) -> Any:
        """A database connection that can reach only this plugin's tables. The engine enforces it."""
        ...

    def settings_box(self, id: str, title: str, fields: Sequence["SettingField"],
                     save: Callable[[Mapping[str, str]], str | None], *,
                     values: Callable[[], Mapping[str, str]] | None = None,
                     status: Callable[[], str] | None = None, help: str = "") -> None:
        """A box on the Settings page, for the values this plugin uses. `fields` are its inputs. `save` receives the
        values the user entered, by field name, and returns a short message to show or raises ContractError to refuse
        them; it must not put a secret in either. `values` gives the current value of each non-secret field, and
        `status` a one-line state such as "Connected". A secret is never read back to the page."""
        ...

    def notify(self, kind: str, message: str, action: str = "", href: str = "", link_text: str = "") -> None:
        """Raise a notice to the user. kind is "error", "warning", or "info". The message is recorded with its kind and
        the plugin that raised it, and shown on the Notifications page until it is acknowledged. `href` is a page of this
        app (starting with /) the notice opens, with `link_text` on its button."""
        ...

    def run_command_grants(self) -> Mapping[str, Sequence[Mapping[str, Any]]]:
        """Read only: for each role that can have the run_command tool (dev, performance, qa), the command patterns a person
        allowed it, as {"pattern": str, "network": bool}. An empty list means the tool is off for that role. Edited in
        the core's Settings page, never from a plugin."""
        ...

    def repos(self) -> Sequence[Mapping[str, str]]:
        """Read only: the repos the user linked, as {"name", "remote" (organization/name), "forge"}."""
        ...

    def paused(self) -> bool:
        """Whether the user paused work. Start nothing while it is true."""
        ...

    def poller(self, id: str, label: str, run: Callable[[], "str | None"], *, minutes: Callable[[], int],
               set_minutes: Callable[[int], None], enabled: Callable[[], bool], set_enabled: Callable[[bool], None]) -> None:
        """Something to check in the background, on the core's scheduler instead of a timer of the plugin's own. `run`
        returns what it found in a few words and raises when it could not look. The person sees it under Settings,
        Polling, and changes its minutes and on/off there, through the functions given."""
        ...

    def can_complete(self) -> bool:
        """Whether `complete` would be answered now: the person allows Claude Code and work is not paused."""
        ...

    def complete(self, agent: str, request: "ModelRequest") -> "ModelResponse":
        """One completion through Claude Code, with no tools. The engine refuses it (ContractError) while Claude Code
        access is off or work is paused, and records its tokens under `agent`."""
        ...

    def wake(self) -> None:
        """Ask the auto loop to check now, rather than at its next scheduled pass. A webhook uses this."""
        ...

    def cycle_step(self, step: Callable[[], None], priority: int = 0) -> None:
        """Run on each pass of the auto loop, after the core's own work. A step that raises is logged; the loop goes on."""
        ...

    def transition_guard(self, guard: "TransitionGuard") -> None:
        """Add a guard to `transition.guard`: it may refuse a stage move after the core's own rules pass."""
        ...

    def model_interceptor(self, interceptor: "ModelInterceptor") -> None:
        """Add an interceptor to `model.around`: it wraps every model call."""
        ...


@runtime_checkable
class Plugin(Protocol):
    """A plugin's entry point resolves to an object with this shape."""
    manifest: Manifest

    def register(self, host: Host) -> None: ...


Settings = Mapping[str, Any]
