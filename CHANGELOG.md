# Changelog

**English** · [Русский](docs/ru/CHANGELOG.md)

## 8.12.1

A review of the web panel. Two of its eight screens were blank and nobody could
tell from the server side: every route answered, the modules loaded, and the
failures were all in how the panel put itself together.

### What was broken

| Screen | Symptom | Cause |
|---|---|---|
| Skills | empty page | `mount()` ignored the section it was given and appended nothing |
| MCP | only the registry search | presets, sessions and the tool box were built but never attached |
| Rail | `nav.skills`, `nav.mcp` | the two labels were missing from both languages |
| Every load | five `401` toasts | Skills and MCP fetched their data at boot, before the token existed |
| Settings | a pasted token vanished | the screen rebuilt itself on every store change, and the request log changes every five seconds |
| Status pill | a bad token read as "No connection" | the pill compared the message to `unauthorized`, but the transport had already rewritten it into a sentence |
| Full access | the passphrase in clear text | it was the placeholder of the password field, and browsers draw placeholders unmasked |
| Arming | `ReferenceError` | the admin URL getter fell back to an undeclared constant |
| Tunnel | the failure reason disappeared | the next poll wiped the error line that was meant to outlast the toast |
| Overview | "Download cloudflared" always shown | `.btn { display: inline-flex }` beat the `hidden` attribute |
| Language switch | other screens kept the old language | only the visible view was rebuilt; the rail groups were never re-translated |
| Theme button | switched the language back | it spread the preferences read at boot instead of the current ones |
| Files, Skills | spacers did nothing | `style="flex:1"` — the CSP is `style-src 'self'`, so inline styles are dropped |
| MCP | Remove never appeared; registry adds never listed | it checked `preset.configured`, a field presets do not have |

### What changed for the operator

- **Views load when opened.** A view now has `onShow`, which the shell calls once
  the session is ready. A view that is never opened makes no requests.
- **Lists repaint only for their own data.** Paint functions get the changed store
  keys. A background poll no longer rebuilds cards and resets "Connecting…" or
  "Checking…" buttons that are still waiting.
- **MCP lists what is stored.** Servers added from the registry or by hand get a
  card next to the presets. Every stored server has **Remove** and **Roll back**.
  The removal toast has an **Undo** button that calls the rollback route.
  Choosing a tool fills the argument box with a skeleton built from its schema;
  Ctrl+Enter calls it.
- **Terminal:** ↑/↓ history, **Clear** (Ctrl+L), the timeout field now allows up
  to 3600 s like the server, and failures are marked in red instead of a "done"
  toast on every command.
- **Files:** Ctrl+S saves, Tab inserts a tab, sizes read as KiB/MiB, and the
  sandbox switch follows the real state (arming full access unlocks the
  workspace too). The browser asks before a reload throws away unsaved edits.
- **Full access** is visible from every screen as a pill in the top bar. The
  idle countdown, which used to read a key nothing wrote, now shows real
  numbers. Enter arms. Passphrase rotation folds away under the arm form.
- **Toasts** can be closed, errors stay longer, and no more than five are shown.
- **Settings** says whether the stored token is accepted, and asks before it is
  forgotten.
- Copy buttons work over plain `http` on a LAN address, where the Clipboard API
  does not exist.

### Guarded by tests

`tests/test_static_panel.py::PanelReviewRegressionTests` pins each bug in a form
that does not need a browser: every route has a label in both languages; every
view fills the section it is given; no view calls the server while mounting; no
inline `style` attributes; every `var(--…)` in the stylesheets is defined;
`[hidden]` wins over component display rules; the passphrase is never a
placeholder; Settings does not rebuild itself while painting.

### Codebase review

The rest of the tree was read in ten stages; each fix below has a regression
test in `tests/test_review_*.py`.

- **Paths under a symlinked directory were all refused** (`core/safe_path`).
  The symlink walk climbed from the target to the *resolved* root, which a path
  built from the unresolved root never reaches, so it went on to `/` and failed
  on the first symlinked ancestor. On macOS (`/tmp`), Termux (`/sdcard`) and in
  bind-mounted containers that was every file request in the workspace. The walk
  now stops at the root; symlinks inside it are still refused.
- **`.gitignore`, `.editorconfig` and `*.env.example` could not be uploaded**
  (`core/upload`) although they were on the text allowlist: `Path.suffix` has no
  suffix for a dotfile and only `.example` for `prod.env.example`. Those entries
  now match as names and compound suffixes; nothing outside the list does.

- **A non-public GET route was served without the token** unless its path
  happened to be in a separate prefix list in `http/app.py`. Every route
  registered today was covered, so nothing leaked, but the next one would have.
  GET auth now follows the route's own `public` flag, like POST and DELETE.
- **The router's exact pass also matched prefixes** of routes that carry both
  (the panel), ahead of every pattern route. Each pass now asks only its kind.
- **`/api/workspace/*` was registered twice**, by two modules.
- **"Is this the local panel" accepted look-alike hosts**: the Host check was
  `startswith("localhost")`, so `localhost.example.com` through a tunnel passed.
  It is now an exact comparison of the host part (port and IPv6 brackets
  stripped), in one place instead of two copies.
- **A `.json` file could not be uploaded to `/api/public/scripts`** with its
  natural `Content-Type`: it was parsed as the legacy JSON document. A JSON body
  sent to `/media`, `/docs` or `/archive` was written as a text file into the
  workspace root. The legacy form is now used only on its own two paths and only
  when no file name is given.
- **`/api/mcp/docs/call` did not validate `timeout`**: a string was a 500, and
  `-1` or `1e9` reached the session. Both MCP call routes share one 1–600 s rule.
- **An exception outside the route table** (the loopback admin listener) closed
  the connection with no status; it is now a JSON 500, logged to stderr.

- **Disarming could be refused** (`services/full_access`): `{"armed": false}`
  with an invalid `duration_seconds` was validated like arming and answered 400,
  leaving full access armed. The stop switch now ignores the duration.
- **A non-string `confirmation`** reached `.strip()` and came back as a 500 (or
  a dropped connection from the loopback listener); it is a 400 now. The phrase
  comparison for arming is constant-time, like the one for rotation already was.
- **The passphrase file was briefly world-readable** (`services/phrase`): the
  temporary file was created with the umask (usually 0644) and `chmod`-ed after
  the write. It is created 0600.
- **Workspace jobs failed under full access** (`services/workspace`): the door
  let a run in when full access was armed, but the job checked YOLO alone and
  ended every time with "YOLO was switched off". Both now apply the same rule.
- **A refused executor submit wedged the approval queue** (`services/approval`):
  the request stayed `executing`, owned the queue, and every later command got
  "another command is pending" until a restart. It is put back to `pending` and
  the answer is a 409.

- **The root helper could not run at all** (`admin_helper`). The installer
  copies it alone to `/usr/local/lib/nerveforge/`, and it imported
  `.core.atomic` and friends: as a script, a relative import fails before
  `main()`. It is self-contained again, deliberately — importing `nerveforge` by
  name would make root execute whatever package the Python path finds, usually
  one the user can write. A test keeps the repeated constants in step.
- **…and the bridge could not talk to it either** (`config_manager`): the JSON
  request was passed as bytes to a text-mode pipe, which fails inside
  `subprocess` before the child starts. Together these made every system unit
  edit, `daemon-reload` and system `restart` fail. The old tests mocked
  `subprocess.run` with answers of the wrong type, which is how both survived;
  the new ones go through a real child process.
- **Root-only files could not be read** (`config_manager.read_config`): the
  `sudo -n cat` branch added bytes to a str and called `.encode()` on bytes.
- **System autostart entries were approved and then refused**: the panel queues
  `.desktop` edits in `/etc/xdg/autostart`, and the helper applied the unit
  extension list to both roots. Each root now has its own list.
- **Reports on hosts without systemd** (`hardware_report`, `service_status`):
  one missing binary (`lscpu` on macOS, `systemctl` in Termux or a container)
  raised out of the whole report as a 500. Each probe now reports its own error.
- **The JSON drop box had the same dotfile blind spot** as `core/upload` and
  now uses the same matcher.

- **Limits set from the panel did not reach the full-access runner**
  (`uzhas_manager`): its output and command ceilings were module globals that
  only `bridge.set_limits` updated, and `POST /api/limits` does not call it.
  Output stayed cut at 50 MiB, and a command above 40 MiB was accepted by the
  service and refused by the runner. The service now passes its current limits
  on every run.
- **`max_body` was never enforced**: settable, shown in the panel, and unread —
  every JSON body was checked against a fixed 64 MiB. Lowering it now works.
- **The bearer token was briefly world-readable** when minted (`write_text`,
  then `chmod`). Token and passphrase share `paths.write_secret`, which creates
  the file 0600 and renames it into place.
- **A malformed `config-monitor.json` kept the bridge from starting**: the
  monitor is built on import, and a file that parsed as a list raised
  `AttributeError`. A bad file is now a lost baseline.
- `platform_support._dedupe_wsl` compared an item with itself; it now checks for
  `wsl` as its docstring says (no change in which shells are offered).

- **The MCP server's workspace and command tools never worked in the receiver**
  (`/api/mcp/server/call`): `Toolbox` called `list_dir`/`read_file`/`write_file`
  and `run`, which the real services do not have — only the test fakes did. They
  now go through `WorkspaceService.handle` (with its YOLO gate and rate limit)
  and `FullAccessService.queue`; `run_command` waits for the job and returns its
  output, as its description says. The fakes now model the real API.
- **Any web page could call the local `--serve --http` MCP server**: only `Host`
  was checked, so a cross-site `text/plain` POST (no preflight) reached
  `tools/call`. `Origin` is now checked as the spec requires, non-JSON bodies
  get 415, and an IPv6 `Host: [::1]` is parsed correctly. `--http HOST:0`
  announces the port it actually bound.
- **A configured server's `env` and `cwd` were ignored**: stored and validated,
  but never passed to the process, so a server needing an API key started
  without it. `env` is added to the inherited environment.
- `servers.json` and its `.prev.json` backups (which hold headers and env) are
  written 0600 via `paths.write_secret`, and concurrent edits from the panel no
  longer overwrite each other. The MCP audit log now redacts secrets inside
  lists too.

- **Downloaded skills were shown as their one-line summary**: `skill_path`
  looked only inside the package, so `read_skill`, the panel and the exported
  document never read the `SKILL.md` that was fetched and installed.
