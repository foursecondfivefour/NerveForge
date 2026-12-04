/* Workspace browser and editor.
 *
 * The file list is rendered from state, never by string concatenation, and the
 * dirty flag lives in the store so switching views or refreshing cannot silently
 * drop an edit.
 */
import { el, fill, field, setText, setAttr } from '../core/dom.js';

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
        attrs: { type: 'button', 'aria-current': state.openFile === join(state.cwd, entry.name) ? 'true' : null },
        children: [
          el('span', { cls: 'glyph', attrs: { 'aria-hidden': 'true' }, text: glyph(entry.type) }),
          el('span', { cls: 'name', text: entry.name }),
          el('span', {
            cls: 'size',
            text: entry.type === 'directory' ? '' : `${entry.size ?? ''} B`,
          }),
        ],
      });
      button.disabled = !['file', 'directory'].includes(entry.type);
      button.addEventListener('click', () => {
        const child = join(state.cwd, entry.name);
        if (entry.type === 'directory') controller.listFiles(child).catch(showError);
        else openFile(child);
      });
      listHolder.appendChild(button);
    });
  }

  function join(cwd, name) {
    return !cwd || cwd === '.' ? name : `${cwd}/${name}`;
  }

  function paintPath() {
    const state = store.get();
    setText(pathLabel, state.cwd || '.');
    if (document.activeElement !== pathInput) pathInput.value = state.cwd || '.';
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
    if (!state.openFile && !editor.value) editor.placeholder = t('files.noFileHint');
    saveBtn.disabled = !(state.unlocked && state.openFile && state.fileDirty);
  }

  function paintControls() {
    const locked = !unlocked();
    for (const node of [search, upBtn, refreshBtn, pathInput, openBtn, sandboxInput, sandboxToggle]) {
      node.disabled = locked;
    }
    sandboxToggle.disabled = false;
    paintList();
    paintPath();
    paintEditor();
    if (!store.get().openFile) pathLabel.textContent = store.get().cwd || '.';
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
      controller.listFiles(parent).catch(showError);
    });

    refreshBtn = el('button', {
      cls: 'btn', attrs: { id: 'fileRefresh', type: 'button', title: t('files.refresh'),
        'aria-label': t('files.refresh') },
      dataset: { size: 'sm', variant: 'ghost' }, text: '↻',
    });
    refreshBtn.addEventListener('click', () => {
      controller.listFiles(store.get().cwd).catch(showError);
    });

    pathLabel = el('div', { cls: 'path', attrs: { id: 'filePath' }, text: '.' });
    listHolder = el('div', { cls: 'list', attrs: { id: 'fileList', role: 'list' } });

    pathInput = el('input', {
      cls: 'input', attrs: { id: 'filePathInput', value: '.', placeholder: t('files.openPlaceholder'),
        'aria-label': t('files.openPlaceholder') },
    });
    pathInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') openFile(pathInput.value.trim());
    });
    openBtn = el('button', {
      cls: 'btn', attrs: { id: 'fileOpen', type: 'button' }, dataset: { size: 'sm' },
      text: t('files.open'),
    });
    openBtn.addEventListener('click', () => openFile(pathInput.value.trim()));

    editorName = el('b', { cls: 'name', attrs: { id: 'editorName' }, text: t('files.noFile') });
    editorStatus = el('span', { cls: 'status', attrs: { id: 'editorStatus' } });
    editor = el('textarea', {
      attrs: { id: 'editorContent', spellcheck: 'false', 'aria-label': t('files.title') },
    });
    editor.addEventListener('input', () => controller.markDirty(true));

    saveBtn = el('button', {
      cls: 'btn', attrs: { id: 'editorSave', type: 'button' }, dataset: { variant: 'primary', size: 'sm' },
      text: t('files.save'),
    });
    saveBtn.addEventListener('click', async () => {
      const state = store.get();
      if (!state.openFile) return;
      try {
        await controller.writeFile(state.openFile, editor.value);
        toast(t('files.saved'));
      } catch (error) { showError(error); }
    });

    sandboxInput = el('input', {
      cls: 'input', attrs: { id: 'sandboxCommand', placeholder: t('files.sandboxPlaceholder') },
    });
    const sandboxRun = el('button', {
      cls: 'btn', attrs: { id: 'sandboxRun', type: 'button' }, dataset: { size: 'sm' },
      text: t('files.sandboxRun'),
    });
    sandboxOut = el('pre', { cls: 'out', attrs: { id: 'sandboxOutput' } });

    sandboxRun.addEventListener('click', async () => {
      const command = sandboxInput.value.trim();
      if (!command) return;
      setText(sandboxOut, t('files.sandboxSent'));
      try {
        const status = await controller.runSandbox(command);
        setText(sandboxOut, `${status.status} · exit ${status.return_code ?? '-'}\n${status.output || ''}`);
      } catch (error) { setText(sandboxOut, error.message); }
    });

    sandboxToggle = el('input', { attrs: { id: 'yoloToggle', type: 'checkbox' } });
    sandboxToggle.addEventListener('change', async () => {
      const wanted = sandboxToggle.checked;
      try {
        const enabled = await controller.toggleSandbox(wanted);
        sandboxToggle.checked = enabled;
        paintControls();
        if (enabled) controller.listFiles(store.get().cwd).catch(showError);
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
                    el('span', { cls: 'spacer', attrs: { style: 'flex:1' } }),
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

    paintControls();
    return { paints: [paintControls] };
  }

  return { mount, id: 'files' };
}
