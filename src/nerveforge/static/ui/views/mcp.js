/* MCP servers.
 *
 * The interesting part of this screen is what it refuses to hide. A preset
 * that needs IDA on a machine without IDA says "tool: ida" and offers no
 * connect button, because a connect that fails in two seconds is worse than a
 * reason shown up front. Only when a server is actually connected does the
 * tool list appear, and only the tools whose names look like reads are one
 * click — the rest ask first.
 */
import { el, fill, setText, setAttr } from '../core/dom.js';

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

  const presets = () => store.get().mcpPresets || [];
  const sessions = () => (store.get().mcp || {}).connected || [];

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
    for (const preset of presets()) {
      const isConnected = connected.has(preset.id);
      const reasons = (preset.blockers || []).filter((b) => !String(b).startsWith('server'));
      const children = [
        el('div', { cls: 'head', children: [
          el('span', { cls: 'title', text: preset.title }),
          el('span', { cls: 'badge', dataset: { state: isConnected ? 'ready' : preset.ready ? 'partial' : 'blocked' },
            text: isConnected ? t('mcp.connected') : preset.ready ? t('mcp.ready') : t('mcp.notReady') }),
        ] }),
        el('p', { cls: 'summary', text: preset.summary }),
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
        actions[0].addEventListener('click', () => {
          controller.mcpDisconnect(preset.id)
            .then(() => { controller.loadMcp(); })
            .catch((error) => toast(error.message, 'error'));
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
          } catch (error) {
            toast(error.message, 'error');
            setText(connect, t('mcp.connect'));
            connect.disabled = false;
          }
        });
        actions.push(connect);
      }
      if (preset.homepage) {
        actions.push(el('a', { cls: 'link', attrs: { href: preset.homepage, target: '_blank', rel: 'noreferrer' },
          text: t('mcp.setup') }));
      }
      if (preset.configured) {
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
            await controller.loadMcp();
            await refreshHealth();
            toast(answer.backup ? t('mcp.removedWithBackup') : t('mcp.removed'));
          } catch (error) {
            toast(error.message, 'error');
          } finally {
            remove.disabled = false;
          }
        });
        actions.push(remove);
      }
      children.push(el('div', { cls: 'actions', children: actions }));
      presetList.appendChild(el('article', { cls: 'card preset', dataset: { ready: preset.ready ? 'true' : 'false' },
        children }));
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
      button.addEventListener('click', () => {
        store.update({ mcpOpen: open ? null : session.id });
        if (!open) controller.loadMcpTools(session.id).catch((error) => toast(error.message, 'error'));
        paintSessions();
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
        cls: 'entry', attrs: { type: 'button', title: tool.description || '' },
        children: [el('span', { cls: 'name', text: tool.name })],
      });
      item.addEventListener('click', () => {
        store.update({ mcpTool: tool.name, mcpToolSchema: tool.inputSchema || {} });
        paintToolForm();
      });
      toolRows.appendChild(item);
    }
    paintToolForm();
  }

  function paintToolForm() {
    const state = store.get();
    const name = state.mcpTool;
    if (!name) {
      argInput.disabled = true;
      callBtn.disabled = true;
      argInput.value = '';
      return;
    }
    const schema = state.mcpToolSchema || {};
    const props = Object.keys(schema.properties || {});
    argInput.disabled = false;
    callBtn.disabled = false;
    argInput.placeholder = props.length ? props.join(', ') : t('mcp.noArgs');
    if (!argInput.value) argInput.value = '{}';
  }

  async function callTool() {
    const state = store.get();
    if (!state.mcpOpen || !state.mcpTool) return;
    let args;
    try {
      args = JSON.parse(argInput.value || '{}');
    } catch {
      toast(t('mcp.badJson'), 'error');
      return;
    }
    copyOut(t('mcp.calling'));
    try {
      const result = await controller.mcpCall(state.mcpOpen, state.mcpTool, args);
      copyOut(result.text || '');
    } catch (error) {
      /* A gated tool answers 409; the operator gets one confirmation, and the
       * retry carries allow_mutating. That is the whole approval UI. */
      if (/changes state|mutat/i.test(error.message)) {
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
      if (row.startable) {
        const add = el('button', {
          cls: 'btn', attrs: { type: 'button' }, dataset: { size: 'sm', variant: 'secondary' },
          text: t('mcp.catalogueAdd'),
        });
        add.addEventListener('click', async () => {
          add.disabled = true;
          try {
            await controller.mcpCatalogueAdd(row.name);
            toast(t('mcp.catalogueAdded', { title: row.title || row.name }));
          } catch (error) {
            toast(error.message, 'error');
            add.disabled = false;
          }
        });
        actions.push(add);
      }
      if (row.repository) {
        actions.push(el('a', { cls: 'link', attrs: { href: row.repository, target: '_blank', rel: 'noreferrer' },
          text: t('mcp.setup') }));
      }
      if (actions.length) children.push(el('div', { cls: 'actions', children: actions }));
      catalogueRows.appendChild(el('article', { cls: 'card', dataset: { ready: row.startable ? 'true' : 'false' },
        children }));
    }
  }

  async function searchCatalogue() {
    setText(catalogueStatus, t('mcp.catalogueSearching'));
    try {
      await controller.mcpCatalogue(catalogueInput.value.trim());
      paintCatalogue();
    } catch (error) {
      setText(catalogueStatus, error.message);
      setAttr(catalogueStatus, 'data-error', 'true');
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

  function paintAll() {
    paintPresets();
    paintCatalogue();
    paintSessions();
    paintToolForm();
  }

  function mount(section) {
    presetList = el('div', { cls: 'grid presets', attrs: { id: 'mcpPresets' } });
    sessionList = el('div', { cls: 'stack sessions', attrs: { id: 'mcpSessions' } });
    toolTitle = el('h3', { attrs: { id: 'mcpToolsTitle' } });
    toolRows = el('div', { cls: 'stack', attrs: { id: 'mcpToolRows' } });
    argInput = el('textarea', { cls: 'input mono', attrs: { id: 'mcpArgs', rows: '3', spellcheck: 'false' },
      text: '{}' });
    callBtn = el('button', { cls: 'btn', attrs: { type: 'button' }, dataset: { variant: 'primary' }, text: t('mcp.call') });
    callBtn.addEventListener('click', callTool);
    callOut = el('pre', { cls: 'out', attrs: { id: 'mcpCallOut' } });
    toolBox = el('section', { cls: 'panel', attrs: { id: 'mcpTools', hidden: '' }, children: [
      toolTitle, toolRows, argInput, el('div', { cls: 'actions', children: [callBtn] }), callOut,
    ] });

    catalogueInput = el('input', { cls: 'input', attrs: { id: 'mcpCatalogueQuery', type: 'search',
      placeholder: t('mcp.cataloguePlaceholder'), spellcheck: 'false' } });
    catalogueInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') searchCatalogue();
    });
    const searchBtn = el('button', { cls: 'btn', attrs: { type: 'button' },
      dataset: { variant: 'secondary' }, text: t('mcp.catalogueSearch') });
    searchBtn.addEventListener('click', searchCatalogue);
    catalogueStatus = el('p', { cls: 'meta', attrs: { id: 'mcpCatalogueStatus' } });
    catalogueRows = el('div', { cls: 'stack', attrs: { id: 'mcpCatalogueRows' } });
    catalogueBox = el('section', { cls: 'panel', attrs: { id: 'mcpCatalogue' }, children: [
      el('h3', { text: t('mcp.catalogueTitle') }),
      el('p', { cls: 'meta', text: t('mcp.catalogueIntro') }),
      el('div', { cls: 'actions', children: [catalogueInput, searchBtn] }),
      catalogueStatus,
      catalogueRows,
    ] });

    controller.loadMcp().catch((error) => toast(error.message, 'error'));
    // The catalogue panel lives under the presets, which are mounted by the
    // shell into its own container, so it is handed over rather than looked up.
    section.appendChild(catalogueBox);

    paintAll();
    // `paints` re-runs on every store change, which includes the health answer
    // itself; asking again from inside it would loop. One request per mount.
    refreshHealth();
    return { paints: [paintAll] };
  }

  return { mount, id: 'mcp' };
}
