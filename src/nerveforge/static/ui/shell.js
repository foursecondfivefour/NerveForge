/* Application shell: builds the rail and the top bar, owns the router, and
 * calls each view's paint functions when the store changes.
 *
 * The old panel attached listeners at module scope and switched panels by
 * toggling a `.current` class on every section. Here a view mounts once and
 * exposes `paints`; the shell decides when they run, so a refresh cannot fire
 * into a view that is not on screen.
 *
 * View contract:
 *   mount(section) -> { paints: [fn(state, changed)] }   builds DOM, no network
 *   onShow()       optional; the view became visible and the session is ready,
 *                  so this is where it loads its data
 *   onMount()      optional; focus the primary control after a user navigation
 *
 * `changed` is the list of store keys that changed, or `null` for "paint
 * everything" (first paint, navigation, language change).
 */
import { el, byId, setText, setAttr, fill } from './core/dom.js';
import { createApi } from './core/api.js';
import { createController } from './core/controller.js';
import { createOverview } from './views/overview.js';
import { createConsole } from './views/console.js';
import { createFiles } from './views/files.js';
import { createQueue } from './views/queue.js';
import { createLogs } from './views/logs.js';
import { createSkills } from './views/skills.js';
import { createMcp } from './views/mcp.js';
import { createSettings, readPreferences, applyPreferences, savePreference } from './views/settings.js';

const ROUTES = [
  { id: 'overview', group: 'nav.group.work', ico: '◎' },
  { id: 'console', group: null, ico: '›_' },
  { id: 'files', group: null, ico: '▤' },
  { id: 'queue', group: null, ico: '✓' },
  { id: 'skills', group: 'nav.group.toolbox', ico: '⚒' },
  { id: 'mcp', group: null, ico: '⇄' },
  { id: 'logs', group: 'nav.group.system', ico: '≡' },
  { id: 'settings', group: null, ico: '⚙' },
];

const TOKEN_KEY = 'nerveForgeToken';
const TOAST_MS = { ok: 4500, warn: 6500, error: 8000 };

