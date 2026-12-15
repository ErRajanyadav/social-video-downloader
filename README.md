# Social Video Downloader

Paste a link; the platform is detected automatically (YouTube, YouTube Shorts, Instagram, Pinterest, TikTok, X (Twitter), LinkedIn, and any public photo/video website) and buttons change accordingly:
- YouTube / YouTube Shorts: video qualities low to high (MP4, with audio), separate MP3 audio (320/192/128/64 kbps), thumbnail (JPG, highest quality)
- Instagram Reels: full reel video in available qualities, separate MP3 audio (320/192/128/64 kbps), reel cover image (JPG)
- Pinterest: photo pins (full-quality photo download) and video pins (video qualities, MP3 audio, photo).
- TikTok / X (Twitter) / LinkedIn / any other website: video qualities, MP3 audio, photo/cover where the public page exposes it (yt-dlp generic extractor, direct media links, og:video/og:image). Public LinkedIn videos work in many cases; login-only videos cannot be downloaded. DRM-protected content cannot be downloaded.

After Fetch, a playable preview WITH SOUND (reel/video player with cover poster) shows before download. Video-only streams are never used for preview: Instagram uses its combined progressive MP4, and YouTube (separate video/audio streams) previews through a server endpoint that merges video+audio with ffmpeg. If no sound preview is possible, the cover/thumbnail image shows instead.

Transcript: under the Transcript section, Download Transcript TXT (plain text) or Download Transcript SRT (with timestamps). Uses the video's subtitles or automatic captions where available (YouTube primarily; other platforms if they provide captions). Language preference: English first, then Hindi, then any available language; manual subtitles are preferred over auto captions within the same language. If a video has no captions, the app shows "No transcript or captions are available for this video" and the transcript buttons are disabled.

Free of cost, unlimited downloads, no ads, no paywall.

Public Instagram reels work without login in most cases. Reels from private accounts, or reels Instagram asks login for, cannot be downloaded and the app shows a clear message. Private and age-restricted YouTube videos cannot be downloaded. Platforms can still rate-limit or block some downloads from their side. YouTube sometimes bot-blocks datacenter server IPs; the app automatically tries several YouTube player clients (mweb with PO token, android_vr, default, web_safari, ios, android, tv) without any account or cookies, and shows a clear message if YouTube still blocks the server.

Download only your own videos or content you have permission to download.

## Run on Windows laptop

1. Install Python from https://www.python.org/downloads/ and tick "Add Python to PATH" during install.
2. Install ffmpeg (needed for MP3 audio and merging high quality video):
   - Open PowerShell and run: `winget install ffmpeg`
   - Close and reopen PowerShell after install.
3. Unzip this folder anywhere, for example Desktop.
4. Double-click `run.bat`. First time it installs Flask and yt-dlp automatically (needs internet, 1-2 minutes).
5. Open browser: http://127.0.0.1:5000
6. Paste video link, click Fetch Video, then choose a quality under Video Quality / Audio Quality, download the thumbnail/cover, or download the transcript (TXT/SRT) if captions are available.
7. To stop: close the black window, or press Ctrl+C in it.

Downloaded files also stay in the `downloads` folder inside this project.

## Run manually (any OS)

```
python -m venv venv
venv\Scripts\pip install -r requirements.txt   (Windows)
./venv/bin/pip install -r requirements.txt      (Mac/Linux)
python app.py
```

## If a download fails

- Private video: cannot download.
- Age-restricted video: needs YouTube sign-in, cannot download here.
- Instagram reel says login required: that reel/account is not public for anonymous download; try a public reel.
- Update yt-dlp: `venv\Scripts\pip install -U yt-dlp`

## YouTube fallback (live server)

YouTube sometimes bot-blocks datacenter IPs (for example the free Render
server) even though the same link works on a laptop. When yt-dlp gets that
bot check, the app automatically falls back to a public Invidious instance
API (default https://yt.chocolatemoo53.com, the official-list instance with
its API open; override with the INVIDIOUS_INSTANCES environment variable,
comma-separated) to fetch video info, streams and captions, then downloads
and merges with ffmpeg as usual. No cookies or account are used.

