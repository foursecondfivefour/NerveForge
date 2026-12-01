**English** · [Русский](ru/PANEL.md)

# Panel architecture

The panel is a static ES-module application served from `static/`. No build
step, no bundler, no third-party code: the browser loads `/static/app.js` as a
module and that module imports the rest. Everything is same-origin, which is
what the content security policy allows.

## Layout of the source

| Path | Lines | Responsibility |
|---|---|---|
| `static/index.html` | ~33 | Document skeleton: stylesheets, the module entry point, a boot placeholder and a `noscript` fallback. |
| `static/app.js` | ~15 | Entry point. Creates the store and the i18n catalogue, then hands both to the shell. Owns nothing else. |
| `static/ui/shell.js` | ~307 | Application frame: the rail, the top bar, the router and the paint loop. |
| `static/ui/core/store.js` | ~73 | One observable state object, changed only through `update()`. |
| `static/ui/core/i18n.js` | ~331 | Russian and English strings, plus `t()` interpolation and a `missing()` audit used by tests. |
| `static/ui/core/dom.js` | ~95 | `el()` element builder, `fill()`, `setText()`, `setAttr()`. Values become text nodes. |
| `static/ui/core/api.js` | ~84 | The only `fetch` call site: bearer token, error mapping, loopback admin calls, token bootstrap. |
| `static/ui/core/controller.js` | ~291 | Every server interaction and the polling loops. Views call this, never the API. |
| `static/ui/views/*.js` | \~1 100 total | One file per screen: overview, console, files, queue, logs, settings. |
| `static/ui/tokens.css` | ~143 | Every colour, size, radius and duration. The only file with colour literals. |
| `static/ui/base.css` | ~208 | Reset, typography and the primitive components (`.btn`, `.input`, `.field`, `.pill`, `.switch`, `.empty`). |
| `static/ui/layout.css` | ~139 | The application shell: rail, top bar, work area, responsive rules. |
| `static/ui/views.css` | ~254 | Per-screen styling built on the primitives. |

## Data flow

```
user event ──▶ view handler ──▶ controller ──▶ api ──▶ server
                                    │
                                    ▼
                                 store.update()
                                    │
                                    ▼
                     shell renders the active view's paint()
```

There is exactly one path from an interaction to the screen. A view never
mutates the DOM of another view and never calls `fetch`; the controller never
touches the DOM. That is what makes a screen readable on its own.

### Why a store instead of direct DOM painting

The previous panel kept a dozen module-level `let` variables and patched the
DOM from wherever the data arrived, so the same value could be written from two
places and a refresh could overwrite a half-finished edit. A single state object
with explicit updates removes that class of bug and makes the six-second refresh
harmless: it can only write values that actually changed.

## Operations that the tunnel process owns

The bridge and the tunnel client are separate processes. The client owns the
provider, so the panel cannot switch a tunnel by itself: it queues a request,
the client applies it, and the client writes the outcome back. Two consequences
are visible in the UI, and both exist because the opposite looked like a bug:

- **The reason travels with the state.** `GET /api/quick` → `tunnel.error`
  carries the message the client recorded for the last failed switch. The
  overview renders it as a persistent line under the control, so it survives the
  toast disappearing. Before this, the reason only reached `tunnel-error.json`
  on disk, which nothing read: choosing Cloudflare or Tailscale waited out the
  timeout and then reported nothing at all.
- **A missing provider is refused immediately.** `POST /api/tunnel/config`
  answers `409` when the selected binary is not on `PATH`, using the same lookup
  the providers use. The panel also checks `capabilities` before sending, so the
  common case does not even leave the browser. Both paths name the missing
  program; neither leaves a request behind for a later start to trip over.

The passphrase for full access is *not* a client secret: the server sends it in
`/api/quick` and the terminal prints it in the startup banner. The overview shows
it in a dedicated row with a reveal toggle. It was previously rendered into the
`placeholder` of a password field, where it was invisible — which read as "the
panel has no phrase".

## How the panel gets its token

The token is issued by the loopback listener, never by the public port, and the
panel must obtain it before it can show anything. That creates one ordering
problem worth knowing about when changing transport code:

1. `GET /api/admin-hint` (public) returns the listener address. It discloses a
   port on the same host — which the docs already print — and nothing else.
2. The panel calls `/bootstrap` on that address. The listener allows its caller
   through CORS *and* through `connect-src`, both restricted to the panel origin.
3. Only then can `/api/quick` answer, and it repeats the address as
   `local_admin_url`, which becomes authoritative.

Before step 1 existed, the address could only come from `/api/quick`, which
needs the token: a browser with empty storage got a 404 on the same origin and
then `401 unauthorized` on every call. That is why a wrong-looking passphrase
was in fact a missing token.

Arming full access prefers the loopback listener, because that is where the
passphrase is checked, and falls back to the same-origin route when the listener
is unreachable. A 401 is never retried elsewhere: it means the token is wrong,
and hiding that would be worse than showing it.

## Security properties

- **Rendering is structural.** `el()` assigns text through `textContent`. No
  view builds markup from strings, so a request path or a command from the
  approval queue cannot become HTML. A test fails on `innerHTML` with any
  interpolation.
- **One network entry point.** `core/api.js` is the only place with a `fetch`
  call, and a test asserts that. Requests carry the bearer token; the loopback
  admin listener additionally gets an `Origin` header from the browser and the
  same token, so another process on the machine cannot drive it.
- **No dynamic code.** No `eval`, no `new Function`, no string timers — required
  by the CSP (`script-src 'self'`) and checked by tests across every module.
- **No inline styles.** The CSP has no `style-src 'unsafe-inline'`, so classes
  are the only styling mechanism, including for the boot placeholder.
- **Assets stay inside `static/`.** The server resolves `/static/*` and
  `/assets/*` through one containment helper and serves only known web
  extensions; traversal, absolute paths and escaping symlinks are rejected.

## Adding a screen

1. Create `static/ui/views/<name>.js` exporting `create<Name>({ store, i18n, controller, toast })`
   with a `mount(container)` that returns `{ paints: [...] }`.
2. Add both languages to `static/ui/core/i18n.js` — `nav.<name>`, a title and a
   subtitle at minimum.
3. Register the route in `ROUTES` inside `static/ui/shell.js`. The rail entry,
   the hash route and the document title follow automatically.

## Languages

English is canonical, matching the documentation. The panel defaults to English
and remembers the operator's choice in `localStorage`. Every string lives in
`i18n.js`; a test fails when a locale misses a key, and another asserts that
Russian actually rendered as Russian rather than falling back.

## Design tokens

`tokens.css` defines a dark and a light block. Only colours are restated in the
light block — geometry and type are shared — and a test enforces that the two
colour sets are identical. A component that needs a new shade adds a semantic
token there rather than a literal in `views.css`.

Density is a second axis: `data-density="compact"` shrinks the spacing scale,
so the same layout fits more rows without a separate compact stylesheet.
