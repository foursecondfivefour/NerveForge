/* MCP servers.
 *
 * The interesting part of this screen is what it refuses to hide. A preset
 * that needs IDA on a machine without IDA says "tool: ida" and offers no
 * connect button, because a connect that fails in two seconds is worse than a
 * reason shown up front. Only when a server is actually connected does the
 * tool list appear, and only the tools whose names look like reads are one
 * click — the rest ask first.
 */
import { el, fill, setText, setAttr, touches, safeUrl } from '../core/dom.js';

const BLOCKER = {
  server: 'mcp.blocker.server',
  runtime: 'mcp.blocker.runtime',
  tool: 'mcp.blocker.tool',
};

export function createMcp({ store, i18n, controller, toast }) {
  const t = (key, vars) => i18n.t(key, vars);

  let presetList;
  let sessionList;
  let toolBox;
  let toolTitle;
  let toolRows;
  let argInput;
  let callBtn;
  let callOut;
  let catalogueBox;
  let catalogueInput;
  let catalogueRows;
  let catalogueStatus;
  let toolDescription;
  let presetStatus;
  let searched = false;
  let searchBtn;

  const presets = () => store.get().mcpPresets || [];
  const sessions = () => (store.get().mcp || {}).connected || [];
  /* What servers.json holds. Presets carry no `configured` flag of their own,
   * so the Remove button, which was gated on one, never appeared; and a server
   * added from the registry is not a preset at all, so it was never listed —
   * "connect it in the presets above" pointed at nothing. */
  const configured = () => (store.get().mcp || {}).configured || [];
  const configuredIds = () => new Set(configured().map((row) => row.id));

  /** Presets first, then stored servers that are not presets (registry adds). */
  function rowsToShow() {
    const known = new Set(presets().map((row) => row.id));
    const extra = configured()
      .filter((row) => !known.has(row.id))
      .map((row) => ({
        id: row.id,
        title: row.title || row.id,
        summary: row.transport === 'http' ? row.url : (row.command || []).join(' '),
        ready: true,
        blockers: [],
        custom: true,
      }));
    return [...presets(), ...extra];
  }

  /* The health report, keyed by id. It is what turns "this server will not
   * start" into "npx is not installed" before anything is spawned, and it is
   * fetched on mount rather than on every paint because it stats the disk. */
  const healthRows = () => ((store.get().mcpHealth || {}).servers || []);
  const healthFor = (id) => healthRows().find((row) => row.id === id) || null;

  function blockerText(blocker) {
    const [kind, value] = String(blocker || '').split(':');
    return BLOCKER[kind] ? t(BLOCKER[kind], { name: value || '' }) : blocker;
  }

  function paintPresets() {
    fill(presetList, []);
    const connected = new Set(sessions().map((row) => row.id));
    const stored = configuredIds();
    const rows = rowsToShow();
    const ready = rows.filter((row) => row.ready).length;
    setText(presetStatus, rows.length ? t('mcp.presetCount', { ready, total: rows.length }) : '');
    if (!rows.length) {
      presetList.appendChild(el('div', { cls: 'empty', children: [
        el('strong', { text: store.get().mcp ? t('mcp.noPresets') : t('mcp.loading') }),
      ] }));
      return;
    }
    for (const preset of rows) {
      const isConnected = connected.has(preset.id);
      const isConfigured = stored.has(preset.id);
      const reasons = (preset.blockers || []).filter((b) => !String(b).startsWith('server'));
      const children = [
        el('div', { cls: 'head', children: [
          el('span', { cls: 'title', text: preset.title }),
          isConfigured ? el('span', { cls: 'tag', text: preset.custom ? t('mcp.custom') : t('mcp.installed') }) : null,
          el('span', { cls: 'badge', dataset: { state: isConnected ? 'ready' : preset.ready ? 'partial' : 'blocked' },
            text: isConnected ? t('mcp.connected') : preset.ready ? t('mcp.ready') : t('mcp.notReady') }),
        ] }),
        el('p', { cls: preset.custom ? 'summary mono' : 'summary', text: preset.summary || '' }),
      ];
      if (reasons.length) {
        children.push(el('p', { cls: 'meta', text: reasons.map(blockerText).join(' · ') }));
      }
      const health = healthFor(preset.id);
      if (health && !health.ok) {
        // The fix, not the code: a code is for the log, a sentence is for the
        // person who has to install Node before this page is any use.
        for (const problem of health.problems || []) {
          children.push(el('p', { cls: 'meta', dataset: { problem: problem.code },
            text: problem.fix }));
        }
      }
      const actions = [];
      if (isConnected) {
        actions.push(el('button', {
          cls: 'btn', attrs: { type: 'button' }, dataset: { size: 'sm', variant: 'ghost' },
          text: t('mcp.disconnect'),
        }));
        actions[0].addEventListener('click', (event) => {
          event.currentTarget.disabled = true;
          controller.mcpDisconnect(preset.id)
            .then(() => controller.loadMcp())
            .then(() => {
              if (store.get().mcpOpen === preset.id) store.update({ mcpOpen: null, mcpTool: null });
            })
            .catch((error) => { toast(error.message, 'error'); paintPresets(); });
        });
      } else {
        const connect = el('button', {
          cls: 'btn', attrs: { type: 'button' }, dataset: { size: 'sm', variant: 'secondary' },
          text: t('mcp.connect'),
        });
        connect.disabled = !preset.ready;
        connect.addEventListener('click', async () => {
          connect.disabled = true;
          setText(connect, t('mcp.connecting'));
          try {
            await controller.mcpConnect(preset.id);
            await controller.loadMcp();
            toast(t('mcp.connectedToast', { title: preset.title }));
            // Straight to the tools of the server just connected.
            controller.loadMcpTools(preset.id).catch(() => {});
          } catch (error) {
            toast(error.message, 'error');
            setText(connect, t('mcp.connect'));
            connect.disabled = false;
          }
        });
        actions.push(connect);
      }
      if (safeUrl(preset.homepage)) {
        actions.push(el('a', { cls: 'link', attrs: { href: safeUrl(preset.homepage), target: '_blank',
          rel: 'noreferrer' }, text: t('mcp.setup') }));
      }
      if (isConfigured) {
        // Two operations that always exist together: take it out, or put back
        // whatever was there before the last change. Removal keeps a copy, so
        // the undo is offered next to it rather than in a different screen.
        const remove = el('button', {
          cls: 'btn', attrs: { type: 'button' }, dataset: { size: 'sm', variant: 'ghost' },
          text: t('mcp.remove'),
        });
        remove.addEventListener('click', async () => {
          if (!window.confirm(t('mcp.removeConfirm', { title: preset.title }))) return;
          remove.disabled = true;
          try {
            const answer = await controller.mcpDelete(preset.id);
            await refreshHealth();
            // The backup exists so the undo can be one click away, not a
            // curl command in the documentation.
            toast(answer.backup ? t('mcp.removedWithBackup') : t('mcp.removed'), 'ok',
              answer.backup ? { label: t('mcp.undo'), run: () => rollback(preset) } : null);
          } catch (error) {
            toast(error.message, 'error');
            remove.disabled = false;
          }
        });
        actions.push(remove);
        const restore = el('button', {
          cls: 'btn', attrs: { type: 'button', title: t('mcp.rollbackHint') },
          dataset: { size: 'sm', variant: 'ghost' }, text: t('mcp.rollback'),
        });
        restore.addEventListener('click', async () => {
          if (!window.confirm(t('mcp.rollbackConfirm', { title: preset.title }))) return;
          restore.disabled = true;
          await rollback(preset);
          restore.disabled = false;
        });
        actions.push(restore);
      }
      children.push(el('div', { cls: 'actions', children: actions }));
      presetList.appendChild(el('article', { cls: 'card preset', dataset: { ready: preset.ready ? 'true' : 'false' },
        children }));
    }
  }

  async function rollback(preset) {
    try {
      await controller.mcpRollback(preset.id);
      await refreshHealth();
      toast(t('mcp.restored', { title: preset.title }));
    } catch (error) {
      toast(error.status === 404 ? t('mcp.noBackup', { title: preset.title }) : error.message, 'error');
    }
  }

  function paintSessions() {
    fill(sessionList, []);
    if (!sessions().length) {
      sessionList.appendChild(el('div', { cls: 'empty', children: [el('strong', { text: t('mcp.noSessions') })] }));
      setAttr(toolBox, 'hidden', '');
      return;
    }
    for (const session of sessions()) {
      const open = store.get().mcpOpen === session.id;
      const button = el('button', {
        cls: 'entry', attrs: { type: 'button', 'aria-current': open ? 'true' : null },
        children: [
          el('span', { cls: 'glyph', attrs: { 'aria-hidden': 'true' }, text: session.alive ? '●' : '○' }),
          el('span', { cls: 'name', text: session.title || session.id }),
          el('span', { cls: 'size', text: t('mcp.toolCount', { n: session.tool_count }) }),
        ],
      });
      if (session.last_error) setAttr(button, 'title', session.last_error);
      button.addEventListener('click', () => {
        if (open) {
          store.update({ mcpOpen: null, mcpTool: null });
          return;
        }
        controller.loadMcpTools(session.id).catch((error) => toast(error.message, 'error'));
      });
      sessionList.appendChild(button);
    }
    paintTools();
  }

  function paintTools() {
    const state = store.get();
    const open = state.mcpOpen;
    if (!open) {
      setAttr(toolBox, 'hidden', '');
      return;
    }
    setAttr(toolBox, 'hidden', null);
    setText(toolTitle, t('mcp.toolsOf', { id: open }));
    const rows = state.mcpTools || [];
    fill(toolRows, []);
    if (!rows.length) {
      toolRows.appendChild(el('div', { cls: 'empty', children: [el('strong', { text: t('mcp.noTools') })] }));
      return;
    }
    for (const tool of rows) {
      const item = el('button', {
        cls: 'entry',
        attrs: { type: 'button', title: tool.description || '', 'aria-current': state.mcpTool === tool.name ? 'true' : null },
        children: [el('span', { cls: 'name', text: tool.name })],
      });
      item.addEventListener('click', () => {
        // A different tool takes different arguments: start from its skeleton.
        argInput.value = skeleton(tool.inputSchema || {});
        copyOut('');
        store.update({ mcpTool: tool.name, mcpToolSchema: tool.inputSchema || {} });
      });
      toolRows.appendChild(item);
    }
    paintToolForm();
  }

  /** `{"path": "", "limit": 0}` from a JSON schema, so nobody types keys blind. */
  function skeleton(schema) {
    const props = schema.properties || {};
    const sample = {};
    for (const [name, raw] of Object.entries(props)) {
      // A schema is a stranger's document: `true` and `null` are both seen.
      const spec = raw && typeof raw === 'object' ? raw : {};
      const type = Array.isArray(spec.type) ? spec.type[0] : spec.type;
      if (spec.default !== undefined) sample[name] = spec.default;
      else if (type === 'number' || type === 'integer') sample[name] = 0;
      else if (type === 'boolean') sample[name] = false;
      else if (type === 'array') sample[name] = [];
      else if (type === 'object') sample[name] = {};
      else sample[name] = '';
    }
    return JSON.stringify(sample, null, 2);
  }

  function paintToolForm() {
    const state = store.get();
    const name = state.mcpTool;
    if (!name) {
      argInput.disabled = true;
      callBtn.disabled = true;
      argInput.value = '';
      setText(toolDescription, t('mcp.pickTool'));
      return;
    }
    const schema = state.mcpToolSchema || {};
    const props = Object.keys(schema.properties || {});
    const tool = (state.mcpTools || []).find((row) => row.name === name);
    setText(toolDescription, `${name}${tool && tool.description ? ` — ${tool.description}` : ''}`);
    argInput.disabled = false;
    callBtn.disabled = calling;
    argInput.placeholder = props.length ? props.join(', ') : t('mcp.noArgs');
    if (!argInput.value) argInput.value = '{}';
  }

  let calling = false;

  async function callTool() {
    const state = store.get();
    if (!state.mcpOpen || !state.mcpTool) return;
    let args;
    try {
      args = JSON.parse(argInput.value || '{}');
    } catch {
      args = null;
    }
    if (!args || typeof args !== 'object' || Array.isArray(args)) {
      toast(t('mcp.badJson'), 'error');
      argInput.focus();
      return;
    }
    copyOut(t('mcp.calling'));
    calling = true;
    callBtn.disabled = true;
    try {
      const result = await controller.mcpCall(state.mcpOpen, state.mcpTool, args);
      copyOut(result.text || '');
    } catch (error) {
      /* A gated tool answers 409; the operator gets one confirmation, and the
       * retry carries allow_mutating. That is the whole approval UI. The
       * status alone is not enough: a server that is disabled or cannot be
       * reached is a 409 too, and it used to be offered as "this tool changes
       * state — run it anyway?", with a retry that could only fail again. */
      if (error.status === 409 && /changes state/i.test(error.message)) {
        if (!window.confirm(t('mcp.confirmMutating', { tool: state.mcpTool }))) {
          copyOut(t('mcp.cancelled'));
          return;
        }
        try {
          const result = await controller.mcpCall(state.mcpOpen, state.mcpTool, args, true);
          copyOut(result.text || '');
        } catch (second) {
          copyOut(second.message, true);
        }
        return;
      }
      copyOut(error.message, true);
    } finally {
      calling = false;
      callBtn.disabled = !store.get().mcpTool;
    }
  }

  function copyOut(text, isError = false) {
    setText(callOut, text);
    setAttr(callOut, 'data-error', isError ? 'true' : null);
  }

  /* The registry search. It is a panel of its own because the answer is the
   * internet's, not this machine's: a row here has not been installed, has not
   * been started, and may never be startable — which is why every row says so
   * and the button only writes the entry, never connects it. */
  function paintCatalogue() {
    const state = store.get();
    fill(catalogueRows, []);
    const rows = state.mcpCatalogue || [];
    if (!searched) {
      setText(catalogueStatus, '');
      setAttr(catalogueStatus, 'data-error', null);
      return;
    }
    if (state.mcpCatalogueError) {
      setText(catalogueStatus, state.mcpCatalogueError);
      setAttr(catalogueStatus, 'data-error', 'true');
      return;
    }
    setAttr(catalogueStatus, 'data-error', null);
    if (!rows.length) {
      setText(catalogueStatus, t('mcp.catalogueEmpty'));
      return;
    }
    setText(catalogueStatus, t('mcp.catalogueCount', { n: rows.length }));
    const stored = configuredIds();
    for (const row of rows) {
      const badge = row.startable ? t('mcp.catalogueStartable') : t('mcp.catalogueBlocked');
      const children = [
        el('div', { cls: 'head', children: [
          el('span', { cls: 'title', text: row.title || row.name }),
          el('span', { cls: 'badge', dataset: { state: row.startable ? 'ready' : 'blocked' }, text: badge }),
        ] }),
        el('p', { cls: 'summary', text: row.description || row.name }),
        el('p', { cls: 'meta mono', text: row.transport === 'http'
          ? row.url
          : (row.command || []).join(' ') }),
      ];
      if (!row.startable && row.blocked_by) {
        children.push(el('p', { cls: 'meta', text: row.blocked_by }));
      }
      const actions = [];
      if (row.startable && stored.has(row.name)) {
        // Already in the list: a second add would replace the stored entry and
        // the values typed into it since, so it is not offered.
        actions.push(el('span', { cls: 'tag', text: t('mcp.catalogueAddedShort') }));
      } else if (row.startable) {
        const add = el('button', {
          cls: 'btn', attrs: { type: 'button' }, dataset: { size: 'sm', variant: 'secondary' },
          text: t('mcp.catalogueAdd'),
        });
        add.addEventListener('click', async () => {
          add.disabled = true;
          try {
            await controller.mcpCatalogueAdd(row.name);
            await controller.loadMcp();
            await refreshHealth();
            setText(add, t('mcp.catalogueAddedShort'));
            toast(t('mcp.catalogueAdded', { title: row.title || row.name }));
          } catch (error) {
            toast(error.message, 'error');
            add.disabled = false;
          }
        });
        actions.push(add);
      }
      // The registry is anyone's to publish to: only a web address is a link.
      if (safeUrl(row.repository)) {
        actions.push(el('a', { cls: 'link', attrs: { href: safeUrl(row.repository), target: '_blank',
          rel: 'noreferrer' }, text: t('mcp.setup') }));
      }
      if (actions.length) children.push(el('div', { cls: 'actions', children: actions }));
      catalogueRows.appendChild(el('article', { cls: 'card', dataset: { ready: row.startable ? 'true' : 'false' },
        children }));
    }
  }

  async function searchCatalogue() {
    searchBtn.disabled = true;
    setAttr(catalogueStatus, 'data-error', null);
    setText(catalogueStatus, t('mcp.catalogueSearching'));
    try {
      await controller.mcpCatalogue(catalogueInput.value.trim());
      searched = true;
      paintCatalogue();
    } catch (error) {
      setText(catalogueStatus, error.message);
      setAttr(catalogueStatus, 'data-error', 'true');
    } finally {
      searchBtn.disabled = false;
    }
  }

  async function refreshHealth() {
    try {
      return await controller.mcpHealth();
    } catch {
      // A health check that fails is not news: the list still renders, and the
      // connect buttons still try. Saying so here would be a banner about a
      // diagnostic.
      return null;
    }
  }

  /* Each block repaints only for its own keys. Rebuilding every card on each
   * poll reset a "Connecting…" button back to "Connect" mid-request, which
   * invited the second click that then failed. */
  function paintAll(state, changed = null) {
    if (touches(changed, ['mcp', 'mcpPresets', 'mcpHealth'])) paintPresets();
    if (touches(changed, ['mcp', 'mcpCatalogue', 'mcpCatalogueError'])) paintCatalogue();
    if (touches(changed, ['mcp', 'mcpOpen', 'mcpTools', 'mcpTool'])) paintSessions();
    if (touches(changed, ['mcpTool', 'mcpToolSchema'])) paintToolForm();
  }

  function block(title, intro, children, attrs = {}, extra = null) {
    return el('section', { cls: 'panel', attrs, children: [
      el('header', { cls: 'panel-head', children: [
        el('div', { cls: 'row-head', children: [el('h3', { text: title }), extra] }),
        intro ? el('p', { cls: 'meta', text: intro }) : null,
      ] }),
      el('div', { cls: 'panel-body stack', children }),
    ] });
  }

  function mount(section) {
    searched = false;
    presetList = el('div', { cls: 'grid presets', attrs: { id: 'mcpPresets' } });
    presetStatus = el('span', { cls: 'chip', attrs: { id: 'mcpPresetStatus' } });
    sessionList = el('div', { cls: 'stack sessions', attrs: { id: 'mcpSessions' } });
    toolTitle = el('h3', { attrs: { id: 'mcpToolsTitle' } });
    toolRows = el('div', { cls: 'stack tool-list', attrs: { id: 'mcpToolRows' } });
    toolDescription = el('p', { cls: 'meta', attrs: { id: 'mcpToolDescription' } });
    argInput = el('textarea', { cls: 'input mono', attrs: { id: 'mcpArgs', rows: '5', spellcheck: 'false',
      'aria-label': t('mcp.args') }, text: '{}' });
    argInput.addEventListener('keydown', (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') { event.preventDefault(); callTool(); }
    });
    callBtn = el('button', { cls: 'btn', attrs: { type: 'button', title: t('mcp.callHint') },
      dataset: { variant: 'primary' }, text: t('mcp.call') });
    callBtn.addEventListener('click', callTool);
    callOut = el('pre', { cls: 'out', attrs: { id: 'mcpCallOut', role: 'status', tabindex: '0' } });
    toolBox = el('section', { cls: 'panel', attrs: { id: 'mcpTools', hidden: '' }, children: [
      el('header', { cls: 'panel-head', children: [toolTitle] }),
      el('div', { cls: 'tool-box', children: [
        toolRows,
        el('div', { cls: 'tool-form stack', children: [
          toolDescription, argInput, el('div', { cls: 'actions', children: [callBtn] }), callOut,
        ] }),
      ] }),
    ] });

    catalogueInput = el('input', { cls: 'input', attrs: { id: 'mcpCatalogueQuery', type: 'search',
      placeholder: t('mcp.cataloguePlaceholder'), 'aria-label': t('mcp.catalogueTitle'), spellcheck: 'false' } });
    catalogueInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') searchCatalogue();
    });
    searchBtn = el('button', { cls: 'btn', attrs: { type: 'button' },
      dataset: { variant: 'secondary' }, text: t('mcp.catalogueSearch') });
    searchBtn.addEventListener('click', searchCatalogue);
    catalogueStatus = el('p', { cls: 'meta', attrs: { id: 'mcpCatalogueStatus', role: 'status' } });
    catalogueRows = el('div', { cls: 'grid presets', attrs: { id: 'mcpCatalogueRows' } });
    catalogueBox = block(t('mcp.catalogueTitle'), t('mcp.catalogueIntro'), [
      el('div', { cls: 'inline-form', children: [catalogueInput, searchBtn] }),
      catalogueStatus,
      catalogueRows,
    ], { id: 'mcpCatalogue' });

    const refresh = el('button', {
      cls: 'btn', attrs: { type: 'button', title: t('logs.refresh'), 'aria-label': t('logs.refresh') },
      dataset: { size: 'sm', variant: 'ghost' }, text: '↻',
      on: { click: () => onShow() },
    });

    fill(section, [
      el('header', { cls: 'view-head', children: [
        el('div', { cls: 'titles', children: [
          el('h2', { text: t('mcp.title') }),
          el('p', { text: t('mcp.subtitle') }),
        ] }),
        el('div', { cls: 'tools', children: [presetStatus, refresh] }),
      ] }),
      block(t('mcp.servers'), '', [presetList], { id: 'mcpServers' }),
      block(t('mcp.sessions'), '', [sessionList], { id: 'mcpSessionPanel' }),
      toolBox,
      catalogueBox,
    ]);

    paintAll(store.get(), null);
    return { paints: [paintAll] };
  }

  /* Loaded when the screen opens, after the session has a token. The health
   * report stats the disk, so it is one request per visit, never per paint. */
  function onShow() {
    controller.loadMcp().catch((error) => toast(error.message, 'error'));
    refreshHealth();
  }

  return { mount, onShow, id: 'mcp' };
}
