"""Read-only service/config monitoring plus staged file changes for systemd/autostart."""
from __future__ import annotations

import configparser
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import paths
from . import platform_support as host
from .core.atomic import atomic_write_text
from .core.console import CHILD_IO
from .core.safe_path import PathEscape, resolve_under_roots

MAX_CONFIG_BYTES = 64 * 1024
#: Installed by scripts/install_system_helper.py; the only runnable file
#: this module asks sudo for.
HELPER_PATH = Path('/usr/local/lib/nerveforge/admin_helper.py')
UNIT_SUFFIXES = {'.service', '.timer', '.socket', '.path', '.target', '.mount', '.automount'}
SYSTEMD_ROOT = Path('/etc/systemd/system')
SYSTEM_AUTOSTART = Path('/etc/xdg/autostart')


class ConfigError(ValueError):
    pass


def roots() -> list[tuple[Path, str]]:
    home = Path.home()
    if host.is_windows():
        appdata = Path(os.environ.get('APPDATA', str(home / 'AppData' / 'Roaming')))
        programdata = Path(os.environ.get('PROGRAMDATA', r'C:\ProgramData'))
        return [
            (programdata / 'Microsoft/Windows/Start Menu/Programs/Startup', 'autostart-system'),
            (appdata / 'Microsoft/Windows/Start Menu/Programs/Startup', 'autostart-user'),
        ]
    return [
        (SYSTEMD_ROOT, 'systemd-system'),
        (home / '.config/systemd/user', 'systemd-user'),
        (SYSTEM_AUTOSTART, 'autostart-system'),
        (home / '.config/autostart', 'autostart-user'),
    ]


def allowed_config_path(raw: str, for_edit: bool = False) -> tuple[Path, str, bool]:
    if host.is_windows():
        raise ConfigError('Изменение системных конфигураций Windows этим режимом не поддерживается; '
                          'он только читает Startup-папки.')
    try:
        matched = resolve_under_roots(raw, roots())
    except PathEscape as e:
        message = str(e)
        if "NUL" in message:
            raise ConfigError('Путь должен быть непустой строкой') from e
        raise ConfigError('Укажите абсолютный путь без сегментов ..') from e
    if not matched:
        raise ConfigError('Поддерживаются только systemd unit-файлы и autostart-конфиги '
                          'в разрешённых каталогах')
    root, scope, p = matched
    is_system = scope in ('systemd-system', 'autostart-system')
    if for_edit:
        if scope.startswith('systemd'):
            valid_name = p.suffix in UNIT_SUFFIXES and p.parent == root
        else:
            valid_name = p.suffix == '.desktop' and p.parent == root
        if not valid_name:
            raise ConfigError('Редактирование разрешено только прямых systemd unit-файлов или '
                              '.desktop autostart-файлов; drop-in пока только отслеживаются')
        if p.parent.is_symlink():
            raise ConfigError('Каталог назначения не может быть symlink')
        if not p.parent.is_dir():
            if scope in ('systemd-user', 'autostart-user') and p.parent.parent.is_dir() \
                    and not p.parent.parent.is_symlink():
                pass
            else:
                raise ConfigError('Каталог назначения должен существовать')
        if p.exists() and (p.is_symlink() or not p.is_file()):
            raise ConfigError('Назначение должно быть обычным файлом, не symlink')
    return p, scope, is_system


def hash_text(text: str) -> str:
    """Hash a config body independently of platform newline translation.

    ``Path.write_text`` stores CRLF on Windows and ``Path.read_text`` converts it
    back on read, so the same logical file hashes differently depending on how it
    was written and read. Both the snapshot and the edit preview go through this
    helper, and the comparison must too, otherwise every edit of a CRLF file is
    rejected as "changed after preview" on Windows.
    """
    return hashlib.sha256(text.replace('\r\n', '\n').replace('\r', '\n').encode('utf-8')).hexdigest()


