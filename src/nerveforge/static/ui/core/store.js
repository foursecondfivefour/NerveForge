/* Minimal observable store.
 *
 * The old panel kept a dozen module-level `let` variables and every function
 * read and wrote them directly, so it was impossible to say what triggered a
 * re-render. Here state is one object, changed only through `update()`, and
 * subscribers are told which keys changed.
 */

const listeners = new Set();

const initial = {
  /* connection */
  token: '',
  connected: false,
  connectionError: '',
  connectionStatus: 0,
  version: '',
  limits: null,

  /* server facts */
  platform: null,
  capabilities: {},
  tunnel: { mode: 'none', url: null, pending: false, error: null },
  phrase: '',
  adminUrl: '',

  /* full access */
  armed: false,
  armedUntil: 0,
  secondsRemaining: 0,
  fullAccess: null,

  /* workspace */
  yoloEnabled: false,
  unlocked: false,
  cwd: '.',
  entries: [],
  openFile: '',
  fileContent: '',
  fileDirty: false,
  fileStatus: '',

  /* jobs and queues */
  jobRunning: false,
  jobStatus: null,
  pending: [],
  events: [],
  requests: [],

  /* skills */
  skills: [],
  skillsSummary: {},
  openSkill: null,
  skillsBody: null,
  skillState: '',
  skillCandidates: [],
  skillFindError: '',
  downloadedSkills: [],
  skillChecks: {},
  tools: [],
  toolsSummary: {},

  /* mcp */
  mcp: null,
  mcpPresets: [],
  mcpHealth: null,
  mcpCatalogue: [],
  mcpCatalogueError: '',
  mcpOpen: null,
  mcpTools: [],
  mcpTool: null,

  /* ui */
  theme: 'dark',
  density: 'comfortable',
  locale: 'en',
  route: 'overview',
};

let state = { ...initial };

/* Every poll parses a fresh JSON answer, so `platform`, `capabilities`,
 * `tunnel` and friends were new objects every six seconds and counted as
 * changed: the console rebuilt its shell list under an open dropdown and every
 * view repainted for nothing. Plain data is compared by value. */
function same(a, b) {
  if (a === b) return true;
  if (!a || !b || typeof a !== 'object' || typeof b !== 'object') return false;
  try { return JSON.stringify(a) === JSON.stringify(b); } catch (_) { return false; }
}

export function createStore() {
  return {
    get: () => state,

    /** Merge a partial state; notify subscribers with the changed keys. */
    update(patch) {
      const changed = [];
      const applied = {};
      for (const [key, value] of Object.entries(patch)) {
        if (same(state[key], value)) continue;
        changed.push(key);
        applied[key] = value;
      }
      if (!changed.length) return;
      state = { ...state, ...applied };
      listeners.forEach((fn) => fn(state, changed));
    },

    /** Subscribe to every change; returns an unsubscribe function. */
    subscribe(fn) {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
  };
}
