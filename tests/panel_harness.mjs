// Behavioural checks for the panel's logic modules, run by
// tests/test_panel_review.py with `node tests/panel_harness.mjs <repo root>`.
//
// The modules are plain ES modules with no build step, so they can be imported
// here as they are served. The DOM-free ones (store, controller) run against a
// fake API; dom.js gets a minimal fake document. Each scenario imports fresh
// module instances (a query string defeats the module cache), because the
// store keeps its state at module level.
import { pathToFileURL } from 'node:url';
import path from 'node:path';

const root = process.argv[2];
let counter = 0;
const load = (relative) => import(
  pathToFileURL(path.join(root, 'src/nerveforge/static/ui', relative)).href + `?n=${counter += 1}`,
);

function fakeStorage({ broken = false } = {}) {
  const data = new Map();
  return {
    data,
    getItem: (key) => { if (broken) throw new Error('SecurityError'); return data.get(key) ?? null; },
    setItem: (key, value) => { if (broken) throw new Error('SecurityError'); data.set(key, String(value)); },
    removeItem: (key) => { if (broken) throw new Error('SecurityError'); data.delete(key); },
  };
}

/** A fake transport that records every call together with the token in use. */
function fakeApi(store, routes = {}, bootstrap = { token: '', phrase: '' }) {
  const calls = [];
  const answer = (kind, route, options) => {
    calls.push({ kind, path: route, token: store.get().token, body: options && options.body });
    const handler = routes[`${kind} ${route}`] || routes[route];
    if (!handler) return {};
    return typeof handler === 'function' ? handler(options) : handler;
  };
  return {
    calls,
    adminUrl: 'http://127.0.0.1:8767',
    setAdminUrl() {},
    request: async (route, options) => answer('request', route, options),
    admin: async (route, options) => answer('admin', route, options),
    bootstrapSession: async () => bootstrap,
  };
}

const i18n = { t: (key) => key };
const results = {};

async function controllerWith({ routes, bootstrap, storage } = {}) {
  globalThis.localStorage = storage || fakeStorage();
  const { createStore } = await load('core/store.js');
  const { createController } = await load('core/controller.js');
  const store = createStore();
  const api = fakeApi(store, routes, bootstrap);
  const toasts = [];
  const controller = createController({ store, api, i18n, toast: (m) => toasts.push(m) });
  return { store, api, controller, toasts };
}

/* forget: both switches go out while the token is still there */
{
  const { store, api, controller } = await controllerWith({
    routes: { '/api/quick': {}, '/api/state': { commands: [] } },
  });
  store.update({ token: 'T'.repeat(40), armed: true, yoloEnabled: true, unlocked: true });
  await controller.forgetSession();
  const stop = api.calls.find((call) => call.path === '/api/full-access/stop');
  const yolo = api.calls.find((call) => call.path === '/yolo/config');
  results.forget = {
    stopToken: stop ? stop.token : null,
    yoloToken: yolo ? yolo.token : null,
    tokenAfter: store.get().token,
    unlockedAfter: store.get().unlocked,
  };
}

/* save: the editor's reference copy follows what was written */
{
  const { store, controller } = await controllerWith({
    routes: { '/api/workspace/write': { result: { backup: null } } },
  });
  store.update({ openFile: 'a.txt', fileContent: 'old', fileDirty: true });
  await controller.writeFile('a.txt', 'new');
  results.save = { fileContent: store.get().fileContent, fileDirty: store.get().fileDirty };
}

/* unlocked mirrors the server: YOLO from /api/state, full access from /api/quick */
{
  let armed = true;
  let yolo = false;
  const { store, controller } = await controllerWith({
    routes: {
      '/api/quick': () => ({ full_access: { armed } }),
      '/api/state': () => ({ commands: [], yolo_enabled: yolo }),
    },
  });
  await controller.refreshAll();
  const whileArmed = store.get().unlocked;
  armed = false;
  await controller.refreshAll();
  const afterExpiry = store.get().unlocked;
  yolo = true;
  await controller.refreshAll();
  const yoloOn = store.get().unlocked;
  await controller.disarmFullAccess();
  results.unlocked = { whileArmed, afterExpiry, yoloOn, afterDisarmWithYolo: store.get().unlocked };
}

/* the panel compares the phrase the way the server does */
{
  const { store, api, controller } = await controllerWith({
    routes: { 'admin /full-access/config': { armed: true } },
  });
  store.update({ phrase: 'Alpha Beta' });
  let error = '';
  try {
    await controller.armFullAccess({ phrase: '  alpha beta ', minutes: 5 });
  } catch (e) { error = e.message; }
  results.phrase = { error, sent: api.calls.some((call) => call.path === '/full-access/config') };
}

/* rotation keeps the value the server stores (trimmed) */
{
  const { store, controller } = await controllerWith({
    routes: { '/api/full-access/passphrase': { ok: true } },
  });
  store.update({ phrase: 'old phrase' });
  await controller.changePhrase('old phrase', '  new phrase here  ');
  results.rotate = { phrase: store.get().phrase };
}

/* the loopback listener is asked on every boot */
{
  const storage = fakeStorage();
  const { store, controller } = await controllerWith({
    storage, bootstrap: { token: 'N'.repeat(40), phrase: 'the phrase' },
  });
  store.update({ token: 'O'.repeat(40) });
  await controller.startSession();
  const rotated = { token: store.get().token[0], phrase: store.get().phrase,
    saved: (storage.data.get('nerveForgeToken') || '')[0] };
  const away = await controllerWith({ bootstrap: { token: '', phrase: '' } });
  away.store.update({ token: 'O'.repeat(40) });
  await away.controller.startSession();
  results.session = { rotated, awayToken: away.store.get().token[0] };
}

