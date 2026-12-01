#!/usr/bin/python3
"""Root-owned, narrowly scoped helper. Install it with scripts/install_system_helper.py."""
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from .core.console import CHILD_IO
from .core.safe_path import PathEscape, PathPolicy, resolve_within

ROOTS = (Path('/etc/systemd/system'), Path('/etc/xdg/autostart'))
UNIT_EXTS = {'.service', '.timer', '.socket', '.path', '.target', '.mount', '.automount'}
MAX_BYTES = 256 * 1024


def safe_system_path(raw: str) -> tuple[Path, Path]:
    """Validate a path strictly inside one of the approved system roots."""
    if not isinstance(raw, str) or not raw or '\x00' in raw:
        raise ValueError('path must be a non-empty string without NUL bytes')
    if '..' in Path(raw).parts:
        raise ValueError('path must be absolute and contain no ..')
    for root in ROOTS:
        try:
            target = resolve_within(raw, root, PathPolicy(relative_only=False,
                                                          forbid_symlinks=True))
        except PathEscape:
            continue
        if root.is_symlink() or not root.is_dir():
            raise ValueError('approved root missing or is a symlink')
        if target.parent != root:
            raise ValueError('only direct children of an approved root are allowed')
        if target.suffix.lower() not in UNIT_EXTS:
            raise ValueError('unsupported unit extension')
        if target.exists() and (target.is_symlink() or not target.is_file()):
            raise ValueError('destination must be a regular file, not a symlink')
        return target, root
    raise ValueError('path outside approved system configuration roots')


def main() -> int:
    if os.geteuid() != 0:
        raise SystemExit('helper must be invoked through sudo')
    raw = sys.stdin.buffer.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise SystemExit('request too large')
    req = json.loads(raw.decode('utf-8'))
    action = req.get('action')
    if action == 'write':
        path, _ = safe_system_path(str(req.get('path', '')))
        content = req.get('content')
        if not isinstance(content, str):
            raise ValueError('content must be text')
        data = content.encode('utf-8')
        if len(data) > MAX_BYTES:
            raise ValueError('content too large')
        mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
        fd, tmp = tempfile.mkstemp(prefix='.nerveforge-', dir=str(path.parent))
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.chown(tmp, 0, 0)
            os.chmod(tmp, mode)
            os.replace(tmp, path)
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
        print(json.dumps({'ok': True, 'path': str(path), 'bytes': len(data)}))
        return 0
    if action == 'daemon_reload':
        p = subprocess.run(['/usr/bin/systemctl', 'daemon-reload'], capture_output=True, **CHILD_IO, timeout=30)
        print(json.dumps({'ok': p.returncode == 0, 'output': (p.stdout + p.stderr)[-8000:]}))
        return p.returncode
    if action == 'restart_service':
        unit = str(req.get('unit', ''))
        if not re.fullmatch(r'[A-Za-z0-9_.@:-]+\.service', unit) or '/' in unit:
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
