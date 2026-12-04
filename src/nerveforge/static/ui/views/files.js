/* Workspace browser and editor.
 *
 * The file list is rendered from state, never by string concatenation, and the
 * dirty flag lives in the store so switching views or refreshing cannot silently
 * drop an edit.
 */
import { el, fill, setText, setAttr, touches, bytes } from '../core/dom.js';

export function createFiles({ store, i18n, controller, toast }) {
  const t = (key, vars) => i18n.t(key, vars);

  let listHolder;
  let pathLabel;
  let pathInput;
  let search;
  let upBtn;
  let refreshBtn;
  let openBtn;
  let editorName;
  let editorStatus;
  let editor;
  let saveBtn;
  let sandboxToggle;
  let sandboxInput;
  let sandboxOut;
  let sandboxRun;
  /* A run in flight. paintControls runs on every poll and used to set
   * `sandboxRun.disabled = locked`, re-enabling the button a second after the
   * click, so Enter or a second click sent the same command twice. */
  let sandboxBusy = false;
  let loadedFor = null;   // the cwd the list was last fetched for, per unlock
  let lastCwd = null;

  const unlocked = () => Boolean(store.get().unlocked);

  const glyph = (type) => (type === 'directory' ? '▸' : type === 'file' ? '·' : '⊘');

  function paintList() {
    const state = store.get();
    fill(listHolder, []);
    if (!state.unlocked) {
      listHolder.appendChild(el('div', {
        cls: 'empty', children: [el('strong', { text: t('files.locked') })],
      }));
      return;
    }
    const filter = (search.value || '').trim().toLowerCase();
    const entries = (state.entries || []).filter(
      (entry) => entry.name.toLowerCase().includes(filter),
    );
    if (!entries.length) {
      listHolder.appendChild(el('div', { cls: 'empty', children: [el('strong', { text: t('files.empty') })] }));
      return;
    }
    entries.forEach((entry) => {
      const button = el('button', {
        cls: 'entry',
        attrs: {
          type: 'button', role: 'listitem', title: entry.name,
          'aria-current': state.openFile === join(state.cwd, entry.name) ? 'true' : null,
        },
        dataset: { type: entry.type },
        children: [
          el('span', { cls: 'glyph', attrs: { 'aria-hidden': 'true' }, text: glyph(entry.type) }),
          el('span', { cls: 'name', text: entry.name }),
          el('span', {
            cls: 'size',
            text: entry.type === 'directory' ? '' : bytes(entry.size),
          }),
        ],
      });
      button.disabled = !['file', 'directory'].includes(entry.type);
      button.addEventListener('click', () => {
        const child = join(state.cwd, entry.name);
        if (entry.type === 'directory') {
          loadedFor = child;
          controller.listFiles(child).catch(showError);
        }
        else openFile(child);
      });
      listHolder.appendChild(button);
    });
  }

  function join(cwd, name) {
    return !cwd || cwd === '.' ? name : `${cwd}/${name}`;
  }

  /* The open-by-path field is prefilled only when the directory changes. It
   * used to be reset to the cwd on every poll, which erased a half-typed path
   * as soon as focus left the field. */
  function paintPath() {
    const state = store.get();
    const cwd = state.cwd || '.';
    setText(pathLabel, cwd);
    setAttr(pathLabel, 'title', cwd);
    if (cwd !== lastCwd) {
      lastCwd = cwd;
      if (document.activeElement !== pathInput) pathInput.value = cwd === '.' ? '' : `${cwd}/`;
    }
  }

  function paintEditor() {
    const state = store.get();
    setText(editorName, state.openFile || t('files.noFile'));
    setAttr(editorStatus, 'data-dirty', state.fileDirty ? 'true' : null);
    setText(editorStatus, state.fileStatus || '');
    const canEdit = Boolean(state.unlocked) && Boolean(state.openFile);
    editor.disabled = !canEdit;
    if (canEdit && editor.value !== (state.fileContent || '') && !state.fileDirty) {
      editor.value = state.fileContent || '';
    }
    editor.placeholder = state.openFile ? '' : t('files.noFileHint');
    saveBtn.disabled = !(state.unlocked && state.openFile && state.fileDirty);
  }

  function paintControls(state = store.get(), changed = null) {
    const locked = !unlocked();
    for (const node of [search, upBtn, refreshBtn, pathInput, openBtn, sandboxInput, sandboxRun]) {
      node.disabled = locked;
    }
    if (sandboxBusy) sandboxRun.disabled = true;
    upBtn.disabled = locked || !state.cwd || state.cwd === '.';
    // The switch mirrors the server: arming full access unlocks the workspace
    // too, and the toggle used to stay off while the list was already usable.
    sandboxToggle.checked = Boolean(state.unlocked);
    if (touches(changed, ['unlocked', 'entries', 'cwd', 'openFile', 'locale'])) paintList();
    paintPath();
    if (touches(changed, ['unlocked', 'openFile', 'fileDirty', 'fileStatus', 'fileContent'])) paintEditor();
    // Unlocked from elsewhere (full access armed): fetch the list once.
    if (state.unlocked && loadedFor !== state.cwd && activeView()) load();
    if (!state.unlocked) loadedFor = null;
  }

  const activeView = () => store.get().route === 'files';

  function load() {
    const cwd = store.get().cwd || '.';
    loadedFor = cwd;
    // On failure loadedFor stays set: retrying on every poll would turn one
    // error into a toast every five seconds.
    controller.listFiles(cwd).catch(showError);
  }

  async function save() {
    const state = store.get();
    if (!state.openFile || !state.fileDirty || !state.unlocked) return;
    saveBtn.disabled = true;
    try {
      await controller.writeFile(state.openFile, editor.value);
      toast(t('files.saved'));
    } catch (error) { showError(error); }
    paintEditor();
  }

  function showError(error) { toast(error.message, 'error'); }

  async function openFile(path) {
    if (!path) return;
    const state = store.get();
    if (state.fileDirty && !window.confirm(t('files.discard'))) return;
    try {
      await controller.readFile(path);
    } catch (error) { showError(error); }
  }

  function mount(container) {
    search = el('input', {
      cls: 'input', attrs: { id: 'fileSearch', type: 'search', placeholder: t('files.filter'),
        'aria-label': t('files.filter') },
    });
    search.addEventListener('input', paintList);

    upBtn = el('button', {
      cls: 'btn', attrs: { id: 'fileUp', type: 'button', title: t('files.up'), 'aria-label': t('files.up') },
      dataset: { size: 'sm', variant: 'ghost' }, text: '↑',
    });
    upBtn.addEventListener('click', () => {
      const cwd = store.get().cwd || '.';
      const parent = cwd.includes('/') ? cwd.split('/').slice(0, -1).join('/') || '.' : '.';
      loadedFor = parent;
      controller.listFiles(parent).catch(showError);
    });

    refreshBtn = el('button', {
      cls: 'btn', attrs: { id: 'fileRefresh', type: 'button', title: t('files.refresh'),
        'aria-label': t('files.refresh') },
      dataset: { size: 'sm', variant: 'ghost' }, text: '↻',
    });
    refreshBtn.addEventListener('click', load);

    pathLabel = el('div', { cls: 'path', attrs: { id: 'filePath' }, text: '.' });
    listHolder = el('div', { cls: 'list', attrs: { id: 'fileList', role: 'list' } });

    pathInput = el('input', {
      cls: 'input', attrs: { id: 'filePathInput', placeholder: t('files.openPlaceholder'),
        'aria-label': t('files.openPlaceholder') },
    });
    pathInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') openFile(pathInput.value.trim().replace(/\/+$/, ''));
    });
    openBtn = el('button', {
      cls: 'btn', attrs: { id: 'fileOpen', type: 'button' }, dataset: { size: 'sm' },
      text: t('files.open'),
    });
    openBtn.addEventListener('click', () => openFile(pathInput.value.trim().replace(/\/+$/, '')));

    editorName = el('b', { cls: 'name', attrs: { id: 'editorName' }, text: t('files.noFile') });
    editorStatus = el('span', { cls: 'status', attrs: { id: 'editorStatus' } });
    editor = el('textarea', {
      attrs: { id: 'editorContent', spellcheck: 'false', 'aria-label': t('files.title') },
    });
    editor.addEventListener('input', () => {
      if (!store.get().fileDirty) controller.markDirty(true);
    });
    editor.addEventListener('keydown', (event) => {
      // Ctrl/Cmd+S saves instead of offering to download the page.
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        event.preventDefault();
        save();
      } else if (event.key === 'Tab' && !event.shiftKey && !event.ctrlKey && !event.altKey) {
        // A tab in a code editor is a character, not a focus jump.
        event.preventDefault();
        const { selectionStart: start, selectionEnd: end } = editor;
        editor.setRangeText('\t', start, end, 'end');
        if (!store.get().fileDirty) controller.markDirty(true);
      }
    });

    saveBtn = el('button', {
      cls: 'btn', attrs: { id: 'editorSave', type: 'button' }, dataset: { variant: 'primary', size: 'sm' },
      text: t('files.save'),
    });
    saveBtn.addEventListener('click', save);
    saveBtn.title = t('files.saveHint');

    sandboxInput = el('input', {
      cls: 'input', attrs: { id: 'sandboxCommand', placeholder: t('files.sandboxPlaceholder') },
    });
    sandboxRun = el('button', {
      cls: 'btn', attrs: { id: 'sandboxRun', type: 'button' }, dataset: { size: 'sm' },
      text: t('files.sandboxRun'),
    });
    sandboxOut = el('pre', { cls: 'out', attrs: { id: 'sandboxOutput' } });

    async function runInSandbox() {
      const command = sandboxInput.value.trim();
      if (!command || sandboxBusy || sandboxRun.disabled) return;
      sandboxBusy = true;
      sandboxRun.disabled = true;
      setAttr(sandboxOut, 'data-error', null);
      setText(sandboxOut, t('files.sandboxSent'));
      try {
        const status = await controller.runSandbox(command);
        setAttr(sandboxOut, 'data-error', status.return_code ? 'true' : null);
        setText(sandboxOut, `${status.status} · exit ${status.return_code ?? '-'}\n${status.output || ''}`);
      } catch (error) {
        setAttr(sandboxOut, 'data-error', 'true');
        setText(sandboxOut, error.message);
      } finally {
        sandboxBusy = false;
        sandboxRun.disabled = !unlocked();
      }
    }
    sandboxRun.addEventListener('click', runInSandbox);
    sandboxInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') { event.preventDefault(); runInSandbox(); }
    });

    sandboxToggle = el('input', { attrs: { id: 'yoloToggle', type: 'checkbox' } });
    sandboxToggle.addEventListener('change', async () => {
      const wanted = sandboxToggle.checked;
      try {
        const enabled = await controller.toggleSandbox(wanted);
        sandboxToggle.checked = enabled;
        paintControls();
        if (enabled) load();
      } catch (error) {
        sandboxToggle.checked = !wanted;
        showError(error);
      }
    });

    fill(container, [
      el('header', {
        cls: 'view-head',
        children: [
          el('div', {
            cls: 'titles',
            children: [el('h2', { text: t('files.title') }), el('p', { text: t('files.subtitle') })],
          }),
          el('div', {
            cls: 'tools',
            children: [
              el('label', {
                cls: 'switch',
                children: [
                  sandboxToggle,
                  el('span', { cls: 'track', attrs: { 'aria-hidden': 'true' } }),
                  el('span', { text: t('files.sandboxToggle') }),
                ],
              }),
            ],
          }),
        ],
      }),
      el('section', {
        cls: 'panel',
        children: [
          el('div', {
            cls: 'files',
            children: [
              el('div', {
                cls: 'browser',
                children: [
                  el('div', { cls: 'toolbar', children: [search, upBtn, refreshBtn] }),
                  pathLabel,
                  listHolder,
                  el('div', { cls: 'open-line', children: [pathInput, openBtn] }),
                ],
              }),
              el('div', {
                cls: 'editor',
                children: [
                  el('div', { cls: 'bar', children: [editorName, editorStatus] }),
                  editor,
                  el('div', { cls: 'bar foot', children: [
                    el('span', { cls: 'faint', text: t('files.footer') }),
                    // A class, not style="flex:1": the CSP is style-src 'self',
                    // so inline styles were silently dropped by the browser.
                    el('span', { cls: 'spacer' }),
                    saveBtn,
                  ] }),
                  el('div', { cls: 'sandbox', children: [sandboxInput, sandboxRun] }),
                  sandboxOut,
                ],
              }),
            ],
          }),
        ],
      }),
    ]);

    lastCwd = null;
    paintControls();
    return { paints: [paintControls] };
  }

  function onShow() {
    if (unlocked()) load();
  }

  function onMount() {
    if (unlocked()) search.focus();
  }

  return { mount, onShow, onMount, id: 'files' };
}
