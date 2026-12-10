"""Everything the plugins have registered. One Registry for the process; each plugin gets its own Host onto it."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from pokepod.application.ports.notifications import local_path


class RegistrationError(Exception):
    """A plugin registered something that clashes with what is already there."""


@dataclass(frozen=True)
class Subscription:
    event_name: str
    handler: Callable[[Any], None]
    priority: int
    plugin: str


@dataclass(frozen=True)
class MigrationSet:
    namespace: str
    plugin: str
    steps: tuple[tuple[int, str, Callable[[Any], None]], ...]


@dataclass(frozen=True)
class Hook:
    """A guard or interceptor, with the plugin that added it. Runs by priority, then plugin name."""
    priority: int
    plugin: str
    item: Any


@dataclass(frozen=True)
class Route:
    path: str
    handler: Callable[..., Any]
    methods: tuple[str, ...]
    plugin: str


@dataclass(frozen=True)
class Screen:
    path: str
    handler: Callable[..., Any]
    tab: str
    plugin: str
    badge: Callable[[], int] | None = None


@dataclass(frozen=True)
class SettingsBox:
    """A plugin's box on the Settings page."""
    plugin: str
    id: str
    title: str
    fields: tuple[Any, ...]  # SettingField
    save: Callable[[Any], "str | None"]
    values: Callable[[], Any] | None
    status: Callable[[], str] | None
    help: str

    @property
    def key(self) -> str:
        return f"{self.plugin}#{self.id}"


@dataclass
class Registry:
    providers: dict[str, dict[str, tuple[str, Callable[[], Any]]]] = field(default_factory=dict)  # port -> name -> (plugin, factory)
    commands: dict[str, tuple[str, Callable[[Any], None], Callable[[Any], int]]] = field(default_factory=dict)
    subscriptions: list[Subscription] = field(default_factory=list)
    migrations: list[MigrationSet] = field(default_factory=list)
    guards: list[Hook] = field(default_factory=list)
    interceptors: list[Hook] = field(default_factory=list)
    routes: list[Route] = field(default_factory=list)
    cycle_steps: list[Hook] = field(default_factory=list)
    wake_handler: Callable[[], None] = lambda: None  # set by the web app to the auto loop's signal
    notifier: Callable[..., None] = lambda kind, source, message, action="": None  # set by the composition root
    command_reader: Callable[[], dict] = lambda: {}  # role -> the run_command patterns a person allowed; set by the composition root
    repo_reader: Callable[[], list] = lambda: []  # the linked repos; set by the composition root
    pause_reader: Callable[[], bool] = lambda: True  # set by the composition root; until then nothing starts
    pollers: list[dict] = field(default_factory=list)  # what each plugin asked the scheduler to run
    completer: Callable[[str, Any], Any] | None = None  # set by the composition root: one completion, no tools
    model_ready: Callable[[], bool] = lambda: False  # set by the composition root: would a completion be answered
    screens: list[Screen] = field(default_factory=list)
    settings_boxes: list[SettingsBox] = field(default_factory=list)
    store_factory: Callable[[str], Any] | None = None  # set by the composition root: opens a store for a plugin

    def cycle_step_functions(self) -> list[Callable[[], None]]:
        return [h.item for h in sorted(self.cycle_steps, key=lambda h: (h.priority, h.plugin))]

    def transition_guards(self) -> list[Any]:
        return [h.item for h in sorted(self.guards, key=lambda h: (h.priority, h.plugin))]

    def model_interceptors(self) -> list[Any]:
        return [h.item for h in sorted(self.interceptors, key=lambda h: (h.priority, h.plugin))]

    def provider(self, port: str, name: str | None = None) -> Callable[[], Any]:
        """The factory for a port. With no name, the port must have exactly one provider."""
        offered = self.providers.get(port, {})
        if name is None:
            if len(offered) != 1:
                raise RegistrationError(f"{port} has {len(offered)} providers ({', '.join(offered) or 'none'}); "
                                        "choose one in the config")
            (name,) = offered
        if name not in offered:
            raise RegistrationError(f"no provider {name!r} for {port}")
        return offered[name][1]

    def subscribers(self, event_name: str) -> list[Subscription]:
        """Handlers for an event, in the order they run: priority first, then plugin name."""
        matching = [s for s in self.subscriptions if s.event_name == event_name]
        return sorted(matching, key=lambda s: (s.priority, s.plugin))