def read_config(path: Path, system: bool = False) -> str:
    try:
        data = path.read_bytes()
    except PermissionError:
        if not system:
            raise ConfigError('Нет прав на чтение файла') from None
        sudo = shutil.which('sudo')
        cat = '/usr/bin/cat'
        if not sudo or not Path(cat).exists():
            raise ConfigError('Нет доступа к системному файлу и не найден sudo/cat') from None
        # Bytes on purpose: the size limit and the UTF-8 check below are about
        # the file, not about a decoded copy. This branch used to add bytes to a
        # str and call `.encode()` on bytes, so a root-only unit could never be
        # read, previewed or edited.
        p = subprocess.run([sudo, '-n', cat, '--', str(path)], capture_output=True, timeout=10)
        if p.returncode:
            reason = p.stderr[-1000:].decode('utf-8', errors='replace').strip()
            raise ConfigError('Не удалось прочитать системный файл без пароля: ' + reason) from None
        data = p.stdout
    if len(data) > MAX_CONFIG_BYTES:
        raise ConfigError('Файл превышает лимит чтения 64 KiB')
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError as e:
        raise ConfigError('Поддерживаются только текстовые UTF-8 файлы') from e
    # Compare in one newline convention. A file checked out on Windows has CRLF,
    # and the editor's proposed text comes from a browser with LF, so without
    # this an unchanged file looks edited and an identical edit is accepted.
    return text.replace('\r\n', '\n')


def validate_text(path: Path, content: str) -> str:
    if not isinstance(content, str):
        raise ConfigError('content должен быть строкой UTF-8')
    data = content.encode('utf-8')
    if len(data) > MAX_CONFIG_BYTES:
        raise ConfigError('Файл превышает лимит 64 KiB')
    if '\x00' in content:
        raise ConfigError('Нулевые байты запрещены')
    if path.suffix == '.desktop':
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read_string(content)
        except configparser.Error as e:
            raise ConfigError('Некорректный desktop-файл: ' + str(e)) from e
        if not parser.has_section('Desktop Entry'):
            raise ConfigError('В .desktop требуется секция [Desktop Entry]')
        kind = parser.get('Desktop Entry', 'Type', fallback='Application')
        if kind == 'Application' and not parser.get('Desktop Entry', 'Exec', fallback='').strip():
            raise ConfigError('Для Type=Application требуется непустой Exec')
        if not parser.get('Desktop Entry', 'Name', fallback='').strip():
            raise ConfigError('В [Desktop Entry] требуется Name')
        return 'desktop-file: структура [Desktop Entry] проверена'
    parser = configparser.ConfigParser(interpolation=None, strict=False, delimiters=('='), comment_prefixes=('#', ';'))
    try:
        parser.read_string(content)
    except configparser.Error as e:
        raise ConfigError('Некорректная структура systemd unit: ' + str(e)) from e
    if shutil.which('systemd-analyze'):
        suffix = path.suffix
        fd, tmp_name = tempfile.mkstemp(prefix='mint-bridge-validate-', suffix=suffix)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(content)
            p = subprocess.run(['systemd-analyze', 'verify', tmp_name], capture_output=True, **CHILD_IO, timeout=20)
            if p.returncode:
                message = (p.stdout + p.stderr).strip()[-3000:]
                raise ConfigError('systemd-analyze verify отклонил unit: ' + message)
        except subprocess.TimeoutExpired as e:
            raise ConfigError('Проверка systemd превысила 20 секунд') from e
        finally:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
        return 'systemd-analyze verify: OK'
    return 'Проверена INI-подобная структура; systemd-analyze не установлен'


def diff_text(path: Path, old: str, new: str) -> str:
    return ''.join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                        fromfile=str(path) + ' (текущая)',
                                        tofile=str(path) + ' (предлагаемая)', n=3)) or '(изменений нет)'


def backup_path(path: Path, content: str | None) -> str:
    base = paths.data_dir() / 'backups'
    base.mkdir(parents=True, exist_ok=True)
    paths.secure_chmod(base, 0o700)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    digest = hashlib.sha256(str(path).encode()).hexdigest()[:10]
    dest = base / f'{stamp}-{time.time_ns()}-{digest}-{path.name}.bak'
    # newline='' keeps the backup byte-identical to what was read: Windows would
    # otherwise rewrite \n as \r\n and the backup would not match its source.
    if content is None:
        dest.write_text('MINT_BRIDGE_NEW_FILE\n', encoding='utf-8', newline='')
    else:
        dest.write_text(content, encoding='utf-8', newline='')
    paths.secure_chmod(dest, 0o600)
    return str(dest)


