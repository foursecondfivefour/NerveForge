/* Overview: what the station is doing, and the two controls that matter most —
 * full access and the tunnel. Everything here is derived from the store.
 */
import { el, fill, field, byId, setText, setAttr } from '../core/dom.js';

export function createOverview({ store, i18n, controller, toast }) {
  const t = (key, vars) => i18n.t(key, vars);
  let tokenRevealed = false;
  let phraseRevealed = false;
  let tunnelBound = false;

  /* ------------------------------------------------------------ access */
  function accessSection() {
    const state = store.get();
    const sentence = el('input', {
      cls: 'input', attrs: { id: 'faPhrase', type: 'password', autocomplete: 'off', spellcheck: 'false' },
    });
    const minutes = el('input', {
      cls: 'input',
      attrs: { id: 'faMinutes', type: 'number', min: 1, max: 1440, value: 120 },
    });
    const armBtn = el('button', {
      cls: 'btn', attrs: { id: 'faArm', type: 'button' },
      dataset: { variant: 'danger', size: 'lg' },
    });
    armBtn.addEventListener('click', async () => {
      try {
        await controller.armFullAccess({ phrase: sentence.value, minutes: Number(minutes.value) });
        sentence.value = '';
        toast(t('access.enabled'));
      } catch (error) { toast(error.message, 'error'); }
    });

    const stopBtn = el('button', {
      cls: 'btn', attrs: { id: 'faStop', type: 'button' }, dataset: { variant: 'ghost', size: 'sm' },
      text: t('access.disable'),
    });
    stopBtn.addEventListener('click', async () => {
      try {
        await controller.disarmFullAccess();
        toast(t('access.disabled'));
      } catch (error) { toast(error.message, 'error'); }
    });

    /* The passphrase is not a secret to hide from the operator — it is printed
       in the terminal banner and shipped by /api/quick. It used to appear only
       as the placeholder of a password field, which is invisible, so the panel
       looked as if it had no phrase at all. Show it as text, with a toggle. */
    const phraseValue = el('code', {
      cls: 'phrase-value', attrs: { id: 'faPhraseValue' },
    });
    const phraseToggle = el('button', {
      cls: 'btn', attrs: { id: 'faPhraseToggle', type: 'button' },
      dataset: { size: 'sm', variant: 'ghost' },
    });
    phraseToggle.addEventListener('click', () => {
      phraseRevealed = !phraseRevealed;
      paint();
    });
    const phraseRow = el('div', {
      cls: 'phrase-row', attrs: { id: 'faPhraseRow' },
      children: [
        el('span', { cls: 'k', text: t('access.phrase') }),
        phraseValue,
        phraseToggle,
      ],
    });
    function paintPhrase() {
      const now = store.get();
      const phrase = now.phrase || '';
      setText(phraseValue, phraseRevealed ? (phrase || '—') : '•'.repeat(phrase.length || 8));
      setAttr(phraseValue, 'title', phraseRevealed ? '' : t('access.phraseHint'));
      setText(phraseToggle, phraseRevealed ? t('access.phraseHide') : t('access.phraseShow', { phrase: '•••' }));
      phraseToggle.disabled = !phrase;
    }

    /* Changing the phrase: three inputs and one button, deliberately not a
     * dialog. It sits below the arm form so a person who just used the phrase
     * can rotate it without hunting, and it asks for the current value because
     * the bearer token alone must not be enough to replace a credential. */
    const changeCurrent = el('input', {
      cls: 'input', attrs: { id: 'faChangeCurrent', type: 'password',
                             autocomplete: 'current-password' },
    });
    const changeNew = el('input', {
      cls: 'input', attrs: { id: 'faChangeNew', type: 'text',
                             autocomplete: 'new-password' },
    });
    const changeBtn = el('button', {
      cls: 'btn', attrs: { id: 'faChangeBtn', type: 'button' },
      text: t('access.change'),
    });
    const changeNote = el('small', {
      cls: 'hint', attrs: { id: 'faChangeNote' }, text: t('access.changeHint'),
    });
    changeBtn.addEventListener('click', async () => {
      changeBtn.disabled = true;
      try {
        await controller.changePhrase(changeCurrent.value, changeNew.value);
        changeCurrent.value = '';
        changeNew.value = '';
        toast(t('access.changeDone'), 'ok');
      } catch (error) {
        toast(error.message, 'error');
      } finally {
        changeBtn.disabled = false;
      }
    });
    const changeRow = el('div', {
      cls: 'access-change', attrs: { id: 'faChangeRow' },
      children: [
        field(t('access.changeCurrent'), changeCurrent, 'field'),
        field(t('access.changeNew'), changeNew, 'field'),
        changeBtn,
        changeNote,
      ],
    });

    const timer = el('span', { cls: 'timer', attrs: { id: 'faTimer' } });
    const pill = el('span', { cls: 'pill', attrs: { id: 'faState' } });

    const node = el('section', {
      cls: 'access', attrs: { id: 'accessCard' },
      children: [
        el('div', {
          cls: 'access-top',
          children: [
            el('span', { cls: 'icon', attrs: { 'aria-hidden': 'true' }, text: '⚡' }),
            el('div', {
              cls: 'titles',
              children: [
                el('b', { text: t('access.title') }),
                el('small', { text: t('access.subtitle') }),
              ],
            }),
            pill,
          ],
        }),
        phraseRow,
        el('div', {
          cls: 'access-form',
          children: [
            field(t('access.phrase'), sentence, 'field'),
            field(t('access.minutes'), minutes, 'field'),
            armBtn,
          ],
        }),
        changeRow,
        el('div', {
          cls: 'access-foot',
          children: [timer, el('span', { cls: 'spacer' }), stopBtn],
        }),
      ],
    });

    /* keep the DOM in step with state without rebuilding the inputs */
    function paint() {
      const now = store.get();
      setAttr(node, 'data-armed', now.armed ? 'true' : null);
      setAttr(pill, 'data-state', now.armed ? 'ok' : 'idle');
      setText(pill, now.armed ? t('access.on') : t('access.off'));
      setText(armBtn, now.armed ? t('access.restart') : t('access.enable'));
      setAttr(armBtn, 'data-variant', now.armed ? 'primary' : 'danger');
      setText(timer, now.armed
        ? t('access.timer', {
          minutes: Math.ceil(Number(now.secondsRemaining || 0) / 60),
          idle: Math.ceil(Number((now.fullAccess && now.fullAccess.idle_seconds_remaining) || 0) / 60),
        })
        : t('access.timerIdle'));
      if (!sentence.value) sentence.placeholder = now.phrase || '';
      setAttr(changeRow, 'data-hidden', now.phrase ? null : 'true');
      if (now.armed && now.minutes) minutes.value = now.minutes;
      paintPhrase();
    }
    paint();
    return { node, paint };
  }

  /* -------------------------------------------------------------- stats */
  function statsSection() {
    const tunnelSelect = el('select', {
      cls: 'input', attrs: { id: 'tunnelSelect', 'aria-label': t('stat.tunnel') },
      children: ['cloudflared', 'tailscale', 'none'].map((mode) => el('option', {
        attrs: { value: mode }, text: t(`tunnel.mode.${mode}`),
      })),
    });
    const applyBtn = el('button', {
      cls: 'btn', attrs: { id: 'tunnelApply', type: 'button' },
      dataset: { size: 'sm', variant: 'primary' }, text: t('tunnel.apply'),
    });
    // Shown only while cloudflared is missing. A download is 40-55 MB, so it
    // is never started by the panel on its own; the operator clicks it.
    const installBtn = el('button', {
      cls: 'btn', attrs: { id: 'tunnelInstall', type: 'button', hidden: '' },
      dataset: { size: 'sm', variant: 'secondary' }, text: t('tunnel.install'),
    });
    let installing = false;
    installBtn.addEventListener('click', async () => {
      if (installing) return;
      installing = true;
      setAttr(installBtn, 'disabled', '');
      setText(installBtn, t('tunnel.installing'));
      try {
        const result = await controller.installCloudflared();
        setText(installBtn, t('tunnel.installed'));
        toast(t('tunnel.installedAt', { path: result.path }));
        paintError('');
        paint();
      } catch (error) {
        toast(error.message, 'error');
        paintError(error.message);
        setText(installBtn, t('tunnel.install'));
      } finally {
        installing = false;
        setAttr(installBtn, 'disabled', null);
      }
    });

    applyBtn.addEventListener('click', async () => {
      const mode = tunnelSelect.value;
      const caps = store.get().capabilities || {};
      // Say "not installed" before queuing anything: the server would refuse
      // anyway, and the operator needs the reason, not a spinner.
      if (mode !== 'none' && caps[mode] === false) {
        const message = t('tunnel.missing', { mode: t(`tunnel.mode.${mode}`) });
        toast(message, 'error');
        paintError(message);
        return;
      }
      toast(t('tunnel.requested', { mode: t(`tunnel.mode.${mode}`) }));
      try {
        const result = await controller.switchTunnel(mode);
        toast(result.url ? t('tunnel.active', { mode: t(`tunnel.mode.${mode}`), url: result.url })
          : t('tunnel.off'));
      } catch (error) {
        toast(error.message, 'error');
        paintError(error.message);
      }
    });

    /* Persistent line under the tunnel control: a toast disappears, but the
       operator needs to know why the switch did not happen after it is gone. */
    const tunnelError = el('p', {
      cls: 'tunnel-error', attrs: { id: 'tunnelError', role: 'status' },
    });
    function paintError(message) {
      const text = message || '';
      setText(tunnelError, text);
      setAttr(tunnelError, 'hidden', text ? null : '');
    }

    const tunnelUrl = el('span', { cls: 'v truncate', attrs: { id: 'tunnelUrl' } });
    const copyUrl = el('button', {
      cls: 'btn', attrs: { type: 'button', title: t('stat.copy') }, dataset: { size: 'sm', variant: 'ghost' },
      text: '⧉',
    });
    copyUrl.addEventListener('click', () => {
      const url = store.get().tunnel && store.get().tunnel.url;
      copy(url || '', t('stat.tunnel'));
    });

    const tokenValue = el('span', {
      cls: 'v truncate', attrs: { id: 'tokenMasked' }, text: '••••••••••••',
    });
    const revealBtn = el('button', {
      cls: 'btn', attrs: { type: 'button' }, dataset: { size: 'sm', variant: 'ghost' },
      text: t('stat.reveal'),
    });
    revealBtn.addEventListener('click', () => {
      tokenRevealed = !tokenRevealed;
      paint();
    });
    const copyToken = el('button', {
      cls: 'btn', attrs: { type: 'button' }, dataset: { size: 'sm', variant: 'ghost' }, text: '⧉',
    });
    copyToken.addEventListener('click', () => copy(store.get().token, t('stat.token')));

    const workspace = el('span', { cls: 'v truncate', attrs: { id: 'workspaceRoot' } });
    const caps = el('span', { cls: 'v dim', attrs: { id: 'capabilityLine' } });

    const node = el('section', {
      cls: 'stats', attrs: { 'aria-label': t('overview.title') },
      children: [
        el('article', {
          cls: 'panel stat',
          children: [
            el('span', { cls: 'k', text: t('stat.tunnel') }),
            el('div', {
              cls: 'tunnel-row',
              children: [tunnelSelect, applyBtn, installBtn],
            }),
            el('div', { cls: 'row', children: [tunnelUrl, copyUrl] }),
            tunnelError,
          ],
        }),
        el('article', {
          cls: 'panel stat',
          children: [
            el('span', { cls: 'k', text: t('stat.token') }),
            tokenValue,
            el('div', { cls: 'row', children: [revealBtn, copyToken] }),
          ],
        }),
        el('article', {
          cls: 'panel stat',
          children: [
            el('span', { cls: 'k', text: t('stat.workspace') }),
            workspace,
            caps,
          ],
        }),
      ],
    });

    function paint() {
      const now = store.get();
      const tunnel = now.tunnel || {};
      if (!tunnelBound) {
        tunnelSelect.value = tunnel.mode || 'none';
        tunnelBound = true;
      } else if (document.activeElement !== tunnelSelect) {
        tunnelSelect.value = tunnel.mode || 'none';
      }
      setText(tunnelUrl, tunnel.url || t('stat.none'));
      paintError(tunnel.error || '');
      setAttr(tunnelUrl, 'title', tunnel.url || '');
      copyUrl.disabled = !tunnel.url;

      const token = now.token || '';
      setText(tokenValue, tokenRevealed && token ? token : '•'.repeat(Math.min(12, token.length || 8)));
      setText(revealBtn, tokenRevealed ? t('stat.hide') : t('stat.reveal'));

      const root = (now.platform && now.platform.workspace_root) || '—';
      setText(workspace, root);
      setAttr(workspace, 'title', root);

      const capsData = now.capabilities || {};
      // The install control is only useful while the binary is missing; once
      // it is there the tunnel switch is the thing to press.
      const missing = capsData.cloudflared === false;
      setAttr(installBtn, 'hidden', missing ? null : '');
      setAttr(installBtn, 'title', missing ? t('tunnel.installHint') : '');
      const mark = (value) => (value ? '✓' : '—');
      setText(caps, t('stat.capsLine', {
        tailscale: mark(capsData.tailscale),
        cloudflared: mark(capsData.cloudflared),
        bwrap: mark(capsData.bubblewrap),
      }));
    }
    paint();
    return { node, paint };
  }

  async function copy(value, label) {
    try {
      await navigator.clipboard.writeText(value || '');
      toast(t('toast.copied', { label }));
    } catch (_) {
      toast(t('toast.copyFailed'), 'error');
    }
  }

  /* ------------------------------------------------------------- compose */
  function mount(container) {
    const access = accessSection();
    const stats = statsSection();

    const notice = el('aside', {
      cls: 'notice', attrs: { role: 'note' },
      children: [
        el('b', { text: t('notice.public') }),
        el('span', { text: t('notice.publicHelp') }),
      ],
    });

    fill(container, [
      el('header', {
        cls: 'view-head',
        children: [
          el('div', {
            cls: 'titles',
            children: [
              el('h2', { text: t('overview.title') }),
              el('p', { text: t('overview.subtitle') }),
            ],
          }),
        ],
      }),
      access.node,
      stats.node,
      notice,
    ]);

    const paints = [access.paint, stats.paint];
    return { paints };
  }

  return { mount, id: 'overview' };
}