class PluginHost:
    """The Host one plugin is given. Everything it registers is attributed to it."""

    def __init__(self, plugin: str, registry: Registry):
        self._plugin = plugin
        self._registry = registry

    def provide(self, port: str, name: str, factory: Callable[[], Any]) -> None:
        offered = self._registry.providers.setdefault(port, {})
        if name in offered:
            owner = offered[name][0]
            raise RegistrationError(f"{self._plugin} cannot provide {port}/{name}: {owner} already does")
        offered[name] = (self._plugin, factory)

    def command(self, name: str, add_parser: Callable[[Any], None], run: Callable[[Any], int]) -> None:
        if name in self._registry.commands:
            owner = self._registry.commands[name][0]
            raise RegistrationError(f"{self._plugin} cannot add command {name!r}: {owner} already has it")
        self._registry.commands[name] = (self._plugin, add_parser, run)

    def subscribe(self, event_name: str, handler: Callable[[Any], None], priority: int = 0) -> None:
        self._registry.subscriptions.append(Subscription(event_name, handler, priority, self._plugin))

    def route(self, path: str, handler: Callable[..., Any], methods: Sequence[str] = ("GET",)) -> None:
        if not path.startswith("/"):
            raise RegistrationError(f"{self._plugin}: a route path starts with /, got {path!r}")
        if any(r.path == path and set(r.methods) & set(methods) for r in self._registry.routes):
            owner = next(r.plugin for r in self._registry.routes if r.path == path)
            raise RegistrationError(f"{self._plugin} cannot serve {path}: {owner} already does")
        self._registry.routes.append(Route(path, handler, tuple(methods), self._plugin))

    def cycle_step(self, step: Callable[[], None], priority: int = 0) -> None:
        self._registry.cycle_steps.append(Hook(int(priority), self._plugin, step))

    def poller(self, id: str, label: str, run: Callable[[], Any], *, minutes, set_minutes, enabled, set_enabled) -> None:
        self._registry.pollers.append({"name": f"{self._plugin}#{id}", "label": label, "run": run, "minutes": minutes,
                                       "set_minutes": set_minutes, "enabled": enabled, "set_enabled": set_enabled})

    def repos(self) -> list[dict]:
        return [dict(r) for r in self._registry.repo_reader()]

    def paused(self) -> bool:
        return self._registry.pause_reader()

    def can_complete(self) -> bool:
        return self._registry.completer is not None and self._registry.model_ready()

    def complete(self, agent: str, request: Any) -> Any:
        if self._registry.completer is None:
            raise RegistrationError(f"{self._plugin}: no model is available to plugins here")
        return self._registry.completer(agent, request)

    def wake(self) -> None:
        self._registry.wake_handler()

    def run_command_grants(self) -> dict:
        return {role: [dict(e) for e in entries] for role, entries in self._registry.command_reader().items()}

    def notify(self, kind: str, message: str, action: str = "", href: str = "", link_text: str = "") -> None:
        if kind not in ("error", "warning", "info", "success"):
            raise RegistrationError(f"{self._plugin}: a notice is error, warning, info, or success, not {kind!r}")
        if href and not local_path(href):
            raise RegistrationError(f"{self._plugin}: a notice links to a page of this app, starting with /, not {href!r}")
        extra = {"href": href, "link_text": link_text} if href else {}
        self._registry.notifier(kind, self._plugin, message, action, **extra)

    def screen(self, path: str, handler: Callable[..., Any], tab: str,
               badge: Callable[[], int] | None = None) -> None:
        if not path.startswith("/"):
            raise RegistrationError(f"{self._plugin}: a screen path starts with /, got {path!r}")
        if any(s.path == path for s in self._registry.screens):
            raise RegistrationError(f"{self._plugin} cannot serve the screen {path}: it is taken")
        self._registry.screens.append(Screen(path, handler, tab, self._plugin, badge))

    def settings_box(self, id: str, title: str, fields: Sequence[Any], save: Callable[[Any], "str | None"], *,
                     values: Callable[[], Any] | None = None, status: Callable[[], str] | None = None,
                     help: str = "") -> None:
        if not id or "#" in id:
            raise RegistrationError(f"{self._plugin}: a settings box id is a short name without #, got {id!r}")
        if any(b.plugin == self._plugin and b.id == id for b in self._registry.settings_boxes):
            raise RegistrationError(f"{self._plugin} already has a settings box {id!r}")
        names = [f.name for f in fields]
        if len(set(names)) != len(names) or not all(n.isidentifier() for n in names):
            raise RegistrationError(f"{self._plugin}: settings box {id!r} needs distinct field names that are identifiers")
        if any(f.kind not in ("text", "url", "email", "number", "password", "checkbox") for f in fields):
            raise RegistrationError(f"{self._plugin}: settings box {id!r} has a field of an unknown kind")
        self._registry.settings_boxes.append(
            SettingsBox(self._plugin, id, title, tuple(fields), save, values, status, help))

    def store(self) -> Any:
        if self._registry.store_factory is None:
            raise RegistrationError(f"{self._plugin}: no database is open for plugins")
        return self._registry.store_factory(self._plugin)

    def transition_guard(self, guard: Any) -> None:
        self._registry.guards.append(Hook(int(guard.priority), self._plugin, guard))

    def model_interceptor(self, interceptor: Any) -> None:
        self._registry.interceptors.append(Hook(int(interceptor.priority), self._plugin, interceptor))

    def migrations(self, namespace: str, steps: Sequence[tuple[int, str, Callable[[Any], None]]]) -> None:
        if namespace != self._plugin:
            raise RegistrationError(f"{self._plugin} may migrate only its own namespace, not {namespace!r}")
        versions = [version for version, _, _ in steps]
        if versions != list(range(1, len(versions) + 1)):
            raise RegistrationError(f"{self._plugin}: migration steps must be numbered 1, 2, ..., got {versions}")
        self._registry.migrations.append(MigrationSet(namespace, self._plugin, tuple(steps)))