Limits: this is best-effort. Public instances can rate-limit, go offline, or
be blocked by YouTube themselves, in which case YouTube may still fail on the
live server while working in the laptop version. Cobalt public APIs require
auth/Turnstile and Piped public APIs were mostly down or bot-blocked when
tested on 15 Dec 2026; a few Piped APIs are still raced as last resorts
(override with PIPED_INSTANCES).

IPv4 fix (15 Dec 2026): the live diag showed yt.chocolatemoo53.com failing
with Errno 101 Network unreachable. That host is dual-stack (A + AAAA) and
Render has no IPv6 route, so Python picked the unreachable IPv6 address.
The app now resolves only A records (AF_INET, DNS-over-HTTPS fallback) and
connects over IPv4 while keeping TLS SNI and Host set to the real hostname,
for Invidious/Piped APIs, captions, thumbnails and stream downloads, with
plain urllib as fallback. If a direct googlevideo stream download fails, it
retries through the Invidious instance proxy (/latest_version?local=true).

## Live YouTube block: diagnosis (15 Dec 2026)

If YouTube works on laptop but not on the live Render site, open:
`https://social-video-downloader-88o0.onrender.com/api/diag/youtube?v=jNQXAC9IVRw`
It reports, from the server IP itself, which Invidious/Piped instances answer
(ok / HTTP 403 / timeout), the IPv4 address used for each
(ipv4.via = ipv4-direct on Render), and whether the bgutil PO-token
provider is on.
Server logs (Render dashboard) now log every yt-dlp client failure and every
Invidious instance failure instead of hiding them.

The Docker image also runs a bgutil PO-token provider on localhost
(127.0.0.1:4416, never exposed) with the matching yt-dlp plugin, which helps
mweb GVS requests. It does not guarantee bypassing an IP bot block. If
YouTube still blocks the Render IP and all public Invidious instances refuse
that IP, the remaining options are a different free host (new IP) or the
laptop version.

Windows: if `run.bat` ever showed `ModuleNotFoundError: No module named
'flask'`, use the latest zip. run.bat now finds py/python, recreates a broken
venv, and always installs requirements when Flask/yt-dlp are missing.

## Website design (15 Dec 2026)

Professional downloader-site layout: sticky header with navigation, clean
hero with a big paste box (Paste button + Fetch Video, Enter key works),
platform chips, trust points, then Features, How It Works (3 steps),
Supported Platforms, FAQ and footer sections. After Fetch, the result card
shows preview with sound on the left and Video Quality, Audio Quality,
Thumbnail/Cover and Transcript download groups on the right (stacked on
mobile). Original design and text, mobile responsive.

## YouTube blocked fallback (oEmbed + thumbnail + timedtext)

If yt-dlp and the Invidious/Piped fallback are both bot-blocked for a
YouTube link (typical on a datacenter IP), Fetch still returns a usable
result instead of only an error, with no YouTube API key needed:

- Video ID extracted from the link (watch, youtu.be, Shorts, live, embed)
- Title and channel via YouTube oEmbed
- Thumbnail download: `https://img.youtube.com/vi/VIDEO_ID/maxresdefault.jpg`,
  falling back to `hqdefault.jpg`
- Preview via the official YouTube iframe embed player
- Transcript attempt via the timedtext captions endpoints
  (`/api/timedtext?type=list`, then the best track in json3, English first,
  then Hindi; TXT and SRT). Availability is only claimed after cues are
  actually fetched, because YouTube sometimes returns an empty timedtext
  body.
- Video/audio buttons are shown disabled with a clear note that video and
  audio download is blocked on this server right now; thumbnail and
  transcript sections stay active. YouTube video download works in the
  laptop version.

## Research fixes (15 Dec 2026, evening)

