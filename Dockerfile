# Build bgutil PO-token provider (helps yt-dlp mweb GVS requests;
# does not guarantee bypassing an IP bot block, but improves odds).
FROM node:22-slim AS potbuild
RUN apt-get update && apt-get install -y --no-install-recommends \
      git ca-certificates python3 make g++ \
    && rm -rf /var/lib/apt/lists/*
RUN git clone --single-branch --branch 2.0.2 \
      https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git /pot \
    && cd /pot/server && npm ci && npx tsc

FROM python:3.12-slim
# TARGETARCH is set by BuildKit (amd64 on Render); default keeps plain
# `docker build` without BuildKit working on x86_64.
ARG TARGETARCH=amd64
RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
# Cloudflare WARP egress for YouTube only: wgcf registers a free WARP
# identity at container start (start.sh) and wireproxy (userspace
# WireGuard, no TUN/root needed) exposes it as SOCKS5 127.0.0.1:1080.
# Pinned versions + SHA-256 from the upstream GitHub releases:
#   wgcf      v2.3.1  github.com/ViRb3/wgcf
#   wireproxy v1.1.3  github.com/windtf/wireproxy
RUN set -eu; \
    arch="${TARGETARCH:-amd64}"; \
    case "$arch" in \
      amd64) \
        wgcf_sha256=4fb7a136aa470ece11d17949c7db07b040ec9c604742dc8680bcf1889f85d0c8; \
        wireproxy_sha256=e88c1d090740373fc606c1bafd81d9a5eadc642cce5667616e20e9d7a444f51c ;; \
      arm64) \
        wgcf_sha256=710ab2d8ac145d81a4cf0c11bdb0e05914f77ae2a45f67b87e718d84b4cb7301; \
        wireproxy_sha256=370e00bd2167960d1ecd1c3c1439715bbaa94a0a110a2040468670c9af6021b6 ;; \
      *) echo "unsupported TARGETARCH: $arch" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /tmp/wgcf \
      "https://github.com/ViRb3/wgcf/releases/download/v2.3.1/wgcf_2.3.1_linux_${arch}"; \
    echo "${wgcf_sha256}  /tmp/wgcf" | sha256sum -c -; \
    curl -fsSL -o /tmp/wireproxy.tar.gz \
      "https://github.com/windtf/wireproxy/releases/download/v1.1.3/wireproxy_linux_${arch}.tar.gz"; \
    echo "${wireproxy_sha256}  /tmp/wireproxy.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/wireproxy.tar.gz -C /tmp wireproxy; \
    install -m 0755 /tmp/wgcf /usr/local/bin/wgcf; \
    install -m 0755 /tmp/wireproxy /usr/local/bin/wireproxy; \
    rm -f /tmp/wgcf /tmp/wireproxy /tmp/wireproxy.tar.gz; \
    wgcf --help >/dev/null; \
    wireproxy -v
# Node runtime + built PO-token server (same container, localhost only).
# Node 22+ is also a yt-dlp EJS JavaScript runtime (enabled in app.py);
# Deno (yt-dlp's default runtime) is installed by the yt-dlp[deno] extra
# in requirements.txt, so both engines are present at no extra cost.
COPY --from=potbuild /usr/local/bin/node /usr/local/bin/node
COPY --from=potbuild /pot/server /opt/bgutil-server
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && node --version \
    && python -c "import shutil,sys,os; d=shutil.which('deno') or os.path.join(os.path.dirname(sys.executable),'deno'); print('deno:',d); assert os.path.isfile(d), 'deno runtime missing'" \
    && python -c "import socks; print('PySocks:', socks.__version__)"
COPY app.py README.md start.sh ./
RUN mkdir -p downloads && chmod +x start.sh
ENV BGUTIL_POT_URL=http://127.0.0.1:4416
# YouTube yt-dlp traffic goes through the WARP SOCKS5 proxy started by
# start.sh; app.py checks reachability and falls back to direct if the
# proxy is down. Instagram/Pinterest always go direct. Set
# WARP_ENABLED=0 and YT_PROXY= (empty) to disable.
ENV YT_PROXY=socks5://127.0.0.1:1080
CMD ["sh", "start.sh"]
