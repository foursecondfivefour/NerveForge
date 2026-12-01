"""Route table and registry for the bridge HTTP API."""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from ..core.errors import ApiError, InternalError


@dataclass
class Route:
    name: str
    handler: Callable[..., object]
    methods: tuple[str, ...] = ("POST",)
    public: bool = False          # no bearer token required
    exact: tuple[str, ...] = ()
    prefixes: tuple[str, ...] = ()
    pattern: re.Pattern | None = None
    prefix_rules: tuple[str, ...] = ()

    def matches(self, path: str) -> bool:
        if path in self.exact:
            return True
        if any(path.startswith(prefix) for prefix in self.prefixes):
            return True
        return bool(self.pattern and self.pattern.match(path))


@dataclass
class RouteTable:
    routes: list[Route] = field(default_factory=list)

    def add(self, *args, **kwargs) -> Route:
        route = Route(*args, **kwargs)
        self.routes.append(route)
        return route

    def resolve(self, path: str, method: str | None = None) -> Route | None:
        path_match = None
        for route in self.routes:
            if not route.matches(path):
                continue
            if method is None or method in route.methods:
                return route
            path_match = path_match or route
        return path_match

    def names(self) -> list[str]:
        return [route.name for route in self.routes]

    def public_paths(self) -> list[str]:
        return [path for route in self.routes if route.public for path in route.exact]

    def table(self) -> list[dict]:
        return [
            {"name": route.name, "methods": list(route.methods), "public": route.public,
             "paths": list(route.exact) + [f"{p}*" for p in route.prefixes]}
            for route in self.routes
        ]


def dispatch(handler, table: RouteTable, method: str, path: str, *, require_auth: bool = True):
    """Resolve a route, enforce auth, and call it with a uniform error surface."""
    route = table.resolve(path, method)
    if route is None:
        return handler.send_json({"error": "not found"}, 404)
    if method not in route.methods:
        return handler.send_json({"error": "method not allowed"}, 405)
    if require_auth and not route.public and not handler.authorized():
        return None
    try:
        return route.handler(handler, path)
    except ApiError:  # re-raised for BaseJsonHandler._dispatch to format
        raise
    except Exception as e:  # never leak tracebacks to clients
        raise InternalError(f"{route.name} failed") from e
