# Social Video Downloader

Paste a link; the platform is detected automatically (YouTube, YouTube Shorts, Instagram, TikTok, X (Twitter), LinkedIn, Facebook, MX Player, other) and buttons change accordingly:
- YouTube / YouTube Shorts: video qualities low to high (MP4, with audio), separate MP3 audio (320/192/128/64 kbps), thumbnail (JPG, highest quality)
- Instagram Reels: full reel video in available qualities, separate MP3 audio (320/192/128/64 kbps), reel cover image (JPG)
- TikTok / X (Twitter) / LinkedIn / Facebook / other: video qualities, MP3 audio, cover/thumbnail where available. Public LinkedIn videos work in many cases; login-only LinkedIn videos cannot be downloaded.
- MX Player: detected, but MX Player videos are usually DRM-protected or login-only and cannot be downloaded; the app shows a clear message.

After Fetch, a playable preview WITH SOUND (reel/video player with cover poster) shows before download. Video-only streams are never used for preview: Instagram uses its combined progressive MP4, and YouTube (separate video/audio streams) previews through a server endpoint that merges video+audio with ffmpeg. If no sound preview is possible, the cover/thumbnail image shows instead.

Transcript: under the Transcript section, Download Transcript TXT (plain text) or Download Transcript SRT (with timestamps). Uses the video's subtitles or automatic captions where available (YouTube primarily; other platforms if they provide captions). Language preference: English first, then Hindi, then any available language; manual subtitles are preferred over auto captions within the same language. If a video has no captions, the app shows "No transcript or captions are available for this video" and the transcript buttons are disabled.

Free of cost, unlimited downloads, no ads, no paywall.

Public Instagram reels work without login in most cases. Reels from private accounts, or reels Instagram asks login for, cannot be downloaded and the app shows a clear message. Private and age-restricted YouTube videos cannot be downloaded. Platforms can still rate-limit or block some downloads from their side. YouTube sometimes bot-blocks datacenter server IPs; the app automatically tries several YouTube player clients (default, tv_embedded, tv, android, ios, web_safari, mweb, android_vr) without any account or cookies, and shows a clear message if YouTube still blocks the server.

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
- Instagram reel says login required: that reel/account is not public for anonymous download; try a public reel. Facebook login-only posts may also fail.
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
