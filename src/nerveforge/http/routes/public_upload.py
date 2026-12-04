"""Public upload endpoints: streaming, class-scoped, rate limited.

Four endpoints, one per class of file, so a limit change for videos cannot
accidentally widen what scripts may contain:

===========================  ==============================  =============
Endpoint                     Accepts                         Store
===========================  ==============================  =============
``POST /api/public/scripts`` text and source (unchanged)     workspace root
``POST /api/public/media``   audio, video, images            ``inbox/media``
``POST /api/public/docs``    pdf, office, epub               ``inbox/docs``
``POST /api/public/archive`` zip, 7z, tar, …                 ``inbox/archive``
===========================  ==============================  =============

All of them stream: memory use is one chunk, whatever the file size. The
declared ``Content-Length`` is checked against the class ceiling before the body
is consumed, and a rejected name costs nothing because it is validated first.

The old JSON shapes are still accepted, because integrations exist and 64 KiB of
text does not need a streaming path. Anything larger must use the raw body.
"""
from __future__ import annotations

from pathlib import Path

from ... import workspace_manager as ws
from ...core.errors import BadRequest, Forbidden, TooManyRequests
from ...core.upload import (  # noqa: F401  (CLASS_DIRS, public_kinds re-exported)
    CLASS_DIRS,
    KINDS,
    UploadConflict,
    UploadError,
    UploadTooLarge,
    check_length,
    public_kinds,
    receive,
    validate_name,
)
from ..router import RouteTable

#: Raw-body endpoints and the class each one accepts.
STREAM_PATHS = {
    "/api/public/scripts": "text",
    "/api/public/media": "media",
    "/api/public/docs": "document",
    "/api/public/archive": "archive",
}

#: JSON endpoints kept for backwards compatibility (small text only).
JSON_PATHS = ("/api/public/assets", "/api/public/scripts")

PUBLIC_PATHS = tuple(STREAM_PATHS) + JSON_PATHS


#: Directory per class inside the workspace. ``text`` keeps the historical
#: workspace root so existing integrations keep finding their files.


def _subdir(kind: str) -> str:
    """Where a class lands; "" means the workspace root."""
    return CLASS_DIRS.get(kind, "")


def _target_dir(kind: str) -> Path:
    relative = _subdir(kind)
    if relative:
        # safe_path refuses symlinks and keeps everything inside the workspace.
        directory = ws.safe_path(relative, allow_root=True)
        directory.mkdir(parents=True, exist_ok=True)
        return directory
    return ws.ensure_root()


def wants_legacy_json(handler, path: str) -> bool:
    """Whether this request is the small JSON document of the old API.

    Only the paths that had a JSON form (``JSON_PATHS``) have one now, and only
    when the caller did not name a file. Two requests used to be misread:

    * a ``.json`` file sent as a raw body to ``/api/public/scripts`` with its
      natural ``Content-Type: application/json`` and an ``X-Filename`` was
      parsed as the legacy document and refused for lacking ``content``;
    * a JSON body sent to ``/api/public/media``, ``/docs`` or ``/archive``
      (which never had a JSON form) was written as a *text* file to the
      workspace root, bypassing the class and the inbox of the endpoint called.
    """
    return path in JSON_PATHS and is_json_request(handler) and not filename_from_headers(handler)


def filename_from_headers(handler) -> str:
    """Accept the name either as a header or as a query parameter.

    A header keeps it out of browser history and server logs; a query parameter
    is what a plain ``curl --data-binary @file`` can set without extra flags.
    Both are validated before use, so neither is trusted as a path.
    """
    from urllib.parse import parse_qs, urlparse

    header = handler.headers.get("X-Filename") or handler.headers.get("X-NerveForge-Filename")
    if header:
        return _decode_header_text(header)
    # parse_qs already percent-decodes as UTF-8, which is what a browser sends.
    query = parse_qs(urlparse(handler.path).query)
    return (query.get("filename") or [""])[0]


def _decode_header_text(raw: str) -> str:
    """Recover UTF-8 sent in a header.

    ``http.server`` decodes header bytes as latin-1 because HTTP header values
    are defined as ISO-8859-1. A client that puts UTF-8 there — which is what
    ``curl -H 'X-Filename: отчёт.pdf'`` does — arrives as mojibake unless the
    bytes are re-decoded. Try that, fall back to the string as given, then
    percent-decode: an ASCII header is unaffected by either step.
    """
    from urllib.parse import unquote

    text = raw
    try:
        text = raw.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        text = raw
    return unquote(text)


