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
        return self.matches_exact(path) or self.matches_pattern(path) or self.matches_prefix(path)

    def matches_exact(self, path: str) -> bool:
        return path in self.exact

    def matches_pattern(self, path: str) -> bool:
        return bool(self.pattern and self.pattern.match(path))

    def matches_prefix(self, path: str) -> bool:
        return any(path.startswith(prefix) for prefix in self.prefixes)


@dataclass
class RouteTable:
    routes: list[Route] = field(default_factory=list)

    def add(self, *args, **kwargs) -> Route:
        route = Route(*args, **kwargs)
        self.routes.append(route)
        return route

    def resolve(self, path: str, method: str | None = None) -> Route | None:
        """The most specific route for this path, in three passes.

        Exact paths come before patterns, and patterns before prefixes, because
        a prefix is the only rule that cannot say where a path ends:
        `/api/skills/*` matches `/api/skills/bundle`. Registration order used to
        decide that, which worked only for as long as nobody added a route
        underneath an existing prefix — and then it failed silently, sending a
        request for one resource to a handler for another. The passes keep the
        old behaviour for everything that was unambiguous and give the specific
        rule the right to exist.
        """
        prefix_match = None
        # Each pass asks only its own kind of rule. A route that carries both an
        # exact path and a prefix (the panel: `/` and `/static/`) used to answer
        # the exact pass through its prefix, ahead of every pattern.
        passes = ((self._exact, Route.matches_exact), (self._pattern, Route.matches_pattern),
                  (self._prefix, Route.matches_prefix))
        for group, matches in passes:
            path_match = None
            for route in group:
                if not matches(route, path):
                    continue
                if method is None or method in route.methods:
                    return route
                path_match = path_match or route
            if group is self._prefix:
                prefix_match = path_match
                continue
            if path_match is not None:
                # A pattern that matches the path but not the method still
                # beats a prefix: the caller asked for this resource and used
                # the wrong verb, which is a 405, not somebody else's handler.
                return path_match
        return prefix_match

    @property
    def _exact(self) -> list[Route]:
        return [route for route in self.routes if route.exact]

    @property
    def _pattern(self) -> list[Route]:
        return [route for route in self.routes if route.pattern]

    @property
    def _prefix(self) -> list[Route]:
        return [route for route in self.routes if route.prefixes]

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
