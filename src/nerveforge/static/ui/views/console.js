/* Terminal: the primary reason the panel exists.
 *
 * Output is appended as text nodes into a <pre>, never as HTML. The view keeps
 * its own scroll position, so a background refresh cannot yank the operator
 * away from the line they are reading.
 */
import { el, fill, field, setText, setAttr } from '../core/dom.js';

/* Output blocks (one per append) kept on screen. Every command's output was appended for the life of
 * the tab, and one verbose build (the output limit is tens of megabytes) left
 * the page slow for everything after it. */
const MAX_BLOCKS = 2000;

const SUGGESTIONS = {
  windows: ['Get-Location', 'Get-ChildItem', 'git status', 'tailscale status', 'systeminfo', 'ipconfig /all'],
  android: ['pwd', 'ls -la', 'termux-battery-status', 'getprop ro.build.version.release', 'uname -a', 'df -h'],
  linux: ['pwd', 'ls -la', 'git status', 'tailscale status', 'uname -a', 'df -h'],
};

export function createConsole({ store, i18n, controller, toast }) {
  const t = (key, vars) => i18n.t(key, vars);

  let output;
  // Rebuilt on mount (a language change remounts the view), so the platform
  // memo must reset with it or the quick commands never come back.
  let commandInput;
  let cwdInput;
  let timeoutInput;
  let shellSelect;
  let runBtn;
  let stopBtn;
  let status;
  let suggestions;
  let suggestionsOs = '';
  let clearBtn;

  /* Command history, newest last, like a shell. Kept for the tab's lifetime
   * only: commands can carry secrets, so they are not written to storage. */
  const history = [];
  let historyIndex = -1;
  let draft = '';

  const os = () => (store.get().platform && store.get().platform.os) || 'linux';

  function append(kind, text) {
    // The placeholder is a hint, not a line of output: drop it on first write.
    if (output.dataset.placeholder !== 'cleared') {
      output.textContent = '';
      output.dataset.placeholder = 'cleared';
    }
    const atBottom = output.scrollHeight - output.scrollTop - output.clientHeight < 40;
    if (clearBtn) clearBtn.disabled = false;
    output.appendChild(el('span', { cls: kind, text: text.endsWith('\n') ? text : text + '\n' }));
    while (output.childElementCount > MAX_BLOCKS) output.firstElementChild.remove();
    if (atBottom) output.scrollTop = output.scrollHeight;
  }

  function fillSuggestions() {
    const current = os();
    if (current === suggestionsOs) return;
    suggestionsOs = current;
    fill(suggestions, (SUGGESTIONS[current] || SUGGESTIONS.linux).map((command) => {
      const button = el('button', { attrs: { type: 'button' }, text: command });
      button.addEventListener('click', () => {
        commandInput.value = command;
        paintControls();
        commandInput.focus();
      });
      return button;
    }));
  }

  function paintShells() {
    const state = store.get();
    const shells = (state.platform && state.platform.shells) || [];
    const previous = shellSelect.value;
    fill(shellSelect, shells.map((shell) => el('option', {
      attrs: { value: shell.id }, text: shell.label,
    })));
    const preferred = state.platform && state.platform.default_shell;
    if (shells.some((shell) => shell.id === previous)) shellSelect.value = previous;
    else if (preferred) shellSelect.value = preferred;
  }

  function paintControls() {
    const state = store.get();
    const busy = Boolean(state.jobRunning);
    const ready = Boolean(state.armed) && Boolean(commandInput.value.trim()) && !busy;
    runBtn.disabled = !ready;
    stopBtn.disabled = !busy && !state.armed;
    setText(runBtn, busy ? t('console.running') : t('console.run'));
    setText(status, busy ? t('console.running')
      : state.armed ? t('console.ready') : t('console.idle'));
    setAttr(status, 'data-state', busy ? 'warn' : state.armed ? 'ok' : 'idle');
  }

  function recall(step) {
    if (!history.length) return;
    if (historyIndex === -1) { draft = commandInput.value; historyIndex = history.length; }
    historyIndex = Math.min(history.length, Math.max(0, historyIndex + step));
    commandInput.value = historyIndex === history.length ? draft : history[historyIndex];
    if (historyIndex === history.length) historyIndex = -1;
    paintControls();
    // Caret to the end, as every shell does.
    const end = commandInput.value.length;
    commandInput.setSelectionRange(end, end);
  }

  function clearOutput() {
    output.textContent = t('console.empty');
    delete output.dataset.placeholder;
    clearBtn.disabled = true;
  }

  async function run() {
    const command = commandInput.value.trim();
    if (!command) return;
    if (history[history.length - 1] !== command) history.push(command);
    if (history.length > 100) history.shift();
    historyIndex = -1;
    draft = '';
    commandInput.value = '';
    paintControls();
    append('echo', `$ ${command}`);
    try {
      const job = await controller.runCommand({
        command,
        shell: shellSelect.value,
        cwd: cwdInput.value.trim(),
        timeout: Number(timeoutInput.value),
      });
      if (job.output) append('out', job.output);
      const failed = job.status !== 'done' || (job.return_code !== 0 && job.return_code !== null
        && job.return_code !== undefined);
      append(failed ? 'err' : 'meta', `[exit ${job.return_code ?? '-'}] ${job.status}`);
      // A toast per command was noise on success; the line above says it.
      if (failed) toast(t('console.failed', { status: job.status, code: job.return_code ?? '-' }), 'warn');
    } catch (error) {
      append('err', `[error] ${error.message}`);
      toast(error.message, 'error');
    }
    paintControls();
    commandInput.focus();
  }

  function mount(container) {
    suggestionsOs = '';
    commandInput = el('input', {
      cls: 'input',
      attrs: {
        id: 'commandInput', spellcheck: 'false', autocomplete: 'off',
        placeholder: t('console.placeholder'), 'aria-label': t('console.placeholder'),
      },
    });
    commandInput.addEventListener('input', paintControls);
    commandInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && !runBtn.disabled) {
        event.preventDefault();
        run();
      } else if (event.key === 'ArrowUp') {
        event.preventDefault();
        recall(-1);
      } else if (event.key === 'ArrowDown') {
        event.preventDefault();
        recall(1);
      } else if (event.key === 'l' && event.ctrlKey) {
        event.preventDefault();
        clearOutput();
      }
    });

    runBtn = el('button', {
      cls: 'btn', attrs: { id: 'runBtn', type: 'button' }, dataset: { variant: 'primary' },
      text: t('console.run'),
    });
    runBtn.addEventListener('click', run);

    stopBtn = el('button', {
      cls: 'btn', attrs: { id: 'stopBtn', type: 'button', title: t('console.stopHint') },
      dataset: { variant: 'danger', size: 'sm' }, text: t('console.stop'),
    });
    stopBtn.addEventListener('click', async () => {
      try {
        await controller.stopEverything();
        append('meta', `[stop] ${t('console.stopped')}`);
        paintControls();
      } catch (error) { toast(error.message, 'error'); }
    });

    shellSelect = el('select', { cls: 'input', attrs: { id: 'shellSelect' } });
    cwdInput = el('input', {
      cls: 'input', attrs: { id: 'cwdInput', placeholder: t('console.cwdPlaceholder') },
    });
    timeoutInput = el('input', {
      // The server and the controller both allow up to an hour; the field
      // stopped at 1440 seconds for no reason anyone could see.
      cls: 'input', attrs: { id: 'timeoutInput', type: 'number', min: 1, max: 3600, value: 120 },
    });
    suggestions = el('div', { cls: 'suggestions', attrs: { id: 'quickCommands' } });

    output = el('pre', {
      cls: 'term',
      attrs: {
        id: 'output', 'aria-live': 'polite', 'aria-label': t('console.title'), tabindex: '0',
      },
      text: t('console.empty'),
    });

    status = el('span', { cls: 'chip', attrs: { id: 'cmdStatus', role: 'status' } });
    clearBtn = el('button', {
      cls: 'btn', attrs: { id: 'clearOutput', type: 'button', title: t('console.clearHint') },
      dataset: { size: 'sm', variant: 'ghost' }, text: t('console.clear'),
      on: { click: () => { clearOutput(); commandInput.focus(); } },
    });
    clearBtn.disabled = true;

    fill(container, [
      el('header', {
        cls: 'view-head',
        children: [
          el('div', {
            cls: 'titles',
            children: [el('h2', { text: t('console.title') }), el('p', { text: t('console.subtitle') })],
          }),
          el('div', { cls: 'tools', children: [status] }),
        ],
      }),
      el('section', {
        cls: 'panel console',
        children: [
          el('div', {
            cls: 'console-bar',
            children: [
              field(t('console.shell'), shellSelect),
              field(t('console.cwd'), cwdInput),
              field(t('console.timeout'), timeoutInput),
            ],
          }),
          el('div', {
            cls: 'command',
            children: [
              el('span', { cls: 'caret', attrs: { 'aria-hidden': 'true' }, text: '$' }),
              commandInput, runBtn, stopBtn,
            ],
          }),
          el('div', { cls: 'suggestions-row', children: [suggestions, clearBtn] }),
          output,
        ],
      }),
    ]);

    fillSuggestions();
    paintShells();
    paintControls();
    const paintPlatform = (state, changed) => {
      if (!changed || changed.includes('platform')) { paintShells(); fillSuggestions(); }
    };
    return { paints: [paintPlatform, paintControls] };
  }

  function onMount() { commandInput.focus(); }

  return { mount, onMount, id: 'console' };
}
