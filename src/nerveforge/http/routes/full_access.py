"""Full access: /api/full-access/* and the legacy /api/uzhas/* aliases."""
from __future__ import annotations

import re

from ...core.errors import BadRequest, NotFound
from ..router import RouteTable

JOB_PREFIXES = ("/api/full-access/jobs/", "/api/uzhas/jobs/")
CONFIG_PATHS = ("/api/full-access/config", "/api/uzhas/config")
STATE_PATHS = ("/api/full-access/state", "/api/uzhas/state")
PHRASE_PATH = "/api/full-access/passphrase"
RUN_PATHS = ("/api/full-access/run", "/api/uzhas/run")


def get_state(handler, path):
    return handler.send_json(handler.app.full_access.state_state())


def post_config(handler, path):
    service = handler.app.full_access
    data = handler.read_json()
    if set(data) - {"armed", "duration_seconds", "confirmation"}:
        raise BadRequest("only armed, duration_seconds and confirmation are accepted")
    armed = data.get("armed")
    if not isinstance(armed, bool):
        raise BadRequest("armed must be boolean")
    try:
        state = service.set_armed(armed, data.get("duration_seconds"), data.get("confirmation"))
    except ValueError as e:
        raise BadRequest(str(e)) from e
    return handler.send_json(state)


def post_phrase(handler, path):
    """Replace the passphrase. Requires the bearer token *and* the current value.

    The token alone is not enough on purpose: it is the value a plugin, a log or
    a screenshot can leak, and rotating the second credential is exactly the
    action a compromised token should not authorise by itself.
    """
    data = handler.read_json()
    if set(data) != {"current", "new"}:
        raise BadRequest("exactly current and new are accepted")
    current, new = data.get("current"), data.get("new")
    if not isinstance(current, str) or not isinstance(new, str):
        raise BadRequest("current and new must be strings")
    try:
        result = handler.app.full_access.change_phrase(current, new)
    except ValueError as exc:
        raise BadRequest(str(exc)) from exc
    return handler.send_json(result)


def post_stop(handler, path):
    return handler.send_json(handler.app.full_access.stop_all())


def post_run(handler, path):
    service = handler.app.full_access
    try:
        result = service.queue(handler.read_json())
    except ValueError as e:
        raise BadRequest(str(e)) from e
    return handler.send_json(result, 202)


def get_job(handler, path):
    for prefix in JOB_PREFIXES:
        if path.startswith(prefix):
            job_id = path[len(prefix):].strip("/")
            return handler.send_json(handler.app.full_access.get_job(job_id))
    raise NotFound("not found")


def register(table: RouteTable, ctx) -> None:
    table.add("full_access_state", get_state, methods=("GET",), exact=STATE_PATHS)
    table.add("full_access_config", post_config, methods=("POST",), exact=CONFIG_PATHS)
    table.add("full_access_stop", post_stop, methods=("POST",), exact=("/api/full-access/stop",))
    table.add("full_access_passphrase", post_phrase, methods=("POST",), exact=(PHRASE_PATH,))
    table.add("full_access_run", post_run, methods=("POST",), exact=RUN_PATHS)
    table.add("full_access_job", get_job, methods=("GET",),
              pattern=re.compile(r"^/api/(?:full-access|uzhas)/jobs/[^/]+$"))
