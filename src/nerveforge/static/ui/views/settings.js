/* Settings: appearance, language and the session.
 *
 * The old panel had no settings screen: theme was a single icon and the token
 * lived in the middle of the work area. Preferences here are stored in
 * localStorage and applied through one function so nothing drifts.
 */
import { el, fill, setText } from '../core/dom.js';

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

function segmented(options, value, onPick) {
  return el('div', {
    cls: 'segmented',
    attrs: { role: 'group' },
    children: options.map((option) => el('button', {
      attrs: { type: 'button', 'aria-pressed': option.id === value ? 'true' : 'false' },
      text: option.label,
      on: { click: () => onPick(option.id) },
    })),
  });
}

export function createSettings({ store, i18n, controller, toast, onPreferences }) {
  const t = (key, vars) => i18n.t(key, vars);
  let container;

  function setting(title, help, control) {
    return el('div', {
      cls: 'setting',
      children: [
        el('div', { cls: 'text', children: [el('b', { text: title }), el('small', { text: help })] }),
        el('div', { cls: 'control', children: [control] }),
      ],
    });
  }

  function paint() {
    const state = store.get();
    const prefs = { theme: state.theme, density: state.density, locale: state.locale };

    const tokenInput = el('input', {
      cls: 'input', attrs: { type: 'password', autocomplete: 'off', spellcheck: 'false',
        placeholder: t('settings.tokenPlaceholder'), 'aria-label': t('settings.tokenPlaceholder') },
    });
    const connect = el('button', {
      cls: 'btn', dataset: { size: 'sm', variant: 'primary' }, attrs: { type: 'button' },
      text: t('settings.connect'),
      on: {
        click: async () => {
          const value = tokenInput.value.trim();
          if (!value) { toast(t('toast.enterToken'), 'error'); return; }
          controller.setToken(value);
          await controller.refreshAll();
          toast(t('toast.connected'));
          tokenInput.value = '';
        },
      },
    });
    const forget = el('button', {
      cls: 'btn', dataset: { size: 'sm' }, attrs: { type: 'button' }, text: t('settings.forget'),
      on: { click: () => controller.forgetSession().catch((error) => toast(error.message, 'error')) },
    });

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
            setting(t('settings.theme'), t('settings.theme.help'), segmented(
              [{ id: 'dark', label: t('settings.dark') }, { id: 'light', label: t('settings.light') }],
              prefs.theme,
              (value) => onPreferences({ ...prefs, theme: value }),
            )),
            setting(t('settings.density'), t('settings.density.help'), segmented(
              [{ id: 'comfortable', label: t('settings.comfortable') },
                { id: 'compact', label: t('settings.compact') }],
              prefs.density,
              (value) => onPreferences({ ...prefs, density: value }),
            )),
            setting(t('settings.language'), t('settings.language.help'), segmented(
              [{ id: 'en', label: 'English' }, { id: 'ru', label: 'Русский' }],
              prefs.locale,
              (value) => onPreferences({ ...prefs, locale: value }),
            )),
            setting(t('settings.session'), t('settings.session.help'),
              el('div', { cls: 'control', children: [tokenInput, connect, forget] })),
          ],
        })],
      }),
      el('p', {
        cls: 'faint',
        attrs: { style: 'font-size:11px' },
        text: `${t('settings.version')}: ${state.version || '—'}`,
      }),
    ]);
  }

  function mount(node) {
    container = node;
    paint();
    return { paints: [paint] };
  }

  return { mount, id: 'settings' };
}