export function mount({ store, i18n }) {
  const t = (key, vars) => i18n.t(key, vars);

  /* ------------------------------------------------------------- toasts */
  const toastRegion = el('div', {
    cls: 'toasts', attrs: { id: 'toastRegion', 'aria-live': 'polite', 'aria-relevant': 'additions' },
  });
  document.body.appendChild(toastRegion);

  /**
   * Show a transient message.
   * @param {string} message
   * @param {'ok'|'warn'|'error'} [kind]
   * @param {{label: string, run: Function}} [action]  one optional button, e.g. Undo
   */
  function toast(message, kind = 'ok', action = null) {
    const close = el('button', {
      cls: 'close', attrs: { type: 'button', 'aria-label': t('toast.close'), title: t('toast.close') },
      text: '×',
    });
    const node = el('div', {
      cls: 'toast', dataset: { kind: kind === 'ok' ? null : kind },
      attrs: { role: kind === 'error' ? 'alert' : 'status' },
      children: [
        el('span', { cls: 'msg', text: message }),
        action ? el('button', {
          cls: 'btn', attrs: { type: 'button' }, dataset: { size: 'sm', variant: 'ghost' },
          text: action.label,
          on: { click: () => { node.remove(); action.run(); } },
        }) : null,
        close,
      ],
    });
    close.addEventListener('click', () => node.remove());
    toastRegion.appendChild(node);
    // Never more than five on screen: a failing poll must not bury the page.
    while (toastRegion.children.length > 5) toastRegion.firstElementChild.remove();
    setTimeout(() => node.remove(), (TOAST_MS[kind] || TOAST_MS.ok) + (action ? 4000 : 0));
  }

  /* --------------------------------------------------------- preferences */
  const prefs = readPreferences();
  applyPreferences(prefs);
  i18n.setLocale(prefs.locale);
  store.update({ theme: prefs.theme, density: prefs.density, locale: prefs.locale });

  /* ------------------------------------------------------------ services */
  const api = createApi(store, i18n);
  const controller = createController({ store, api, i18n, toast });

  /**
   * Apply and persist preferences. The locale is switched *before* the store
   * is told, so the repaint the update triggers already speaks the new
   * language; the old order painted once in the old language and then rebuilt.
   */
  function setPreferences(patch) {
    const current = store.get();
    const next = {
      theme: current.theme, density: current.density, locale: current.locale, ...patch,
    };
    const localeChanged = next.locale !== current.locale;
    applyPreferences(next);
    savePreference('theme', next.theme);
    savePreference('density', next.density);
    savePreference('locale', next.locale);
    if (localeChanged) i18n.setLocale(next.locale);
    store.update({ theme: next.theme, density: next.density, locale: next.locale });
    if (localeChanged) paintAll();
  }

  const views = {
    overview: createOverview({ store, i18n, controller, toast }),
    console: createConsole({ store, i18n, controller, toast }),
    files: createFiles({ store, i18n, controller, toast }),
    queue: createQueue({ store, i18n, controller, toast }),
    skills: createSkills({ store, i18n, controller, toast }),
    mcp: createMcp({ store, i18n, controller, toast }),
    logs: createLogs({ store, i18n, controller, toast }),
    settings: createSettings({ store, i18n, controller, toast, onPreferences: setPreferences }),
  };

  /* ------------------------------------------------------------- markers */
  const navItems = new Map();
  const groupLabels = [];
  const mounts = new Map();
  let activeRoute = '';
  // Set once the session has a token and the first refresh ran. Before that a
  // view's onShow would only collect 401s — which is what the Skills and MCP
  // screens used to do on every page load, behind the operator's back.
  let ready = false;

  function mountView(id) {
    const mounted = mounts.get(id);
    mounted.node.replaceChildren();
    const result = views[id].mount(mounted.node);
    mounted.paints = (result && result.paints) || [];
    mounted.stale = false;
  }

  function go(route, { focus = true } = {}) {
    const next = views[route] ? route : 'overview';
    if (next === activeRoute) return;
    activeRoute = next;
    store.update({ route: next });
    if (location.hash !== `#${next}`) history.replaceState(null, '', `#${next}`);

    for (const [id, item] of navItems) {
      if (id === next) item.setAttribute('aria-current', 'page');
      else item.removeAttribute('aria-current');
    }
    for (const [id, mounted] of mounts) {
      if (id === next) mounted.node.setAttribute('data-active', '');
      else mounted.node.removeAttribute('data-active');
    }
    // A view built before a language change is rebuilt on its way in.
    if (mounts.get(next) && mounts.get(next).stale) mountView(next);
    paintTitle();
    paintView(next, null);
    const view = views[next];
    if (ready && view.onShow) view.onShow();
    if (focus && view.onMount) view.onMount();
  }

  function paintView(id, changed) {
    const mounted = mounts.get(id);
    if (!mounted) return;
    const state = store.get();
    for (const paint of mounted.paints) paint(state, changed);
  }

  function paintTitle() {
    if (!activeRoute) return;
    const title = t(`nav.${activeRoute}`);
    setText(byId('crumb'), title);
    document.title = `${title} · ${t('app.name')}`;
  }

  /* ---------------------------------------------------------------- rail */
  function buildRail() {
    const nav = el('nav', { cls: 'rail-nav', attrs: { 'aria-label': t('nav.label') } });
    for (const route of ROUTES) {
      if (route.group) {
        const group = el('div', { cls: 'rail-group', text: t(route.group) });
        groupLabels.push({ node: group, key: route.group });
        nav.appendChild(group);
      }
      const item = el('button', {
        cls: 'nav-item',
        attrs: { type: 'button', 'data-route': route.id, title: t(`nav.${route.id}`) },
        children: [
          el('span', { cls: 'ico', attrs: { 'aria-hidden': 'true' }, text: route.ico }),
          el('span', { cls: 'label', text: t(`nav.${route.id}`) }),
          route.id === 'queue' ? el('span', { cls: 'count', attrs: { id: 'queueCount' } }) : null,
        ],
        on: { click: () => go(route.id) },
      });
      navItems.set(route.id, item);
      nav.appendChild(item);
    }
    return nav;
  }

  const themeBtn = el('button', {
    cls: 'btn', attrs: { type: 'button', id: 'themeToggle' },
    dataset: { size: 'sm', variant: 'ghost', icon: 'true' }, text: '◐',
    // Reads the store, not the preferences captured at boot: the old handler
    // spread a stale copy and silently switched the language back.
    on: { click: () => setPreferences({ theme: store.get().theme === 'dark' ? 'light' : 'dark' }) },
  });

  function paintThemeButton() {
    const label = store.get().theme === 'dark' ? t('settings.toLight') : t('settings.toDark');
    setAttr(themeBtn, 'title', label);
    setAttr(themeBtn, 'aria-label', label);
  }

  function buildRailFoot() {
    const who = el('div', {
      cls: 'who',
      children: [
        el('b', { attrs: { id: 'connText' }, text: t('status.connecting') }),
        el('small', { attrs: { id: 'osBadge' }, text: '—' }),
      ],
    });
    paintThemeButton();
    return el('div', { cls: 'rail-foot', children: [who, el('div', { cls: 'rail-actions', children: [themeBtn] })] });
  }

  /* -------------------------------------------------------------- layout */
  const tagline = el('small', { text: t('app.tagline') });
  const rail = el('aside', {
    cls: 'rail',
    children: [
      el('div', {
        cls: 'rail-brand',
        children: [
          el('img', { attrs: { src: '/assets/nerveforge-mark.png', alt: '', width: 28, height: 28 } }),
          el('div', {
            cls: 'name',
            children: [el('b', { text: t('app.name') }), tagline],
          }),
        ],
      }),
      buildRail(),
      buildRailFoot(),
    ],
  });

  const connPill = el('span', {
    cls: 'pill', attrs: { id: 'connPill', role: 'status' }, dataset: { state: 'idle' },
    children: [
      el('i', { cls: 'dot', attrs: { 'aria-hidden': 'true' } }),
      el('span', { attrs: { id: 'connLabel' }, text: t('status.connecting') }),
    ],
  });
  const armedPill = el('span', {
    cls: 'pill', attrs: { id: 'armedPill', hidden: '' }, dataset: { state: 'warn' },
    children: [el('span', { attrs: { 'aria-hidden': 'true' }, text: '⚡' }), el('span', { attrs: { id: 'armedLabel' } })],
  });
  armedPill.addEventListener('click', () => go('overview'));

  const topbar = el('header', {
    cls: 'topbar',
    children: [
      el('div', {
        cls: 'cluster',
        children: [
          el('h1', { attrs: { id: 'crumb' }, text: t('nav.overview') }),
          el('span', { cls: 'sub', attrs: { id: 'crumbSub' }, text: `· ${t('app.name')}` }),
        ],
      }),
      el('div', { cls: 'spacer' }),
      el('div', { cls: 'cluster', children: [armedPill, connPill] }),
    ],
  });

  const work = el('main', { cls: 'work', attrs: { id: 'main', tabindex: '-1' } });
  const main = el('div', { cls: 'main', children: [topbar, work] });
  const root = el('div', { cls: 'app', children: [rail, main] });

  const skip = el('a', { cls: 'skip-link', attrs: { href: '#main' }, text: t('nav.skip') });
  skip.addEventListener('click', (event) => {
    // The router owns the hash; a plain anchor jump would navigate to "main".
    event.preventDefault();
    work.focus();
  });

  /** Mount every view once into its own section; only the active one displays. */
  function buildViews() {
    for (const route of ROUTES) {
      const section = el('section', {
        cls: 'view', dataset: { view: route.id }, attrs: { 'aria-label': t(`nav.${route.id}`) },
      });
      mounts.set(route.id, { node: section, paints: [], stale: false });
      work.appendChild(section);
      mountView(route.id);
    }
  }

  /** Re-translate the chrome after a language change, keeping the active route. */
  function paintAll() {
    document.documentElement.lang = i18n.locale;
    paintTitle();
    setText(tagline, t('app.tagline'));
    setText(byId('crumbSub'), `· ${t('app.name')}`);
    setText(skip, t('nav.skip'));
    for (const { node, key } of groupLabels) setText(node, t(key));
    for (const route of ROUTES) {
      const item = navItems.get(route.id);
      if (!item) continue;
      const label = item.querySelector('.label');
      if (label) setText(label, t(`nav.${route.id}`));
      setAttr(item, 'title', t(`nav.${route.id}`));
    }
    paintThemeButton();
    paintConnection(store.get());
    // Views own their own markup, so a language change rebuilds them: the
    // active one now, the rest when they are next opened. Before, only the
    // active one was rebuilt and the others kept the old language for good.
    for (const [id, mounted] of mounts) {
      setAttr(mounted.node, 'aria-label', t(`nav.${id}`));
      if (id === activeRoute) {
        mountView(id);
        mounted.node.setAttribute('data-active', '');
        paintView(id, null);
        if (ready && views[id].onShow) views[id].onShow();
      } else {
        mounted.stale = true;
      }
    }
  }

  function paintConnection(state) {
    const conn = byId('connLabel');
    const pill = byId('connPill');
    const text = byId('connText');
    let label = t('status.connecting');
    let stateName = 'idle';
    if (state.connected) { label = t('status.online'); stateName = 'ok'; }
    else if (state.connectionError) {
      label = state.connectionStatus === 401 ? t('status.unauthorized') : t('status.offline');
      stateName = 'danger';
    }
    setText(conn, label);
    setText(text, label);
    if (pill) {
      setAttr(pill, 'data-state', stateName);
      setAttr(pill, 'title', state.connected ? '' : state.connectionError || '');
    }

    const badge = byId('osBadge');
    if (badge) {
      const platform = state.platform;
      const shells = ((platform && platform.shells) || []).map((shell) => shell.label).join(' / ');
      const textValue = platform ? `${platform.label || platform.os}${shells ? ` · ${shells}` : ''}` : '—';
      setText(badge, textValue);
      setAttr(badge, 'title', textValue);
    }

    const count = byId('queueCount');
    const pending = (state.pending || []).length;
    // `.count:empty` hides the badge; "0" is not news worth a coloured pill.
    if (count) setText(count, pending ? String(pending) : '');

    // Full access is the one state that must be visible from every screen.
    setAttr(armedPill, 'hidden', state.armed ? null : '');
    if (state.armed) {
      setText(byId('armedLabel'), t('access.topbar', {
        minutes: Math.max(1, Math.ceil(Number(state.secondsRemaining || 0) / 60)),
      }));
    }
    paintThemeButton();
  }

  /* -------------------------------------------------------------- render */
  function render(state, changed) {
    paintConnection(state);
    if (activeRoute) paintView(activeRoute, changed);
  }

  /* ---------------------------------------------------------------- boot */
  async function start() {
    buildViews();
    fill(document.body, []);  // drop the static skeleton
    document.body.append(skip, root, toastRegion);

    go(location.hash.replace('#', '') || 'overview', { focus: false });

    window.addEventListener('hashchange', () => {
      go(location.hash.replace('#', '') || 'overview');
    });
    // An unsaved edit is the one thing a reload must not lose silently.
    window.addEventListener('beforeunload', (event) => {
      if (store.get().fileDirty) {
        event.preventDefault();
        event.returnValue = '';
      }
    });

    store.subscribe(render);

    let saved = '';
    try { saved = localStorage.getItem(TOKEN_KEY) || ''; } catch (_) { /* private mode */ }
    if (saved) store.update({ token: saved });
    await controller.startSession();
    if (!store.get().token) {
      // Without a token every request is 401 and the panel looks broken. Say so
      // and point at Settings instead of rendering empty screens.
      toast(t('auth.tokenMissing'), 'error', { label: t('nav.settings'), run: () => go('settings') });
    }
    await controller.refreshAll();
    controller.startPolling();
    controller.refreshEvents().catch(() => {});
    controller.refreshRequests().catch(() => {});

    ready = true;
    paintConnection(store.get());
    paintView(activeRoute, null);
    const view = views[activeRoute];
    if (view && view.onShow) view.onShow();
  }

  start();
}
