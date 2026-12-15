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
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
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
    && python -c "import shutil,sys,os; d=shutil.which('deno') or os.path.join(os.path.dirname(sys.executable),'deno'); print('deno:',d); assert os.path.isfile(d), 'deno runtime missing'"
COPY app.py README.md start.sh ./
RUN mkdir -p downloads && chmod +x start.sh
ENV BGUTIL_POT_URL=http://127.0.0.1:4416
CMD ["sh", "start.sh"]
