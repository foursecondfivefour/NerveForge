#!/usr/bin/python3
"""Root-owned, narrowly scoped helper. Install it with scripts/install_system_helper.py.

This file is **self-contained on purpose**: it imports nothing from the
``nerveforge`` package. The installer copies it alone to
``/usr/local/lib/nerveforge/admin_helper.py`` and ``config_manager`` runs it as
``sudo /usr/bin/python3 <that file>``, so there is no package around it.

It used to import ``.core.atomic``, ``.core.console`` and ``.core.safe_path``.
Run as a script, a relative import fails before the first line of ``main`` with
"attempted relative import with no known parent package", so every system unit
edit, ``daemon-reload`` and ``restart`` through the helper ended in a traceback.
Importing the package by absolute name instead would be worse: root would
execute whatever ``nerveforge`` the Python path happens to find, which on most
installs is a directory the unprivileged user can write. The few lines it needs
are repeated here; ``tests/test_review_managers.py`` keeps them in step with the
shared versions.
"""
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOTS = (Path('/etc/systemd/system'), Path('/etc/xdg/autostart'))
UNIT_EXTS = {'.service', '.timer', '.socket', '.path', '.target', '.mount', '.automount'}
#: What the autostart root holds. ``config_manager`` lets the panel queue edits
#: of system ``.desktop`` files, and the helper used to apply the unit list to
#: both roots, so every such edit was approved and then refused here.
DESKTOP_EXTS = {'.desktop'}
MAX_BYTES = 256 * 1024
#: Same contract as ``core.console.CHILD_IO``: children's output is UTF-8 text.
CHILD_IO = {'text': True, 'encoding': 'utf-8', 'errors': 'replace'}
#: Same prefix as ``core.atomic.TEMP_PREFIX``, so a leftover is recognisable.
TEMP_PREFIX = '.nerveforge-'


def _extensions_for(root: Path) -> set:
    return DESKTOP_EXTS if root.name == 'autostart' else UNIT_EXTS


def safe_system_path(raw: str) -> tuple:
    """Validate a path that is a direct child of one approved system root."""
    if not isinstance(raw, str) or not raw or '\x00' in raw:
        raise ValueError('path must be a non-empty string without NUL bytes')
    candidate = Path(raw)
    if '..' in candidate.parts or not candidate.is_absolute():
        raise ValueError('path must be absolute and contain no ..')
    for root in ROOTS:
        root = Path(root)
        if candidate.parent != root:
            if root in candidate.parents:
                raise ValueError('only direct children of an approved root are allowed')
            continue
        if root.is_symlink() or not root.is_dir():
            raise ValueError('approved root missing or is a symlink')
        if candidate.suffix.lower() not in _extensions_for(root):
            raise ValueError('unsupported unit extension')
        if candidate.is_symlink() or (candidate.exists() and not candidate.is_file()):
            raise ValueError('destination must be a regular file, not a symlink')
        return candidate, root
    raise ValueError('path outside approved system configuration roots')


def atomic_write(target: Path, data: bytes, *, mode=None, uid=None, gid=None) -> None:
    """Write next to the target, fsync, chown/chmod, rename (``core.atomic``)."""
    target = Path(target)
    if mode is None:
        try:
            mode = stat.S_IMODE(target.stat().st_mode)
        except FileNotFoundError:
            mode = 0o644
    fd, tmp = tempfile.mkstemp(prefix=TEMP_PREFIX, dir=str(target.parent))
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if uid is not None and gid is not None and hasattr(os, 'chown'):
            os.chown(tmp, uid, gid)
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def main() -> int:
    # Windows has no geteuid; the helper is a POSIX/sudo tool, so a missing
    # geteuid means "not root" rather than an AttributeError.
    if getattr(os, "geteuid", lambda: -1)() != 0:
        raise SystemExit('helper must be invoked through sudo')
    raw = sys.stdin.buffer.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise SystemExit('request too large')
    req = json.loads(raw.decode('utf-8'))
    action = req.get('action')
    if action == 'ping':
        # `ensure_admin` asks for this: it proves that sudo runs exactly this
        # helper without a password, which a probe of another command cannot.
        print(json.dumps({'ok': True, 'pong': True}))
        return 0
    if action == 'write':
        path, _ = safe_system_path(str(req.get('path', '')))
        content = req.get('content')
        if not isinstance(content, str):
            raise ValueError('content must be text')
        # No size check here: the request is read with a MAX_BYTES ceiling
        # above, and JSON cannot be shorter than the text it carries, so a
        # larger payload can never get this far.
        data = content.encode('utf-8')
        # root-owned system file: same atomic sequence, different owner.
        atomic_write(path, data, uid=0, gid=0)
        print(json.dumps({'ok': True, 'path': str(path), 'bytes': len(data)}))
        return 0
    if action == 'daemon_reload':
        p = subprocess.run(['/usr/bin/systemctl', 'daemon-reload'], capture_output=True, **CHILD_IO, timeout=30)
        print(json.dumps({'ok': p.returncode == 0, 'output': (p.stdout + p.stderr)[-8000:]}))
        return p.returncode
    if action == 'restart_service':
        unit = str(req.get('unit', ''))
        # A leading '-' would be read by systemctl as an option, not a unit, so
        # the character class alone is not enough to keep this a unit name.
        if (not re.fullmatch(r'[A-Za-z0-9_.@:-]+\.service', unit)
                or '/' in unit or unit.startswith('-')):
            raise ValueError('invalid system service unit name')
        p = subprocess.run(['/usr/bin/systemctl', 'restart', unit], capture_output=True, **CHILD_IO, timeout=60)
        print(json.dumps({'ok': p.returncode == 0, 'unit': unit, 'output': (p.stdout + p.stderr)[-8000:]}))
        return p.returncode
    raise ValueError('unsupported action')


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as e:
        print(json.dumps({'ok': False, 'error': str(e)}))
        raise SystemExit(1) from e
