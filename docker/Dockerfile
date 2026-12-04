# NerveForge in a container.
#
# The image looks small and boring on purpose. NerveForge is standard-library
# Python, so there is nothing to install beyond the interpreter and the two
# tunnel binaries it may want to start.
#
# What this container is: a bridge that runs arbitrary commands and edits files
# in a workspace. That is the product, not a flaw. Read SECURITY.md before you
# publish one on the internet, and mount the data directory on a volume that
# survives a restart — the token lives there.
#
#   docker build -f docker/Dockerfile -t nerveforge .
#   docker run --rm -it -p 8766:8766 -v nf-data:/data nerveforge
#
# Port 8766 is the panel and the public API. Port 8767 is the admin listener
# (token and passphrase delivery); it binds the container's own loopback and is
# not reachable from the host. Take the token from `docker logs` (the banner)
# or `/data/config/token` and paste it into the panel's Settings.
FROM python:3.12-slim

ARG NERVEFORGE_UID=10001
ARG NERVEFORGE_GID=10001

# Labels are metadata a platform reads without running the image: an audit
# tool should be able to answer "what is this, which version, where did it come
# from, what licence, and when was it built" from the labels alone. The OCI
# names are the standard; the rest mirror them so `docker inspect` stays legible.
ARG NERVEFORGE_VERSION=0.0.0
ARG NERVEFORGE_REVISION=unknown
ARG NERVEFORGE_CREATED=unknown

LABEL org.opencontainers.image.title="NerveForge" \
      org.opencontainers.image.description="AI agent gateway: a local terminal behind one bearer token" \
      org.opencontainers.image.source="https://github.com/foursecondfivefour/NerveForge" \
      org.opencontainers.image.url="https://github.com/foursecondfivefour/NerveForge" \
      org.opencontainers.image.documentation="https://github.com/foursecondfivefour/NerveForge/blob/main/docs/DEPLOY.md" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.vendor="foursecondfivefour" \
      org.opencontainers.image.version="${NERVEFORGE_VERSION}" \
      org.opencontainers.image.revision="${NERVEFORGE_REVISION}" \
      org.opencontainers.image.created="${NERVEFORGE_CREATED}" \
      org.opencontainers.image.base.name="docker.io/library/python:3.12-slim" \
      com.github.foursecondfivefour.nerveforge.tunnel-default="none" \
      com.github.foursecondfivefour.nerveforge.audit="commands are hashed into /data/uzhas.jsonl; see SECURITY.md"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/home/nerveforge \
    NERVEFORGE_DATA_DIR=/data \
    NERVEFORGE_CONFIG_DIR=/data/config \
    NERVEFORGE_WORKSPACE=/workspace \
    NERVEFORGE_BIND=0.0.0.0

# The build has to work on a runner that is slow, cold and occasionally offline
# from github.com. `wheel` is installed explicitly because pip needs `bdist_wheel`
# to build this project, and a fresh environment does not reliably have it.
#
# cloudflared is optional and its absence must not fail the build: the bridge
# runs on 127.0.0.1 only when it is missing, which is the honest default for a
# container anyway. Set CLOUDFLARED_VERSION=skip to build with no tunnel binary.
#
# The binary is checked against the SHA-256 Cloudflare publishes in the notes of
# that release, the same rule the in-app downloader follows; it used to be
# installed unverified. Changing CLOUDFLARED_VERSION means changing both sums.
ARG CLOUDFLARED_VERSION=2024.12.2
ARG CLOUDFLARED_SHA256_AMD64=5237675a5e806120729acc78c5be02f9db5f406717699587abfa72b49b39fe40
ARG CLOUDFLARED_SHA256_ARM64=96e8f95e878c1d4154d91c42781749ab66ca8088f1f3e6e6bc78c25c921e6b64
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl; \
    pip install --no-cache-dir "setuptools>=61" wheel; \
    arch="$(dpkg --print-architecture)"; \
    case "$arch" in \
      amd64) cf_arch=amd64; cf_sum="$CLOUDFLARED_SHA256_AMD64" ;; \
      arm64) cf_arch=arm64; cf_sum="$CLOUDFLARED_SHA256_ARM64" ;; \
      *) echo "unsupported arch: $arch" >&2; exit 1 ;; \
    esac; \
    if [ "$CLOUDFLARED_VERSION" != "skip" ]; then \
      curl -fsSL --retry 5 --retry-delay 3 --retry-all-errors \
        "https://github.com/cloudflare/cloudflared/releases/download/${CLOUDFLARED_VERSION}/cloudflared-linux-${cf_arch}" \
        -o /usr/local/bin/cloudflared; \
      echo "${cf_sum}  /usr/local/bin/cloudflared" | sha256sum -c -; \
      chmod +x /usr/local/bin/cloudflared; \
    else \
      echo "cloudflared skipped; the bridge will run on 127.0.0.1 only"; \
    fi; \
    apt-get purge -y --auto-remove curl; \
    rm -rf /var/lib/apt/lists/*

# A non-root user: the bridge warns about running as root, and a container is
# where that warning is easiest to ignore and most expensive.
RUN groupadd --gid "${NERVEFORGE_GID}" nerveforge \
 && useradd --uid "${NERVEFORGE_UID}" --gid "${NERVEFORGE_GID}" --create-home \
            --shell /usr/sbin/nologin nerveforge \
 && mkdir -p /data /workspace \
 && chown -R nerveforge:nerveforge /data /workspace

WORKDIR /opt/nerveforge
COPY pyproject.toml README.md VERSION ./
COPY src ./src
# --no-build-isolation: setuptools and wheel are installed above, so pip does not
# need to reach PyPI again in the middle of the build.
RUN pip install --no-cache-dir --no-build-isolation . \
 && python -c "import nerveforge, pathlib; p = pathlib.Path(nerveforge.__file__).parent; \
assert (p / 'static' / 'index.html').is_file(), 'panel missing from the package'"
RUN rm -rf /opt/nerveforge

USER nerveforge

# 8766 panel + public API. 8767 (token/passphrase) is not exposed.
#
# The bridge binds 0.0.0.0 for 8766 above (NERVEFORGE_BIND): a container's
# 127.0.0.1 is its own namespace, so the default would make a published port
# answer nothing. The admin listener on 8767 stays on that loopback on purpose:
# its Origin check stops browsers, not other processes, so the loopback bind is
# the real protection, and binding it wider would offer the token to every
# container on the same network. There is no proxy to it; the token comes from
# the logs.

# The probe checks meaning, not reachability: a 200 from a bridge whose panel
# directory is missing or whose token never loaded would otherwise look healthy
# while the operator sees an empty page. `ok` in the body is false in exactly
# those cases, and it is cheap — four stat/access calls, no token, no state walk.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import json,sys,urllib.request; \
r = urllib.request.urlopen('http://127.0.0.1:8766/api/health', timeout=4); \
d = json.load(r); \
sys.exit(0 if r.status == 200 and d.get('ok') is True else 1)"

# --tunnel none by default: a container that silently opens a public tunnel on
# start is a surprise, and this product has enough of those behind it already.
# Opt in with `--tunnel cloudflared` (or NERVEFORGE_TUNNEL=cloudflared).
ENV NERVEFORGE_TUNNEL=none
ENTRYPOINT ["sh", "-c", "exec nerveforge --tunnel \"${NERVEFORGE_TUNNEL:-none}\" --no-browser \"$@\"", "--"]