- **Tools installed by the panel could still show "missing"**: the installer
  names the file after the archive member and adds `.exe` on Windows, but
  `find_binary` only looked for bare command names (radare2, yara, and every
  download on Windows).
- **Archive installs failed with `/tmp` on tmpfs**: the binary was staged in the
  system temp dir and moved with `os.replace`, which cannot cross filesystems.
  Staging now happens next to the target.
- Skill updates compare the exact bytes, so a CRLF skill is no longer reported
  as changed on every check; a failed write during an update (disk full) now
  restores the previous file; `remove` refuses names that are not skill names.

- **Every tunnel switch from the panel was reported as a failure**:
  `poll_requests` unpacked the URL returned by `TunnelManager.start` as a
  `(mode, url)` pair (the test mocked a tuple), so the switch happened but
  raised `TypeError`/`ValueError` and the status line was never printed.
- **The tool catalogue offered downloads that could not work**: radare2 on
  Linux/macOS fell back to the Windows zip and installed `radare2.exe`; the adb
  template matched no published asset, so the download always failed (it now
  targets the project's static Android builds).
- `.tar.xz`, `.tar.bz2` and bare `.tar` assets are unpacked (only gzip was);
  the cloudflared archive is staged next to its target, like the tool installer.
- `tunnel.json` is written atomically and 0600 (the bridge reads it mid-write;
  it holds the public URL); a status, error or request file that parses but has
  the wrong shape no longer turns `GET /api/tunnel` into a 500.

- **The `nerveforge` command the installer put on PATH never ran on Windows**:
  it was a batch file named `nerveforge.exe` ("not a valid Win32
  application"). It is now `nerveforge.cmd`, and `uninstall` also removes the
  Python file the shim runs.
- **`setup_windows.ps1` died with a stack trace on a machine without Python**:
  the Microsoft Store alias writes to stderr, which `$ErrorActionPreference =
  'Stop'` turns into a terminating error in Windows PowerShell 5.1, so the
  friendly "install Python" message never appeared. The probe now tolerates it.

- **A container lost its token and history on every recreate**:
  `NERVEFORGE_DATA_DIR` was set by the Dockerfile, compose and Ansible and read
  by nothing, so the token, passphrase and audit logs stayed in the home
  directory outside the `/data` volume that the docs say holds them. `paths` now
  honours `NERVEFORGE_DATA_DIR` and a new `NERVEFORGE_CONFIG_DIR`; the image
  keeps both on `/data`. The Ansible role points them at the locations an
  existing install already uses, so an upgrade keeps its token.
- **Choosing a tunnel in the Ansible role failed**: the cloudflared task used
  three variables nothing defined. They now have defaults, with the SHA-256 sums
  Cloudflare publishes. The default `nf_version` named a tag that does not exist
  (`8.9.0`; tags are `v`-prefixed), and the health check was skipped for the
  default local-only setting.
- The image verifies the cloudflared binary it downloads; the compose file no
  longer replaces the image's `ok: true` healthcheck with a bare status check;
  `--build-arg NERVEFORGE_UID` works (the ARG was spelled `NERVEForge_UID`). CI
  now parses `setup_windows.ps1` with both PowerShell editions.

- **Review follow-up — runtime.** A command whose background child left the
  process group (`setsid`, `nohup … &`) no longer turns a timeout or a disarm
  into "could not run the command" with the output lost. `ensure_admin` probes
  the root helper itself (new `ping` action) instead of `sudo -n /usr/bin/true`,
  so a sudoers rule for the helper alone works. Windows listeners use
  `SO_EXCLUSIVEADDRUSE` instead of `SO_REUSEADDR`, which let a second process
  share 8766. `NERVEFORGE_PORT` is honoured and a bad port is a clear message,
  not an import-time traceback. The token, the passphrase, `config-monitor.json`
  and the tunnel request/error files are written through unique 0600 temp files
  (concurrent writers used to collide on one fixed `.tmp`); the upload budget
  follows its module setting like the other limits.

- **Review follow-up — MCP.** `--serve --http` refused every standard
  2025-06-18 / 2025-11-25 client with `400 HeaderMismatch`: those revisions
  require the `MCP-Protocol-Version` header and have no `_meta` to match it, so
  only the modern revision is now held to that check (this project's own legacy
  client failed against its own server). A stdio server's `stderr_tail` kept
  the first 200 lines and never showed the error that came later; it is now the
  newest 200, appended under the lock. An error result with an image is
  reported as truncated; the stdio server reads bytes and writes UTF-8, so a
  non-UTF-8 line or a cp1252 console no longer ends it.

- **Review follow-up — tools and skills.** The panel's jadx install copied only
  the `bin/jadx` launcher out of the zip, without `lib/*.jar`, so it could never
  start (on Windows it installed the POSIX script). Tools that are a launcher
  plus files (jadx everywhere, radare2 on Windows with its DLLs) are now
  unpacked whole into `tools/<id>/` — regular files only, `..`, absolute names
  and links refused, 1 GiB cap — and a reinstall swaps the folder. A pip tool
  installs without `--user` inside a virtualenv (where pip refuses it: the
  Ansible deployment), reports the real site directory and is visible without a
  restart. Skill files are written through unique temp names, `SOURCE` too and
  0600, and `remove` clears the temp files a failed write left behind.

- **Review follow-up — downloader and installer.** Every download failure said
  "cloudflared", including a jadx checksum error; messages now name the
  repository. `services.system` no longer imports from `http.routes`
  (`public_kinds` lives in `core.upload`), and `limit_human` no longer prints
  "0 GiB" for a limit under a gibibyte. The installer's start step works from a
  checkout without `run.py` (it now puts `src` on `PYTHONPATH`); running as
  administrator is a warning without a misleading `"fatal": true` in the JSON
  report; the tunnel step reports the installed version; one `make_executable`
  that keeps the file's mode.

- **Review follow-up — container.** The compose file published
  `127.0.0.1:8767:8767`, but the bridge binds the bootstrap listener to the
  container's own loopback, which no port mapping reaches, and the Dockerfile
  promised a panel proxy that does not exist. The mapping is gone and the
  Dockerfile, compose file and DEPLOY guide say how to get the token in a
  container (the banner in `docker compose logs`, or `/data/config/token`, pasted
  in Settings). The loopback bind stays: the `Origin` check stops browsers, not
  other containers on the network.

- **Review follow-up — Windows.** Concurrent writers of the token or the
  config-monitor state could crash on Windows: `MoveFileEx` answers "access
  denied" while another writer is replacing the same file, where POSIX `rename`
  simply wins. `core.atomic.replace` retries that short window on Windows only,
  and secret, atomic and workspace writes use it. Three older tests assumed
  POSIX (`SO_REUSEADDR` on the bridge socket, jadx's single-file launcher) and
  are now platform-aware.

- **Review follow-up — release tag and asset fallback.** `nf_version`, the tag
  Ansible's source mode clones, stayed at `v8.12.0` after the bump to 8.12.1
  because `scripts/bump_version.py` neither bumped nor checked it; it now does
  both for the role defaults, the inventory example and DEPLOY.md (a `v8.12.1`
  release tag must exist before a source-mode deploy of this version). The
  tool-download fallback compared only the project name and the last
  extension, so `radare2-…-macos-x86_64.tar.gz` could stand in for the wanted
  Android tarball; it now requires the platform words and the full extension to
  agree and ignores only the version.

- **Web panel review — backend.** The panel page carried `connect-src 'self'`,
  and a browser enforces the *page's* policy, so every call to the loopback
  admin listener (token bootstrap, passphrase, YOLO, full-access window) was
  refused before it was sent; a page served to a loopback client now lists
  `http://127.0.0.1:8767` and `http://localhost:8767`, a page served through a
  tunnel keeps the strict policy. A failed tunnel switch left its notice for ten
  minutes, so it showed under a working tunnel and a retry failed on its first
  poll with the old message; a new request and a successful switch now clear
  it. With `--keep-funnel` a request to stop was dropped silently and the panel
  waited out its timeout; the refusal is now reported. In the MCP catalog a
  non-numeric star count broke the whole search and a `javascript:` repository
  became a link; both are now neutralised.

- **Web panel review — frontend.** "Forget token" dropped the token before
  disarming, so full access and YOLO stayed on; they are now turned off first.
  `unlocked` stuck after the window expired; it now follows the server (armed
  or YOLO). A save left the editor's reference copy at the old text. Boolean
  attributes went through `el()` as strings (`spellcheck: 'false'` turned it
  on). The passphrase was compared stricter than the server does, a saved token
  skipped the bootstrap so a rotated token or the phrase never arrived, and a
  `localStorage` that throws stopped the boot. Each poll repainted every view
  even when nothing changed. Registry links go through `safeUrl`, the console
  keeps at most 2000 output blocks, deleting a downloaded skill asks first, the
  sandbox run button can no longer be re-enabled mid-run by a poll, and the
  store declares every key the views read. Logic tests run the real modules in
  node (`tests/panel_harness.mjs`).

- **MCP store review.** The mutation gate missed the common write verbs
  (`update_issue`, `edit_file`, `move_file`, `merge_pull_request`,
  `push_files`, `add-…`), so they ran without the operator's confirmation; the
  list now covers them. Offline, every read of `/api/mcp` retried the
  always-on documentation server and paid a full connect timeout; a failure is
  now left alone for 60 s (an explicit connect still tries). One slow launch
  held the service lock, so the MCP screen and every other connect hung behind
  it; launches are now serialised per server. A catalogue placeholder
  (`TOKEN=""`) overrode the token exported in the shell. Adding a catalogue
  entry twice replaced it and the values typed into it since (now a 409, and
  the panel shows it as added). Deleting a preset that was only connected
  stopped it and then answered 404. A package preset could not be stored
  through `POST /api/mcp/config`, and a blocked package hid a usable remote of
  the same registry entry. In the panel, a disabled or unreachable server's
  409 was offered as "this tool changes state — run anyway?", delete and
  rollback left the dead session's tools open, and a schema property that is
  not an object broke the argument skeleton.

- **Skills store review.** A downloaded skill with the name of a shipped one
  was written, reported as installed, never shown and could not be removed; it
  is now refused, the finder says why, and a leftover folder is marked and
  removable. A reinstall from the finder replaced a hand-edited `SKILL.md`
  with no copy; the old file is kept as `SKILL.md.bak`. In the panel the
  finder kept offering "Install" after an install, and a removal left its
  check result, the open document and "Reinstall" behind.

- **Refused uploads on Windows.** A public upload refused by its name or size
  was answered before its body was read, and Windows turns a close with unread
  data into a reset: the client saw "connection reset" instead of the 400 and
  its reason (and the Windows CI job failed on it intermittently). A body of up
  to 64 KiB is now read before the refusal; a large declared body still is not.

- **MCP store search.** The registry matches a substring of the server *name*
  only, and names look like `io.github.<owner>/<repo>`: a search for "github"
  matched nearly every entry, two words matched nothing, descriptions were
  never looked at, and the panel listed the first twenty alphabetically
  because the ranking had no notion of relevance. `catalog.find` now asks for
  each subject word separately (as written and as the start of the short name,
  following a second page for broad words), merges the answers and ranks them
  by where the words occur — short name, title, owner, description — with a
  hit in the hosting prefix counting for nothing. Stop words ("mcp server
  for…") are dropped, common Russian subjects are translated ("файлы" →
  filesystem), off-topic entries are left out instead of padding the list,
  and one failed request no longer empties the answer.

## 8.12.0

Installing an MCP server was a single write, and everything after it was missing.
Updating replaced the entry wholesale: `created_at` reset and the catalogue
`preset` disappeared, so a server added in September looked new every time it was
touched and the line back to the catalogue it came from was gone. Deleting was
final — the config entry, the running session, no copy — which is the wrong
default for a file that can only be fixed by hand. And a broken entry announced
itself as a child process that printed nothing and died.

### The lifecycle now holds together

| Operation | Before | Now |
|---|---|---|
| Install | `POST /api/mcp/config` | unchanged |
| Update | upsert, identity lost | `POST /api/mcp/update`: keeps `created_at` and `preset`, reports `changed`, closes the old session |
| Undo | — | `POST /api/mcp/rollback`: restores the version saved before the last update or delete |
| Delete | entry gone, no copy | stops the process first, then saves `<id>.prev.json`, then deletes |
| Why won't it start | a child that dies silently | `GET /api/mcp/health`: per server, a code and a fix |

The health check looks at the config and at `PATH`, never at the network, so the
panel can call it on mount and show "Node.js is not on PATH" next to the row that
needs it rather than after a failed connect.

### Clean means clean

- Deleting the last server deletes `servers.json`; `load()` already treats a
  missing file as "no servers", so nothing is lost and an uninstall leaves the
  install as it was found.
- Backups are one file per server (`<id>.prev.json`), not a growing directory:
  repeated updates do not pile up.
- Backups are `0600` and written with a name derived from the id, which is
  sanitised — `../../escape` cannot write outside the config directory.
- The CI job runs install → update → rollback → delete four times and fails if
  the install ends up with a file it did not start with.

### DELETE did not exist

A live request to `DELETE /api/mcp/delete` was answered with
`BaseHTTPRequestHandler`'s HTML 501: the route was in the table, it was in the
generated API reference, and `BaseJsonHandler` had no `do_DELETE` at all. Every
documented way to remove a server from outside the panel returned an HTML error
page. All three are fixed and there is a test named after the failure, because
this is the kind of breakage that a route table cannot show.

Two bugs surfaced while writing those checks: `probe()` reported an empty
`command` for every pip-installed preset, so the panel could not say how Serena
starts and the health check called a working preset "no command"; and removing
the last server left an empty `servers.json` behind for good.

## 8.11.0

The passphrase was a constant of the build. Every installation shared it, the
repository published it, and 8.9.0 had to fight the public endpoint that handed
it out. Moving it out of the public answer fixed the leak without fixing the
shape of the problem: a value nobody chose and everybody knows is a ritual, not a
second step.

### It belongs to the installation now

| | Before | Now |
|---|---|---|
| Where it comes from | `"yesiknow"`, in the source | generated on first run, or chosen by the operator |
| Where it lives | three copies in three files | `<config>/phrase`, mode 0600, next to the token |
| How it changes | rebuild | `POST /api/full-access/passphrase`, or the panel |
| Who can change it | — | the bearer token **and** the current value |

The route needs both on purpose. The token is the value a plugin, a log line or a
screenshot leaks; rotating the second credential is exactly the action a leaked
token must not authorise by itself. A successful change disarms full access and
the old value stops working immediately.

Three details that are there for a reason:

- **Generated from a word list**, three words and a number, because the operator
  reads it off a terminal and retypes it on a phone.
- **Written through a temporary file.** A crash mid-write leaves the previous
  value readable; an empty `phrase` file would lock the operator out of their own
  machine.
- **`yesiknow` is accepted once and refused forever.** Accepted so an upgrade
  does not lock anyone out of a server they already run; refused as a *new* value
  because re-adopting it would recreate the 8.9.0 problem in one keystroke.

### The error message stopped repeating the value

`set_armed` used to answer a mismatch with `Для полного доступа нужно ввести
точно: <the phrase>` — which put the passphrase in a response body, a log line
and a screenshot. It now says where to find it and nothing more.

## 8.10.0

The container probe asked whether the process answered, not whether it was
useful. `GET /api/health` returned `{"ok": true}` for a bridge whose panel
directory was missing — the exact failure 8.9.0 fixed — so a container could sit
there reporting healthy while the operator saw an empty page.

### The probe now checks meaning

```json
{"ok": true, "service": "nerveforge", "version": "8.10.0",
 "checks": {"panel": true, "data_dir": true, "data_writable": true,
            "token_loaded": true},
 "uptime_seconds": 42.1, "full_access_armed": false}
```

`ok` is the conjunction of `checks`, and the image's healthcheck reads `ok`
rather than the status code. The four conditions are the ones that make the
bridge useful: a panel to serve, a data directory, a directory that can be
written to, and a token that loaded.

The answer stays public, so it carries booleans and file names only — never the
token, never the passphrase, never an absolute path. `uptime_seconds` is
monotonic: a container clock can jump, and an uptime that goes backwards reads
worse than none.

### The image is auditable without being run

`docker inspect` now answers what a platform or an auditor needs: the full
`org.opencontainers.image.*` set (title, description, version, revision, created,
source, url, documentation, licenses, vendor, base name), plus two
project-specific labels saying that the default tunnel is `none` and that
commands are hashed into `/data/uzhas.jsonl`. CI passes version, revision and
build time as build args and fails if the labels are empty — a declared label
with no value is worse than no label, because an audit tool will trust it.

## 8.9.0

The second step of arming full access was published. `GET /api/agent-prompt`
has always been public — that is the point, it is how a fresh agent learns the
protocol — and it answered with `"full_access_phrase": "yesiknow"` to anyone who
knew the URL. The passphrase was meant to stop a stray click, not to be a
secret, but a constant printed to the whole internet is not a step at all.

### The phrase is a loopback credential now

It travels with the token, because it is the same kind of thing and can be
delivered by the same listener:

| Where | Before | Now |
|---|---|---|
| `GET /api/agent-prompt` (public) | `full_access_phrase: "yesiknow"` | a hint saying to ask the operator |
| `GET /api/quick` (bearer) | `phrase: "yesiknow"` | absent |
| `GET 127.0.0.1:8767/bootstrap` (loopback, Origin-checked) | `{token}` | `{token, phrase}` |
| The terminal banner | printed | printed, unchanged |

The panel reads it from `/bootstrap` on every boot and does not cache it, so
arming full access in the browser still works and nothing needs the phrase from
a public answer anymore. `SECURITY.md` still says the passphrase guards against
a stray click and is not a second factor; that was true before and stays true,
but it is now at least not pre-announced.

### One constant, not three

`services/system.py` carried the literal twice, next to the real definition in
`services/full_access.py`. Both copies now import `FULL_ACCESS_PHRASE`, and a
test fails if the string appears anywhere else under `src/`.


### A container, and a role that installs one

`docker/Dockerfile` builds a small image (`python:3.12-slim`, no runtime
dependencies, `cloudflared` included, non-root uid 10001). `docker/docker-compose.yml`
adds the two volumes that matter and publishes the loopback bootstrap listener on
`127.0.0.1` only. The tunnel is off by default: a container that opens a public
address on start is a surprise with a shell behind it.

`ansible/roles/nerveforge` does the same job for a long-lived host — dedicated
user, data directory, hardened systemd unit, optional `cloudflared` — and
deliberately never arms full access and never stores the token.

### The panel was not in the package

Exercising a real `pip install` instead of a checkout found that `static/` and
`assets/` sat *next to* the package, so an installed copy resolved them to a
directory that does not exist and served 404 for every stylesheet and module. The
container would have shown an empty page. Both directories moved inside
`nerveforge/` and are declared in `package-data`; an installed NerveForge now
serves its own panel without the repository around it.

### Breaking

`GET /api/quick` no longer returns `phrase`. A client that read it there must
call `/bootstrap` on the loopback listener instead.

## 8.8.0

A downloaded skill was a copy that never learned it had an original. 8.6 made it
easy to take one from GitHub; this release makes it possible to ask, later,
whether the thing on this machine is still the thing upstream has — and to take
the new one deliberately.

### Check is a read, update is a write

Two routes, and the gap between them is the feature:

| Route | Effect |
|---|---|
| `GET /api/skills/downloaded/<name>/check-updates` | Compares the local file with the one it came from, by SHA-256. Changes nothing. |
| `POST /api/skills/downloaded/<name>/update` | Fetches again, validates, replaces. Keeps `SKILL.md.bak`. |

The update re-fetches instead of reusing the check. A check authorising a write
is exactly the kind of permission worth re-earning: the file on GitHub can
change between the two, and the one moment a skill is most dangerous is the
moment it is being replaced.

### Nothing checks on a timer

The bridge reaches GitHub when a person presses *Check*, and never on its own.
A receiver that polls a third party while the operator sleeps is a different
product, and one this project does not want to be. The rule is not a comment
either: `DownloadedSkillsPanelTests` reads `skills.js` and `controller.js` and
fails if `skillCheck` or `skillSources` ever appears inside a timer.

### Four answers, because "different" is not "better"

The check answers one of four states, and each is a decision a person can make:

- **`current`** — the same bytes as upstream;
- **`update`** — upstream has a different file that would install;
- **`broken`** — upstream changed, but the new file would not install: a
  `name` that no longer matches the folder, no `description`. Staying on the
  old version is the right answer, and the reason is shown rather than hidden
  behind a generic failure;
- **`unknown`** — no `SOURCE` was recorded, or GitHub could not be reached. The
  message says which of the two, because the fixes are different.

A file is compared by content, never by a version number: a skill has none, and
a commit date says when someone edited, not what changed.

### The old copy is kept

An update writes the new file and leaves the previous one as `SKILL.md.bak` —
one generation, not a history. A procedure may be something the operator edited
by hand, and dropping that edit silently is a small, annoying data loss. A
refused update puts the working file back, so a skill is never left missing
because an upstream file turned out to be invalid.

### In the panel

Downloaded skills get their own panel above the finder, which previously did
not exist at all: the screen could install a skill and then had no way to show
it. Each row carries *Check*, *Update* (only after a check says there is
something to take), *Remove*, and a link to the repository. A skill with a
backup says so; a skill with no recorded source says that instead of offering a
check that cannot work.

## 8.7.0


The installer stops being three shell scripts that each grew their own answers
and becomes one Python program with the same steps everywhere. That is a
smaller change than it sounds, and a more useful one than it looks: the old
scripts were not wrong, they were separate. `setup.sh` knew about APT,
`setup_termux.sh` about `pkg`, `setup_windows.ps1` about `winget`, and each had
its own idea of what "Python is missing" or "the tunnel is not installed"
should say.

### One program, ten steps, one place to fix a step

`./nerveforge install` runs the same ten steps on Linux, macOS, Windows and
Termux: Python version, administrator rights, tunnel choice, tunnel download,
config and data folders, the working folder, a shortcut, a `nerveforge`
command, a program check, and the start. Each step prints one line saying what
it found — a path, a version, a reason — and the run stops at the first step
that cannot go on, with a remedy on the line below it. A step that fails but
does not block anything (a blocked `cloudflared` download on a machine that
works fine locally) says so and lets the rest continue.

The ten steps live in `installer/actions.py`, the questions in `menu.py`, the
rendering in `render.py`. A new step is a function and an entry in one tuple;
there is no second script to bring in line.

### Three promises the flags keep

- **`--plan` changes nothing.** It goes through the same step table and prints
  only the steps that would change the machine, so the plan cannot drift from
  the run.
- **`--yes` answers the defaults, and the defaults are quiet.** Shortcuts
  default to yes on a desktop and skip themselves on a server or in Termux; the
  `nerveforge` command defaults to *no* — it is offered, not assumed. On a
  headless machine `--yes` installs nothing beyond the folders the bridge needs.
- **`--uninstall` draws the line at the operator's own content.** It removes
  the shortcut, the launcher and the downloaded `cloudflared`. It keeps the
  token, the settings, the installed skills and the audit log, and says that it
  kept them. An uninstall that deleted a token would be a data-loss bug wearing
  an installer's clothes.

### The scripts you have keep working

`setup.sh`, `setup_termux.sh` and `setup_windows.ps1` are now hand-overs: they
find a Python 3.10+, say which one, and run `nerveforge install` with your
arguments. `run.py` still starts the bridge and `./nerveforge` is the new name
for it, so a shortcut or a README from an earlier version does not break. The
Windows script lost its own `winget` logic and its four switches: flags belong
in `nerveforge install`, where every platform gets them.

### Tests

`InstallerTests` used to read `setup_windows.ps1` and assert on its BOM, its
`chr(46)` trick and its brace balance — tests of a script, not of an installer.
They are replaced by 71 tests that run the real steps against a temporary
`HOME`: an old Python fails with the reason, a relative workspace is refused, a
declined download is a skip rather than a crash, running twice creates one
shortcut, `--plan` creates nothing, and `--uninstall` keeps the token.

Two Windows bugs came out of writing them that way. The `.cmd` wrapper did not
pass on `%ERRORLEVEL%`, so a launcher whose Python had gone missing would flash a
console and report success; it now holds the window open on a failure and exits
with the code. And the read-only-directory tests assumed `os.geteuid`, which
Windows does not have: they now skip on a platform without POSIX permission bits
and are joined by a test that refuses an unguarded `os.geteuid` anywhere in the
installer.

## 8.6.0

Skills stop being only the twelve that ship here. The Skills screen has a search
that reaches GitHub, ranks what it finds, and installs the one you pick — and the
ranking is the part worth explaining, because the interesting thing about a
recommendation is disagreeing with it.

### Three signals, and the cases that shaped them

`toolkit/skillrank.py` weighs repository stars (6), the author's standing (4) and
freshness (3). Three rules sit on top of those weights, each answering a case
that actually happens in this ecosystem:

- **The floor is absolute.** Under 100 stars a repository scores zero however
  famous its author is. A hundred-thousand-follower account with a twenty-star
  repository is not evidence of anything — and a brand-new repository from a
  prolific account is what a compromised account looks like, too.
- **The author lifts, never rescues.** The operator named this exception
  directly: a first-time account whose repository is nevertheless well known is
  completely normal here, and a rule that preferred authors over repositories
  would throw it away. A 4,000-star repository with three followers scores 71,
  above a 200-star one from an account with 100,000. The author term adds to a
  real repository; it never supplies one.
- **A giant repository's fame is damped.** 486,000 stars against 15,000
  followers means the *project* is famous, not the person, and a thousand skills
  inherit the number. Past twenty times the author's following and 10,000 stars,
  the repository term loses up to a third. The damping can only lower, never
  lift, so it cannot undo the floor.

### Stars say "good", not "on topic"

The first live run answered "malware triage" with a REST-API skill out of a
half-million-star repository, at 97/100. It was a good source and not an answer.
So the search now reads the file — at most eight per search, because each read
is a GitHub call — and a file that does not mention the query's subject scores
zero however famous it is. Words every skill shares ("skill", "mcp", "agent")
are dropped before that comparison, since they cannot distinguish anything.

### Discovery, and the two searches behind it

`GET /api/skills/sources?q=` combines GitHub's code search (files that actually
mention the words — precise) with its repository search (collections that
mention them in a README — broad), inspects at most eight repositories, and
caps a single repository at 25 skills so a thousand-file collection cannot
crowd out everything else. A repository that cannot be read is one lost lead,
not a failed search; the panel is told what was skipped.

### Installing, and where it goes

`POST /api/skills/downloaded` re-reads the file from GitHub rather than trusting
the browser, checks its front matter against the spec (`name` present, valid,
matching the folder; `description` present), and writes
`<data>/skills/<name>/SKILL.md` atomically, with a `SOURCE` file recording the
repository, path, stars, author's following, date and score.

Outside the package on purpose: `pip install --upgrade` replaces the package
directory, and a skill the operator fetched should survive that and an
uninstall. Downloaded skills are listed beside the shipped ones with
`source: "downloaded"`, can shadow nothing that ships here, and are removed with
`DELETE /api/skills/downloaded/<name>` — which refuses a shipped skill.

A downloaded skill is untrusted prose an agent will follow. That is why the
file is re-fetched, size-capped at 256 KB, required to be UTF-8, validated
before it is written, and written outside the package rather than into the
library it is meant to extend.

## 8.5.0

MCP catches up with the protocol, and the preset list stops being the only
source of servers.

### 2026-07-28, and the revision before it

The bridge speaks the **2026-07-28** revision, which removes the handshake:
there is no `initialize`, no `ping`, no session. A server advertises its
versions and capabilities through `server/discover`, and every request carries
`_meta` with the protocol version, the client's identity and its capabilities.

Rather than break every 2025-06-18 server still in the wild, the client is
**dual-era**. It probes with `server/discover` first — the revision asks stdio
clients to, precisely so that an older server can answer "method not found" and
be recognised — and falls back to `initialize` when the answer is not modern.
On HTTP the probe is the same question with a different tell: `400` with
`-32022` names the versions the server does speak and is retried with one of
them, `404` with `-32601` means this endpoint only knows the handshake, and a
bare `400` means the same thing less politely. The era is then a property of
the session: `_meta` is added only in the modern one, and `Mcp-Session-Id` is
sent only in the legacy one, because the new revision has no sessions to resume.

The server half answers both. `server/discover` returns `supportedVersions`,
capabilities, instructions, `ttlMs` and `resultType: "complete"`; `initialize`
still answers with `2025-06-18`; and `handle_http()` returns the status codes
the revision makes meaningful — `400` with `UnsupportedProtocolVersionError`
listing what it speaks, `404` with `-32601` for a method it does not have (the
new revision needs that to be distinguishable from an old SSE endpoint), `400
HeaderMismatch` when the `MCP-Protocol-Version` header disagrees with `_meta`,
and `202` for a notification.

`nerveforge --serve --http 127.0.0.1:8765` is the self-serve listener: the same
tools over Streamable HTTP, stateless by construction, with a `Host` check that
turns away a DNS-rebinding page and a `405` for `GET` that says to POST.

### The registry, fetched rather than compiled in

`GET /api/mcp/catalogue?q=` searches the public MCP registry
(`registry.modelcontextprotocol.io`) and returns only servers this machine could
start, each with the argv or URL the bridge would use. `POST
/api/mcp/catalogue/add` re-reads the entry from the registry — never from the
request body — validates it again, and writes it to `servers.json` without
connecting it.

A registry document is written by a stranger, so every field is treated as
untrusted: a package is only run through a runtime the bridge knows (`npx`,
`uvx`, `dnx`, `docker run`) and only if its identifier is a name rather than a
path or a flag; an endpoint must be HTTPS or plain HTTP on loopback; a
description is flattened to one line and truncated; environment variables keep
their names and lose their values. A server that fails those checks is still
listed, greyed, with the reason — a refused row teaches more than a missing one.
Answers are cached for five minutes and a failure is never cached.

### Eighteen presets, and the ones that need a package

Added: `deepwiki` (hosted, keyless, public repositories), `serena-mcp` (★31.9k,
`pip install serena-agent`, started from the bridge's own interpreter),
`github-mcp`, `adb-mcp` and `ios-mcp`. `ida-pro-mcp` stays pinned to
mrexodia's build — the most-starred bridge and the one this project tests
against — and the note now says why: a preset that silently becomes "the
newest thing" is a preset that breaks on someone else's release day.

`installer.install()` now runs `pip install --user` for a tool whose whole
identity is a Python package (`volatility3`, `pymobiledevice3`), so the panel's
Download button covers them too instead of pointing at a terminal.

### Phones: adb and fastboot apart

`adb` and `fastboot` were one tool id with two binaries, which meant a skill
that needed one claimed the other. They are now separate: `adb` drives a
running device, `fastboot` writes to one that is not booted, and each has its
own packages (including `dnf` and `scoop`) and its own `adb-mcp` preset. The
agent prompt says where they are, so installing the bridge is a request rather
than a scavenger hunt.

## 8.4.0

Skills become files somebody else can read. The twelve procedures were already
good advice and already carried a verdict computed from what this machine has
installed; they were written in a shape only this bridge understood. They now
follow the **Agent Skills** standard (`SKILL.md`), which Claude Code, Cursor,
Codex, Copilot and the rest of the agentskills.io clients load directly.

### One file, two audiences

The layout moved from `skills/<id>.md` to `skills/<id>/SKILL.md`, and the front
matter is generated by `skillcatalog.front_matter()` instead of being written by
hand: `name` (which the spec requires to match the folder, lowercase, no double
hyphens), `description` (what it does and when to use it, capped at 1024
characters), `license`, and everything the bridge needs under `metadata` —
category, tags, required and optional tools. A test checks the rules that a
client would otherwise enforce by silently refusing the file.

Three routes make the export real rather than nominal:

- `GET /api/skills/<id>/SKILL.md` answers `text/markdown`, front matter included,
  ready to drop into `.agents/skills/<id>/`. `/skill.md` in lowercase answers the
  same thing — an agent holding one spelling should not have to discover the other.
- `GET /api/skills/bundle` returns every skill as `{id, path, content}` plus the
  version that produced them, so a dozen files can be written in one request.
- `GET /api/skills/<id>/validate` reports what would stop the file from loading:
  the name rules, the description limit, and whether the folder, the file and the
  name agree.

`GET /api/skills/<id>` still returns the procedure in `body`, but now without the
YAML block: the verdict and the tool list are already fields next to it, and two
copies of one fact are one copy too many.

### What did not travel

`metadata.tools` goes with the file, but the *check* of it cannot: another client
does not know what is installed on this machine. So the exported skill says what
it needs and the bridge says whether it is there — `ready`, `partial`, `blocked` —
and that split is documented instead of being left to be discovered.

### Everything else

- `firmware-iOT` is now `firmware-iot`. The standard permits lowercase letters,
  digits and single hyphens; the old name would have been rejected by the clients
  this release is for. The catalog id, the folder and the docs agree.
- `pyproject.toml` ships `toolkit/skills/*/SKILL.md` as package data, so an
  installed bridge has the same procedures as a checkout instead of twelve
  one-line summaries. Verified against a built wheel: 12 `SKILL.md` entries.
- The old flat layout is still read if it is found, so a tree that was installed
  before this release keeps working.
- `/llms.txt` and `/api/agent-prompt` gained a `skills` section and the three new
  routes: an agent should be told to read a procedure before improvising the
  order of steps in a reversing job.
- Routes 63 → 66, tests 1680 → 1698. `Table.resolve` now prefers an exact path, then a
  pattern, then a prefix: a prefix cannot say where a path ends, and this release is the first
  to add routes underneath one.

## 8.3.0

Context7, on by default. The bridge has spoken MCP in both directions since
8.2.0, and the one server it should never have to be asked about is the one
that knows what the libraries on this machine actually look like today.
`context7` is now a preset, the only preset that opens itself, and the agent is
told to use it before writing code rather than merely allowed to.

### Context7: documentation that is not from memory

A model's memory of an API is a snapshot, and the code it writes against that
snapshot compiles until it does not. Context7 indexes current documentation for
libraries and frameworks and serves it over MCP; the bridge connects to it at
`https://mcp.context7.com/mcp` over Streamable HTTP with **no token and no local
install**. It is the first preset to be **hosted**: it points at somebody else's
HTTPS endpoint, so `probe()` has no `server` blocker to report and no runtime to
look for — either the network is there or it is not.

Two new fields carry that: `Preset.hosted` (no local process to be missing) and
`Preset.auto_connect` (open without a click). `GET /api/mcp` now lists
`always_on` and opens those servers on first read; failures are returned in the
payload instead of raised, because a bridge with no internet is a normal state
and the rest of the API must keep working.

"Always available" had to mean three things, or it would have been a sentence in
a README:

- **The agent is told.** `/llms.txt`, `GET /api/docs` and `GET /api/agent-prompt`
  say that library documentation is looked up before code depending on a
  third-party API is written — on every such task, not after a failure.
- **The tools are one call away.** `GET /api/mcp/docs` lists the server's tools
  and connects it; `POST /api/mcp/docs/call` calls one without a prior listing,
  which is the request an agent makes after a reconnect when its cache is empty.
- **An IDE agent sees it without being told.** The bridge's own MCP server gained
  a ninth tool, `docs`, which discovers Context7's tool names at call time
  instead of hard-coding them: `get-library-docs` and `query-docs` have both
  shipped, and a name written into this repository would be a bug waiting for
  someone else's release. A reader that returns pages is preferred over a
  resolver that only finds an id, and the arguments are named the way the
  chosen tool's own `inputSchema` names them, so `context7CompatibleLibraryID`
  and `libraryId` both work without either being in the code.

A free key from `context7.com/dashboard` raises the rate limits and stays
optional; if one is configured it travels as an `Authorization` header and is
redacted in the audit log like every other secret.

### Everything else

- `GET /api/mcp` answers with `always_on` alongside the sessions and presets.
- The MCP client presets went from twelve to thirteen, and the bridge's own MCP
  server from eight tools to nine; README, `docs/API.md` (generated), TOOLKIT,
  ARCHITECTURE and the Russian mirrors follow.
- Reading `/api/mcp` now makes one HTTPS request when Context7 is not connected.
  It is the module's only exception to "reading never causes anything to
  happen", and the module docstring says so.

## 8.2.0

8.2.0 collects everything that had accumulated under `Unreleased`: the public
drop box that streams five-gigabyte uploads, the panel rewritten from scratch,
the token bootstrap fix, the cloudflared installer, and skills + MCP. It also
retires the transitional headings those entries lived under, so the history
reads as five releases rather than three releases and a pile of "earlier"
sections. `VERSION` and every artifact behind it now say 8.2.0.

### Skills, MCP clients and MCP servers

The agent could already drive the bridge; it had no idea what the machine it was
running on could *do*. Three things close that gap, and they are deliberately
separate: a **skill** is knowledge plus the tools it needs, an **MCP client**
talks to somebody else's tool server, and an **MCP server** exposes this bridge
to somebody else's client.

A skill is a Markdown file under `toolkit/skills/` with a declared list of
tools. `GET /api/skills` reports each one as `ready`, `partial` or `blocked`
based on what is actually installed here, and `read_skill` hands the body to an
agent only alongside that verdict — a skill that needs IDA and runs on a box
without it says so instead of failing halfway through a procedure. Twelve
skills ship: binary triage, function recovery, native debugging, malware
static analysis, YARA authoring, dependency audit, protocol reversing, Android
APK, firmware/IoT, disk forensics, memory forensics, dynamic tracing. On a bare
container three are ready, one is one button away, and eight are blocked —
which is the honest answer, not a bug.

The tool catalogue is 24 entries across RE, debugging, mobile, forensics and
networking. Each carries the release asset a download would use, so the
`install` route and `python -m nerveforge.toolkit --install radare2` follow the
same cloudflared pattern: GitHub release, SHA-256 from the same API response,
into the data dir, mode `0700`, no `PATH`, no root. Tools that publish no
standalone Linux binary — Ghidra, IDA, Binary Ninja, the Sleuth Kit — say
"use a package manager" instead of offering a button that would fail.

MCP works in both directions. As a client, `GET /api/mcp/presets` describes
twelve bridges (ida-pro-mcp, ghidra-mcp, ghidra-headless-mcp, radare2-mcp,
binaryninja-mcp, x64dbg-mcp, jadx-mcp, frida-mcp, volatility-mcp, tsk-mcp,
yara-mcp, nmap-mcp) and reports exactly what blocks each one: a missing tool, a
missing runtime, or an HTTP server that is not listening. HTTP presets connect
to a server the user already runs; stdio presets spawn a child only when asked
— nothing is launched at startup. Every call is written to
`<data dir>/mcp-audit.jsonl` with secret-looking arguments redacted, and a tool
whose name suggests a mutation (`rename_`, `patch_`, `run_*`, `set_*`…) is
refused with `409` until `allow_mutating` is passed, which the panel only does
after a confirmation. As a server, `python -m nerveforge.toolkit --serve`
speaks MCP 2025-06-18 over stdio and exposes eight tools; `--allow-write` is a
separate flag because a bridge that can write to the workspace should have to
be asked for twice.

The panel gets two tabs: **Skills** (what is ready, what each one needs, an
install button where one exists) and **MCP** (presets with their blockers,
connected servers and their tools, a call box that asks before a mutation).

Tests went from 1432 to 1660 and the new package is at 99% branch coverage.
Six of those tests found real defects rather than covering them: `send()` let a
`ValueError` from a closed pipe escape as a 500; `arguments: []` was silently
accepted because `or {}` turns an empty list into a dict; a `jadx-1.0.tar.gz`
was saved as `asset.gz` and installed as if the tarball *were* the binary;
`mcp.connect` could lose a live connection because a server's `serverInfo` was
not JSON; a mutation refusal was mapped to `400` where the panel expects `409`;
and a reader thread that saw EOF left waiting requests to time out instead of
waking them. Two preset bugs also surfaced: `ghidra-mcp` required a `java_token`
tool that does not exist (there is now a real `java` entry), and every
`ToolSpec` gained the ability to resolve an asset name per host so the Android
and Windows variants are reachable.

### cloudflared installs itself, on request

A tunnel is useless without `cloudflared`, and "go download a 40 MB binary and
put it on your `PATH`" is the step where people stop. The panel now offers a
**Download cloudflared** button whenever the binary is missing, and
`python3 -m nerveforge.tunnel.cli --install-cloudflared` does the same from a
terminal.

Neither touches `PATH` or the system: the file lands in
`<data dir>/bin/cloudflared` with mode `0700`, and `find_binary()` prefers that
copy over anything installed elsewhere — otherwise a `PATH` copy could shadow
the one the button just verified and the button would look broken. Nothing is
downloaded at startup; the two ways in are the button and the flag.

The download is verified rather than trusted. The asset's `digest` comes from
the same GitHub API response that names the release, so a version and a hash
cannot drift apart; an asset without a digest is refused outright. The body
streams to a temp file next to the target, the SHA-256 and size are checked
before `os.replace`, and any failure — bad digest, truncated body, `404`,
`403` rate limit — leaves no file behind. On macOS the release is a `.tgz`, so
one member is unpacked by basename; `extractall` would let an archive pick its
own path. `GET /api/tunnel/provider` reports what is installed and where, and
`POST /api/tunnel/install` returns `409` with the reason rather than a `500`.


### Coverage, seventh pass: everything but two lines

**1362 tests** (was 1340). Uncovered lines: 19 -> 2 of 3639 statements — the
`main()` calls under `if __name__ == "__main__"` in `bridge.py` and
`tunnel/cli.py`. Coverage cannot see them from a test process by definition,
and both are covered by the subprocess test that starts the CLI.

One thing worth naming rather than hiding: `config_manager` and
`workspace_manager` both carry a `_is_link_or_reparse`, and they disagree on
purpose. The config scanner fails closed — a path it cannot inspect is excluded
from the snapshot — because a config file that cannot be read should not be
diffed. The workspace helper fails open, because there the containment check is
what refuses an escape, not the listing. Both behaviours are now covered, so
the next person to "unify" them will break a test that explains why not.

### Coverage, sixth pass: 99%, nineteen lines left

**1340 tests** (was 1307). Uncovered lines: 34 -> 19 of 3639 statements.

Two tests in this pass found something rather than covering something:
`TunnelManager.read_status` raised `AttributeError` on a status file holding a
JSON list — valid JSON, not a status — where every other corrupt case returns
"none". The tunnel process and the bridge disagree about that file's shape
across versions, so the shape is now checked.

### Coverage, fifth pass: 99%

**1307 tests** (was 1287). Uncovered lines: 42 -> 34.

What is left is refusal code: a root-owned helper that finds its approved root
gone, a socket that will not take `SO_REUSEADDR`, an unknown approval kind, a
tunnel provider whose binary is missing. Thirty-four lines across fifteen files,
most of them `except OSError: pass` around cleanup.

### Coverage, fourth pass: 98% -> 99%

**1287 tests** (was 1270). Uncovered lines: 56 -> 42.

The last stretch was made of fallbacks rather than features: a JSON form of
`tailscale funnel status` that carries no URL, a chmod the filesystem refuses, a
symlink whose target cannot be read back. Those branches only run when the
primary answer is missing, which is why they survived three passes.

### Coverage, third pass: 94% -> 98%

**1270 tests** (was 907). Uncovered lines: 217 -> 56 over 3637 statements.

This pass went after whole files rather than branches. Eight modules that sat
at 88-95% are now at or near 100%: `public_upload.py`, `tunnel/commands.py`,
`tunnel/manager.py`, `http/routes/system.py` (89% -> 98%), `core/upload.py`,
`core/audit.py`, `core/safe_path.py` and `routes/full_access.py`. Three more
reached 100% outright: `services/full_access.py`, `paths.py`, `platform_support.py`.

The tests found one real bug, and it was in a message rather than a mechanism:
an absolute path handed to the workspace guard was refused with the English
"only relative paths are allowed" while every sibling rule answers in Russian.
The helper produces that string; `workspace_manager.safe_path` rewrites the
known ones and did not match this one, because it looked for "absolute" and the
text says "relative". The panel would have shown two languages for one rule.

What is left is mostly defensive code: `except OSError: pass` around best-effort
cleanup, Windows-only reparse-point checks, and the `# pragma: no cover` guards
that assert a condition the layers above already enforce.

### Coverage, continued: 78% -> 94%

The second pass went after the paths that only run on somebody else's machine:
a sudo read of a system unit, a Windows PowerShell probe, a tunnel whose child
exits before it prints its URL. Those branches never execute on a CI box, which
is exactly why they rot.

| File | Before | After |
|---|---|---|
| `tunnel/cli.py` | 48% | 98% |
| `tunnel/providers.py` | 58% | 97% |
| `workspace_manager.py` | 71% | 95% |
| `bridge.py` | 72% | 98% |
| `admin_helper.py` | 71% | 99% |
| `config_manager.py` | 66% | 90% |
| `http/routes/system.py` | 77% | 89% |
| `uzhas_manager.py` | 81% | 97% |
| `http/app.py` | 82% | 95% |

Four real bugs surfaced while writing the tests, none of them found by reading:

- **A misspelled panel asset answered 400, not 404.** `_static_file` checked
  containment but not existence, so the caller tried to read a path that was
  not there and reported it as "asset unavailable". Any typo in a URL looked
  like a server fault to the browser.
- **`systemctl` accepted an option where a unit name belongs.** The unit-name
  regex allowed a leading `-`, so `--instance=...`-shaped input was passed to
  `systemctl` as root by the admin helper. It now refuses anything starting
  with `-`, and unit names are length-bounded.
- **Two decoding conventions lived in `config_manager`.** Most child processes
  came back as text via `CHILD_IO`; the sudo read and the root-helper call
  decoded bytes by hand. Both now follow the same contract.
- **A size check that could not fire.** `admin_helper` compared the payload
  against `MAX_BYTES` after reading stdin with the same limit; JSON is never
  shorter than the text it carries, so the branch was dead. Removed rather than
  left as decoration.

`admin_helper.py` also grew `HELPER_PATH` as a constant — the installed path was
written out twice, which is one place too many to change.

**907 tests** (was 407). Uncovered lines: 784 -> 217.

### Coverage up, duplication down

Two measurements, both taken before and after.

**Coverage: 71% -> 78%** (1048 -> 784 uncovered lines). The three worst files
were not random — all three sat on the path between a request and a shell:

| File | Before | After |
|---|---|---|
| `services/approval.py` | 25% | 87% |
| `services/configs.py` | 23% | 97% |
| `services/workspace.py` | 37% | 94% |

`approval.py` was the sharpest edge: everything that runs on the machine passes
through the queue, and three quarters of it had never executed under test. The
new tests pin the arrow — pending, approved, executing, done or error — and the
two properties that make the queue worth having: only one request is in flight,
and nothing runs without an approval. A request cancelled between submit and
pickup does not run. A failure mid-execution still clears `active_id`, or the
queue would jam forever.

**Duplication: four shared behaviours had drifted apart.**

| Duplicated | Where | Now |
|---|---|---|
| `MAX_TIMEOUT = 3600` | four declarations | one, in `core/command.py` |
| command and timeout rules | three copies | `check_command`, `check_timeout` |
| atomic write (temp, fsync, rename) | `config_manager`, `admin_helper` | `core/atomic.py` |
| "is this path under an approved root" | `config_manager`, `admin_helper` | `safe_path.resolve_under_roots` |

These were not cosmetic. Two copies had already diverged: `write_user_file`
preserved the mode of the file it replaced and the root helper did not, and the
config editor's root lookup returned a scope label that the helper's copy had no
way to produce. `MAX_TIMEOUT` living in four places is a limit that will be
changed in three of them.

The command rules are the reason this matters. A command-length ceiling is what
keeps an approved request from becoming an unbounded shell argument; the timeout
ceiling is what keeps a job from pinning a worker thread. A rule written three
times is a rule that will disagree with itself.

Writing the tests also found one real behaviour worth naming: the sandboxed
runner refuses to start without `bubblewrap`. That is now a test, not a comment.

**907 tests** (was 301), coverage measured with `coverage.py` over `src/`, and
`pylint --enable=duplicate-code` reports no blocks over six lines.

### Added: 5 GiB public uploads, streamed instead of buffered

- **The public drop box stopped being a JSON endpoint in disguise.** It accepted
  one JSON document, decoded the body into memory, then re-encoded `content` to
  bytes — three copies of the file at peak. 64 KiB was a ceiling set by that
  design, not by any decision about what should be uploadable. A raw body is now
  written to disk in 1 MiB chunks: measured while uploading 200 MiB, server RSS
  stayed at 24 MB, so memory is independent of file size.
- **One route per class of file**, so a limit raised for video cannot widen what
  documents accept: `/api/public/media` (audio, video, images) → `inbox/media`,
  `/api/public/docs` (pdf, office, epub) → `inbox/docs`, and
  `/api/public/archive` (zip, 7z, tar, gz, xz) → `inbox/archive`. Each accepts up
  to 5 GiB with a separate budget of 3/min and 20/hour.
- **Nothing is read before the request is acceptable.** `Content-Length` is
  compared to the class ceiling, and the name is validated for traversal,
  control characters, Windows device names and length, before the body is
  consumed. Measured: a declared 6 GiB upload is refused with `413` in 10 ms
  without transferring a byte.
- **A name comes from `X-Filename` or `?filename=`** — whichever the client finds
  easier. Neither is treated as a path: only a bare filename is accepted.
- **Every write returns its `sha256`**, computed during the write rather than in a
  second pass, so a transfer can be verified without re-reading the file.
- **`/api/public/scripts` keeps the JSON form.** `Content-Type: application/json`
  still means the old 64 KiB document, so existing integrations are unchanged;
  a raw body on the same route streams instead.
- Rate limits are unchanged for text (5/min, 30/hour) and new for large files
  (3/min, 20/hour). A refused upload does not consume the minute window.

The honest downside, now stated in `SECURITY.md`: a single anonymous request can
occupy 5 GiB of disk, and a sustained flood is capped at roughly 100 GiB by the
hourly budget. Content is not filtered — only the extension is checked, and an
archive is not unpacked on upload. That is the cost of a large drop box without
a token; the route is still removable.

### Fixed: `unauthorized` on a fresh browser, and a rewritten Windows installer

- **The panel can obtain its own token again.** The token comes from the
  loopback listener, and the panel learned that listener's address from
  `/api/quick` — which itself requires the token. On a browser with nothing in
  storage the first bootstrap therefore went to the empty base (a 404 on the
  same origin), the token was never fetched, and every request afterwards was
  `401 unauthorized`. Entering `yesiknow` looked like a rejected passphrase; it
  was a missing token. Two fixes: `GET /api/admin-hint` publishes the listener
  address on a public route (a port, never the token), and the bootstrap tries
  every route instead of assuming the first one works. A 401 now says what to do
  and points at Settings instead of reporting `unauthorized`.
- **`connect-src` no longer blocks the admin call.** The strict policy applied
  to both listeners, so the panel on `:8766` was not allowed to call `:8767` at
  all. Each listener now states the extra origins it accepts; the panel policy
  is unchanged, and the admin policy lists only the panel.
- **Arming falls back, verification does not.** `POST /full-access/config` goes
  to the loopback listener first; if that listener is unreachable the same-origin
  route is used. A rejection of the token itself is reported, never retried.
- **`setup_windows.ps1` rewritten.** It is now a sequence of small functions, one
  per concern (admin notice, Python, tunnel, workspace, summary), each of which
  either reports what it found or names the reason it stopped. New
  `-InstallTunnel`, `-TunnelMode` and `-NoStart` switches; `cloudflared` and
  Tailscale can be installed through winget after an explicit answer, which is
  the step the old script only mentioned in a warning.

### Fixed: the panel's tunnel switch and the missing passphrase

- **The tunnel switch no longer looks dead.** Choosing Cloudflare or Tailscale
  queued a request, waited up to 30 seconds, and then reported only `timeout` —
  the reason was written to `tunnel-error.json` and never read by anyone. The
  reason now travels with the state: `GET /api/quick` → `tunnel.error`, shown as
  a persistent line under the control and in the toast. `POST
  /api/tunnel/config` answers `409` immediately when the provider is not
  installed, instead of queueing a request that can only fail.
- **The passphrase is visible.** `yesiknow` was only ever written into the
  `placeholder` of a password input, which is invisible, so the panel looked as
  if it had no phrase at all. The access card now shows it in a dedicated row
  with a reveal toggle; it still comes from the server and is never hardcoded.

### Fixed: first run on a non-UTF-8 Windows

- **No more `UnicodeDecodeError` on startup.** The receiver prints Russian after
  switching its own console to UTF-8, but the tunnel client read that output as
  text without naming an encoding, so Windows decoded it with the system code
  page (`cp1251`) and died on the first Cyrillic byte:
  `'charmap' codec can't decode byte 0x98 in position 7`. The traceback appeared
  in the output-mirroring thread even though the panel had already started, so
  the first run looked broken. All child processes are now started through a
  single contract in `core/console.py`: `CHILD_IO` decodes their output as UTF-8
  with `errors="replace"`, and `child_env()` pins `PYTHONIOENCODING=utf-8` (plus
  `PYTHONUTF8=1`) so the child writes UTF-8 in the first place. A stray byte now
  costs one character, never the log thread.

### Panel rebuilt from scratch

- **New interface.** A navigation rail replaces the tab row; the hero block, the
  status strip and the connect bar are gone, so the work area starts at the top
  of the window. Six screens — overview, terminal, files, queue, journal,
  settings — share one component vocabulary instead of ad-hoc classes per
  section.
- **`app.js` split into ES modules.** `static/ui/` holds the shell, one store,
  the i18n catalogue, a DOM builder, the transport, a controller and one file per
  screen; `app.js` is a 15-line entry point. The server now serves `/static/*`
  and `/assets/*` as contained prefixes instead of two hardcoded filenames, which
  is what made the split possible at all.
- **Bilingual.** English is the default, matching the documentation; Russian is a
  full mirror. A test fails when a locale misses a key.
- **Rendering is structural.** No view builds markup from strings, so a request
  path or a queued command can never become HTML; `innerHTML` with interpolation
  fails the suite.
- **Design tokens.** `tokens.css` owns every colour for both themes, and a test
  compares the two colour sets so a light-theme control cannot go invisible.
- **Two real defects found while rebuilding:** the panel called the loopback
  admin listener without the bearer token that listener requires, and the
  terminal never cleared its placeholder line.
- Panel documentation: `docs/PANEL.md` and `docs/ru/PANEL.md`.

## 8.0.0

- **Bilingual documentation (English is now the default):** every document exists in English at its
  canonical path and in Russian under `docs/ru/` with the same file name. Each file starts with a
  language switcher. `README.md`, `SECURITY.md`, `CONTRIBUTING.md`, `AGENTS.md`, `CHANGELOG.md`,
  `docs/*.md` and every ADR are covered.
- **`docs/API.md` is generated in both languages** from the live route table: `scripts/gen_api_doc.py`
  writes `docs/API.md` (English) and `docs/ru/API.md` (Russian) together.
- **New `scripts/check_docs.py`** verifies the two languages stay in sync: every document has a
  counterpart, switcher links resolve, both versions have the same number of code blocks, version
  strings match, and the test count claimed in the README equals the number of tests in `tests/`.
  A silently broken check was found and fixed here: `unittest discover --dry-run` does not exist
  before Python 3.13, so the count is now parsed statically and verified against a real run (236).
- **`bump_version.py` covers the Russian copies** as well and reports each artifact with `--check`.
- **Fixed a Windows-only path bug found by CI:** `core/safe_path.py` ran the `reject_home` escape
  check before consulting the policy, and `contains_escape` treats a leading drive letter or a UNC
  prefix as suspicious. An absolute policy therefore rejected every Windows path inside its own
  approved root — `admin_helper` refused valid targets, while every Linux test stayed green.
  `admin_helper` and `config_manager` no longer demand POSIX absoluteness themselves; containment
  decides. A regression test using `//server/share/...` (absolute and flagged by the same checker)
  now fails on Linux too if the ordering comes back.
- **Fixed CRLF handling in config edits:** hashes were taken from text whose newlines depended on how the
  file was last written, so on Windows every edit of a CRLF unit file was rejected as "changed after
  preview". Both the preview and the comparison now hash through `config_manager.hash_text`, which
  normalises newlines first, and the config snapshot hashes the text form rather than raw bytes.
- **Fixed Cyrillic console output on Windows:** progress lines are printed in Russian while a Windows
  console or pipe defaults to a legacy code page that cannot encode them, so the `print` inside a request
  handler raised `UnicodeEncodeError` and took the request down with it — this is what failed the data-limit
  endpoints on the Windows runner. `core/console.py` reconfigures stdout/stderr to UTF-8 (with a
  `errors="replace"` fallback) at the entry points and on importing `bridge`.
- **Tests:** 236 (was 219) — `BilingualDocsTests` in `tests/test_release_metrics.py`.


Рефакторинг завершён: монолитный `bridge.py` (1270 строк) разложен на слои, у каждого изменяемого состояния теперь один владелец.

### Крупные изменения

- **`bridge.py` — только точка сборки** (≈300 строк): порт, токен, серверы, запуск. Маршруты — таблица `RouteTable` в `http/routes/`, операции — сервисы в `services/`, состояние — `service/state.py::ReceiverState` под одним `RLock`.
- **Туннели вынесены в пакет `tunnel/`** с явным жизненным циклом: коды возврата `0/1/2/3`, `SIGINT`/`SIGTERM` не рвут работу посередине, `TailscaleProvider` сбрасывает Funnel только если поднимал его сам.
- **`POST /api/tunnel/config` реализован.** Маршрут годами был описан в документации, но обработчика не было — кнопка «Применить» в панели получала `404`.

### Безопасность

- CSP и security-заголовки на всех ответах; инлайн-стиль панели заменён классом.
- Импорт без побочных эффектов; сервер без инициализированного токена отвечает `401` (fail closed).
- Единый примитив путей `core/safe_path.py`; `~` и Windows-абсолютные формы отклоняются на любой ОС.
- `su`/`tsu` экранируют команду через `shlex.quote`; `sudo` вызывается как `sudo -n -- <shell> -c`.
- Unity-мост удалён; публичные загрузки стали универсальными (create-only, allowlist ≈50 расширений, 64 КиБ, 5/мин, 30/час).

### Инфраструктура

- `core/`: `AuditLog`, `FixedWindowRateLimiter`, `JobStore`, `Limits`, `ApiError`, `safe_path`, `process`.
- `config/monitor.py`: снапшоты и дрейф systemd/autostart, устойчивость к битому JSON.
- Единый источник версии `_version.py` + `bump_version.py` с `--check`; `docs/API.md` генерируется из таблицы маршрутов (`scripts/gen_api_doc.py`, проверка в тестах).
- CI на Linux (3.10, 3.12) и Windows: тесты, ruff, `compileall`, `node --check`, `bash -n`.
- **213 тестов** (было 66 в 7.0.7).

### Несовместимости

- `tunnel.py` стал пакетом `tunnel/`: импорт `from nerveforge import tunnel` работает, но `nerveforge.tunnel.main` теперь живёт в `nerveforge.tunnel.cli`.
- `nerveforge` возвращает коды `2`/`3` там, где раньше был `1`; юнит-файлы, проверяющие код возврата, нужно обновить.
- `/api/tunnel/config` отвечает `202` (заявка), а не `200` с готовым адресом: применяет её процесс, владеющий туннелем.


- **Этап 7 — туннели и жизненный цикл:** `tunnel.py` разбит на пакет `tunnel/` (`cli.py`, `manager.py`, `providers.py`, `commands.py`). `TunnelManager` держит ровно одного активного провайдера; состояние больше не живёт в модульных глобалах (`children`, `_tunnel_mode`, `tunnel_url`), поэтому тесты управляют менеджером напрямую.
- **Честные коды возврата и сигналы:** `SIGINT`/`SIGTERM`/`SIGBREAK` выставляют флаг и дают текущему шагу завершиться, после чего останавливаются приёмник и туннель. Коды: `0` — штатная остановка, `1` — приёмник не поднялся или умер сам, `2` — неверные аргументы, отсутствующий провайдер или отказ от подтверждения при запуске от администратора, `3` — прерывание на старте. Раньше смерть приёмника возвращала `1`, но падение `cloudflared` посреди работы приводило к тому же коду `1` без остановки второго процесса; теперь оба останавливаются.
- **`stop_tailscale` больше не зависит от глобального режима:** `TailscaleProvider` сбрасывает Funnel только если Funnel поднимал именно этот запуск (`started`), поэтому упавший `funnel --bg` не оставляет висящий публичный вход, а `--keep-funnel` по-прежнему сохраняет его.
- **`POST /api/tunnel/config` наконец существует.** Маршрут был описан в `/api/docs` и вызывался кнопкой «Применить», но обработчика не было — панель получала `404`. Теперь заявка ставится в очередь (`202`), её применяет процесс, владеющий туннелем, результат виден в `GET /api/tunnel`, ошибка переключения — в `tunnel-error.json` и в консоли процесса.
- **Единый примитив завершения процессов:** `core/process.py` (`process_options`, `signal_tree`, `terminate_tree`/`terminate_all`) заменил две разошедшиеся копии в `tunnel.py` и `uzhas_manager.py`.
- **Тесты:** 213 (было 178) — `tests/test_tunnel_lifecycle.py` (32 теста: коды возврата, сигналы, менеджер, провайдеры, канал заявок, завершение процессов) и маршрут `/api/tunnel/config` в `tests/test_v7_features.py`.

- **Этап 5 — конфигурации:** `ConfigMonitor` вынесен в `nerveforge/config/monitor.py` (инъекция `scan_fn` и `state_path`, ротация событий, устойчивость к битому JSON), `config_manager.ConfigMonitor` остался алиасом. Появился единый примитив `core/safe_path.py` (`PathPolicy`, `resolve_within`, `contains_escape`), на который переведены `workspace_manager.safe_path`, `config_manager.allowed_config_path` и `admin_helper.safe_system_path` — правила содержания путей больше не дублируются.
- **Этап 6 — фронтенд:** панель больше не хардкодит порт админ-слушателя и кодовую фразу: оба значения приходят из `GET /api/quick` (`local_admin_url`, `local_admin_port`, `phrase`), в `index.html` убран `placeholder="yesiknow"`. Добавлены тесты «нет `yesiknow` в клиенте», «порт упомянут только как fallback», «все `$('id')` существуют в разметке» и `node --check` для `app.js`.
- **Этап 3 (завершён) — импорт без побочных эффектов:** `import nerveforge.bridge` больше не создаёт каталоги и токен; их создаёт явный `bootstrap()` (вызывается из `main()` и лениво при первом `bridge.TOKEN`). Сервер без инициализированного токена отвечает `401` (fail closed). Добавлены subprocess-тесты, проверяющие, что импорт не создаёт ни одного файла в `$HOME`.
- **Этап 4 — безопасность:** на все ответы добавлены `Content-Security-Policy` (без inline), `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Cross-Origin-Opener-Policy`; инлайн-стиль панели заменён классом. `safe_path` теперь отклоняет `~`-пути и Windows-абсолютные формы на любой ОС; `allowed_config_path` отвергает NUL-байты и symlink-файлы. Матрица «все защищённые роуты → 401» и совместимость панели с CSP закреплены тестами.
- **Универсальный терминал вместо Unity-моста:** `platform_support` получил реестр оболочек (`bash`, `zsh`, `sh`, `fish`, `powershell`, `pwsh`, `cmd`, `wsl`, `wsl-bash`) с автодетектом по PATH/Termux/Git-for-Windows; `uzhas_manager.build_argv` больше не ветвится по имени, а по типу оболочки (`posix`/`powershell`/`cmd`/`wsl`).
- **Публичные загрузки стали универсальными:** `/api/public/assets` принимает ≈50 текстовых расширений (`.sh`, `.ps1`, `.py`, `.json`, `.yaml`, `.service`, `.dockerfile`, `.cs`, `.shader`, …) вместо только `.cs`/`.shader`; allowlist расширяется через `NERVEFORGE_PUBLIC_UPLOAD_EXTRA`, список виден в `GET /api/quick` → `capabilities.public_upload`; бинарники и пути по-прежнему отклоняются. `/api/public/scripts` сохранён как legacy `.cs`-роут.
- **Этап 2 — декомпозиция `bridge.py` (1270 → ~270 строк):** новые пакеты `http/` (`base_handler`, `router`, `app`, `routes/{system,commands,full_access,workspace,configs}`) и `services/` (`approval`, `full_access`, `workspace`, `configs`, `system`); `bridge.py` — только composition root (порт, токен, сервер, запуск). Маршруты описаны таблицей `RouteTable` с явными `public`-флагами и `405` для неверных методов.
- **Этап 3 (частично) — единое состояние:** `service/state.py::ReceiverState` держит лимиты, очереди `JobStore`, аудит, лимитеры и флаги полного доступа под одним `RLock`; хендлеры получают контекст `AppContext` через `self.app`, а не читают модульные глобалы. Старые имена (`bridge.uzhas_enabled`, `bridge.MAX_COMMAND`) работают как проекции на `bridge.state`.
- **Исправлено:** `POST /api/limits` с `{"max_body": 0}` возвращал 200 (falsy-fallback); теперь любой явный 0/`false` отклоняется с 400.
- **Безопасность:** `/api/local-bootstrap` больше не отдаёт токен даже при `NERVEFORGE_PREVIEW_BOOTSTRAP=1`. Токен выдаёт только loopback-слушатель `127.0.0.1:8767/bootstrap`.
- **Лимиты:** `POST /api/limits` и `set_limits` проверяют типы и верхнюю границу (64 МиБ); некорректные значения возвращают `400` вместо падения с `500`.
- **Память:** очередь подтверждений `commands` теперь очищается (ранее записи накапливались бесконечно, в отличие от `uzhas_jobs`/`workspace_jobs`).
- **sudo/su:** исправлена ветка `su`/`tsu` — команда и путь к оболочке экранируются через `shlex.quote`; для `sudo` используется форма `sudo -n -- <shell> -c <command>`.
- **Версия:** единый источник `src/nerveforge/_version.py` + `scripts/bump_version.py`; `pyproject.toml` использует dynamic version.
- **CI:** GitHub Actions на Linux (Python 3.10/3.12) и Windows: unit-тесты, `compileall`, `node --check`, `bash -n`.
- **Тесты:** 121 тест (было 66). Добавлены прямые тесты `config_manager` и `admin_helper`, проверки границ лимитов, eviction очереди, env-обхода bootstrap и кавычек в `sudo`/`su`.
- **Этап 1 рефакторинга — новые сервисы `core/`:** `AuditLog` (три копии JSONL-аудита заменены одним классом с ротацией и `tail`), `FixedWindowRateLimiter` (вместо `deque`-лимитеров в хендлерах), `JobStore` (единая эвикция для `commands`/`workspace_jobs`/`uzhas_jobs`), `Limits` (валидация вынесена из `bridge.py`), `ApiError` (+ маппинг в JSON через `Handler._dispatch`) и структурированный JSON-логгер. Покрытие: `tests/test_core_services.py`.

## 7.0.7

- **Починен `POST /api/limits`**: эндпоинт падал с `UnboundLocalError` (тело запроса читалось до присвоения переменной) и находился *до* проверки Bearer-токена. Теперь блок работает после авторизации; добавлен регрессионный тест — всего **66 тестов**.
- **Здравые таймеры полного доступа**: idle-таймаут 10 минут и максимум 24 часа (по умолчанию 24 часа) вместо 365 дней — код теперь соответствует SECURITY.md.
- **Единый предел таймаута команд — 3600 с** на всех эндпоинтах: раньше API принимал до 86400, а раннер `uzhas.run` отклонял всё свыше 3600 (задача падала уже при исполнении).
- Удалён мёртвый rate-limit полного доступа: функция «лимита 10 запусков/мин» всегда возвращала `True`, а врущее сообщение об ошибке осталось в коде. В SECURITY.md оставлено честное «rate-limit не применяется».
- `local_ui`-флаг (отображение поля `diff`) теперь требует и looppeer-peer, и loopback Host — раньше достаточно было подставить заголовок `Host`.
- **Версии выровнены по 7.0.7**: README, `VERSION`, `pyproject.toml`, `__init__.py`, `setup_termux.sh`, HTTP-заголовок `Server`. URL в `pyproject.toml` указывают на текущий репозиторий (`foursecondfivefour/NerveForge`) вместо чужого `drcerg/nerveforge`.
- **Убраны упоминания несуществующего GitHub Actions CI** из README, CONTRIBUTING и DEVELOPMENT.md (CI в проекте нет — отражено честно).
- SECURITY.md: приоритет авто-режима туннеля приведён к коду — Cloudflare Quick Tunnel → Tailscale Funnel → локально.

## 7.0.1

- Добавлена полная нативная поддержка **Android (Termux aarch64)** и установщик `setup_termux.sh`.
- Добавлены эндпоинты самодокументирования для ИИ-агентов: `/api/docs`, `/llms.txt` и `/api/agent-prompt`.
- Обновлена документация (`README.md`, `AGENTS.md`, `docs/ARCHITECTURE.md`) с подробным руководством по использованию приёмника и интеграции с Arena.ai.
- Набор unit-тестов расширен до 65 тестов (включая кроссплатформенные тесты для Android/Termux).
- HTTP-запросы больше не печатаются в терминал: они пишутся в кольцевой буфер и отображаются во вкладке «Журнал» панели.
- Закрыт обход `/api/local-bootstrap` через подставные `Host`/`Origin` заголовки. Токен выдаёт только loopback-слушатель `127.0.0.1:8767/bootstrap`.
- Поддержка динамических лимитов данных до 40 МБ команд / 50 МБ вывода / 64 МБ тела запросов.

## 7.0.0

- Tailscale Funnel стал основным туннелем; Cloudflare Quick Tunnel — резервный и полностью опциональный. Новый режим `--tunnel auto|tailscale|cloudflared|none` и `--keep-funnel`.
- Веб-панель полностью переработана: тёмная тема по умолчанию, вкладки, компактная статусная строка, терминал с быстрыми командами, редактор файлов, журнал событий.
- Добавлен «полный доступ»: кнопка в панели + кодовая фраза `yesiknow`. После активации произвольные команды выполняются без очереди подтверждений, с произвольным `cwd` и выбором оболочки.
- Файловые операции рабочей папки разблокируются как проектной песочницей YOLO, так и полным доступом.
- Добавлены API `/api/quick`, `/api/tunnel`, `/api/events`, `/api/full-access/config`, `/api/full-access/run`, `/api/full-access/jobs/<id>`, `/api/full-access/stop`.
- Обновлены установщики: Tailscale определяется автоматически, для Windows добавлен флаг `-InstallTailscale`.
- Исправлен рассинхрон версии в `__init__.py`.

## 6.3.2

- Extended anonymous, create-only Unity upload to ShaderLab `.shader` assets via `/api/public/assets`; `.cs` uploads remain on `/api/public/scripts`.
- Kept bearer authentication on every API other than the explicitly public Unity asset upload routes.

## 6.3.1

- Added an always-on anonymous `POST /api/public/scripts` endpoint for creating new `.cs` files in the configured workspace root without a bearer token.
- Restricted anonymous uploads to new files only (no overwrite), 64 KiB per file, 5 requests per minute, and 30 per hour; all other API routes remain bearer-protected.
- Added prominent UI and startup warnings that public Unity script uploads can execute code when imported by Unity.
- Added Windows and cross-platform tests for anonymous upload scope, rate limits, path validation, and no-overwrite behavior.

## 6.3.0

- Added native Windows receiver startup with a PowerShell setup script, user-scoped data paths, and optional Unity `Assets` workspace selection.
- Added automatic OS/shell capability reporting; approved and locally armed commands can use PowerShell/CMD on Windows or Bash on Linux.
- Added configurable maximum arm duration, retained idle expiration, and quick-off cancellation of active process trees.
- Kept Windows project command execution fail-closed until a verified sandbox exists; Windows service mutation and elevation remain disabled.
- Added cross-platform API, timer, shell selection, path, and cancellation tests plus Windows CI coverage.
