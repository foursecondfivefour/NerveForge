/* DOM helpers.
 *
 * The old panel built markup by concatenating HTML strings and then relied on
 * `escapeHtml` being called everywhere, which is one missed call away from an
 * injection — and the queue rendered server data that way. Here elements are
 * created from a spec object: values become text nodes, never markup, so
 * escaping is structural instead of remembered.
 */

/**
 * Create an element.
 * @param {string} tag  e.g. "div", "button", "span"
 * @param {object} [spec]
 * @param {string} [spec.cls]     class attribute
 * @param {string} [spec.text]    text content (never parsed as HTML)
 * @param {string} [spec.html]    explicit markup, only for static trusted content
 * @param {object} [spec.attrs]   attributes and properties
 * @param {object} [spec.dataset] data-* values
 * @param {object} [spec.on]      event listeners, e.g. { click: fn }
 * @param {Array}  [spec.children]
 */
export function el(tag, spec = {}) {
  const node = document.createElement(tag);
  if (spec.cls) node.className = spec.cls;
  if (spec.text !== undefined) node.textContent = String(spec.text);
  if (spec.html !== undefined) node.innerHTML = spec.html;
  if (spec.attrs) {
    for (const [name, value] of Object.entries(spec.attrs)) {
      if (value === undefined || value === null || value === false) continue;
      if (name in node && typeof node[name] === 'boolean') {
        // A boolean property takes the attribute's meaning, not the string's
        // truthiness: `hidden: ''` set `node.hidden = ''` (false, so visible)
        // and `spellcheck: 'false'` set `node.spellcheck = 'false'` (true).
        node[name] = value === true || value === '' || value === name || value === 'true';
      } else if (name in node && typeof node[name] !== 'object') {
        node[name] = value;
      } else {
        node.setAttribute(name, value === true ? '' : String(value));
      }
    }
  }
  if (spec.dataset) {
    for (const [name, value] of Object.entries(spec.dataset)) {
      if (value !== undefined && value !== null) node.dataset[name] = String(value);
    }
  }
  if (spec.on) {
    for (const [event, handler] of Object.entries(spec.on)) node.addEventListener(event, handler);
  }
  for (const child of spec.children || []) {
    if (child === null || child === undefined || child === false) continue;
    node.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
  }
  return node;
}

/** Replace every child of `parent` with `nodes`. */
export function fill(parent, nodes) {
  parent.replaceChildren(...(nodes || []));
  return parent;
}

/** `document.getElementById`, kept short because it is used constantly. */
export const byId = (id) => document.getElementById(id);

/** Set text only when it changed — avoids layout thrash on the 6 s refresh. */
export function setText(node, value) {
  const text = value === undefined || value === null ? '' : String(value);
  if (node && node.textContent !== text) node.textContent = text;
}

/** Toggle an attribute only when needed. */
export function setAttr(node, name, value) {
  if (!node) return;
  const current = node.getAttribute(name);
  const next = value === undefined || value === null || value === false ? null : String(value);
  if (current !== next) {
    if (next === null) node.removeAttribute(name);
    else node.setAttribute(name, next);
  }
}

/** A labelled field: <label class="field"><span>..</span><control/></label>. */
export function field(label, control, cls = 'field') {
  return el('label', { cls, children: [el('span', { text: label }), control] });
}

/** Format epoch seconds as a local time string; usable in any locale. */
export function timeOf(seconds, withDate = false) {
  const date = new Date((Number(seconds) || 0) * 1000);
  if (Number.isNaN(date.getTime())) return '';
  const options = withDate
    ? { dateStyle: 'short', timeStyle: 'medium' }
    : { timeStyle: 'medium' };
  try {
    return date.toLocaleString(undefined, options);
  } catch (_) {
    return date.toISOString();
  }
}

/**
 * Whether a repaint is needed for `keys`.
 *
 * The shell passes the list of store keys that changed; `null` means "paint
 * everything" (first paint, navigation, language change). Views use this to
 * leave lists alone when only an unrelated poll landed — rebuilding a list
 * every five seconds steals keyboard focus and resets half-typed inputs.
 */
export function touches(changed, keys) {
  if (!changed) return true;
  return changed.some((key) => keys.includes(key));
}

/** Human-readable byte size: 0 B, 912 B, 4.2 KiB, 1.3 MiB. */
export function bytes(value) {
  const size = Number(value);
  if (!Number.isFinite(size) || size < 0) return '';
  if (size < 1024) return `${size} B`;
  const units = ['KiB', 'MiB', 'GiB', 'TiB'];
  let scaled = size;
  let unit = -1;
  do { scaled /= 1024; unit += 1; } while (scaled >= 1024 && unit < units.length - 1);
  return `${scaled >= 10 ? scaled.toFixed(0) : scaled.toFixed(1)} ${units[unit]}`;
}

/**
 * A link target that is safe to put in `href`: an absolute http(s) URL, or ''.
 *
 * Links in the MCP and skill lists come from public registries and GitHub,
 * which anyone can publish to; `javascript:` or `data:` must not become a
 * clickable link even though the CSP would also stop the script.
 */
export function safeUrl(value) {
  const text = String(value || '').trim();
  return /^https?:\/\/[^\s]+$/i.test(text) ? text : '';
}
