/* All server interaction in one place.
 *
 * Views never call the API: they call a controller method and re-render from
 * the store. That keeps the previous mixing of "fetch, then patch the DOM
 * directly" out of the UI layer, and it makes every operation testable by
 * reading one file.
 */

const POLL_MS = 6000;
const EVENTS_MS = 12000;
const REQUESTS_MS = 5000;

const FULL_ACCESS_POLL_MS = 700;
const WORKSPACE_POLL_MS = 900;

/* Storage can throw (a browser with site data blocked, Safari's private
 * mode): a SecurityError here used to reject startSession and stop the boot
 * before the first refresh. The token simply is not remembered then. */
function remember(key, value) {
  try {
    if (value) localStorage.setItem(key, value);
    else localStorage.removeItem(key);
  } catch (_) { /* storage unavailable */ }
}

/* The server compares the passphrase trimmed and case-insensitively; the
 * panel's own check compared it exactly and refused "  Phrase " the server
 * would have taken. */
const samePhrase = (a, b) => String(a || '').trim().toLowerCase() === String(b || '').trim().toLowerCase();

export function createController({ store, api, i18n, toast }) {
  let timers = [];

  const t = (key, vars) => i18n.t(key, vars);
  const state = () => store.get();

  /* ------------------------------------------------------------ helpers */
  /* The HTTP status travels with the message: the transport rewrites a 401
   * into a sentence for the operator, so comparing the text to "unauthorized"
   * (as the status pill did) never matched and a rejected token read as
   * "No connection". */
  function setConnection(connected, connectionError = '', connectionStatus = 0) {
    store.update({ connected, connectionError, connectionStatus });
  }

  /* The workspace is open while the server says so: Project YOLO is on, or
   * full access is armed. `unlocked` used to be sticky — once true it stayed
   * true after full access expired, and the Files screen offered a list the
   * server then refused — and YOLO switched on before a reload read as off. */
  function applyFullAccess(fullAccess) {
    const armed = Boolean(fullAccess && fullAccess.armed);
    store.update({
      armed,
      // Kept whole: the access card shows the idle countdown from it, and
      // before this it read a `fullAccess` key nothing ever wrote.
      fullAccess: fullAccess || null,
      secondsRemaining: Number((fullAccess && fullAccess.seconds_remaining) || 0),
      unlocked: armed || Boolean(state().yoloEnabled),
    });
  }

  function applyYolo(enabled) {
    const yoloEnabled = Boolean(enabled);
    store.update({ yoloEnabled, unlocked: yoloEnabled || Boolean(state().armed) });
  }

  function applyPlatform(platform) {
    if (!platform) return;
    store.update({ platform });
  }

  /* ------------------------------------------------------------- pulling */
  async function refreshQuick() {
    const quick = await api.request('/api/quick');
    if (quick.local_admin_url) api.setAdminUrl(quick.local_admin_url);
    applyPlatform(quick.platform);
    applyFullAccess(quick.full_access);
    store.update({
      capabilities: quick.capabilities || {},
      tunnel: quick.tunnel || { mode: 'none', url: null },
      version: quick.version || '',
      limits: quick.limits || null,
    });
    setConnection(true);
    return quick;
  }

  async function refreshQueue() {
    const data = await api.request('/api/state');
    const pending = (data.commands || []).filter(
      (item) => item.status === 'pending' || item.status === 'executing',
    );
    store.update({ pending });
    if (typeof data.yolo_enabled === 'boolean') applyYolo(data.yolo_enabled);
    return pending;
  }

  async function refreshEvents() {
    const data = await api.request('/api/events');
    store.update({ events: data.events || [] });
    return data.events || [];
  }

  async function refreshRequests() {
    const data = await api.request('/api/requests?limit=300');
    store.update({ requests: data.requests || [] });
    return data.requests || [];
  }

  /** One full refresh; used at startup and by the polling loop. */
  async function refreshAll() {
    try {
      await refreshQuick();
      await refreshQueue();
      return true;
    } catch (error) {
      setConnection(false, error.message, error.status || 0);
      return false;
    }
  }

  function startPolling() {
    timers.forEach((id) => clearInterval(id));
    timers = [
      setInterval(() => { refreshAll().catch(() => {}); }, POLL_MS),
      setInterval(() => {
        if (!state().connected) return;
        refreshRequests().catch(() => {});
      }, REQUESTS_MS),
      setInterval(() => {
        if (!state().connected) return;
        refreshEvents().catch(() => {});
      }, EVENTS_MS),
    ];
  }

  function stopPolling() {
    timers.forEach((id) => clearInterval(id));
    timers = [];
  }

  /* ------------------------------------------------------------- session */
  /* The loopback listener is asked on every boot, not only when no token is
   * saved. It is the only source of the passphrase outside the terminal, so
   * with a remembered token the phrase row stayed empty and the rotation form
   * hidden from the second visit on; and it is the authority on the token, so
   * a token rotated on the server is replaced instead of failing with 401
   * until someone pastes the new one. Away from loopback every attempt fails
   * and the saved token is used as before. */
  async function startSession() {
    let token = state().token;
    const minted = await api.bootstrapSession();
    if (minted.token && minted.token !== token) {
      token = minted.token;
      remember('nerveForgeToken', token);
      store.update({ token });
    }
    if (minted.phrase) store.update({ phrase: minted.phrase });
    return token;
  }

  function setToken(token) {
    remember('nerveForgeToken', token);
    store.update({ token });
  }

  /* Switching things off needs the token, so it happens before the token is
   * dropped. In the old order both calls went out without it, were refused
   * with 401, and "forget" left full access armed and the workspace open. */
  async function forgetSession() {
    try { await api.request('/api/full-access/stop', { method: 'POST', body: {} }); } catch (_) { /* already off */ }
    try { await api.admin('/yolo/config', { method: 'POST', body: { enabled: false } }); } catch (_) { /* not reachable */ }
    store.update({ token: '', phrase: '', armed: false, yoloEnabled: false, unlocked: false });
    remember('nerveForgeToken', '');
    toast(t('settings.forgot'));
    await refreshAll();
  }

  /* -------------------------------------------------------------- access */
  /**
   * Arming runs through the loopback listener, which is the only place that
   * checks the passphrase. If the browser cannot reach it (CSP, firewall, a
   * different profile), fall back to the same-origin route so the panel still
   * works — the phrase is verified either way.
   */
  async function postFullAccess(path, body) {
    if (api.adminUrl) {
      try {
        return await api.admin('/full-access/config', { method: 'POST', body });
      } catch (error) {
        // 401 means the token itself is wrong — that is the operator's problem
        // to see, and retrying elsewhere would only hide it. Anything else
        // (blocked by CSP, listener down, wrong profile) is exactly when the
        // same-origin route is worth a try.
        if (error.status === 401) throw error;
      }
    }
    return api.request(path, { method: 'POST', body });
  }

  async function armFullAccess({ phrase, minutes }) {
    if (!Number.isInteger(minutes) || minutes < 1 || minutes > 1440) {
      throw new Error(t('access.badMinutes'));
    }
    const expected = state().phrase;
    if (expected && !samePhrase(phrase, expected)) throw new Error(t('access.badPhrase'));
    const result = await postFullAccess('/api/full-access/config', {
      armed: true, duration_seconds: minutes * 60, confirmation: phrase,
    });
    applyFullAccess(result);
    return result;
  }

  /* Rotation asks the server to prove nothing on our side: the current value
   * goes up, the server compares it in constant time, and a mismatch is a 400.
   * Checking here as well would be a second opinion nothing asked for. */
  async function changePhrase(current, next) {
    const result = await api.request('/api/full-access/passphrase', {
      method: 'POST', body: { current, new: next },
    });
    // The old value is dead; the panel must not keep showing it. The server
    // stores the new one trimmed, so the panel does too.
    store.update({ phrase: String(next).trim(), armed: false, secondsRemaining: 0,
      unlocked: Boolean(state().yoloEnabled) });
    return result;
  }

  async function disarmFullAccess() {
    const result = await api.request('/api/full-access/stop', { method: 'POST', body: {} });
    applyFullAccess(result);
    store.update({ jobRunning: false });
    return result;
  }

  /* ------------------------------------------------------------- console */
  async function runCommand({ command, shell, cwd, timeout }) {
    if (!state().armed) throw new Error(t('console.idle'));
    if (!Number.isInteger(timeout) || timeout < 1 || timeout > 3600) {
      throw new Error(t('console.badTimeout'));
    }
    const body = { command, timeout_seconds: timeout, shell };
    if (cwd) body.cwd = cwd;
    store.update({ jobRunning: true });
    try {
      const job = await api.request('/api/full-access/run', { method: 'POST', body });
      return await waitForJob(job.id, (status) => {
        store.update({ jobStatus: status });
      });
    } finally {
      store.update({ jobRunning: false });
    }
  }

  async function waitForJob(id, onStatus) {
    let last = '';
    for (;;) {
      const job = await api.request('/api/full-access/jobs/' + encodeURIComponent(id));
      if (job.status !== last) {
        last = job.status;
        onStatus(job);
      }
      if (!['queued', 'running'].includes(job.status)) return job;
      await new Promise((resolve) => setTimeout(resolve, FULL_ACCESS_POLL_MS));
    }
  }

  async function stopEverything() {
    const result = await api.request('/api/full-access/stop', { method: 'POST', body: {} });
    applyFullAccess(result);
    store.update({ jobRunning: false });
    return result;
  }

  /* --------------------------------------------------------------- tunnel */
  async function switchTunnel(mode) {
    // The server refuses immediately when the provider is not installed, so a
    // missing binary never turns into a silent 30-second wait.
    const queued = await api.request('/api/tunnel/config', { method: 'POST', body: { mode } });
    store.update({ tunnel: { ...state().tunnel, ...(queued.status || {}), pending: true } });
    // The tunnel process owns the provider, so the switch is queued there and
    // applied by the process that can actually replace it; poll until it lands
    // or the tunnel process reports a failure.
    for (let attempt = 0; attempt < 15; attempt += 1) {
      await new Promise((resolve) => setTimeout(resolve, 1000));
      const quick = await api.request('/api/quick');
      const current = quick.tunnel || {};
      if ((current.mode || 'none') === mode && !current.pending) {
        store.update({ tunnel: current });
        return current;
      }
      if (current.error) {
        store.update({ tunnel: current });
        throw new Error(t('tunnel.error', { error: current.error }));
      }
    }
    const current = state().tunnel;
    store.update({ tunnel: { ...current, pending: false } });
    throw new Error(t('tunnel.failed', { error: t('tunnel.timeout') }));
  }

  async function installCloudflared(force = false) {
    // A 40 MB download, so the caller has to have asked for it. The server
    // verifies the SHA-256 it got from GitHub before the file is renamed into
    // place; a mismatch comes back as a 409 with the reason.
    const result = await api.request('/api/tunnel/install',
      { method: 'POST', body: { force: Boolean(force) } });
    store.update({ capabilities: { ...state().capabilities, cloudflared: true } });
    return result;
  }

  /* ------------------------------------------------- skills and MCP */

  async function loadSkills() {
    // Readiness is computed on the server from what is installed, so the panel
    // never guesses about a tool it cannot see.
    const answer = await api.request('/api/skills');
    store.update({ skills: answer.skills || [], skillsSummary: answer.summary || {} });
    return answer.skills || [];
  }

  async function openSkill(id) {
    const skill = await api.request(`/api/skills/${encodeURIComponent(id)}`);
    // The body is kept with its id: the list rows are replaced by every
    // reload of /api/skills (each visit, each tool download), and the open
    // document used to fall back to its one-line summary when they were.
    store.update({ openSkill: id, skillsBody: { ...skill, id } });
    const rows = (state().skills || []).map((row) => (row.id === id ? { ...row, body: skill.body } : row));
    store.update({ skills: rows });
    return skill;
  }

  /* Keep the open document in step after an update: a skill that changed on
   * disk while the panel was showing the old text would be the one lie this
   * screen exists to prevent. A re-read is cheap and local. */
  async function reopenIfOpen(id) {
    if (state().openSkill !== id) return;
    try {
      await openSkill(id);
    } catch (error) {
      store.update({ openSkill: null, skillsBody: null });
    }
  }

  async function loadTools() {
    const answer = await api.request('/api/tools');
    store.update({ tools: answer.tools || [], toolsSummary: answer.summary || {} });
    return answer.tools || [];
  }

  async function installTool(id) {
    const report = await api.request('/api/tools/install', { method: 'POST', body: { id } });
    return report;
  }

  async function loadMcp() {
    const answer = await api.request('/api/mcp');
    store.update({ mcp: answer, mcpPresets: answer.presets || [] });
    return answer;
  }

  async function mcpConnect(id, force = false) {
    const session = await api.request('/api/mcp/connect', { method: 'POST', body: { id, force } });
    return session;
  }

  async function mcpHealth() {
    const answer = await api.request('/api/mcp/health');
    store.update({ mcpHealth: answer });
    return answer;
  }

  async function mcpUpdate(id, fields) {
    const answer = await api.request('/api/mcp/update', { method: 'POST', body: { ...fields, id } });
    await loadMcp();
    return answer;
  }

  /* Delete and rollback both stop the server's session on the bridge. The
   * tool pane kept listing the tools of that dead session, and a call from it
   * reconnected — to the configuration that was just removed or replaced. */
  function closeToolsOf(id) {
    if (state().mcpOpen === id) store.update({ mcpOpen: null, mcpTool: null, mcpTools: [] });
  }

  async function mcpRollback(id) {
    const answer = await api.request('/api/mcp/rollback', { method: 'POST', body: { id } });
    closeToolsOf(id);
    await loadMcp();
    return answer;
  }

  async function mcpDelete(id) {
    const answer = await api.request(`/api/mcp/delete?id=${encodeURIComponent(id)}`, { method: 'DELETE' });
    closeToolsOf(id);
    await loadMcp();
    return answer;
  }

  async function mcpCatalogue(query) {
    const answer = await api.request(`/api/mcp/catalogue?q=${encodeURIComponent(query || '')}`);
    store.update({ mcpCatalogue: answer.servers || [], mcpCatalogueError: answer.error || '' });
    return answer;
  }

  async function mcpCatalogueAdd(name) {
    return api.request('/api/mcp/catalogue/add', { method: 'POST', body: { name } });
  }

  async function skillSources(query) {
    const answer = await api.request(`/api/skills/sources?q=${encodeURIComponent(query)}`);
    store.update({ skillCandidates: answer.candidates || [],
      skillFindError: answer.error || '' });
    return answer;
  }

  async function skillInstall(repository, path) {
    const report = await api.request('/api/skills/downloaded', { method: 'POST',
      body: { repository, path } });
    // The search results are not fetched again, so the row kept saying
    // "Install" for a skill that now is; every candidate with that name is.
    const name = report.id;
    if (name) {
      const rows = (state().skillCandidates || []).map(
        (row) => (row.name === name ? { ...row, installed: true } : row));
      store.update({ skillCandidates: rows });
      await reopenIfOpen(name);
    }
    return report;
  }

  async function loadDownloaded() {
    const answer = await api.request('/api/skills/downloaded');
    store.update({ downloadedSkills: answer.skills || [] });
    return answer.skills || [];
  }

  async function skillRemove(name) {
    const answer = await api.request(`/api/skills/downloaded/${encodeURIComponent(name)}`,
      { method: 'DELETE' });
    // A check result outlived the file, and so did the open document and the
    // finder's "Reinstall": all three describe a skill that is gone.
    const checks = { ...(state().skillChecks || {}) };
    delete checks[name];
    const rows = (state().skillCandidates || []).map(
      (row) => (row.name === name ? { ...row, installed: false } : row));
    store.update({ skillChecks: checks, skillCandidates: rows });
    if (state().openSkill === name) store.update({ openSkill: null, skillsBody: null });
    return answer;
  }

  /* Checking is a read and only happens on a click: the bridge has no timer
   * that polls GitHub, and this is the only caller of the check route. */
  async function skillCheck(name) {
    const report = await api.request(
      `/api/skills/downloaded/${encodeURIComponent(name)}/check-updates`);
    const checks = { ...(state().skillChecks || {}), [name]: report };
    store.update({ skillChecks: checks });
    return report;
  }

  async function skillUpdate(name) {
    const report = await api.request(
      `/api/skills/downloaded/${encodeURIComponent(name)}/update`, { method: 'POST' });
    const checks = { ...(state().skillChecks || {}) };
    delete checks[name];
    store.update({ skillChecks: checks });
    await loadSkills();
    await loadDownloaded();
    await reopenIfOpen(name);
    return report;
  }

  async function mcpDisconnect(id) {
    return api.request('/api/mcp/disconnect', { method: 'POST', body: { id } });
  }

  async function loadMcpTools(id) {
    const answer = await api.request(`/api/mcp/tools?id=${encodeURIComponent(id)}`);
    store.update({ mcpOpen: id, mcpTools: answer.tools || [], mcpTool: null });
    return answer.tools || [];
  }

  async function mcpCall(id, tool, args = {}, allowMutating = false) {
    return api.request('/api/mcp/call', {
      method: 'POST',
      body: { id, tool, arguments: args, allow_mutating: Boolean(allowMutating) },
    });
  }

  /* -------------------------------------------------------------- files */
  async function toggleSandbox(enabled) {
    const result = await api.admin('/yolo/config', { method: 'POST', body: { enabled } });
    applyYolo(result.enabled);
    return Boolean(result.enabled);
  }

  async function listFiles(path) {
    const target = path || '.';
    const data = await api.request('/api/workspace/list', { method: 'POST', body: { path: target } });
    const entries = (data.result && data.result.entries) || [];
    store.update({ cwd: target, entries });
    return entries;
  }

  async function readFile(path) {
    const data = await api.request('/api/workspace/read', { method: 'POST', body: { path } });
    store.update({
      openFile: path,
      fileDirty: false,
      fileStatus: `${data.result.bytes} B`,
      fileContent: data.result.content,
    });
    return data.result;
  }

  function markDirty(dirty) {
    store.update({ fileDirty: dirty, fileStatus: dirty ? t('files.dirty') : state().fileStatus });
  }

  async function writeFile(path, content) {
    const data = await api.request('/api/workspace/write', {
      method: 'POST', body: { path, content },
    });
    const backup = data.result && data.result.backup;
    store.update({
      // What is on disk now. Without it the editor compared its text with the
      // content read before the edit, found them different once the dirty flag
      // cleared, and put the old text back on screen; the next save wrote it.
      fileContent: content,
      fileDirty: false,
      fileStatus: backup ? t('files.backup', { path: backup }) : t('files.saved'),
    });
    return data.result;
  }

  async function runSandbox(command) {
    const job = await api.request('/api/workspace/run', {
      method: 'POST', body: { command, timeout_seconds: 120 },
    });
    for (;;) {
      const status = await api.request('/api/workspace/jobs/' + encodeURIComponent(job.id));
      if (!['queued', 'running'].includes(status.status)) return status;
      await new Promise((resolve) => setTimeout(resolve, WORKSPACE_POLL_MS));
    }
  }

  /* -------------------------------------------------------------- queue */
  async function decide(id, action) {
    await api.request(`/api/commands/${encodeURIComponent(id)}/${action}`, { method: 'POST', body: {} });
    return refreshQueue();
  }

  return {
    refreshQuick, refreshQueue, refreshEvents, refreshRequests, refreshAll,
    startPolling, stopPolling,
    startSession, setToken, forgetSession,
    armFullAccess, disarmFullAccess, changePhrase,
    runCommand, stopEverything,
    switchTunnel, installCloudflared,
    loadSkills, openSkill, loadTools, installTool,
    loadMcp, mcpConnect, mcpCatalogue, mcpCatalogueAdd, mcpDisconnect, loadMcpTools, mcpCall,
    mcpHealth, mcpUpdate, mcpRollback, mcpDelete,
    skillSources, skillInstall, loadDownloaded, skillRemove, skillCheck, skillUpdate,
    toggleSandbox, listFiles, readFile, markDirty, writeFile, runSandbox,
    decide,
  };
}
