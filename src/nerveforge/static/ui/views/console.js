/* Terminal: the primary reason the panel exists.
 *
 * Output is appended as text nodes into a <pre>, never as HTML. The view keeps
 * its own scroll position, so a background refresh cannot yank the operator
 * away from the line they are reading.
 */
import { el, fill, field, setText, setAttr } from '../core/dom.js';

const SUGGESTIONS = {
  windows: ['Get-Location', 'Get-ChildItem', 'git status', 'tailscale status', 'systeminfo', 'ipconfig /all'],
  android: ['pwd', 'ls -la', 'termux-battery-status', 'getprop ro.build.version.release', 'uname -a', 'df -h'],
  linux: ['pwd', 'ls -la', 'git status', 'tailscale status', 'uname -a', 'df -h'],
};

export function createConsole({ store, i18n, controller, toast }) {
  const t = (key, vars) => i18n.t(key, vars);

  let output;
  let commandInput;
  let cwdInput;
  let timeoutInput;
  let shellSelect;
  let runBtn;
  let stopBtn;
  let status;
  let suggestions;
  let suggestionsOs = '';

  const os = () => (store.get().platform && store.get().platform.os) || 'linux';

  function append(kind, text) {
    // The placeholder is a hint, not a line of output: drop it on first write.
    if (output.dataset.placeholder !== 'cleared') {
      output.textContent = '';
      output.dataset.placeholder = 'cleared';
    }
    const atBottom = output.scrollHeight - output.scrollTop - output.clientHeight < 40;
    output.appendChild(el('span', { cls: kind, text: text.endsWith('\n') ? text : text + '\n' }));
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
    setText(status, busy ? t('console.running')
      : state.armed ? t('console.ready') : t('console.idle'));
  }

  async function run() {
    const command = commandInput.value.trim();
    if (!command) return;
    append('echo', `$ ${command}`);
    try {
      const job = await controller.runCommand({
        command,
        shell: shellSelect.value,
        cwd: cwdInput.value.trim(),
        timeout: Number(timeoutInput.value),
      });
      append('meta', `[exit ${job.return_code ?? '-'}] ${job.status}`);
      if (job.output) append('out', job.output);
      toast(t('console.done'));
    } catch (error) {
      append('err', `[error] ${error.message}`);
      toast(error.message, 'error');
    }
    paintControls();
  }

  function mount(container) {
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
      }
    });

    runBtn = el('button', {
      cls: 'btn', attrs: { id: 'runBtn', type: 'button' }, dataset: { variant: 'primary' },
      text: t('console.run'),
    });
    runBtn.addEventListener('click', run);

    stopBtn = el('button', {
      cls: 'btn', attrs: { id: 'stopBtn', type: 'button' },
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
      cls: 'input', attrs: { id: 'timeoutInput', type: 'number', min: 1, max: 1440, value: 120 },
    });
    suggestions = el('div', { cls: 'suggestions', attrs: { id: 'quickCommands' } });

    output = el('pre', {
      cls: 'term',
      attrs: {
        id: 'output', 'aria-live': 'polite', 'aria-label': t('console.title'), tabindex: '0',
      },
      text: t('console.empty'),
    });

    status = el('span', { cls: 'chip', attrs: { id: 'cmdStatus' } });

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
          suggestions,
          output,
        ],
      }),
    ]);

    fillSuggestions();
    paintShells();
    paintControls();
    return { paints: [paintShells, paintControls, fillSuggestions] };
  }

  function onMount() { commandInput.focus(); }

  return { mount, onMount, id: 'console' };
}
