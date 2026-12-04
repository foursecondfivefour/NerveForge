/* Application shell: builds the rail and the top bar, owns the router, and
 * calls each view's paint functions when the store changes.
 *
 * The old panel attached listeners at module scope and switched panels by
 * toggling a `.current` class on every section. Here a view mounts once and
 * exposes `paints`; the shell decides when they run, so a refresh cannot fire
 * into a view that is not on screen.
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

export function mount({ store, i18n }) {
  /* ------------------------------------------------------------- toasts */
  const toastRegion = el('div', { cls: 'toasts', attrs: { id: 'toastRegion', 'aria-live': 'polite' } });
  document.body.appendChild(toastRegion);

  function toast(message, kind = 'ok') {
    const node = el('div', {
      cls: 'toast', dataset: { kind: kind === 'ok' ? null : kind },
      children: [el('span', { cls: 'msg', text: message })],
    });
    toastRegion.appendChild(node);
    setTimeout(() => node.remove(), 4500);
  }

  /* --------------------------------------------------------- preferences */
  const prefs = readPreferences();
  applyPreferences(prefs);
  store.update({ theme: prefs.theme, density: prefs.density, locale: prefs.locale });
  i18n.setLocale(prefs.locale);

  /* ------------------------------------------------------------ services */
  const api = createApi(store, i18n);
  const controller = createController({ store, api, i18n, toast });

  function setPreferences(next) {
    applyPreferences(next);
    savePreference('theme', next.theme);
    savePreference('density', next.density);
    savePreference('locale', next.locale);
    store.update({ theme: next.theme, density: next.density, locale: next.locale });
    i18n.setLocale(next.locale);
    paintAll();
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
  const mounts = new Map();
  let activeRoute = '';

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
    const title = i18n.t(`nav.${next}`);
    setText(byId('crumb'), title);
    document.title = `${title} · ${i18n.t('app.name')}`;
    paintView(next);
    if (focus) {
      const view = views[next];
      if (view.onMount) view.onMount();
    }
  }

  function paintView(id) {
    const mounted = mounts.get(id);
    if (!mounted) return;
    for (const paint of mounted.paints) paint();
  }

  /* ---------------------------------------------------------------- rail */
  function buildRail() {
    const nav = el('nav', { cls: 'rail-nav', attrs: { 'aria-label': i18n.t('nav.overview') } });
    for (const route of ROUTES) {
      if (route.group) {
        nav.appendChild(el('div', { cls: 'rail-group', text: i18n.t(route.group) }));
      }
      const item = el('button', {
        cls: 'nav-item', attrs: { type: 'button', 'data-route': route.id },
        children: [
          el('span', { cls: 'ico', attrs: { 'aria-hidden': 'true' }, text: route.ico }),
          el('span', { cls: 'label', text: i18n.t(`nav.${route.id}`) }),
          route.id === 'queue' ? el('span', { cls: 'count', attrs: { id: 'queueCount' } }) : null,
        ],
        on: { click: () => go(route.id) },
      });
      navItems.set(route.id, item);
      nav.appendChild(item);
    }
    return nav;
  }

  function buildRailFoot() {
    const who = el('div', {
      cls: 'who',
      children: [
        el('b', { attrs: { id: 'connText' }, text: i18n.t('status.connecting') }),
        el('small', { attrs: { id: 'osBadge' }, text: '—' }),
      ],
    });
    const themeBtn = el('button', {
      cls: 'btn', attrs: { type: 'button', title: '◐', 'aria-label': '◐' },
      dataset: { size: 'sm', variant: 'ghost', icon: 'true' }, text: '◐',
      on: {
        click: () => setPreferences({
          ...prefs,
          theme: document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark',
        }),
      },
    });
    return el('div', { cls: 'rail-foot', children: [who, el('div', { cls: 'rail-actions', children: [themeBtn] })] });
  }

  /* -------------------------------------------------------------- layout */
  const rail = el('aside', {
    cls: 'rail',
    children: [
      el('div', {
        cls: 'rail-brand',
        children: [
          el('img', { attrs: { src: '/assets/nerveforge-mark.png', alt: '', width: 28, height: 28 } }),
          el('div', {
            cls: 'name',
            children: [
              el('b', { text: i18n.t('app.name') }),
              el('small', { text: i18n.t('app.tagline') }),
            ],
          }),
        ],
      }),
      buildRail(),
      buildRailFoot(),
    ],
  });

  const connPill = el('span', {
    cls: 'pill', attrs: { id: 'connPill' }, dataset: { state: 'idle' },
    children: [
      el('i', { cls: 'dot', attrs: { 'aria-hidden': 'true' } }),
      el('span', { attrs: { id: 'connLabel' }, text: i18n.t('status.connecting') }),
    ],
  });

  const topbar = el('header', {
    cls: 'topbar',
    children: [
      el('div', {
        cls: 'cluster',
        children: [
          el('h1', { attrs: { id: 'crumb' }, text: i18n.t('nav.overview') }),
          el('span', { cls: 'sub', text: `· ${i18n.t('app.name')}` }),
        ],
      }),
      el('div', { cls: 'spacer' }),
      el('div', { cls: 'cluster', children: [connPill] }),
    ],
  });

  const work = el('div', { cls: 'work', attrs: { id: 'main' } });
  const main = el('div', { cls: 'main', children: [topbar, work] });
  const root = el('div', { cls: 'app', children: [rail, main] });

  const skip = el('a', { cls: 'skip-link', attrs: { href: '#main' }, text: '→' });

  /** Mount every view once into its own section; only the active one displays. */
  function buildViews() {
    for (const route of ROUTES) {
      const view = views[route.id];
      const section = el('section', {
        cls: 'view', dataset: { view: route.id }, attrs: { 'aria-label': i18n.t(`nav.${route.id}`) },
      });
      mounts.set(route.id, { node: section, paints: [] });
      work.appendChild(section);
      const mounted = view.mount(section);
      mounts.set(route.id, { node: section, paints: (mounted && mounted.paints) || [] });
    }
  }

  /** Rebuild the chrome after a language change, keeping the active route. */
  function paintAll() {
    document.documentElement.lang = i18n.locale;
    setText(byId('crumb'), i18n.t(`nav.${activeRoute}`));
    for (const route of ROUTES) {
      const item = navItems.get(route.id);
      if (!item) continue;
      const label = item.querySelector('.label');
      if (label) setText(label, i18n.t(`nav.${route.id}`));
    }
    const conn = store.get();
    paintConnection(conn);
    for (const [id, mounted] of mounts) {
      if (id === activeRoute) {
        // Views own their own markup, so a language change remounts them.
        mounted.node.replaceChildren();
        const refreshed = views[id].mount(mounted.node);
        mounted.paints = (refreshed && refreshed.paints) || [];
        mounted.node.setAttribute('data-active', '');
      }
    }
  }

  function paintConnection(state) {
    const conn = byId('connLabel');
    const pill = byId('connPill');
    const text = byId('connText');
    let label = i18n.t('status.connecting');
    let stateName = 'idle';
    if (state.connected) { label = i18n.t('status.online'); stateName = 'ok'; }
    else if (state.connectionError) {
      label = state.connectionError === 'unauthorized' || state.connectionError === 'HTTP 401'
        ? i18n.t('status.unauthorized')
        : i18n.t('status.offline');
      stateName = 'danger';
    }
    setText(conn, label);
    setText(text, label);
    if (pill) setAttr(pill, 'data-state', stateName);

    const badge = byId('osBadge');
    if (badge) {
      const platform = state.platform;
      const shells = ((platform && platform.shells) || []).map((shell) => shell.label).join(' / ');
      setText(badge, platform ? `${platform.label || platform.os}${shells ? ` · ${shells}` : ''}` : '—');
    }

    const count = byId('queueCount');
    if (count) setText(count, String((state.pending || []).length));
  }

  /* -------------------------------------------------------------- render */
  function render(state, changed) {
    paintConnection(state);
    if (activeRoute) paintView(activeRoute);
    if (changed.includes('locale')) paintAll();
  }

  /* ---------------------------------------------------------------- boot */
  async function start() {
    buildViews();
    fill(document.body, []);  // drop the static skeleton
    document.body.append(skip, root, toastRegion);

    if (location.hash) {
      const initial = location.hash.replace('#', '');
      if (views[initial]) activeRoute = '';
    }
    go(location.hash.replace('#', '') || 'overview', { focus: false });

    window.addEventListener('hashchange', () => {
      go(location.hash.replace('#', '') || 'overview');
    });

    store.subscribe(render);

    const saved = localStorage.getItem(TOKEN_KEY) || '';
    if (saved) store.update({ token: saved });
    await controller.startSession();
    if (!store.get().token) {
      // Without a token every request is 401 and the panel looks broken. Say so
      // and point at Settings instead of rendering empty screens.
      toast(i18n.t('auth.tokenMissing'), 'error');
    }
    await controller.refreshAll();
    controller.startPolling();
    controller.refreshEvents().catch(() => {});
    controller.refreshRequests().catch(() => {});
    if (store.get().unlocked) controller.listFiles('.').catch(() => {});

    paintConnection(store.get());
    paintView(activeRoute);
  }

  start();
}