- yt-dlp latest with `yt-dlp[default,curl-cffi,deno]`: `[default]` pulls the
  matching yt-dlp-ejs challenge-solver scripts, `[deno]` installs the Deno
  JavaScript runtime yt-dlp enables by default. Docker also ships Node 22+
  (for the bgutil PO-token server), and app.py now explicitly enables both
  deno and node via `js_runtimes` (previously Node was present but never
  enabled for yt-dlp, so YouTube JS challenges could not be solved).
  `remote_components: ejs:github` is allowed only as a safety net.
- YouTube player-client order: mweb first (bgutil PO token mainly helps
  mweb), then android_vr, then yt-dlp default clients, web_safari with
  Chrome impersonation, ios, android, tv. The old tv_embedded pin is removed.
- Gentle pacing: sleep between YouTube requests, 1-3s before downloads,
  single concurrent fragment, max 2 extraction/download jobs at once
  (queue), and a simple per-IP fetch rate limit.
- YouTube blocked fallback kept: oEmbed title, thumbnail download, iframe
  embed preview, timedtext transcript attempt.
- Honest limit: these fixes solve the JS-challenge/format problem, not an
  IP reputation block. If YouTube still bot-blocks the live server IP, the
  remaining options are cookies from a throwaway account (account risk),
  a residential proxy (paid), a different host/IP, or the laptop/home-IP
  version. A YouTube Data API key does not provide downloads.

## Pinterest and any-website photo/video (15 Dec 2026)

- Pinterest detection (pinterest.com, regional domains, pin.it): video pins
  via yt-dlp's Pinterest extractor (qualities, MP3, photo); photo pins via
  og:image upgraded to i.pinimg.com/originals full quality, with a
  Download Photo button.
- Any other public website link (including VFX/stock/video sites): yt-dlp
  generic extractor first, then direct media URL (.mp4/.webm/.mov/.jpg/
  .png/.webp/.gif) and og:video / og:image / twitter:image metadata
  fallback. Only public media works; login-only and DRM-protected content
  cannot be downloaded and is not promised.
- Facebook and MX Player removed from the website UI, chips and supported
  list at Raj Sir's request.

## Cloudflare WARP proxy for YouTube (Docker / live server)

YouTube bot-blocks many datacenter IPs, so in Docker the app routes only
yt-dlp YouTube extraction/download through a free Cloudflare WARP tunnel:

- Dockerfile installs pinned, SHA-256-verified binaries: wgcf v2.3.1
  (github.com/ViRb3/wgcf) and wireproxy v1.1.3
  (github.com/windtf/wireproxy), amd64 and arm64.
- warp-up.sh (called by start.sh) registers a free WARP identity
  (`wgcf register --accept-tos`), generates the WireGuard profile, pins
  the endpoint to an IPv4 address (Render has no IPv6 route), and runs
  wireproxy, a userspace WireGuard client (no TUN device or root
  needed), as SOCKS5 on 127.0.0.1:1080. It then verifies the tunnel
  with Cloudflare's trace endpoint (`warp=on`) and logs the result.
  Identity files stay in a private directory with 600 permissions and
  are never logged or committed; on Render's ephemeral filesystem a
  fresh identity is registered on each deploy/restart.
- Blocking is per-video/per-client: one video can show the blocked
  fallback while another works on the same WARP IP. So via WARP the
  app tries more player clients in order (default, android_vr, ios,
  tv_embedded, tv, web_safari with impersonation, mweb) - sequential,
  extra clients only run when earlier ones are bot-blocked. If every
  client is still bot-blocked, it rotates the WARP identity ONCE
  (`sh warp-up.sh rotate`: kill wireproxy, delete the registration,
  register fresh for a new egress IP, restart, verify `warp=on`) and
  retries the strongest 3 clients. Rotation is cooldown-guarded
  (once per 3 minutes) so Cloudflare registration is never hammered.
