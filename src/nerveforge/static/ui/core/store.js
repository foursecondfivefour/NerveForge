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
  unlocked: false,
  cwd: '.',
  entries: [],
  openFile: '',
  fileDirty: false,
  fileStatus: '',

  /* jobs and queues */
  jobRunning: false,
  pending: [],
  events: [],
  requests: [],

  /* skills */
  skills: [],
  skillsSummary: {},
  openSkill: null,
  skillState: '',
  skillCandidates: [],
  skillFindError: '',
  downloadedSkills: [],
  skillChecks: {},
  tools: [],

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

export function createStore() {
  return {
    get: () => state,

    /** Merge a partial state; notify subscribers with the changed keys. */
    update(patch) {
      const changed = [];
      for (const [key, value] of Object.entries(patch)) {
        if (state[key] !== value) changed.push(key);
      }
      if (!changed.length) return;
      state = { ...state, ...patch };
      listeners.forEach((fn) => fn(state, changed));
    },

    /** Subscribe to every change; returns an unsubscribe function. */
    subscribe(fn) {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
  };
}