def write_user_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_write_text(path, content)


def ensure_admin() -> None:
    helper = HELPER_PATH
    sudo = shutil.which('sudo')
    if not helper.is_file() or not sudo:
        raise ConfigError('Не установлен ограниченный root-helper. Запустите python3 scripts/install_system_helper.py один раз.')
    # Probe the command that will really run. `sudo -n /usr/bin/true` failed
    # under the natural narrow rule (NOPASSWD for the helper only), and passed
    # for a rule that allows `true` but not the helper. Any JSON answer means
    # sudo ran the helper as root: an older helper without `ping` says
    # "unsupported action", which still proves that.
    try:
        p = subprocess.run([sudo, '-n', '/usr/bin/python3', str(helper)],
                           input=json.dumps({'action': 'ping'}), capture_output=True,
                           timeout=10, **CHILD_IO)
    except (OSError, subprocess.SubprocessError) as e:
        raise ConfigError(f'sudo -n без пароля недоступен для этого действия: {e}') from e
    try:
        answer = json.loads(p.stdout or '')
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        reason = (p.stderr or '').strip()[-300:]
        raise ConfigError('sudo -n без пароля недоступен для этого действия'
                          + (f': {reason}' if reason else ''))


def _admin_helper(payload: dict) -> dict:
    helper = HELPER_PATH
    sudo = shutil.which('sudo')
    if not helper.is_file() or not sudo:
        raise ConfigError('Не установлен ограниченный root-helper. Запустите python3 scripts/install_system_helper.py один раз.')
    # Text in, text out: with CHILD_IO the pipe encodes `input` as UTF-8, which
    # is exactly what the helper reads from sys.stdin.buffer. Passing bytes here
    # (as this did) makes subprocess call `.encode()` on them and fail before
    # the helper starts.
    raw = json.dumps(payload, ensure_ascii=False)
    p = subprocess.run([sudo, '-n', '/usr/bin/python3', str(helper)], input=raw,
                       capture_output=True, timeout=60, **CHILD_IO)
    out = p.stdout
    err = p.stderr
    try:
        result = json.loads(out) if out.strip() else {}
    except json.JSONDecodeError:
        result = {'output': out}
    if p.returncode or not result.get('ok', p.returncode == 0):
        raise ConfigError(result.get('error') or err or result.get('output') or f'root-helper завершился с кодом {p.returncode}')
    return result


def apply_edit(raw_path: str, content: str, expected_old_hash: str | None = None) -> dict:
    path, scope, system = allowed_config_path(raw_path, for_edit=True)
    if path.exists() and path.is_symlink():
        raise ConfigError('Файл стал symlink после постановки запроса; правка остановлена')
    old = read_config(path, system=system) if path.exists() else None
    current_hash = hash_text(old) if old is not None else None
    if current_hash != expected_old_hash:
        raise ConfigError('Файл изменился после предпросмотра; отменено. Создайте новый diff и подтвердите его заново.')
    validation = validate_text(path, content)
    backup = backup_path(path, old)
    if system:
        result = _admin_helper({'action': 'write', 'path': str(path), 'content': content})
    else:
        write_user_file(path, content)
        result = {'ok': True, 'path': str(path), 'bytes': len(content.encode('utf-8'))}
    return {'path': str(path), 'backup': backup, 'validation': validation, 'write': result}