- app.py reads `YT_PROXY` (Docker default `socks5://127.0.0.1:1080`,
  PySocks provides yt-dlp SOCKS support) and applies it to YouTube
  yt-dlp attempts only. Instagram, Pinterest and all other platforms
  always go direct. If the proxy is unreachable or a proxy error occurs,
  YouTube falls back to a direct connection instead of failing.
- Disable with `WARP_ENABLED=0` and `YT_PROXY=` (empty). Check live
  status at `/api/diag/youtube` (`yt_proxy_configured`,
  `yt_proxy_reachable`).

Honest limit: WARP egress is a Cloudflare network IP, not a home or
residential IP. It changes the egress address YouTube sees, which can
help when the host IP is bot-blocked, but YouTube may still block WARP
ranges; there is no guarantee. The laptop version (home IP) remains the
most reliable YouTube route.

## Free-tier memory fix (15 Dec 2026, night)

The Render free instance (~512 MB RAM) was dying during YouTube
extraction via WARP, returning an HTML 502. Footprint reduced:

- Gunicorn: 1 worker x 2 threads (was 4), `--max-requests 50` worker
  recycling so leaked yt-dlp/JS-engine memory cannot accumulate to OOM,
  `--timeout 600` kept for long downloads.
- bgutil PO-token Node sidecar OFF when WARP is on (WARP egress IP is
  the fix); it only runs with `WARP_ENABLED=0` or `BGUTIL_ENABLED=1`.
  app.py also only sends the PO-token extractor arg in that case.
- One JS runtime only: Node from the Docker image (`yt-dlp[deno]`
  extra dropped; Deno remains a laptop fallback if already installed).
- YouTube via WARP: default client first (one attempt in the common
  case); more clients + one WARP identity rotation only when blocked
  (see WARP section). A genuinely low-res video (max <360p) is
  accepted immediately instead of burning every client.
- Lighter yt-dlp opts: no comments, no sidecar files, no playlist
  expansion, skip HLS + translated subtitles (DASH kept for HD),
  socket timeout 15s, fewer retries, 1 concurrent fragment, no runtime
  GitHub component fetch.
- ONE extraction/download at a time (lock, 60s queue), then a JSON
  503 "busy" error. Invidious/Piped fallback race capped at 3 threads.
- All `/api/*` errors are JSON (never HTML), and the page tolerates a
  non-JSON response (e.g. Render HTML 502 while restarting) with a
  clear "wait a minute" message.

## Video download OOM fix (15 Dec 2026, later)

Fetch/audio/transcript/thumbnail passed via WARP, but a 360p video
download restarted the instance: the old selector `<format_id>+bestaudio`
forced an ffmpeg merge even when the chosen format already had sound,
and yt-dlp's merger adds `-movflags +faststart`, a second pass over
the whole file. Fixed, memory stays flat at any file size:

- Progressive combined format preferred at the chosen quality
  (YouTube format 18 at 360p; the quality list itself now prefers a
  combined format over video-only at the same size), so no merge runs
  at all. A combined format is only preferred at exactly the chosen
  height - HD is never silently downgraded to 360p to avoid merging.
- Merge only when unavoidable (HD): ffmpeg `-threads 1` in/out,
  `-filter_threads 1`, `-max_muxing_queue_size 512`, and
  `-movflags -faststart` cancelling yt-dlp's `+faststart` pass
  (verified: moov stays at the end, file plays everywhere). Same
  low-memory args for MP3 extraction, preview remux and the
  Invidious fallback merge.
- Downloads land on disk (8 KB copy buffer; 1 MB Range requests,
  streamed to disk, not held in RAM) and are streamed to the browser
  in 64 KB chunks from
  a private per-request directory, then deleted. Nothing loads the
  file into RAM.
- Transient network truncation mid-download now retries (another
  client resumes from the `.part` file; 5 transfer retries).

## 502 restart-gap fix (15 Dec 2026, night)

After video+audio downloads worked, clicking Thumbnail/Transcript
could show Render's 502 page. Three causes, all fixed:

