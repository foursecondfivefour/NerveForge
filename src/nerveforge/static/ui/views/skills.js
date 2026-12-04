/* Skills and tools.
 *
 * The panel's job here is to stop a lie before it starts: a skill that names a
 * decompiler the machine does not have should say so on its face, not after
 * the agent has spent a turn discovering it. So every row carries its state
 * (`ready` / `partial` / `blocked`) and the missing tool by name, and the only
 * button offered is the one that can actually fix it — a verified download
 * from the tool's own releases.
 */
import { el, fill, safeUrl, setText, setAttr, touches } from '../core/dom.js';

const STATE_ORDER = ['ready', 'partial', 'blocked'];

export function createSkills({ store, i18n, controller, toast }) {
  const t = (key, vars) => i18n.t(key, vars);

  let skillList;
  let toolList;
  let stateFilter;
  let queryInput;
  let summaryLine;
  let bodyPanel;
  let bodyTitle;
  let bodyText;
  let findInput;
  let findRows;
  let findStatus;
  let downloadedRows;
  let downloadedStatus;
  let toolStatus;
  let searched = false;

  const skills = () => store.get().skills || [];
  const tools = () => store.get().tools || [];

  function badge(state) {
    return el('span', {
      cls: 'badge',
      dataset: { state },
      text: t(`skills.state.${state}`),
    });
  }

  function paintSummary() {
    const rows = skills();
    const counts = rows.reduce((acc, row) => {
      acc[row.state] = (acc[row.state] || 0) + 1;
      return acc;
    }, {});
    setText(summaryLine, STATE_ORDER
      .filter((state) => counts[state])
      .map((state) => t(`skills.count.${state}`, { n: counts[state] }))
      .join(' · ') || t('skills.empty'));
  }

  function paintSkills() {
    const state = store.get();
    // The text box filters by words, the select by state. The old code read
    // the select as the text filter and never looked at the text box at all.
    const filter = (queryInput.value || '').trim().toLowerCase();
    const wanted = state.skillState || '';
    fill(skillList, []);
    const rows = skills().filter((row) => {
      if (wanted && row.state !== wanted) return false;
      if (!filter) return true;
      return `${row.id} ${row.title} ${row.summary || ''} ${(row.tags || []).join(' ')}`
        .toLowerCase().includes(filter);
    });
    if (!rows.length) {
      skillList.appendChild(el('div', { cls: 'empty', children: [
        el('strong', { text: skills().length ? t('skills.none') : t('skills.empty') }),
      ] }));
      return;
    }
    for (const row of rows) {
      const missing = (row.missing || []).join(', ');
      const card = el('article', {
        cls: 'card skill',
        dataset: { state: row.state },
        children: [
          el('div', { cls: 'head', children: [
            el('span', { cls: 'title', text: row.title }),
            badge(row.state),
          ] }),
          el('p', { cls: 'summary', text: row.summary }),
          el('p', {
            cls: 'meta',
            text: missing ? t('skills.missing', { tools: missing })
              : t('skills.allPresent'),
          }),
          el('div', { cls: 'actions', children: [
            el('button', {
              cls: 'btn', attrs: { type: 'button', 'aria-expanded': state.openSkill === row.id ? 'true' : 'false',
                'aria-controls': 'skillBody' },
              dataset: { size: 'sm', variant: state.openSkill === row.id ? 'primary' : null },
              text: state.openSkill === row.id ? t('skills.hide') : t('skills.read'),
            }),
          ] }),
        ],
      });
      card.querySelector('button').addEventListener('click', () => {
        if (state.openSkill === row.id) {
          store.update({ openSkill: null });
          paintSkills();
          paintBody();
          return;
        }
        controller.openSkill(row.id)
          .then(() => { if (bodyPanel.scrollIntoView) bodyPanel.scrollIntoView({ behavior: 'smooth', block: 'start' }); })
          .catch((error) => toast(error.message, 'error'));
      });
      skillList.appendChild(card);
    }
  }

  function paintBody() {
    const state = store.get();
    const open = skills().find((row) => row.id === state.openSkill);
    if (!open) {
      setAttr(bodyPanel, 'hidden', '');
      return;
    }
    setAttr(bodyPanel, 'hidden', null);
    setText(bodyTitle, open.title);
    // The fetched document wins over the list row, which a reload of the list
    // replaces with one that has no body.
    const fetched = state.skillsBody && state.skillsBody.id === open.id ? state.skillsBody.body : '';
    setText(bodyText, fetched || open.body || open.summary);
  }

  function paintTools() {
    fill(toolList, []);
    const rows = tools();
    const present = rows.filter((row) => row.available).length;
    setText(toolStatus, rows.length ? t('tools.count', { present, total: rows.length }) : '');
    if (!rows.length) {
      toolList.appendChild(el('div', { cls: 'empty', children: [el('strong', { text: t('tools.empty') })] }));
      return;
    }
    for (const row of rows) {
      const actions = [];
      if (row.available) {
        actions.push(el('span', { cls: 'ok', text: row.via === 'module' ? t('tools.viaModule') : t('tools.installed') }));
      } else {
        actions.push(el('span', { cls: 'off', text: t('tools.missing') }));
      }
      if (!row.available && row.install_plan && row.install_plan.downloadable) {
        const button = el('button', {
          cls: 'btn', attrs: { type: 'button' }, dataset: { size: 'sm', variant: 'secondary' },
          text: t('tools.download'),
        });
        button.addEventListener('click', async () => {
          button.disabled = true;
          setText(button, t('tools.downloading'));
          try {
            const report = await controller.installTool(row.id);
            toast(t('tools.installedAt', { path: report.path }));
            await controller.loadTools();
            await controller.loadSkills();
            paintTools();
            paintSkills();
            paintSummary();
          } catch (error) {
            toast(error.message, 'error');
            setText(button, t('tools.download'));
            button.disabled = false;
          }
        });
        actions.push(button);
      } else if (!row.available) {
        const packages = Object.entries(row.packages || {})
          .map(([manager, name]) => `${manager}: ${name}`).join(', ');
        if (packages) {
          actions.push(el('code', { cls: 'hint', text: packages }));
        }
      }
      toolList.appendChild(el('div', { cls: 'row tool', dataset: { available: row.available ? 'true' : 'false' },
        children: [
          el('span', { cls: 'label', text: row.label }),
          el('span', { cls: 'category', text: row.category }),
          el('span', { cls: 'spacer' }),
          ...actions,
        ] }));
    }
  }

  /* Downloaded skills: the ones this machine took from someone else.
   *
   * Two buttons, and the difference between them is the whole point. "Check"
   * reads GitHub and nothing else — it is the only call here that reaches the
   * network, and it happens because a person pressed it, never on a timer.
   * "Update" replaces the file, keeps the old one as SKILL.md.bak, and only
   * appears once a check has said there is something to take.
   *
   * The state words are deliberately plain: "current", "update available",
   * "upstream is broken", "not known". A person reading a list of procedures
   * they did not write needs to know whether what they have is what upstream
   * has, and needs to be able to say "not now".
   */
  const CHECK_BADGE = {
    current: 'ready',
    update: 'partial',
    broken: 'blocked',
    unknown: 'blocked',
  };

  function checkLine(row) {
    const check = (store.get().skillChecks || {})[row.id];
    if (!check) return '';
    if (check.state === 'current') return t('skills.dlCurrent');
    if (check.state === 'update') return t('skills.dlAvailable');
    if (check.state === 'broken') return t('skills.dlBroken');
    return t('skills.dlUnknown');
  }

  function paintDownloaded() {
    const state = store.get();
    fill(downloadedRows, []);
    const rows = state.downloadedSkills || [];
    if (!rows.length) {
      setText(downloadedStatus, t('skills.dlEmpty'));
      return;
    }
    setText(downloadedStatus, t('skills.dlCount', { n: rows.length }));
    for (const row of rows) {
      const check = (state.skillChecks || {})[row.id];
      const children = [
        el('div', { cls: 'head', children: [
          el('span', { cls: 'title', text: row.id }),
          check ? el('span', {
            cls: 'badge', dataset: { state: CHECK_BADGE[check.state] || 'blocked' },
            text: checkLine(row),
          }) : el('span', { cls: 'badge', dataset: { state: 'partial' },
            text: t('skills.dlUnchecked') }),
        ] }),
        el('p', { cls: 'meta mono', text: row.repository
          ? `${row.repository} · ${row.source_path || ''}` : t('skills.dlNoSource') }),
      ];
      if (check && check.reason) children.push(el('p', { cls: 'meta', text: check.reason }));
      if (row.edited) children.push(el('p', { cls: 'meta', text: t('skills.dlBackup') }));
      if (row.shadowed) children.push(el('p', { cls: 'meta', text: t('skills.dlShadowed') }));

      const actions = [];
      const checkButton = el('button', {
        cls: 'btn', attrs: { type: 'button' }, dataset: { size: 'sm', variant: 'secondary' },
        text: t('skills.dlCheck'),
      });
      checkButton.addEventListener('click', async () => {
        checkButton.disabled = true;
        setText(checkButton, t('skills.dlChecking'));
        try {
          const report = await controller.skillCheck(row.id);
          if (report.state === 'update') toast(t('skills.dlFound', { name: row.id }));
          if (report.state === 'broken') toast(report.reason, 'error');
        } catch (error) {
          toast(error.message, 'error');
        }
        paintDownloaded();
      });
      actions.push(checkButton);

      if (check && check.state === 'update') {
        const updateButton = el('button', {
          cls: 'btn', attrs: { type: 'button' }, dataset: { size: 'sm' },
          text: t('skills.dlUpdate'),
        });
        updateButton.addEventListener('click', async () => {
          updateButton.disabled = true;
          setText(updateButton, t('skills.dlUpdating'));
          try {
            const report = await controller.skillUpdate(row.id);
            toast(report.changed ? t('skills.dlUpdated', { name: row.id })
              : t('skills.dlUnchanged', { name: row.id }));
            paintAll();
          } catch (error) {
            toast(error.message, 'error');
            setText(updateButton, t('skills.dlUpdate'));
            updateButton.disabled = false;
          }
        });
        actions.push(updateButton);
      }
      const removeButton = el('button', {
        cls: 'btn', attrs: { type: 'button' }, dataset: { size: 'sm', variant: 'secondary' },
        text: t('skills.dlRemove'),
      });
      removeButton.addEventListener('click', async () => {
        // The file is deleted, not hidden; MCP removal already asked first.
        if (!window.confirm(t('skills.dlRemoveConfirm', { name: row.id }))) return;
        removeButton.disabled = true;
        try {
          await controller.skillRemove(row.id);
          await controller.loadSkills();
          await controller.loadDownloaded();
          toast(t('skills.dlRemoved', { name: row.id }));
        } catch (error) {
          toast(error.message, 'error');
          removeButton.disabled = false;
        }
        paintAll();
      });
      actions.push(removeButton);
      if (row.repository) {
        actions.push(el('a', {
          cls: 'link', attrs: { href: safeUrl(`https://github.com/${row.repository}`),
            target: '_blank', rel: 'noreferrer' }, text: t('skills.findOpen'),
        }));
      }
      children.push(el('div', { cls: 'actions', children: actions }));
      downloadedRows.appendChild(el('article', { cls: 'card', children }));
    }
  }

  /* Sources from GitHub. The panel's job is to show the numbers behind the
   * verdict, not just the verdict: a person who disagrees with "this one" needs
   * to see the stars, the author and the date it came from, and be able to pick
   * the other one. The button installs that exact file, which the bridge
   * re-reads and validates before it writes anything. */
  function paintFind() {
    const state = store.get();
    fill(findRows, []);
    const rows = state.skillCandidates || [];
    // Nothing has been asked yet: "nothing matched" would be a lie.
    if (!searched) {
      setText(findStatus, '');
      setAttr(findStatus, 'data-error', null);
      return;
    }
    if (state.skillFindError) {
      setText(findStatus, state.skillFindError);
      setAttr(findStatus, 'data-error', 'true');
      return;
    }
    setAttr(findStatus, 'data-error', null);
    if (!rows.length) {
      setText(findStatus, t('skills.findEmpty'));
      return;
    }
    setText(findStatus, t('skills.findCount', { n: rows.length }));
    for (const row of rows) {
      const children = [
        el('div', { cls: 'head', children: [
          el('span', { cls: 'title', text: row.name }),
          el('span', {
            cls: 'badge',
            dataset: { state: row.best ? 'ready' : row.score > 0 ? 'partial' : 'blocked' },
            text: row.best ? t('skills.findBest') : `${row.score}/100`,
          }),
        ] }),
        el('p', { cls: 'meta mono', text: `${row.repository} · ${row.path}` }),
        el('p', { cls: 'meta', text: row.explanation }),
      ];
      if (row.refused) {
        children.push(el('p', { cls: 'meta', text: row.refused }));
      }
      if (row.shipped) {
        children.push(el('p', { cls: 'meta', text: t('skills.findShipped', { name: row.name }) }));
      }
      const actions = [];
      if (!row.refused && !row.shipped && row.score > 0) {
        const button = el('button', {
          cls: 'btn', attrs: { type: 'button' }, dataset: { size: 'sm', variant: 'secondary' },
          text: row.installed ? t('skills.findReinstall') : t('skills.findInstall'),
        });
        button.addEventListener('click', async () => {
          button.disabled = true;
          setText(button, t('skills.findInstalling'));
          try {
            await controller.skillInstall(row.repository, row.path);
            toast(t('skills.findInstalled', { name: row.name }));
            await controller.loadSkills();
            await controller.loadDownloaded();
            paintFind();
          } catch (error) {
            toast(error.message, 'error');
            setText(button, row.installed ? t('skills.findReinstall') : t('skills.findInstall'));
            button.disabled = false;
          }
        });
        actions.push(button);
      }
      if (row.repository) {
        actions.push(el('a', {
          cls: 'link', attrs: { href: safeUrl(`https://github.com/${row.repository}`), target: '_blank',
            rel: 'noreferrer' }, text: t('skills.findOpen'),
        }));
      }
      if (actions.length) children.push(el('div', { cls: 'actions', children: actions }));
      findRows.appendChild(el('article', {
        cls: 'card', dataset: { ready: row.best ? 'true' : 'false' }, children,
      }));
    }
  }

  let findButton;
  async function searchSources() {
    const query = findInput.value.trim();
    if (!query) { findInput.focus(); return; }
    findButton.disabled = true;
    setAttr(findStatus, 'data-error', null);
    setText(findStatus, t('skills.findSearching'));
    try {
      await controller.skillSources(query);
      searched = true;
      paintFind();
    } catch (error) {
      setText(findStatus, error.message);
      setAttr(findStatus, 'data-error', 'true');
    } finally {
      findButton.disabled = false;
    }
  }

  /* Each list repaints only when its own data changed: a background poll of
   * the request log used to rebuild every card, which reset the "Checking…"
   * and "Installing…" buttons of a request still in flight. */
  function paintAll(state, changed = null) {
    if (touches(changed, ['skills', 'skillState'])) paintSummary();
    if (touches(changed, ['skills', 'skillState', 'openSkill'])) paintSkills();
    if (touches(changed, ['skills', 'openSkill', 'skillsBody'])) paintBody();
    if (touches(changed, ['tools'])) paintTools();
    if (touches(changed, ['downloadedSkills', 'skillChecks'])) paintDownloaded();
    if (touches(changed, ['skillCandidates', 'skillFindError'])) paintFind();
  }

  function section(title, intro, children, attrs = {}) {
    return el('section', { cls: 'panel', attrs, children: [
      el('header', { cls: 'panel-head', children: [
        el('h3', { text: title }),
        intro ? el('p', { cls: 'meta', text: intro }) : null,
      ] }),
      el('div', { cls: 'panel-body stack', children }),
    ] });
  }

  function mount(container) {
    searched = false;
    summaryLine = el('span', { cls: 'chip', attrs: { id: 'skillsSummary', role: 'status' } });
    stateFilter = el('select', {
      cls: 'input', attrs: { id: 'skillsStateFilter', 'aria-label': t('skills.filterState') },
      children: [
        el('option', { attrs: { value: '' }, text: t('skills.anyState') }),
        ...STATE_ORDER.map((state) => el('option', { attrs: { value: state }, text: t(`skills.state.${state}`) })),
      ],
    });
    stateFilter.value = store.get().skillState || '';
    stateFilter.addEventListener('change', () => {
      store.update({ skillState: stateFilter.value });
    });
    queryInput = el('input', {
      cls: 'input', attrs: { id: 'skillsSearch', type: 'search', placeholder: t('skills.filter'),
        'aria-label': t('skills.filter') },
    });
    queryInput.addEventListener('input', paintSkills);

    skillList = el('div', { cls: 'grid skills', attrs: { id: 'skillList' } });
    findInput = el('input', {
      cls: 'input', attrs: { id: 'skillFindQuery', type: 'search',
        placeholder: t('skills.findPlaceholder'), 'aria-label': t('skills.findTitle'), spellcheck: 'false' },
    });
    findInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') searchSources();
    });
    findButton = el('button', {
      cls: 'btn', attrs: { type: 'button' }, dataset: { variant: 'secondary' },
      text: t('skills.findSearch'),
    });
    findButton.addEventListener('click', searchSources);
    findStatus = el('p', { cls: 'meta', attrs: { id: 'skillFindStatus', role: 'status' } });
    findRows = el('div', { cls: 'grid skills', attrs: { id: 'skillFindRows' } });
    downloadedRows = el('div', { cls: 'grid skills', attrs: { id: 'downloadedRows' } });
    downloadedStatus = el('p', { cls: 'meta', attrs: { id: 'downloadedStatus' } });
    toolList = el('div', { cls: 'stack tools', attrs: { id: 'toolList' } });
    toolStatus = el('span', { cls: 'chip', attrs: { id: 'toolStatus' } });
    bodyTitle = el('h3', { attrs: { id: 'skillBodyTitle' } });
    bodyText = el('pre', { cls: 'skill-text', attrs: { id: 'skillBodyText', tabindex: '0' } });
    const closeBody = el('button', {
      cls: 'btn', attrs: { type: 'button', 'aria-label': t('skills.hide'), title: t('skills.hide') },
      dataset: { size: 'sm', variant: 'ghost' }, text: t('skills.hide'),
      on: { click: () => store.update({ openSkill: null }) },
    });
    bodyPanel = el('section', { cls: 'panel', attrs: { id: 'skillBody', hidden: '' }, children: [
      el('header', { cls: 'panel-head row-head', children: [bodyTitle, closeBody] }),
      el('div', { cls: 'panel-body', children: [bodyText] }),
    ] });

    fill(container, [
      el('header', {
        cls: 'view-head',
        children: [
          el('div', { cls: 'titles', children: [
            el('h2', { text: t('skills.title') }),
            el('p', { text: t('skills.subtitle') }),
          ] }),
          el('div', { cls: 'tools', children: [summaryLine] }),
        ],
      }),
      el('section', { cls: 'panel', attrs: { id: 'skillCatalogue' }, children: [
        el('div', { cls: 'panel-toolbar', children: [queryInput, stateFilter] }),
        el('div', { cls: 'panel-body', children: [skillList] }),
      ] }),
      bodyPanel,
      // The downloaded list sits above the finder that adds to it, so a skill
      // installed from search shows up a moment after the toast.
      section(t('skills.dlTitle'), t('skills.dlIntro'), [downloadedStatus, downloadedRows],
        { id: 'skillDownloaded' }),
      section(t('skills.findTitle'), t('skills.findIntro'), [
        el('div', { cls: 'inline-form', children: [findInput, findButton] }),
        findStatus,
        findRows,
      ], { id: 'skillFind' }),
      el('section', { cls: 'panel', attrs: { id: 'toolPanel' }, children: [
        el('header', { cls: 'panel-head row-head', children: [el('h3', { text: t('tools.title') }), toolStatus] }),
        el('div', { cls: 'panel-body', children: [toolList] }),
      ] }),
    ]);

    paintAll(store.get(), null);
    return { paints: [paintAll] };
  }

  /* Data is read when the screen is opened — after the session has a token —
   * not when the module is built at boot, which only collected 401s. Still one
   * GET each, no polling; nothing here reaches GitHub without a click. */
  function onShow() {
    controller.loadSkills().catch((error) => toast(error.message, 'error'));
    controller.loadTools().catch((error) => toast(error.message, 'error'));
    controller.loadDownloaded().catch((error) => toast(error.message, 'error'));
  }

  function onMount() { if (queryInput) queryInput.focus(); }

  return { mount, onShow, onMount, id: 'skills' };
}