def run_system_action(action: str, unit: str | None = None) -> dict:
    if host.is_windows():
        raise ConfigError('Изменение служб Windows через удалённый мост отключено; доступен только read-only статус.')
    if action in ('user_daemon_reload', 'restart_user_service'):
        argv = ['/usr/bin/systemctl', '--user']
        if action == 'user_daemon_reload':
            argv.append('daemon-reload')
        else:
            if (not unit or len(unit) > 256 or unit.startswith('-')
                    or not re.fullmatch(r'[A-Za-z0-9_.@:-]+\.service', unit)):
                raise ConfigError('invalid user service unit name')
            argv.extend(['restart', unit])
        p = subprocess.run(argv, capture_output=True, **CHILD_IO, timeout=60)
        if p.returncode:
            raise ConfigError((p.stdout + p.stderr)[-3000:] or f'user systemctl returned {p.returncode}')
        return {'ok': True, 'output': (p.stdout + p.stderr)[-3000:]}
    if action not in ('daemon_reload', 'restart_service'):
        raise ConfigError('Недопустимое действие systemd')
    return _admin_helper({'action': action, **({'unit': unit} if unit else {})})


def _run_report(argv: list[str], *, timeout: int = 15, limit: int = 16000) -> dict:
    try:
        p = subprocess.run(argv, capture_output=True, **CHILD_IO, timeout=timeout)
        return {'command': ' '.join(argv), 'return_code': p.returncode,
                'output': (p.stdout + p.stderr)[-limit:]}
    except Exception as e:
        return {'command': ' '.join(argv), 'return_code': None, 'output': str(e)}


def system_report() -> dict:
    if host.is_windows():
        powershell = shutil.which('powershell.exe') or shutil.which('pwsh.exe') or shutil.which('powershell') or shutil.which('pwsh')
        if not powershell:
            return {'generated_at': time.time(), 'platform': host.platform_info(),
                    'windows_services': {'return_code': None, 'output': 'PowerShell недоступен.'}}
        script = "Get-Service | Where-Object {$_.Status -ne 'Running'} | Select-Object -First 100 Name,Status | ConvertTo-Json -Compress"
        return {'generated_at': time.time(), 'platform': host.platform_info(),
                'non_running_services': _run_report([powershell, '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', script])}
    return {
        'generated_at': time.time(),
        'platform': host.platform_info(),
        'system_failed_units': _run_report(['/usr/bin/systemctl', '--no-pager', '--failed', '--no-legend']),
        'system_active_services': _run_report(['/usr/bin/systemctl', '--no-pager', 'list-units', '--type=service', '--state=running', '--no-legend']),
        'user_failed_units': _run_report(['/usr/bin/systemctl', '--user', '--no-pager', '--failed', '--no-legend']),
        'user_active_services': _run_report(['/usr/bin/systemctl', '--user', '--no-pager', 'list-units', '--type=service', '--state=running', '--no-legend']),
    }


def hardware_report() -> dict:
    if host.is_windows():
        powershell = shutil.which('powershell.exe') or shutil.which('pwsh.exe') or shutil.which('powershell') or shutil.which('pwsh')
        if not powershell:
            return {'source': 'Windows platform API', 'return_code': None, 'output': 'PowerShell недоступен.'}
        script = (
            "$os=Get-CimInstance Win32_OperatingSystem; "
            "$cs=Get-CimInstance Win32_ComputerSystem; "
            "$cpu=Get-CimInstance Win32_Processor | Select-Object -First 1; "
            "[pscustomobject]@{OS=$os.Caption;Version=$os.Version;Manufacturer=$cs.Manufacturer;"
            "Model=$cs.Model;LogicalProcessors=$cs.NumberOfLogicalProcessors;"
            "MemoryGiB=[math]::Round($cs.TotalPhysicalMemory/1GB,1);CPU=$cpu.Name} | ConvertTo-Json -Compress"
        )
        result = _run_report([powershell, '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', script])
        return {'source': 'Get-CimInstance (read-only)', **result}
    if shutil.which('inxi'):
        report = _run_report(['inxi', '-Fz', '-c', '0'], timeout=20, limit=40000)
        text = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', report['output'])
        text = re.sub(r'\x03\d{1,2}', '', text)
        return {'source': 'inxi -Fz -c 0', 'return_code': report['return_code'],
                'output': text[-40000:]}
    # Each probe through _run_report: macOS has no lscpu/free/lsblk and Termux
    # no lsblk, and one missing binary used to raise out of the whole report.
    parts = []
    for argv in (["uname", "-a"], ["lscpu"], ["free", "-h"],
                 ["lsblk", "-d", "-o", "NAME,SIZE,ROTA,TYPE,MODEL"],
                 ["bash", "-lc", "lspci -nn 2>/dev/null | grep -Ei 'VGA|3D|Display|Network|Ethernet|Audio|Host bridge' || true"]):
        report = _run_report(argv)
        parts.append('$ ' + ' '.join(argv) + '\n' + report['output'])
    return {'source': 'read-only fallback', 'return_code': 0, 'output': '\n'.join(parts)[-40000:]}


