/* Russian and English strings in one place.
 *
 * English is canonical, matching the documentation: the docs are written in
 * English and Russian mirrors them. The panel follows the same rule so a new
 * screen is written once with both languages side by side.
 *
 * Keys are flat and dotted so a missing translation is obvious in review; `t()`
 * falls back to English and then to the key itself instead of rendering
 * "undefined" in the UI.
 */

const STRINGS = {
  ru: {
    'app.name': 'NerveForge',
    'app.tagline': 'WORKBENCH',

    'nav.group.work': 'Работа',
    'nav.group.system': 'Система',
    'nav.overview': 'Обзор',
    'nav.console': 'Терминал',
    'nav.files': 'Файлы',
    'nav.queue': 'Очередь',
    'nav.logs': 'Журнал',
    'nav.settings': 'Настройки',

    'status.online': 'Подключено',
    'status.offline': 'Нет связи',
    'status.unauthorized': 'Токен не подошёл',
    'status.connecting': 'Подключение…',

    'overview.title': 'Обзор',
    'overview.subtitle': 'Состояние станции, доступ и адреса — всё на одном экране.',

    'access.title': 'Полный доступ',
    'access.subtitle': 'Произвольный shell без песочницы и подтверждений',
    'access.phrase': 'Кодовая фраза',
    'access.phraseHint': 'Кодовая фраза задана сервером: нажмите, чтобы показать',
    'access.phraseShow': 'Показать {phrase}',
    'access.phraseHide': 'Скрыть фразу',
    'access.minutes': 'Длительность, мин',
    'access.enable': 'Включить',
    'access.restart': 'Перезапустить',
    'access.disable': 'Выключить сейчас',
    'access.on': 'АКТИВЕН',
    'access.off': 'ВЫКЛЮЧЕН',
    'access.timerIdle': 'Таймер не активен',
    'access.timer': 'Осталось ~{minutes} мин · простой {idle} мин',
    'access.badMinutes': 'Длительность должна быть от 1 до 1440 минут',
    'access.badPhrase': 'Кодовая фраза не совпала',
    'access.enabled': 'Полный доступ включён',
    'access.disabled': 'Полный доступ выключен, процессы остановлены',

    'stat.tunnel': 'Туннель',
    'stat.token': 'Токен',
    'stat.workspace': 'Рабочая папка',
    'stat.none': 'нет',
    'stat.copy': 'Копировать',
    'stat.reveal': 'Показать',
    'stat.hide': 'Скрыть',
    'stat.capsLine': 'tailscale {tailscale} · cloudflared {cloudflared} · bwrap {bwrap}',

    'tunnel.apply': 'Применить',
    'tunnel.mode.cloudflared': 'Cloudflare Quick Tunnel',
    'tunnel.mode.tailscale': 'Tailscale Funnel',
    'tunnel.mode.none': 'Только локально',
    'tunnel.requested': 'Запрос на {mode} отправлен, жду применения…',
    'tunnel.active': 'Туннель {mode} активен: {url}',
    'tunnel.off': 'Туннель отключён (локальный режим)',
    'tunnel.failed': 'Ошибка переключения туннеля: {error}',
    'tunnel.missing': 'Не установлено: {mode}. Установите программу и повторите.',
    'tunnel.error': 'Туннель не переключился: {error}',
    'tunnel.timeout': 'истекло время ожидания',
    'tunnel.install': 'Скачать cloudflared',
    'tunnel.installing': 'Скачиваю…',
    'tunnel.installed': 'Скачано',
    'tunnel.installedAt': 'cloudflared установлен: {path}',
    'tunnel.installHint': 'Скачать в папку данных, без root и без изменения PATH',
    'auth.unauthorized': 'Токен не принят. Возьмите его из баннера в терминале или из Настроек.',
    'auth.tokenMissing': 'Панель не получила токен автоматически. Вставьте его на экране «Настройки».',

    'console.title': 'Терминал',
    'console.subtitle': 'Команды выполняются на этой машине в выбранной оболочке.',
    'console.shell': 'Оболочка',
    'console.cwd': 'Рабочая папка',
    'console.cwdPlaceholder': 'по умолчанию — домашняя папка',
    'console.timeout': 'Таймаут, с',
    'console.placeholder': 'Например: git status или Get-ChildItem',
    'console.run': 'Выполнить',
    'console.stop': 'Стоп',
    'console.idle': 'Включите полный доступ, чтобы выполнять команды',
    'console.running': 'Команда выполняется…',
    'console.ready': 'Полный доступ активен — подтверждения не требуются',
    'console.badTimeout': 'Таймаут должен быть от 1 до 3600 секунд',
    'console.done': 'Команда завершена',
    'console.stopped': 'Полный доступ выключен, дерево процессов остановлено',
    'console.empty': '// вывод команд появится здесь',

    'files.title': 'Файлы',
    'files.subtitle': 'Правки внутри рабочей папки; при перезаписи создаётся бэкап.',
    'files.sandboxToggle': 'Песочница YOLO',
    'files.filter': 'Фильтр…',
    'files.up': 'Наверх',
    'files.refresh': 'Обновить',
    'files.open': 'Открыть',
    'files.openPlaceholder': 'путь внутри рабочей папки',
    'files.noFile': 'Файл не выбран',
    'files.noFileHint': 'Файл откроется здесь',
    'files.save': 'Сохранить',
    'files.footer': 'UTF-8 · до 256 KiB · бэкап при перезаписи',
    'files.empty': 'Пусто или ничего не найдено',
    'files.locked': 'Включите полный доступ или песочницу YOLO',
    'files.dirty': 'Есть несохранённые изменения',
    'files.saved': 'Файл сохранён',
    'files.discard': 'Отбросить несохранённые изменения?',
    'files.sandboxPlaceholder': 'команда в Bubblewrap (Linux)',
    'files.sandboxRun': 'Запустить в песочнице',
    'files.sandboxSent': 'Задача отправлена…',
    'files.backup': 'Бэкап: {path}',

    'queue.title': 'Очередь подтверждений',
    'queue.subtitle': 'Команды из чата ждут вашего решения.',
    'queue.empty': 'Очередь пуста',
    'queue.approve': 'Разрешить',
    'queue.reject': 'Отклонить',
    'queue.cwd': 'cwd: {cwd}',

    'logs.title': 'Журнал',
    'logs.subtitle': 'HTTP-запросы и события аудита.',
    'logs.requests': 'HTTP-запросы',
    'logs.events': 'События аудита',
    'logs.filter': 'Фильтр пути',
    'logs.noRequests': 'Запросов пока нет',
    'logs.noEvents': 'Событий пока нет',
    'logs.refresh': 'Обновить',

    'settings.title': 'Настройки',
    'settings.subtitle': 'Внешний вид, язык и сеанс. Хранится в этом браузере.',
    'settings.theme': 'Тема',
    'settings.theme.help': 'Тёмная по умолчанию; светлая для яркого окружения.',
    'settings.dark': 'Тёмная',
    'settings.light': 'Светлая',
    'settings.density': 'Плотность',
    'settings.density.help': 'Компактная показывает больше строк на экране.',
    'settings.comfortable': 'Обычная',
    'settings.compact': 'Компактная',
    'settings.language': 'Язык интерфейса',
    'settings.language.help': 'Английский — основной, русский — зеркало документации.',
    'settings.session': 'Сеанс',
    'settings.session.help': 'Токен хранится в localStorage этого браузера.',
    'settings.forget': 'Забыть токен',
    'settings.forgot': 'Сеанс отключён',
    'settings.connect': 'Подключить',
    'settings.tokenPlaceholder': 'Токен (для удалённой панели)',
    'settings.version': 'Версия',

    'notice.public': 'Публичная загрузка текстовых файлов включена без токена.',
    'notice.publicHelp': 'Любой, кто знает адрес, может создать новый файл с разрешённым расширением в корне рабочей папки. Файлы только создаются, не перезаписываются. Эндпоинты: POST /api/public/assets и POST /api/public/scripts.',

    'toast.copied': '{label} скопировано',
    'toast.copyFailed': 'Не удалось скопировать (разрешите доступ к буферу)',
    'toast.connected': 'Подключение обновлено',
    'toast.enterToken': 'Введите токен',
  },

  en: {
    'app.name': 'NerveForge',
    'app.tagline': 'WORKBENCH',

    'nav.group.work': 'Work',
    'nav.group.system': 'System',
    'nav.overview': 'Overview',
    'nav.console': 'Terminal',
    'nav.files': 'Files',
    'nav.queue': 'Queue',
    'nav.logs': 'Journal',
    'nav.settings': 'Settings',

    'status.online': 'Connected',
    'status.offline': 'No connection',
    'status.unauthorized': 'Token rejected',
    'status.connecting': 'Connecting…',

    'overview.title': 'Overview',
    'overview.subtitle': 'Station state, access and addresses on one screen.',

    'access.title': 'Full access',
    'access.subtitle': 'Arbitrary shell without sandbox or confirmations',
    'access.phrase': 'Passphrase',
    'access.phraseHint': 'The passphrase comes from the server: click to reveal',
    'access.phraseShow': 'Reveal {phrase}',
    'access.phraseHide': 'Hide the passphrase',
    'access.minutes': 'Duration, min',
    'access.enable': 'Enable',
    'access.restart': 'Restart',
    'access.disable': 'Disable now',
    'access.on': 'ARMED',
    'access.off': 'DISARMED',
    'access.timerIdle': 'Timer inactive',
    'access.timer': '~{minutes} min left · {idle} min idle',
    'access.badMinutes': 'Duration must be between 1 and 1440 minutes',
    'access.badPhrase': 'Passphrase did not match',
    'access.enabled': 'Full access enabled',
    'access.disabled': 'Full access disabled, processes stopped',

    'stat.tunnel': 'Tunnel',
    'stat.token': 'Token',
    'stat.workspace': 'Workspace',
    'stat.none': 'none',
    'stat.copy': 'Copy',
    'stat.reveal': 'Reveal',
    'stat.hide': 'Hide',
    'stat.capsLine': 'tailscale {tailscale} · cloudflared {cloudflared} · bwrap {bwrap}',

    'tunnel.apply': 'Apply',
    'tunnel.mode.cloudflared': 'Cloudflare Quick Tunnel',
    'tunnel.mode.tailscale': 'Tailscale Funnel',
    'tunnel.mode.none': 'Local only',
    'tunnel.requested': 'Requested {mode}, waiting for it to apply…',
    'tunnel.active': '{mode} tunnel active: {url}',
    'tunnel.off': 'Tunnel disabled (local mode)',
    'tunnel.failed': 'Tunnel switch failed: {error}',
    'tunnel.missing': 'Not installed: {mode}. Install it and try again.',
    'tunnel.error': 'The tunnel did not switch: {error}',
    'tunnel.timeout': 'timed out',
    'tunnel.install': 'Download cloudflared',
    'tunnel.installing': 'Downloading…',
    'tunnel.installed': 'Downloaded',
    'tunnel.installedAt': 'cloudflared installed at {path}',
    'tunnel.installHint': 'Download into the data directory; no root, no PATH change',
    'auth.unauthorized': 'The token was rejected. Copy it from the terminal banner or enter it in Settings.',
    'auth.tokenMissing': 'The panel could not fetch a token on its own. Paste it on the Settings screen.',

    'console.title': 'Terminal',
    'console.subtitle': 'Commands run on this machine in the selected shell.',
    'console.shell': 'Shell',
    'console.cwd': 'Working directory',
    'console.cwdPlaceholder': 'defaults to the home directory',
    'console.timeout': 'Timeout, s',
    'console.placeholder': 'For example: git status or Get-ChildItem',
    'console.run': 'Run',
    'console.stop': 'Stop',
    'console.idle': 'Enable full access to run commands',
    'console.running': 'Command running…',
    'console.ready': 'Full access active — no confirmations required',
    'console.badTimeout': 'Timeout must be between 1 and 3600 seconds',
    'console.done': 'Command finished',
    'console.stopped': 'Full access disabled, process tree stopped',
    'console.empty': '// command output appears here',

    'files.title': 'Files',
    'files.subtitle': 'Edits stay inside the workspace; overwriting creates a backup.',
    'files.sandboxToggle': 'YOLO sandbox',
    'files.filter': 'Filter…',
    'files.up': 'Up',
    'files.refresh': 'Refresh',
    'files.open': 'Open',
    'files.openPlaceholder': 'path inside the workspace',
    'files.noFile': 'No file selected',
    'files.noFileHint': 'The file opens here',
    'files.save': 'Save',
    'files.footer': 'UTF-8 · up to 256 KiB · backup on overwrite',
    'files.empty': 'Empty or nothing matched',
    'files.locked': 'Enable full access or the YOLO sandbox',
    'files.dirty': 'Unsaved changes',
    'files.saved': 'File saved',
    'files.discard': 'Discard unsaved changes?',
    'files.sandboxPlaceholder': 'command in Bubblewrap (Linux)',
    'files.sandboxRun': 'Run in sandbox',
    'files.sandboxSent': 'Job submitted…',
    'files.backup': 'Backup: {path}',

    'queue.title': 'Approval queue',
    'queue.subtitle': 'Commands from the chat wait for your decision.',
    'queue.empty': 'Queue is empty',
    'queue.approve': 'Approve',
    'queue.reject': 'Reject',
    'queue.cwd': 'cwd: {cwd}',

    'logs.title': 'Journal',
    'logs.subtitle': 'HTTP requests and audit events.',
    'logs.requests': 'HTTP requests',
    'logs.events': 'Audit events',
    'logs.filter': 'Filter path',
    'logs.noRequests': 'No requests yet',
    'logs.noEvents': 'No events yet',
    'logs.refresh': 'Refresh',

    'settings.title': 'Settings',
    'settings.subtitle': 'Appearance, language and session. Stored in this browser.',
    'settings.theme': 'Theme',
    'settings.theme.help': 'Dark by default; light for bright environments.',
    'settings.dark': 'Dark',
    'settings.light': 'Light',
    'settings.density': 'Density',
    'settings.density.help': 'Compact fits more rows on screen.',
    'settings.comfortable': 'Comfortable',
    'settings.compact': 'Compact',
    'settings.language': 'Interface language',
    'settings.language.help': 'English is canonical; Russian mirrors the documentation.',
    'settings.session': 'Session',
    'settings.session.help': 'The token is stored in this browser localStorage.',
    'settings.forget': 'Forget token',
    'settings.forgot': 'Session closed',
    'settings.connect': 'Connect',
    'settings.tokenPlaceholder': 'Token (for a remote panel)',
    'settings.version': 'Version',

    'notice.public': 'Anonymous text upload is enabled without a token.',
    'notice.publicHelp': 'Anyone who knows the address can create a new file with an allowed extension in the workspace root. Files are created, never overwritten. Endpoints: POST /api/public/assets and POST /api/public/scripts.',

    'toast.copied': '{label} copied',
    'toast.copyFailed': 'Copy failed (allow clipboard access)',
    'toast.connected': 'Connection updated',
    'toast.enterToken': 'Enter a token',
  },
};

export const LOCALES = ['en', 'ru'];
const DEFAULT_LOCALE = 'en';

export function createI18n() {
  let locale = DEFAULT_LOCALE;

  const table = (lang) => STRINGS[lang] || STRINGS[DEFAULT_LOCALE];

  return {
    get locale() { return locale; },

    setLocale(next) {
      locale = LOCALES.includes(next) ? next : DEFAULT_LOCALE;
      document.documentElement.lang = locale;
      return locale;
    },

    /** Translate `key`, interpolating `{name}` placeholders. */
    t(key, vars) {
      let text = table(locale)[key];
      if (text === undefined) text = STRINGS[DEFAULT_LOCALE][key];
      if (text === undefined) return key;
      if (!vars) return text;
      return text.replace(/\{(\w+)\}/g, (match, name) => (
        Object.hasOwn(vars, name) ? String(vars[name]) : match
      ));
    },

    /** Keys missing from a locale — used by the panel's own test suite. */
    missing(lang) {
      return Object.keys(STRINGS[DEFAULT_LOCALE]).filter((key) => !Object.hasOwn(table(lang), key));
    },

    keys() { return Object.keys(STRINGS[DEFAULT_LOCALE]); },
  };
}
