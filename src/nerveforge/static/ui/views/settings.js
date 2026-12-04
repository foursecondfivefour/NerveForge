/* Settings: appearance, language and the session.
 *
 * The old panel had no settings screen: theme was a single icon and the token
 * lived in the middle of the work area. Preferences here are stored in
 * localStorage and applied through one function so nothing drifts.
 */
import { el, fill, setText, setAttr } from '../core/dom.js';

const KEYS = {
  theme: 'nerveForgeTheme',
  density: 'nerveForgeDensity',
  locale: 'nerveForgeLocale',
};

export function readPreferences() {
  const read = (key, fallback) => {
    try { return localStorage.getItem(key) || fallback; } catch (_) { return fallback; }
  };
  return {
    theme: read(KEYS.theme, 'dark') === 'light' ? 'light' : 'dark',
    density: read(KEYS.density, 'comfortable') === 'compact' ? 'compact' : 'comfortable',
    locale: read(KEYS.locale, 'en') === 'ru' ? 'ru' : 'en',
  };
}

export function savePreference(name, value) {
  try { localStorage.setItem(KEYS[name], value); } catch (_) { /* private mode */ }
}

export function applyPreferences(prefs) {
  document.documentElement.dataset.theme = prefs.theme;
  document.documentElement.dataset.density = prefs.density;
  document.documentElement.lang = prefs.locale;
}

function segmented(options, value, onPick, label) {
  const group = el('div', {
    cls: 'segmented',
    attrs: { role: 'group', 'aria-label': label },
    children: options.map((option) => el('button', {
      attrs: { type: 'button', 'aria-pressed': option.id === value ? 'true' : 'false' },
      dataset: { value: option.id },
      text: option.label,
      on: { click: () => onPick(option.id) },
    })),
  });
  return group;
}

function press(group, value) {
  for (const button of group.querySelectorAll('button')) {
    setAttr(button, 'aria-pressed', button.dataset.value === value ? 'true' : 'false');
  }
}

export function createSettings({ store, i18n, controller, toast, onPreferences }) {
  const t = (key, vars) => i18n.t(key, vars);
  let theme;
  let density;
  let language;
  let version;
  let sessionState;

  function setting(title, help, control) {
    return el('div', {
      cls: 'setting',
      children: [
        el('div', { cls: 'text', children: [el('b', { text: title }), el('small', { text: help })] }),
        el('div', { cls: 'control', children: [control] }),
      ],
    });
  }

  /* Built once. The old screen rebuilt itself on every store change — and the
   * request log changes every five seconds — so a token being pasted into the
   * field vanished before the operator could press Connect. */
  function mount(container) {
    const state = store.get();
    const tokenInput = el('input', {
      cls: 'input', attrs: { type: 'password', autocomplete: 'off', spellcheck: 'false',
        placeholder: t('settings.tokenPlaceholder'), 'aria-label': t('settings.tokenPlaceholder') },
    });
    const connect = el('button', {
      cls: 'btn', dataset: { size: 'sm', variant: 'primary' }, attrs: { type: 'button' },
      text: t('settings.connect'),
    });
    async function submit() {
      const value = tokenInput.value.trim();
      if (!value) { toast(t('toast.enterToken'), 'error'); tokenInput.focus(); return; }
      connect.disabled = true;
      controller.setToken(value);
      const ok = await controller.refreshAll();
      connect.disabled = false;
      if (ok) {
        toast(t('toast.connected'));
        tokenInput.value = '';
      } else {
        toast(store.get().connectionError || t('status.offline'), 'error');
      }
    }
    connect.addEventListener('click', submit);
    tokenInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') { event.preventDefault(); submit(); }
    });
    const forget = el('button', {
      cls: 'btn', dataset: { size: 'sm' }, attrs: { type: 'button' }, text: t('settings.forget'),
      on: {
        click: () => {
          if (!window.confirm(t('settings.forgetConfirm'))) return;
          controller.forgetSession().catch((error) => toast(error.message, 'error'));
        },
      },
    });

    theme = segmented(
      [{ id: 'dark', label: t('settings.dark') }, { id: 'light', label: t('settings.light') }],
      state.theme, (value) => onPreferences({ theme: value }), t('settings.theme'),
    );
    density = segmented(
      [{ id: 'comfortable', label: t('settings.comfortable') }, { id: 'compact', label: t('settings.compact') }],
      state.density, (value) => onPreferences({ density: value }), t('settings.density'),
    );
    language = segmented(
      [{ id: 'en', label: 'English' }, { id: 'ru', label: 'Русский' }],
      state.locale, (value) => onPreferences({ locale: value }), t('settings.language'),
    );
    sessionState = el('small', { cls: 'session-state' });
    version = el('p', { cls: 'faint version-line' });

    fill(container, [
      el('header', {
        cls: 'view-head',
        children: [
          el('div', {
            cls: 'titles',
            children: [el('h2', { text: t('settings.title') }), el('p', { text: t('settings.subtitle') })],
          }),
        ],
      }),
      el('section', {
        cls: 'panel',
        children: [el('div', {
          cls: 'panel-body settings',
          children: [
            setting(t('settings.theme'), t('settings.theme.help'), theme),
            setting(t('settings.density'), t('settings.density.help'), density),
            setting(t('settings.language'), t('settings.language.help'), language),
            el('div', {
              cls: 'setting session',
              children: [
                el('div', { cls: 'text', children: [
                  el('b', { text: t('settings.session') }),
                  el('small', { text: t('settings.session.help') }),
                  sessionState,
                ] }),
                el('div', { cls: 'control', children: [tokenInput, connect, forget] }),
              ],
            }),
          ],
        })],
      }),
      version,
    ]);
    paint();
    return { paints: [paint] };
  }

  function paint(state = store.get()) {
    press(theme, state.theme);
    press(density, state.density);
    press(language, state.locale);
    setText(sessionState, state.token
      ? (state.connected ? t('settings.sessionOk') : t('settings.sessionBad'))
      : t('settings.sessionNone'));
    setAttr(sessionState, 'data-state', state.token && state.connected ? 'ok' : 'warn');
    setText(version, `${t('settings.version')}: ${state.version || '—'}`);
  }

  return { mount, id: 'settings' };
}
