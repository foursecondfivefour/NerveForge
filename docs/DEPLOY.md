# Deploying NerveForge

**English** · [Русский](ru/DEPLOY.md)

Two supported ways to run the bridge somewhere other than your laptop: a
container, and an Ansible role. Both are thin on purpose — NerveForge is
standard-library Python, so there is nothing to compile and no service mesh to
configure.

Read [SECURITY.md](../SECURITY.md) first. Both options below can produce a
machine on the internet that runs any command for anyone holding one token. That
is the product; decide deliberately whether you want it exposed.

---

## Container

```bash
docker build -f docker/Dockerfile -t nerveforge .
docker run --rm -it -p 8766:8766 -v nf-data:/data nerveforge
```

Or with the compose file, which also publishes the loopback listener on
`127.0.0.1` only:

```bash
docker compose -f docker/docker-compose.yml up -d
docker compose -f docker/docker-compose.yml logs -f
```

### What the image is

| Property | Value |
|---|---|
| Base | `python:3.12-slim` |
| Runtime dependencies | none beyond the interpreter |
| `cloudflared` | installed at build time (override with `--build-arg CLOUDFLARED_VERSION=…`) |
| User | `nerveforge` (uid 10001), not root |
| Ports | `8766` panel + API; `8767` (bootstrap) stays inside the container |
| Default tunnel | `none` |

### Inspecting a built image

The image is auditable without being run:

```bash
docker inspect nerveforge --format '{{json .Config.Labels}}' | python -m json.tool
docker inspect nerveforge --format '{{json .Config.Healthcheck.Test}}'
```

| Label | Meaning |
|---|---|
| `org.opencontainers.image.version` | the NerveForge version in the image |
| `org.opencontainers.image.revision` | the commit it was built from |
| `org.opencontainers.image.created` | build timestamp, RFC 3339 |
| `org.opencontainers.image.licenses` | `MIT` |
| `com.github.foursecondfivefour.nerveforge.tunnel-default` | `none` |

Build them in with `--build-arg NERVEFORGE_VERSION=$(cat VERSION)
--build-arg NERVEFORGE_REVISION=$(git rev-parse HEAD)
--build-arg NERVEFORGE_CREATED=$(date -u +%Y-%m-%dT%H:%M:%SZ)`. Left out, the
labels say `unknown` — and an audit tool that trusts a label will trust that too.

### What "healthy" means here

The healthcheck reads `ok` from `/api/health`, not the status code. `ok` is false
when any of four conditions fails:

| Check | Fails when |
|---|---|
| `panel` | `static/index.html` is not next to the package |
| `data_dir` | the data directory does not exist |
| `data_writable` | the process cannot write to it |
| `token_loaded` | no token was read at startup |

A probe that only tested reachability passed on a bridge with no panel at all,
which is how an empty page could look healthy. The body is public: booleans and
file names, never a credential.

### Decisions worth knowing

**The tunnel stays off by default.** A container that opens a public tunnel the
moment it starts is a surprise with a shell at the end of it. Opt in
explicitly:

```bash
docker run --rm -it -p 8766:8766 -v nf-data:/data \
  -e NERVEFORGE_TUNNEL=cloudflared nerveforge
```

**`/data` must be a volume.** It holds the token, the audit log, the skill
backups and the MCP audit trail. Without it, every `docker run` mints a new token
and throws the history away — occasionally useful, never a good default.
The token and the passphrase sit in `/data/config` (`NERVEFORGE_CONFIG_DIR`). A
named volume takes the image's ownership; a host directory or a `--tmpfs` mount
must be writable by uid 10001 (`chown 10001:10001 DIR`, or
`--tmpfs /data:uid=10001,gid=10001`), or the bridge cannot start.

**`/workspace` is where the agent works.** Mount the project there. It is
read-write on purpose: a bridge that cannot write files is a read-only API.

**Port 8767 stays inside the container.** That listener hands out the token and
the passphrase after an `Origin` check, and it binds the container's own
loopback, which no `-p` mapping reaches; the compose file does not publish it.
The `Origin` check stops browsers, not other processes, so the loopback bind is
the protection and should stay. In a container, take the token from the banner
(`docker compose logs nerveforge`) or `docker compose exec nerveforge cat
/data/config/token` and paste it in the panel under Settings.

**Outbound access is the point.** The container needs to reach the internet for
tunnels, GitHub (skills, tool catalogue) and Context7 (documentation lookups).
If you put it behind an egress policy, those features degrade quietly: skills
report `unknown`, and documentation lookups fail.

---

## Ansible

```bash
cd ansible
cp inventory.example.ini inventory.ini   # edit ansible_host and ansible_user
ansible-playbook -i inventory.ini site.yml
```

The role takes two shapes:

| `nf_install_mode` | What happens |
|---|---|
| `source` (default) | clones the repository at `nf_version`, installs into a virtualenv, writes a hardened systemd unit |
| `image` | copies `docker/docker-compose.yml` and runs the stack with `docker compose` |

### What it sets up

- a system user `nerveforge` with `/usr/sbin/nologin`;
- `/var/lib/nerveforge` (0750) for data, `/srv/nerveforge/workspace` for files;
- `/etc/nerveforge.env` and a systemd unit with `NoNewPrivileges`,
  `ProtectSystem=strict`, `ProtectHome=read-only`, an empty capability set and a
  `@system-service` syscall filter;
- `cloudflared` in `/usr/local/bin` when `nf_tunnel` is `cloudflared` or `auto`.

### What it deliberately does not do

**It never arms full access.** Arming is a runtime decision made in the panel
with the passphrase. A provisioning tool that leaves a shell armed after every
reboot is a different product.

**It never stores the token.** The bridge mints its own on first start and keeps
it in the data directory, so the token is never a variable in an inventory file,
a vault or a log.

### Variables you will actually change

```yaml
nf_version: "v8.12.1"      # a tag (v-prefixed), branch or commit
nf_tunnel: none            # none | cloudflared | tailscale | auto
nf_workspace: /srv/nerveforge/workspace
nf_public_upload_extra: "" # e.g. ".txt,.log" to extend the drop box
```

Full list: `ansible/roles/nerveforge/defaults/main.yml`.

### Checking the result

```bash
systemctl status nerveforge
journalctl -u nerveforge -n 30       # the banner prints the token and the panel port
curl -s http://127.0.0.1:8766/api/health
```

The health endpoint needs no token and answers `{"ok": true, "service":
"nerveforge"}`. The token itself is in the journal, once, at startup.

---

## Which one

| You want | Use |
|---|---|
| A quick look, or a disposable instance | `docker run` |
| The agent to work on one project directory | compose, with `/workspace` mounted |
| A long-lived host with a proper unit and journal | Ansible, `source` mode |
| Reuse an existing Docker host | Ansible, `image` mode |

Neither option opens a tunnel by default. That decision is yours to make and it
is the one worth thinking about.