- Gunicorn `--max-requests 50` recycled the only worker right after
  a few downloads. Removed (opt back in with `GUNICORN_MAX_REQUESTS`
  only if a leak is proven). Now 1 worker x 4 threads, `--preload`
  so a replacement worker starts fast; extra threads serve page,
  health and cached thumbnail/transcript while a download streams.
- WARP registration/handshake ran BEFORE gunicorn, so on every
  instance restart the port stayed closed for up to a minute (502).
  WARP now starts in the background in parallel; gunicorn opens the
  port immediately, and the first YouTube extraction waits briefly
  for the tunnel inside app.py instead of falling back to the
  bot-blocked direct IP. `GET /api/health` answers instantly and
  reports whether the WARP proxy is reachable yet.
- Thumbnail/Transcript clicks re-ran the full yt-dlp extraction
  even though Fetch had just extracted the same video. Fetch now
  caches a slim info dict (formats, caption tracks, thumbnail
  URLs) per video id in memory + JSON on disk (30 min TTL,
  `INFO_CACHE_TTL`), and finished transcript TXT/SRT plus thumbnail
  image bytes are cached too. YouTube thumbnails are fetched from
  the fixed img.youtube.com URL with no extraction at all, and a
  YouTube transcript tries the light timedtext endpoints before
  any extraction. Video/audio downloads still extract fresh.
- The page downloads thumbnail/transcript via fetch with automatic
  retry on 502/503 and an on-page message, instead of navigating
  to an error page. CORS for the GitHub Pages frontend
  (errajanyadav.github.io) is in app.py, with `/api/health`.

## Speed fixes (16 Dec 2026)

Raj Sir reported the site felt very slow. Main causes: sequential
YouTube player clients (a slow/blocked first client burned its full
timeout before the next started), no gzip/cache headers on the page,
and the free instance sleeping between visits.

- Staggered parallel client race (info fetch only, never downloads):
  the strongest player client starts alone; only if it has not
  finished within `YT_RACE_DELAY` seconds (default 2.5) does the second
  client start in parallel, and the first good result wins. A
  360p-only result never beats waiting for the other racer. The
  common fast case still spawns exactly one JS engine, so Render
  free memory stays flat; `YT_RACE=0` disables the race. A losing
  racer thread cannot be killed in Python: it is daemonised, bounded
  by the same socket timeouts, and its result is discarded.
- Singleflight cache: concurrent fetches of the same link (double
  tap, paste-prefetch + Fetch click, two tabs) share one extraction.
  Info cache raised to 64 entries; cached fetches are exempt from
  the per-IP rate limit. After a fetch, thumbnail bytes and the
  transcript are warmed in the background (light calls only, never
  extraction) so those clicks are instant.
- Paste-prefetch: 300 ms after a valid link is pasted/typed, the page
  quietly fetches info in the background; pressing Fetch Video then
  answers from cache/singleflight instead of starting cold.
- Gzip for page/JSON/transcript text responses (never file
  downloads or preview streams), page minified at startup (CSS/HTML/
  JS whitespace only, JS logic byte-identical), strong ETag with
  304 revalidation, `Cache-Control: public, max-age=300,
  stale-while-revalidate=86400` on the page.
- Keep-alive: `GET /api/ping` (and `/ping`) returns a 2-byte `ok`
  with no proxy check or extraction, for external pingers; the page
  itself pings every 4 minutes while open so the free instance does
  not fall asleep between paste and download. Note: an external
  pinger is still needed to keep it awake when nobody has the page
  open, and Render free sleep policy can change.
- Removed the 0.5 s artificial `sleep_interval_requests` pacing and
  cached the JS-runtime lookup.

## YouTube blocked-again regression fix (16 Dec 2026)

Live YouTube video/audio blocked again, transcript failing, slow
first fetch. Root causes and fixes, all in app.py:

