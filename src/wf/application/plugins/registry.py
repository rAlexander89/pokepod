"""Everything the bundles have registered. One Registry for the process; each bundle gets its own Host onto it."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Sequence


class RegistrationError(Exception):
    """A bundle registered something that clashes with what is already there."""


@dataclass(frozen=True)
class Subscription:
    event_name: str
    handler: Callable[[Any], None]
    priority: int
    bundle: str


@dataclass(frozen=True)
class MigrationSet:
    namespace: str
    bundle: str
    steps: tuple[tuple[int, str, Callable[[Any], None]], ...]


@dataclass(frozen=True)
class Hook:
    """A guard or interceptor, with the bundle that added it. Runs by priority, then bundle name."""
    priority: int
    bundle: str
    item: Any


@dataclass(frozen=True)
class Route:
    path: str
    handler: Callable[..., Any]
    methods: tuple[str, ...]
    bundle: str


@dataclass
class Registry:
    providers: dict[str, dict[str, tuple[str, Callable[[], Any]]]] = field(default_factory=dict)  # port -> name -> (bundle, factory)
    commands: dict[str, tuple[str, Callable[[Any], None], Callable[[Any], int]]] = field(default_factory=dict)
    subscriptions: list[Subscription] = field(default_factory=list)
    migrations: list[MigrationSet] = field(default_factory=list)
    guards: list[Hook] = field(default_factory=list)
    interceptors: list[Hook] = field(default_factory=list)
    routes: list[Route] = field(default_factory=list)
    cycle_steps: list[Hook] = field(default_factory=list)

    def cycle_step_functions(self) -> list[Callable[[], None]]:
        return [h.item for h in sorted(self.cycle_steps, key=lambda h: (h.priority, h.bundle))]

    def transition_guards(self) -> list[Any]:
        return [h.item for h in sorted(self.guards, key=lambda h: (h.priority, h.bundle))]

    def model_interceptors(self) -> list[Any]:
        return [h.item for h in sorted(self.interceptors, key=lambda h: (h.priority, h.bundle))]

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
        """Handlers for an event, in the order they run: priority first, then bundle name."""
        matching = [s for s in self.subscriptions if s.event_name == event_name]
        return sorted(matching, key=lambda s: (s.priority, s.bundle))


class BundleHost:
    """The Host one bundle is given. Everything it registers is attributed to it."""

    def __init__(self, bundle: str, registry: Registry):
        self._bundle = bundle
        self._registry = registry

    def provide(self, port: str, name: str, factory: Callable[[], Any]) -> None:
        offered = self._registry.providers.setdefault(port, {})
        if name in offered:
            owner = offered[name][0]
            raise RegistrationError(f"{self._bundle} cannot provide {port}/{name}: {owner} already does")
        offered[name] = (self._bundle, factory)

    def command(self, name: str, add_parser: Callable[[Any], None], run: Callable[[Any], int]) -> None:
        if name in self._registry.commands:
            owner = self._registry.commands[name][0]
            raise RegistrationError(f"{self._bundle} cannot add command {name!r}: {owner} already has it")
        self._registry.commands[name] = (self._bundle, add_parser, run)

    def subscribe(self, event_name: str, handler: Callable[[Any], None], priority: int = 0) -> None:
        self._registry.subscriptions.append(Subscription(event_name, handler, priority, self._bundle))

    def route(self, path: str, handler: Callable[..., Any], methods: Sequence[str] = ("GET",)) -> None:
        if not path.startswith("/"):
            raise RegistrationError(f"{self._bundle}: a route path starts with /, got {path!r}")
        if any(r.path == path and set(r.methods) & set(methods) for r in self._registry.routes):
            owner = next(r.bundle for r in self._registry.routes if r.path == path)
            raise RegistrationError(f"{self._bundle} cannot serve {path}: {owner} already does")
        self._registry.routes.append(Route(path, handler, tuple(methods), self._bundle))

    def cycle_step(self, step: Callable[[], None], priority: int = 0) -> None:
        self._registry.cycle_steps.append(Hook(int(priority), self._bundle, step))

    def transition_guard(self, guard: Any) -> None:
        self._registry.guards.append(Hook(int(guard.priority), self._bundle, guard))

    def model_interceptor(self, interceptor: Any) -> None:
        self._registry.interceptors.append(Hook(int(interceptor.priority), self._bundle, interceptor))

    def migrations(self, namespace: str, steps: Sequence[tuple[int, str, Callable[[Any], None]]]) -> None:
        versions = [version for version, _, _ in steps]
        if versions != list(range(1, len(versions) + 1)):
            raise RegistrationError(f"{self._bundle}: migration steps must be numbered 1, 2, ..., got {versions}")
        self._registry.migrations.append(MigrationSet(namespace, self._bundle, tuple(steps)))
