/* Panel entry point.
 *
 * This file only wires the modules together: it owns no state and no DOM
 * beyond the mount point. Everything else lives in ./ui/ so each concern can be
 * read on its own — the previous single file mixed transport, formatting, state
 * and rendering in 614 lines of top-level code.
 */
import { createStore } from './ui/core/store.js';
import { createI18n } from './ui/core/i18n.js';
import { mount } from './ui/shell.js';

const store = createStore();
const i18n = createI18n();

mount({ store, i18n });