- Blocked-fallback results (title/thumbnail only, no formats) were
  cached as normal info for 30 minutes, so later fetches showed no
  qualities and dead download buttons. They are now flagged
  `_blocked_fallback` and never served from cache; the next fetch
  re-extracts. A cached YouTube entry with no formats is also a miss.
- WARP identity rotation only fired when the LAST error was a bot
  block and the proxy was still up. It now fires on ANY bot-block
  seen during the request (info race, sequential clients, and
  video/audio download), even if the proxy had fallen back to
  direct mid-request. Once per request, 180 s cooldown as before.
- Transcript timedtext went direct from the datacenter IP and got
  empty/blocked bodies. Timedtext, oEmbed and caption-file fetches
  now go through the WARP SOCKS5 tunnel first (manual SOCKS5
  handshake in app.py), direct only as fallback. An empty/blocked
  transcript result rotates the WARP identity once and retries, and
  a blocked caption-track file falls back to timedtext+rotation
  before returning an error.
- Qualities were hidden when format height arrived as a string,
  only in resolution/format_note, or only as a known YouTube itag.
  `_format_dimensions` recovers width/height from all of those;
  qualities dedupe by label (portrait 720x1280 = 720p, one button).
  The slim cache now keeps resolution/format_note/qualityLabel.
- Preview duration: server normalizes duration from numeric,
  numeric-string, lengthSeconds or duration_string; the page
  formats h:mm:ss (a 3:21:33 video no longer shows 201:33, float
  seconds no longer break the padding).
- Slow first fetch: the Invidious race no longer runs early and
  stalls up to 25 s before remaining WARP clients/rotation; it is
  the final fallback with a 10 s cap. Race stagger 4 s -> 2.5 s,
  paste-prefetch 700 ms -> 300 ms, WARP wait 25 s -> 12 s,
  timedtext attempts capped at 4 with 10 s timeouts.

Honest limit unchanged: WARP egress is a Cloudflare IP, not a home
IP; YouTube may block a fresh identity too. Rotation gives another
chance, not a guarantee. Live verification still needed after
deploy: fetch, video download, audio, thumbnail, transcript.

## False "not available" download fix (16 Dec 2026)

Fetch, thumbnail and transcript passed but video/audio download
failed with a false "not available". Root causes: a client-specific
"Video not available" / "Requested format is not available" error
was NOT retryable, so the download aborted on the first player
client (and the error message falsely said the video was removed);
the client that won the fetch was not remembered, so download
started again from a possibly blocked client; and a format_id
picked at fetch time could be stale in the download extraction's
format list.

Fixes, all in app.py:

- "not available" / "unavailable" / format errors / 403 / 429 are
  now retryable and count as a block: every other player client is
  tried, then the WARP identity rotates once and the strongest
  clients retry. Private/age-restricted still fail fast. Error
  text no longer claims the video was removed for format errors.
- The winning fetch client is cached (`_yt_client`) and tried
  first on download.
- On any download error, layered recovery (`_download_recovery`):
  1. cached format URL direct stream through the same WARP tunnel
     (signed googlevideo URLs are egress-IP bound; Range request,
     streamed to disk, combined format preferred, low-memory
     ffmpeg merge/MP3 only when needed; stale format_id falls
     back to chosen height/best);
  2. fresh info extraction (other clients, WARP rotation on
     block), then direct stream from the fresh format URLs;
  3. relaxed-selector download extraction (stale format_id
     dropped, height/best only, winning client first);
  4. one more fresh extraction + direct stream in case layer 3
     rotated the WARP identity (new IP needs newly signed URLs).

Mock-tested: retryable/block classification, preferred-client
ordering, stale-format picker, cached direct combined/audio/merge,
WARP stream bytes, client retry, rotation retry, all four recovery
layers, and the /api/download endpoint end to end. Live
verification still needed after deploy: fetch, then video and
audio download, thumbnail, transcript. Honest limit unchanged:
WARP is a Cloudflare IP, not a home IP; rotation is another
chance, not a guarantee.