/* storage that throws does not stop the session */
{
  const { store, controller } = await controllerWith({
    storage: fakeStorage({ broken: true }), bootstrap: { token: 'B'.repeat(40), phrase: '' },
  });
  let error = '';
  try {
    await controller.startSession();
    controller.setToken('C'.repeat(40));
  } catch (e) { error = e.message; }
  results.storage = { error, token: store.get().token[0] };
}

/* tunnel: a previous failure is not reported as this attempt's */
{
  let polls = 0;
  const { controller } = await controllerWith({
    routes: {
      '/api/tunnel/config': { status: { mode: 'none' } },
      '/api/quick': () => {
        polls += 1;
        return { tunnel: polls < 2 ? { mode: 'none', pending: true, error: null }
          : { mode: 'tailscale', pending: false, url: 'https://x.ts.net', error: null } };
      },
    },
  });
  const realTimeout = globalThis.setTimeout;
  globalThis.setTimeout = (fn) => realTimeout(fn, 0);
  let outcome;
  try { outcome = (await controller.switchTunnel('tailscale')).url; } catch (e) { outcome = `error: ${e.message}`; }
  globalThis.setTimeout = realTimeout;
  results.tunnel = { outcome };
}

/* MCP store: delete and rollback close the tool pane of the server they stop */
{
  const { store, controller } = await controllerWith({
    routes: { '/api/mcp': { connected: [], configured: [], presets: [] },
      '/api/mcp/rollback': { ok: true } },
  });
  store.update({ mcpOpen: 'mine', mcpTool: 'decompile', mcpTools: [{ name: 'decompile' }] });
  await controller.mcpDelete('mine');
  const afterDelete = { open: store.get().mcpOpen, tools: store.get().mcpTools.length };
  store.update({ mcpOpen: 'other', mcpTools: [{ name: 'x' }] });
  await controller.mcpDelete('mine');
  const otherKept = store.get().mcpOpen;
  store.update({ mcpOpen: 'mine', mcpTools: [{ name: 'x' }] });
  await controller.mcpRollback('mine');
  results.storeMcp = { afterDelete, otherKept, afterRollback: store.get().mcpOpen };
}

/* skills store: the finder and the downloaded list follow install and remove */
{
  const { store, controller } = await controllerWith({
    routes: {
      'request /api/skills/downloaded': (options) => (options && options.method === 'POST'
        ? { ok: true, id: 'triage' } : { skills: [] }),
      '/api/skills/downloaded/triage': { ok: true, id: 'triage' },
    },
  });
  store.update({ skillCandidates: [
    { name: 'triage', repository: 'a/b', installed: false },
    { name: 'triage', repository: 'c/d', installed: false },
    { name: 'other', repository: 'e/f', installed: false },
  ] });
  await controller.skillInstall('a/b', 'skills/triage/SKILL.md');
  const installed = store.get().skillCandidates.map((row) => row.installed);
  store.update({ skillChecks: { triage: { state: 'update' }, other: { state: 'current' } },
    openSkill: 'triage', skillsBody: { id: 'triage', body: 'x' } });
  await controller.skillRemove('triage');
  results.storeSkills = {
    installed,
    afterRemove: store.get().skillCandidates.map((row) => row.installed),
    checks: Object.keys(store.get().skillChecks),
    openSkill: store.get().openSkill,
  };
}

/* store: an equal answer is not a change */
{
  const { createStore } = await load('core/store.js');
  const store = createStore();
  const seen = [];
  store.subscribe((state, changed) => seen.push(changed));
  store.update({ platform: { os: 'linux', shells: [{ id: 'bash' }] } });
  store.update({ platform: { os: 'linux', shells: [{ id: 'bash' }] } });
  store.update({ platform: { os: 'linux', shells: [{ id: 'zsh' }] } });
  results.store = { notifications: seen.length };
}

/* dom: boolean properties take the attribute's meaning */
{
  class FakeElement {
    constructor(tag) {
      this.tagName = tag; this.hidden = false; this.spellcheck = true; this.disabled = false;
      this.title = ''; this.attributes = {}; this.children = []; this.dataset = {};
    }
    setAttribute(name, value) { this.attributes[name] = value; }
    addEventListener() {}
    appendChild(child) { this.children.push(child); }
  }
  globalThis.document = { createElement: (tag) => new FakeElement(tag), createTextNode: (t) => t };
  const dom = await load('core/dom.js');
  const hidden = dom.el('button', { attrs: { hidden: '' } });
  const noSpell = dom.el('input', { attrs: { spellcheck: 'false' } });
  const spell = dom.el('input', { attrs: { spellcheck: 'true' } });
  const disabled = dom.el('button', { attrs: { disabled: true } });
  results.dom = {
    hidden: hidden.hidden, noSpell: noSpell.spellcheck, spell: spell.spellcheck, disabled: disabled.disabled,
    safe: typeof dom.safeUrl === 'function'
      ? [dom.safeUrl('https://github.com/a/b'), dom.safeUrl('javascript:alert(1)'),
        dom.safeUrl('data:text/html,x'), dom.safeUrl(' http://example.com/x ')]
      : null,
  };
}

console.log(JSON.stringify(results));
