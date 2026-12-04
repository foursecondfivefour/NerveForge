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
# Port 8766 is the panel and the public API. Port 8767 is the loopback admin
# listener (token and passphrase delivery); it is published on 127.0.0.1 only by
# the compose file, never on the tunnel.
FROM python:3.12-slim

ARG NERVEForge_UID=10001
ARG NERVEFORGE_GID=10001

LABEL org.opencontainers.image.title="NerveForge" \
      org.opencontainers.image.description="AI agent gateway: a local terminal behind one bearer token" \
      org.opencontainers.image.source="https://github.com/foursecondfivefour/NerveForge" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    HOME=/home/nerveforge \
    NERVEFORGE_DATA_DIR=/data \
    NERVEFORGE_WORKSPACE=/workspace

# cloudflared is optional: without it the bridge runs on 127.0.0.1 only, which is
# the honest default for a container. The binary is downloaded from Cloudflare's
# own release page, not from a mirror.
ARG CLOUDFLARED_VERSION=2024.12.2
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends curl ca-certificates; \
    arch="$(dpkg --print-architecture)"; \
    case "$arch" in \
      amd64) cf_arch=amd64 ;; \
      arm64) cf_arch=arm64 ;; \
      *) echo "unsupported arch: $arch" >&2; exit 1 ;; \
    esac; \
    curl -fsSL "https://github.com/cloudflare/cloudflared/releases/download/${CLOUDFLARED_VERSION}/cloudflared-linux-${cf_arch}" \
      -o /usr/local/bin/cloudflared; \
    chmod +x /usr/local/bin/cloudflared; \
    apt-get purge -y --auto-remove curl; \
    rm -rf /var/lib/apt/lists/*

# A non-root user: the bridge warns about running as root, and a container is
# where that warning is easiest to ignore and most expensive.
RUN groupadd --gid "${NERVEFORGE_GID}" nerveforge \
 && useradd --uid "${NERVEForge_UID}" --gid "${NERVEFORGE_GID}" --create-home \
            --shell /usr/sbin/nologin nerveforge \
 && mkdir -p /data /workspace \
 && chown -R nerveforge:nerveforge /data /workspace

WORKDIR /opt/nerveforge
COPY pyproject.toml README.md VERSION ./
COPY src ./src
COPY static ./static
RUN pip install --no-cache-dir . \
 && rm -rf /opt/nerveforge

USER nerveforge

# 8766 panel + public API, 8767 loopback bootstrap (token/passphrase)
EXPOSE 8766 8767

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; \
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8766/api/health', timeout=3).status == 200 else 1)"

# --tunnel none by default: a container that silently opens a public tunnel on
# start is a surprise, and this product has enough of those behind it already.
# Opt in with `--tunnel cloudflared` (or NERVEFORGE_TUNNEL=cloudflared).
ENV NERVEFORGE_TUNNEL=none
ENTRYPOINT ["sh", "-c", "exec nerveforge --tunnel \"${NERVEFORGE_TUNNEL:-none}\" --no-browser \"$@\"", "--"]