def receive_stream(handler, kind_name: str) -> dict:
    """Entry point for a raw-body upload; called by the HTTP layer."""
    kind = KINDS[kind_name]
    filename = filename_from_headers(handler)
    name = validate_name(filename, kind)

    try:
        declared = int(handler.headers.get("Content-Length", ""))
    except ValueError:
        raise UploadError("Content-Length is required for uploads") from None
    check_length(declared, kind)

    if not handler.app.state.take_upload_slot():
        raise TooManyRequests("anonymous upload limit reached")

    target = _target_dir(kind_name) / name
    handler.upload_body_started = True
    result = receive(handler.rfile.read, target, declared=declared, kind=kind)
    handler.app.state.log_workspace("anonymous-upload", result.name)
    payload = result.to_dict()
    payload["endpoint"] = handler.path if "?" not in handler.path else handler.path.split("?")[0]
    payload["store"] = _subdir(kind_name) or "."
    return payload


#: A refused upload smaller than this is read to the end before the answer.
DRAIN_LIMIT = 64 * 1024


def discard_unread_body(handler) -> None:
    """Read a small, still unread body so the refusal reaches the client.

    A name or size check fails before a byte of the body is read. Closing a
    socket with unread data makes Windows send RST instead of FIN, so a client
    there saw "connection reset" rather than the 400 and its reason. Only a
    small body is drained: a declared 5 GiB is refused precisely so that it is
    *not* read.
    """
    if getattr(handler, "upload_body_started", False):
        return
    try:
        declared = int(handler.headers.get("Content-Length", "") or 0)
    except ValueError:
        return
    if 0 < declared <= DRAIN_LIMIT:
        try:
            handler.rfile.read(declared)
        except OSError:
            pass


def is_json_request(handler) -> bool:
    """A JSON body means the small legacy document, not a raw file.

    Keeping the two shapes on the same path costs one header check and means an
    integration written against 8.0.0 keeps working, while ``curl
    --data-binary`` (which sends no JSON content type) gets the streaming path.
    """
    ctype = (handler.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    return ctype == "application/json"


def post_stream(handler, path: str):
    kind_name = STREAM_PATHS.get(path)
    if kind_name is None:  # pragma: no cover - guard against a routing mistake
        raise BadRequest("unknown upload endpoint")
    if wants_legacy_json(handler, path):
        # /api/public/scripts predates streaming and is still used with JSON.
        return post_public_json(handler, path)
    from ...core.errors import ApiError

    try:
        payload = receive_stream(handler, kind_name)
    except ApiError as exc:
        status = exc.status
        discard_unread_body(handler)
        return handler.send_public_json({"error": exc.message, "code": exc.code}, status)
    except OSError as exc:
        return handler.send_public_json({"error": f"upload failed: {exc.strerror or exc}"}, 500)
    return handler.send_public_json(payload, 201)


def post_workspace(handler, path):
    service = handler.app.workspace
    try:
        result = service.handle(path, handler.read_json())
    except (Forbidden, TooManyRequests):
        raise
    except ValueError as e:
        raise BadRequest(str(e)) from e
    status = result.pop("_status", 200)
    if status == 202:
        return handler.send_json(result, 202)
    return handler.send_json(result, status)


def post_public_json(handler, path):
    """Legacy JSON upload path: small text only, unchanged semantics."""
    service = handler.app.workspace
    try:
        result = service.public_upload(path, handler.read_json())
    except TooManyRequests as e:
        return handler.send_public_json({"error": e.message}, 429)
    except ws.WorkspaceError as e:
        status = 409 if "already exists" in str(e).lower() else 400
        return handler.send_public_json({"error": str(e)}, status)
    except ValueError as e:
        return handler.send_public_json({"error": str(e)}, 400)
    except Exception:
        return handler.send_public_json({"error": "upload failed"}, 500)
    return handler.send_public_json(result, 201)


def options_public(handler, path):
    return handler.send_bytes(b"", "text/plain; charset=utf-8", 204, extra_headers={
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, X-Filename",
        "Access-Control-Max-Age": "300",
    })


def register(table: RouteTable, ctx) -> None:
    # ``/api/workspace/*`` is registered by routes/workspace.py. It was added
    # here as well, so the table, `/api/docs` and the generated API reference
    # listed the route twice.
    for name, path in (("public_upload", "/api/public/scripts"),
                       ("public_media", "/api/public/media"),
                       ("public_docs", "/api/public/docs"),
                       ("public_archive", "/api/public/archive")):
        table.add(name, post_stream, methods=("POST",), public=True, exact=(path,))
        table.add(f"{name}_preflight", options_public, methods=("OPTIONS",),
                  public=True, exact=(path,))
    # Backwards-compatible JSON upload (create-only, 64 KiB text).
    table.add("public_asset", post_public_json, methods=("POST",), public=True,
              exact=("/api/public/assets",))
    table.add("public_asset_preflight", options_public, methods=("OPTIONS",),
              public=True, exact=("/api/public/assets",))


__all__ = ["PUBLIC_PATHS", "STREAM_PATHS", "JSON_PATHS", "CLASS_DIRS", "register",
           "receive_stream", "public_kinds", "filename_from_headers",
           "UploadConflict", "UploadTooLarge"]