def service_status(unit: str, scope: str = 'system') -> dict:
    if host.is_windows():
        if not re.fullmatch(r'[A-Za-z0-9_.@:-]{1,128}', unit):
            raise ConfigError('Некорректное имя службы Windows')
        powershell = shutil.which('powershell.exe') or shutil.which('pwsh.exe') or shutil.which('powershell') or shutil.which('pwsh')
        if not powershell:
            raise ConfigError('PowerShell недоступен для проверки службы')
        script = f"Get-Service -Name '{unit}' -ErrorAction Stop | Select-Object Name,DisplayName,Status,StartType | ConvertTo-Json -Compress"
        result = _run_report([powershell, '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', script])
        return {'scope': 'windows', 'unit': unit, **result}
    # A leading '-' would be parsed by systemctl as an option; the length bound
    # keeps a unit name a name rather than a place to hide a payload.
    if (len(unit) > 256 or unit.startswith('-')
            or not re.fullmatch(r'[A-Za-z0-9_.@:-]+\.(service|timer|socket|path|target)', unit)):
        raise ConfigError('Некорректное имя systemd unit')
    if scope not in ('system', 'user'):
        raise ConfigError('scope должен быть system или user')
    argv = ['/usr/bin/systemctl']
    if scope == 'user':
        argv.append('--user')
    argv.extend(['--no-pager', 'show', unit, '-p', 'Id', '-p', 'Description', '-p', 'LoadState',
                 '-p', 'ActiveState', '-p', 'SubState', '-p', 'UnitFileState', '-p', 'Result', '-p', 'ExecMainStatus'])
    # Through _run_report so a host without systemctl (macOS, Termux, most
    # containers) answers with the reason instead of a 500.
    report = _run_report(argv, timeout=12)
    return {'scope': scope, 'unit': unit, 'return_code': report['return_code'],
            'output': report['output'][-6000:]}


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        if host.is_windows():
            return bool(getattr(path.lstat(), 'st_file_attributes', 0) & 0x400)
    except OSError:
        return True
    return False


def scan_snapshot() -> dict:
    snapshot = {}
    visited = 0
    for root, scope in roots():
        if not root.exists() or not root.is_dir():
            continue
        for current, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not _is_reparse_or_symlink(Path(current, d)))
            for name in sorted(files):
                path = Path(current) / name
                rel = str(path)
                try:
                    if _is_reparse_or_symlink(path):
                        try:
                            val = 'symlink:' + os.readlink(path)
                        except OSError:
                            val = 'reparse-point'
                        kind = 'symlink'
                    elif not path.is_file():
                        continue
                    elif path.stat().st_size > 128 * 1024:
                        val = 'oversize:' + str(path.stat().st_size)
                        kind = 'oversize'
                    else:
                        val = hash_text(path.read_bytes().decode('utf-8', errors='replace'))
                        kind = 'file'
                    snapshot[rel] = {'hash': val, 'scope': scope, 'kind': kind}
                    visited += 1
                    if visited >= 500:
                        return snapshot
                except (OSError, PermissionError):
                    snapshot[rel] = {'hash': 'unreadable', 'scope': scope, 'kind': 'unreadable'}
    return snapshot


# Backwards-compatible re-export: ConfigMonitor now lives in
# nerveforge/config/monitor.py, which imports this module lazily inside its
# default scan — so this direction of the import has to stay here, at the end.
from .config.monitor import ConfigMonitor  # noqa: E402,F401
