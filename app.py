import base64, copy, gzip, hashlib, html, http.client, json, logging, os, re, shutil, socket, ssl, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote, urlparse
from flask import Flask, request, jsonify, send_file, Response
import yt_dlp

def _host_is(host, domain):
    return host == domain or host.endswith("." + domain)

def detect_platform(url):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if _host_is(host, "youtube.com") or _host_is(host, "youtu.be"):
        if "/shorts/" in (parsed.path or ""):
            return "YouTube Shorts"
        return "YouTube"
    if _host_is(host, "instagram.com"):
        return "Instagram"
    if _host_is(host, "pinterest.com") or host == "pin.it" or ".pinterest." in host:
        return "Pinterest"
    if _host_is(host, "x.com") or _host_is(host, "twitter.com"):
        return "X (Twitter)"
    if _host_is(host, "tiktok.com"):
        return "TikTok"
    if _host_is(host, "linkedin.com"):
        return "LinkedIn"
    if _host_is(host, "vimeo.com"):
        return "Vimeo"
    if _host_is(host, "dailymotion.com") or host == "dai.ly":
        return "Dailymotion"
    if _host_is(host, "reddit.com") or host == "redd.it":
        return "Reddit"
    if _host_is(host, "snapchat.com"):
        return "Snapchat"
    if _host_is(host, "threads.net") or _host_is(host, "threads.com"):
        return "Threads"
    # Any other website (including VFX/stock/video sites): yt-dlp generic
    # extractor + og:video/og:image fallback decide if media is public.
    return "Other Website"

def is_youtube(platform):
    return platform in ("YouTube", "YouTube Shorts")

def cover_label(platform):
    if platform == "Instagram":
        return "Reel Cover"
    if is_youtube(platform):
        return "Thumbnail"
    if platform == "Pinterest":
        return "Photo"
    return "Photo / Cover"

def best_thumbnails(info):
    thumbs = [t for t in (info.get("thumbnails") or []) if t.get("url")]
    thumbs.sort(key=lambda t: (t.get("width") or 0) * (t.get("height") or 0), reverse=True)
    urls = [t["url"] for t in thumbs]
    if info.get("thumbnail") and info["thumbnail"] not in urls:
        urls.insert(0, info["thumbnail"])
    return urls

# ---- Transcript (subtitles / automatic captions) ----
def _lang_rank(lang):
    lang = (lang or "").lower()
    if lang == "en" or lang.startswith("en-"):
        return 0
    if lang == "hi" or lang.startswith("hi-"):
        return 1
    return 2

def pick_caption_track(info):
    """Best caption track: English, then Hindi, then any; manual before auto."""
    candidates = []
    for source_order, (key, label) in enumerate(
            (("subtitles", "Subtitles"), ("automatic_captions", "Auto captions"))):
        for lang, formats in (info.get(key) or {}).items():
            usable = [f for f in (formats or []) if f.get("url")]
            if not usable:
                continue
            ext_rank = {"json3": 0, "vtt": 1, "srt": 2, "srv3": 3, "ttml": 4}
            usable.sort(key=lambda f: ext_rank.get((f.get("ext") or "").lower(), 9))
            exact = 0 if (lang or "").lower() in ("en", "hi") else 1
            candidates.append(((_lang_rank(lang), source_order, exact, lang or ""),
                               {"language": lang, "source": label,
                                "format": usable[0]}))
    if not candidates:
        return None
    candidates.sort(key=lambda c: c[0])
    return candidates[0][1]

def transcript_meta(info):
    track = pick_caption_track(info)
    if not track:
        return {"transcript_available": False, "transcript_language": None,
                "transcript_source": None}
    return {"transcript_available": True,
            "transcript_language": track["language"],
            "transcript_source": track["source"]}

def _fetch_text(url):
    # YouTube caption files (googlevideo / youtube.com timedtext) are
    # bot-blocked from the datacenter IP just like extraction: go via
    # the WARP proxy first when it is up, direct only as fallback.
    host = (urlparse(url).hostname or "").lower()
    if any(h in host for h in ("youtube.com", "googlevideo.com",
                               "ytimg.com")):
        try:
            text = _fetch_text_via_warp(url, timeout=12)
            if text and text.strip():
                return text
        except Exception as e:
            log.warning("caption fetch via WARP failed host=%s err=%s; "
                        "trying direct", host, str(e)[:160])
    # Captions may live on dual-stack hosts (Invidious/googlevideo); force
    # IPv4 first so Render (no IPv6 route) does not die with Errno 101.
    try:
        _status, _headers, body, _diag = _https_get_ipv4(
            url, {"User-Agent": "Mozilla/5.0"}, timeout=30)
        return body.decode("utf-8", "replace")
    except Exception:
        pass
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
        with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
            return r.read().decode("utf-8", "replace")

def _clean_cue_text(text):
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()

def _parse_timestamp(value):
    value = value.strip().replace(",", ".")
    parts = value.split(":")
    try:
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        return float(value)
    except ValueError:
        return 0.0

def parse_captions(raw, ext):
    """Return [(start_seconds, end_seconds, text), ...] from caption data."""
    cues = []
    ext = (ext or "").lower()
    if ext == "json3" or raw.lstrip().startswith("{"):
        try:
            data = json.loads(raw)
        except Exception:
            data = {}
        for event in data.get("events") or []:
            text = _clean_cue_text("".join(
                seg.get("utf8", "") for seg in event.get("segs") or []))
            if not text:
                continue
            start = (event.get("tStartMs") or 0) / 1000.0
            dur = (event.get("dDurationMs") or 2000) / 1000.0
            cues.append((start, start + max(dur, 0.5), text))
        return cues
    if ext in ("vtt", "srt") or "-->" in raw:
        blocks = re.split(r"\n\s*\n", raw.replace("\r\n", "\n"))
        for block in blocks:
            m = re.search(r"(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{1,3})\s*-->\s*"
                          r"(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{1,3})", block)
            if not m:
                continue
            lines = [ln for ln in block.split("\n")
                     if "-->" not in ln and not ln.strip().isdigit()
                     and ln.strip() and not ln.startswith(("WEBVTT", "Kind:", "Language:"))]
            text = _clean_cue_text(" ".join(lines))
            if text:
                cues.append((_parse_timestamp(m.group(1)),
                             _parse_timestamp(m.group(2)), text))
        return cues
    # srv3 / ttml / srv1 XML-ish captions
    for m in re.finditer(r"<(?:p|text)\b([^>]*)>(.*?)</(?:p|text)>", raw, re.S):
        attrs, body = m.group(1), m.group(2)
        def _attr(name):
            mm = re.search(name + r'="([^"]+)"', attrs)
            return mm.group(1) if mm else None
        start_raw = _attr("t") or _attr("start") or _attr("begin") or "0"
        dur_raw = _attr("d") or _attr("dur") or "2000"
        try:
            start = float(start_raw)
            if start > 10000 or _attr("t"):  # srv3 uses milliseconds
                start /= 1000.0
            dur = float(dur_raw)
            if dur > 100 or _attr("d"):
                dur /= 1000.0
        except ValueError:
            start, dur = 0.0, 2.0
        text = _clean_cue_text(body)
        if text:
            cues.append((start, start + max(dur, 0.5), text))
    return cues

def transcript_txt(cues):
    lines = []
    for _, _, text in cues:
        if lines and (text == lines[-1] or text in lines[-1]):
            continue
        lines.append(text)
    body = " ".join(lines)
    body = re.sub(r"([.?!।])\s+", r"\1\n", body)
    return body.strip() + "\n"

def _srt_time(seconds):
    ms = int(round(max(seconds, 0) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

def transcript_srt(cues):
    out = []
    for i, (start, end, text) in enumerate(cues, 1):
        if end <= start:
            end = start + 2
        out.append(f"{i}\n{_srt_time(start)} --> {_srt_time(end)}\n{text}\n")
    return "\n".join(out)

app = Flask(__name__)
logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("downloader")
DOWNLOAD_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "downloads")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

# ---- JavaScript runtime for yt-dlp EJS challenge solver ----
# yt-dlp >=2025.11 needs a real JS engine + yt-dlp-ejs scripts (pulled by
# the [default] extra in requirements.txt) for full YouTube formats.
# Deno is enabled by yt-dlp by default; Node 22+ must be enabled
# explicitly, which the old code never did even though Docker already
# shipped Node for bgutil. Detect both (PATH, then beside the Python
# executable, where pip installs the deno binary) and pass explicitly.
def _find_js_runtime(name):
    found = shutil.which(name)
    if found:
        return found
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    for cand in (os.path.join(exe_dir, name), os.path.join(exe_dir, name + ".exe")):
        if os.path.isfile(cand):
            return cand
    return None

_JS_RUNTIMES_CACHE = None
def js_runtimes_opt():
    global _JS_RUNTIMES_CACHE
    if _JS_RUNTIMES_CACHE is not None:
        return dict(_JS_RUNTIMES_CACHE)
    # ONE runtime only (free-tier memory): Node is already in the Docker
    # image; Deno is only a fallback for laptop runs without Node.
    # Running both engines per extraction wastes RAM on Render free.
    forced = os.environ.get("JS_RUNTIME", "").strip().lower()
    names = (forced,) if forced in ("node", "deno") else ("node", "deno")
    for name in names:
        path = _find_js_runtime(name)
        if path:
            _JS_RUNTIMES_CACHE = {name: {"path": path}}
            return dict(_JS_RUNTIMES_CACHE)
    _JS_RUNTIMES_CACHE = {}
    return {}

def apply_yt_dlp_common_opts(opts, youtube=False):
    """Lightweight opts for Render free tier (~512 MB RAM).

    The instance was dying (HTML 502) during YouTube extraction: every
    player-client attempt spawns a JS engine for the EJS challenge, and
    comments / translated subtitles / HLS manifests bloat the info dict.
    Keep extraction lean: no comments, no sidecar files, no playlist
    expansion, short socket timeout, few retries, one fragment at a time.
    """
    runtimes = js_runtimes_opt()
    if runtimes:
        opts.setdefault("js_runtimes", runtimes)
    # ejs scripts ship with yt-dlp[default]; do NOT allow a GitHub fetch
    # at runtime (extra network + memory, and a hang risk on free tier).
    opts.setdefault("getcomments", False)
    opts.setdefault("writeinfojson", False)
    opts.setdefault("writedescription", False)
    opts.setdefault("writeannotations", False)
    opts.setdefault("writesubtitles", False)
    opts.setdefault("writeautomaticsub", False)
    opts.setdefault("noplaylist", True)
    opts.setdefault("socket_timeout", 15)
    opts.setdefault("retries", 2)
    opts.setdefault("fragment_retries", 2)
    opts.setdefault("extractor_retries", 1)
    opts.setdefault("concurrent_fragments", 1)
    # Downloads land on disk (outtmpl in DOWNLOAD_DIR), never in RAM:
    # 8 KB copy buffer keeps the footprint flat at any file size.
    # http_chunk_size is only the Range-request size (streamed to
    # disk in buffersize pieces, not held in RAM), so keep 1 MB:
    # smaller chunks mean more requests and more chances for a
    # truncated read to kill the download.
    opts.setdefault("http_chunk_size", 1048576)
    opts.setdefault("buffersize", 8192)
    # Low-memory ffmpeg when a merge/extract is unavoidable (HD
    # YouTube has no progressive format): one thread in and out, a
    # small muxing queue, and NO +faststart. yt-dlp's merger appends
    # "-movflags +faststart" itself, which makes ffmpeg do a second
    # pass over the whole file to relocate the moov atom - on Render
    # free that pass, on top of extraction, OOM-killed the instance
    # during a 360p download. Args here are appended after yt-dlp's,
    # and a later -movflags wins, so -faststart cancels it (verified:
    # moov stays at the end, file still plays everywhere).
    opts.setdefault("postprocessor_args", {
        "merger+ffmpeg_i": ["-threads", "1"],
        "merger+ffmpeg_o": ["-threads", "1", "-filter_threads", "1",
                            "-max_muxing_queue_size", "512",
                            "-movflags", "-faststart"],
        "extractaudio+ffmpeg_i": ["-threads", "1"],
        "extractaudio+ffmpeg_o": ["-threads", "1", "-filter_threads", "1"],
    })
    if youtube:
        opts.setdefault("sleep_interval_requests", 0)  # no artificial pacing: it only added latency
    return opts

# ---- YouTube-only proxy (Cloudflare WARP via wireproxy in Docker) ----
# start.sh registers a free WARP identity with wgcf and runs wireproxy as
# a userspace WireGuard client exposing SOCKS5 on 127.0.0.1:1080, then
# exports YT_PROXY=socks5://127.0.0.1:1080 (see Dockerfile). Only yt-dlp
# YouTube extraction/download uses it, so YouTube sees a Cloudflare WARP
# egress IP instead of the host's datacenter IP. Instagram, Pinterest and
# every other platform always go direct (proxy=""), and if the proxy is
# down YouTube falls back to a direct connection instead of failing.
# Honest limit: WARP egress is still a Cloudflare network IP, not a home /
# residential IP, so YouTube may still bot-block it. No guarantee.
_YT_PROXY_CACHE = {"url": None, "ok": False, "checked": 0.0}
_YT_PROXY_LOCK = threading.Lock()

def _mask_proxy(proxy):
    try:
        p = urlparse(proxy)
        if p.scheme and p.hostname and p.port:
            return f"{p.scheme}://{p.hostname}:{p.port}"
    except Exception:
        pass
    return "<invalid>"

def _youtube_proxy(wait_seconds=0):
    """YT_PROXY if set, valid and TCP-reachable (cached 30s), else None.

    start.sh now launches WARP in the BACKGROUND and execs gunicorn
    immediately, so the port opens at once (no Render 502 gap while
    the WARP handshake runs). The first YouTube extraction may
    therefore arrive before wireproxy is listening: with
    wait_seconds > 0 it polls briefly for the tunnel instead of
    instantly falling back to the bot-blocked direct IP. Light
    requests (page, health, cached thumbnail/transcript) never wait.
    """
    proxy = os.environ.get("YT_PROXY", "").strip()
    if not proxy:
        return None
    parsed = urlparse(proxy)
    if (parsed.scheme not in ("socks5", "socks5h", "http", "https")
            or not parsed.hostname or not parsed.port):
        log.warning("YT_PROXY invalid (%s); YouTube will go direct",
                    _mask_proxy(proxy))
        return None
    deadline = time.time() + max(0, wait_seconds)
    while True:
        now = time.time()
        with _YT_PROXY_LOCK:
            if (_YT_PROXY_CACHE["url"] == proxy
                    and now - _YT_PROXY_CACHE["checked"] < 30):
                if _YT_PROXY_CACHE["ok"]:
                    return proxy
                if now >= deadline:
                    return None
                # Negative cache from before WARP finished starting:
                # do not trust it while we are willing to wait.
                _YT_PROXY_CACHE.update(url=None, ok=False, checked=0.0)
        ok = False
        try:
            with socket.create_connection((parsed.hostname, parsed.port),
                                          timeout=2):
                ok = True
        except Exception as e:
            if now >= deadline:
                log.warning("YT_PROXY %s unreachable (%s); YouTube falling "
                            "back to direct connection",
                            _mask_proxy(proxy), e)
        with _YT_PROXY_LOCK:
            _YT_PROXY_CACHE.update(url=proxy, ok=ok, checked=time.time())
        if ok:
            return proxy
        if time.time() >= deadline:
            return None
        time.sleep(0.5)

def _invalidate_youtube_proxy():
    with _YT_PROXY_LOCK:
        _YT_PROXY_CACHE.update(url=None, ok=False, checked=0.0)

def _is_proxy_error(e):
    low = str(e).lower()
    return any(s in low for s in (
        "socks", "proxyerror", "proxy error", "tunnel connection failed",
        "failed to establish a new connection", "connection refused"))

# ONE extraction/download at a time: Render free is ~512 MB and a single
# yt-dlp + JS-engine extraction can spike past that; two at once OOM-kills
# the instance (HTML 502 for everyone). Extra requests queue briefly,
# then get a clean JSON "busy" error instead of a dead instance.
_EXTRACT_SEMAPHORE = threading.BoundedSemaphore(1)

class BusyError(RuntimeError):
    """Extraction queue full; caller should return HTTP 503 JSON."""
# Simple per-IP rate limit for /api/info (fetch spam protection).
_INFO_LAST = {}
_INFO_LOCK = threading.Lock()
def info_rate_limited(ip):
    now = time.time()
    with _INFO_LOCK:
        last = _INFO_LAST.get(ip, 0)
        _INFO_LAST[ip] = now
        if len(_INFO_LAST) > 500:
            _INFO_LAST.clear()
    return (now - last) < 0.8

def clean_error(e, url=""):
    msg = str(e)
    low = msg.lower()
    if is_youtube(detect_platform(url)) and any(s in low for s in (
            "sign in to confirm", "not a bot", "confirm you're not a bot",
            "confirm you’re not a bot", "bot check")):
        return ("YouTube is blocking this server right now with a bot check, so this "
                "YouTube link cannot be fetched here at the moment. Please try again "
                "after some time. Instagram, TikTok, LinkedIn and other platforms "
                "still work, and YouTube links work in the laptop version.")
    if is_youtube(detect_platform(url)) and any(s in low for s in (
            "no video formats", "requested format is not available",
            "format is not available", "no downloadable format")):
        # Client/format-specific failure, NOT proof the video is gone:
        # fetch often succeeds on another player client while the
        # download extraction hits this. Never tell the user the
        # video was removed for a format error.
        return ("YouTube did not return a downloadable format for this link "
                "from this server right now. Please try again in a minute, "
                "or try another quality.")
    if is_youtube(detect_platform(url)) and any(s in low for s in (
            "not available", "unavailable")):
        return ("YouTube returned 'not available' for this link from this "
                "server right now. Please try again in a minute.")
    if detect_platform(url) == "Instagram" and any(s in low for s in (
            "login", "log in", "cookies", "checkpoint", "empty media response",
            "rate-limit", "rate limit", "429", "403", "not available for anonymous")):
        return ("Instagram is asking for login for this reel, so it cannot be downloaded here. "
                "Public reels usually work; private-account reels cannot be downloaded.")
    if "Private video" in msg or "private" in msg.lower():
        return "This video is private, so it cannot be downloaded."
    if "age-restricted" in low or "confirm your age" in low or "age restricted" in low:
        return "This video is age-restricted and needs sign-in, so it cannot be downloaded here."
    if "not available" in msg.lower() or "unavailable" in msg.lower():
        return "This video is not available (removed, region-blocked, or wrong link)."
    if detect_platform(url) == "LinkedIn" and any(s in low for s in (
            "login", "log in", "cookies", "sign in", "403", "429", "not available")):
        return ("LinkedIn is asking for login for this video, so it cannot be downloaded here. "
                "Public LinkedIn videos sometimes work; login-only videos cannot be downloaded.")
    if "drm" in low:
        return "This video is DRM-protected, so it cannot be downloaded."
    if "Unsupported URL" in msg:
        return ("This link is not supported, or it has no public photo/video. Paste a YouTube, "
                "YouTube Shorts, Instagram, Pinterest, TikTok, X (Twitter), LinkedIn, or any "
                "public photo/video link. DRM-protected and login-only content cannot be downloaded.")
    return ("Could not fetch this link. Check that the link is correct and public, "
            "then try again.")

# YouTube sometimes bot-blocks datacenter IPs for some player clients but not
# others. Order (research, Dec 2026): mweb first because the bgutil PO-token
# provider mainly helps mweb GVS requests; android_vr next (often passes
# where web clients are bot-checked, sometimes lower quality); then the
# current yt-dlp default clients (no pin, so yt-dlp updates apply); then
# web_safari with Chrome impersonation, ios, android, tv. tv_embedded pin
# removed: it no longer reliably returns formats and pinning old clients
# hides yt-dlp's newer defaults. No cookies/account are used.
YOUTUBE_ATTEMPTS = [
    {"player_client": ["mweb"]},        # + bgutil PO token when available
    {"player_client": ["android_vr"]},
    {"player_client": ["default"]},
    {"player_client": ["web_safari"], "impersonate": True},
    {"player_client": ["tv"]},
]
# Via WARP the egress IP is the fix, so PO token/bgutil/deno are off.
# Default first: full formats when the IP passes, so the common case
# is still ONE attempt. The rest only run when YouTube bot-blocks
# that client for this video (Raj Sir's FGSx2D_kigk showed the blocked
# fallback while a song worked on the same WARP IP - blocking is
# per-video/per-client, not all-or-nothing). Attempts are sequential
# and each JS-engine spawn is freed before the next, so memory stays
# flat; only time grows, and only on blocked videos. mweb is last:
# without a PO token it usually returns 360p-only.
YOUTUBE_ATTEMPTS_WARP = [
    {"player_client": ["default"]},
    {"player_client": ["android_vr"]},
    {"player_client": ["ios"]},
    {"player_client": ["tv_embedded"]},
    {"player_client": ["tv"]},
    {"player_client": ["web_safari"], "impersonate": True},
    {"player_client": ["mweb"]},
]
# After a WARP identity rotation (new egress IP) only the strongest
# clients retry, to bound time/memory on an already-failed request.
YOUTUBE_ATTEMPTS_WARP_ROTATED = YOUTUBE_ATTEMPTS_WARP[:3]

def _is_retryable_youtube_error(e):
    low = str(e).lower()
    # Genuinely terminal states: another client/IP cannot help.
    if any(s in low for s in ("private video", "age-restricted",
                              "age restricted", "confirm your age")):
        return False
    return any(s in low for s in (
        "sign in to confirm", "not a bot", "no video formats",
        "page needs to be reloaded", "drm protected", "403", "429",
        "requested format is not available", "format is not available",
        # False "not available": one player client (often the first
        # download client) says the video/format is unavailable while
        # fetch just succeeded on another client. This used to abort
        # the download on the FIRST client with a false "removed"
        # message; now every other client gets its chance, then
        # WARP rotation, then cached-format direct stream.
        "not available", "unavailable", "forbidden",
        "unable to download video data", "unable to download webpage",
        "urlopen error", "remote end closed", "connection aborted",
        "server disconnected", "read timed out",
        # Transient network truncation mid-download: another client
        # attempt resumes from the .part file on disk instead of
        # failing the whole download (seen locally: "93689 bytes
        # read, 155555 more expected. Giving up after 2 retries").
        "bytes read", "more expected", "incomplete read",
        "connection reset", "timed out", "eof occurred"))

def _is_youtube_block_error(e):
    """Bot-block of this egress IP (worth a WARP identity rotation),
    as opposed to private/age/DRM videos where a new IP cannot help."""
    low = str(e).lower()
    if any(s in low for s in ("private video", "age-restricted",
                              "age restricted", "confirm your age")):
        return False
    return any(s in low for s in (
        "sign in to confirm", "not a bot", "confirm you're not a bot",
        "confirm you’re not a bot", "bot check", "403", "429",
        "not available", "unavailable", "no video formats",
        "requested format is not available", "forbidden"))

# WARP identity rotation: at most once per request, and at most once
# per cooldown window overall, so a run of blocked videos cannot
# hammer Cloudflare registration (429 risk) or churn wireproxy.
_WARP_ROTATE_LOCK = threading.Lock()
_WARP_LAST_ROTATE = {"at": 0.0}
WARP_ROTATE_COOLDOWN = 180  # seconds

def _rotate_warp_identity():
    """Restart wireproxy with a fresh free WARP registration (new
    egress IP) via warp-up.sh. Only when YT_PROXY is the local
    wireproxy SOCKS5 and the script/binaries exist (Docker/Render);
    on a laptop this is a no-op. Returns True if the tunnel is back
    up and verified. Identity files are never read or logged here."""
    proxy = os.environ.get("YT_PROXY", "").strip()
    parsed = urlparse(proxy)
    if (parsed.scheme not in ("socks5", "socks5h")
            or parsed.hostname not in ("127.0.0.1", "localhost")):
        return False
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "warp-up.sh")
    if not os.path.isfile(script) or not shutil.which("wgcf") \
            or not shutil.which("wireproxy"):
        log.info("warp rotate skipped: warp-up.sh/wgcf/wireproxy missing")
        return False
    with _WARP_ROTATE_LOCK:
        now = time.time()
        if now - _WARP_LAST_ROTATE["at"] < WARP_ROTATE_COOLDOWN:
            log.info("warp rotate skipped: cooldown (%ss left)",
                     int(WARP_ROTATE_COOLDOWN - (now - _WARP_LAST_ROTATE["at"])))
            return False
        _WARP_LAST_ROTATE["at"] = now
        log.warning("youtube blocked via WARP on all clients; "
                    "rotating WARP identity once for a fresh egress IP")
        try:
            proc = subprocess.run(["sh", script, "rotate"],
                                  capture_output=True, text=True,
                                  timeout=90)
        except Exception as e:
            log.warning("warp rotate failed to run: %s", e)
            return False
        for line in (proc.stdout or "").splitlines():
            log.info("%s", line)
        if proc.returncode != 0:
            log.warning("warp rotate exit=%s; tunnel not verified",
                        proc.returncode)
            return False
    _invalidate_youtube_proxy()
    return _youtube_proxy(wait_seconds=10) is not None


# ---- Light YouTube text fetch via WARP (timedtext / oEmbed) ----
# Regression 15-16 Dec: transcript timedtext went DIRECT from the
# Render datacenter IP, so YouTube returned empty/blocked bodies even
# though yt-dlp extraction via WARP worked. These helpers fetch light
# youtube.com text through the same wireproxy SOCKS5 tunnel.
def _socks5_connect(proxy, host, port, timeout):
    """TCP connection to host:port through a SOCKS5 proxy (manual
    handshake, no auth or username/password). Raises on failure."""
    from urllib.parse import unquote
    pp = urlparse(proxy)
    raw = socket.create_connection((pp.hostname, pp.port), timeout=timeout)
    raw.settimeout(timeout)
    try:
        methods = b"\x00\x02" if pp.username else b"\x00"
        raw.sendall(b"\x05" + bytes([len(methods)]) + methods)
        resp = raw.recv(2)
        if len(resp) != 2 or resp[0] != 5 or resp[1] == 0xFF:
            raise RuntimeError("SOCKS5 handshake rejected")
        if resp[1] == 2:  # username/password
            user = unquote(pp.username or "").encode()
            pw = unquote(pp.password or "").encode()
            raw.sendall(b"\x01" + bytes([len(user)]) + user
                        + bytes([len(pw)]) + pw)
            resp = raw.recv(2)
            if len(resp) != 2 or resp[1] != 0:
                raise RuntimeError("SOCKS5 auth rejected")
        host_b = host.encode("idna")
        raw.sendall(b"\x05\x01\x00\x03" + bytes([len(host_b)]) + host_b
                    + int(port).to_bytes(2, "big"))
        head = raw.recv(4)
        if len(head) != 4 or head[1] != 0:
            raise RuntimeError(f"SOCKS5 connect failed rep="
                               f"{head[1] if len(head) > 1 else '?'}")
        atyp = head[3]
        if atyp == 1:
            raw.recv(4)
        elif atyp == 3:
            raw.recv(raw.recv(1)[0])
        elif atyp == 4:
            raw.recv(16)
        raw.recv(2)  # bound port
        return raw
    except Exception:
        raw.close()
        raise

def _fetch_text_via_warp(url, timeout=12):
    """GET url as text through the WARP SOCKS5 proxy. Raises if the
    proxy is down or the HTTP status is >= 400 (403/429 = blocked)."""
    proxy = _youtube_proxy(wait_seconds=10)
    if not proxy:
        raise RuntimeError("WARP proxy not reachable")
    if urlparse(proxy).scheme not in ("socks5", "socks5h"):
        raise RuntimeError("YT_PROXY is not SOCKS5")
    current = url
    for _hop in range(5):
        parsed = urlparse(current)
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        sock = _socks5_connect(proxy, host, port, timeout)
        if parsed.scheme == "https":
            sock = _tls_context().wrap_socket(sock, server_hostname=host)
        sock.settimeout(timeout)
        conn_cls = (http.client.HTTPSConnection
                    if parsed.scheme == "https"
                    else http.client.HTTPConnection)
        conn = conn_cls(host, port, timeout=timeout)
        conn.sock = sock
        try:
            conn.request("GET", path, headers={
                "User-Agent": BROWSER_HEADERS["User-Agent"],
                "Accept-Language": "en-US,en;q=0.9",
                "Accept-Encoding": "identity", "Connection": "close",
                "Host": parsed.netloc})
            resp = conn.getresponse()
            body = resp.read()
            if resp.status in (301, 302, 303, 307, 308) \
                    and resp.getheader("Location"):
                from urllib.parse import urljoin
                current = urljoin(current, resp.getheader("Location"))
                continue
            if resp.status >= 400:
                raise RuntimeError(f"HTTP {resp.status} via WARP from {host}")
            if (resp.getheader("Content-Encoding") or "").lower() == "gzip":
                body = gzip.decompress(body)
            return body.decode("utf-8", "replace")
        finally:
            conn.close()
    raise RuntimeError("too many redirects via WARP")

def _is_youtube_text_host(url):
    host = (urlparse(url).hostname or "").lower()
    return _host_is(host, "youtube.com") or _host_is(host, "youtu.be")


# ---- YouTube fallback via public Invidious instances ----
# Tested 2026-12-15 from sandbox: Cobalt public API needs JWT/Turnstile or
# returns error.api.youtube.login; Piped public APIs mostly down or bot-blocked
# (pipedapi.ducks.party returned SignInConfirmNotBotException). The Invidious
# instance yt.chocolatemoo53.com (only official-list instance with API open)
# returned full adaptive formats for rxnW4NN1w4U and jNQXAC9IVRw, and its
# googlevideo stream URLs downloaded (HTTP 206) from a different IP, so they
# are not strictly IP-bound. This is a best-effort fallback only: public
# instances can rate-limit or disappear. Override with INVIDIOUS_INSTANCES
# env (comma-separated). No cookies, no account, no DRM bypass.
DEFAULT_INVIDIOUS = [
    "https://yt.chocolatemoo53.com",      # only official-list instance with API open (Dec 2026)
    "https://invidious.tiekoetter.com",   # official list; API flag off, tried anyway
    "https://invidious.nerdvpn.de",       # official list; API flag off, tried anyway
    "https://inv.nadeko.net",             # official list; endpoint disabled/CAPTCHA, tried last
]
# Piped public APIs tested 15 Dec 2026: most down (502/521/410) and
# pipedapi.ducks.party answered but YouTube bot-blocked ITS IP. Kept as
# last-resort racers anyway: a different instance IP may pass later, and
# all of them are dual-stack, so the IPv4-forced client below applies.
DEFAULT_PIPED = [
    "https://pipedapi.ducks.party",
    "https://pipedapi.kavin.rocks",
    "https://pipedapi.leptons.xyz",
    "https://pipedapi.reallyaweso.me",
]

def youtube_video_id(url):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if _host_is(host, "youtu.be"):
        return parsed.path.strip("/").split("/")[0] or None
    m = re.search(r"/(?:shorts|live|embed|v)/([A-Za-z0-9_-]{6,})", parsed.path or "")
    if m:
        return m.group(1)
    from urllib.parse import parse_qs
    v = parse_qs(parsed.query).get("v") or []
    return v[0] if v else None


BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/131.0.0.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}

# ---- IPv4-forced HTTPS client ----
# Render live diag 15 Dec 2026: yt.chocolatemoo53.com failed with
# "URLError Errno 101 Network unreachable". That host (and tiekoetter,
# nerdvpn, nadeko, pipedapi.*) is dual-stack: A + AAAA both published.
# Render free instances have no IPv6 route, and Python/urllib happily
# picks the AAAA address first, so every Invidious call died before TLS
# even though a perfectly good A record exists (chocolatemoo53 A =
# 207.241.173.117, AAAA = 2602:fb54:1400::35 at diag time).
# Fix: resolve ONLY A records (getaddrinfo AF_INET, DNS-over-HTTPS as
# fallback), connect to that IPv4 address, but keep TLS SNI and the
# HTTP Host header set to the real hostname so virtual hosting and
# certificate validation work exactly as normal. If an https_proxy is
# configured (laptop/sandbox), tunnel with CONNECT to the IPv4 address
# first, then fall back to CONNECT hostname. Callers fall back to plain
# urllib if the IPv4 path fails for any other reason.
_A_CACHE = {}
_A_CACHE_LOCK = threading.Lock()
_LAST_HTTP_DIAG = {}

def _doh_a_records(host):
    """A records via DNS-over-HTTPS (Cloudflare, then Google)."""
    for url in (f"https://cloudflare-dns.com/dns-query?name={host}&type=A",
                f"https://dns.google/resolve?name={host}&type=A"):
        try:
            req = urllib.request.Request(
                url, headers={"accept": "application/dns-json",
                              "User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
            ips = [a["data"] for a in data.get("Answer") or []
                   if a.get("type") == 1 and a.get("data")]
            if ips:
                return ips
        except Exception as e:
            log.warning("DoH A lookup failed host=%s via=%s err=%s",
                        host, url.split("/")[2], e)
    return []

def resolve_ipv4(host, force_doh=False):
    """IPv4 addresses for host: AF_INET resolver first, DoH fallback."""
    now = time.time()
    with _A_CACHE_LOCK:
        cached = _A_CACHE.get(host)
    if cached and now - cached[0] < 600 and not force_doh:
        return list(cached[1]), cached[2]
    ips, source = [], "getaddrinfo-AF_INET"
    if _proxy_for(host):
        # Behind a proxy the local resolver may return split-horizon /
        # intercept addresses (sandbox returns 198.18.x.x); the real A
        # record from DoH is what CONNECT <ip> needs.
        ips = _doh_a_records(host)
        source = "dns-over-https"
    if not ips and not force_doh:
        try:
            ips = sorted({info[4][0] for info in socket.getaddrinfo(
                host, 443, socket.AF_INET, socket.SOCK_STREAM)})
            source = "getaddrinfo-AF_INET"
        except Exception as e:
            log.warning("AF_INET resolve failed host=%s err=%s", host, e)
    if not ips:
        ips = _doh_a_records(host)
        source = "dns-over-https"
    if ips:
        with _A_CACHE_LOCK:
            _A_CACHE[host] = (now, list(ips), source)
    return ips, source

def _tls_context():
    cafile = os.environ.get("SSL_CERT_FILE", "")
    if cafile and os.path.exists(cafile):
        return ssl.create_default_context(cafile=cafile)
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()

def _proxy_for(host):
    proxies = urllib.request.getproxies()
    proxy = proxies.get("https") or proxies.get("http")
    if not proxy:
        return None
    no_proxy = (os.environ.get("no_proxy") or os.environ.get("NO_PROXY") or "")
    if host.lower() in {x.strip().lower().lstrip(".")
                         for x in no_proxy.split(",") if x.strip()}:
        return None
    return proxy

def _connect_tls_ipv4(host, port, timeout):
    """TLS socket to host via an IPv4 address, SNI = real hostname.

    Returns (tls_socket, diag). Raises the last error if every A record
    (and the DoH retry) fails.
    """
    ctx = _tls_context()
    proxy = _proxy_for(host)
    if proxy:
        # Some egress proxies accept CONNECT <ip> but never complete TLS
        # (sandbox MITM proxy does exactly this); fail fast to urllib.
        timeout = min(timeout, 6)
    errors = []
    for force_doh in (False, True):
        ips, source = resolve_ipv4(host, force_doh=force_doh)
        if not ips:
            errors.append(f"no A record for {host} ({source})")
            continue
        for ip in ips:
            try:
                if proxy:
                    sock = _proxy_connect(proxy, ip, port, timeout)
                    via = "ipv4-proxy-connect"
                else:
                    sock = socket.create_connection((ip, port), timeout=timeout)
                    via = "ipv4-direct"
                sock.settimeout(timeout)
                tls = ctx.wrap_socket(sock, server_hostname=host)
                diag = {"host": host, "ipv4": ip, "ipv4_all": ips,
                        "resolve_source": source, "via": via, "sni": host}
                _LAST_HTTP_DIAG[host] = diag
                log.info("https ipv4 OK host=%s ip=%s via=%s source=%s",
                         host, ip, via, source)
                return tls, diag
            except Exception as e:
                errors.append(f"{ip}: {type(e).__name__}: {e}")
                log.warning("https ipv4 FAIL host=%s ip=%s err=%s", host, ip, e)
        # AF_INET addresses all failed: retry once with DoH A records
        # (covers a stale/broken local resolver). If DoH gives the same
        # list, the second pass is skipped by the cache check below.
        if not force_doh:
            doh_ips = _doh_a_records(host)
            if not doh_ips or set(doh_ips) <= set(ips):
                break
            with _A_CACHE_LOCK:
                _A_CACHE[host] = (time.time(), doh_ips, "dns-over-https")
    diag = {"host": host, "ipv4": None, "via": "ipv4-failed",
            "error": "; ".join(errors)[:300]}
    _LAST_HTTP_DIAG[host] = diag
    raise RuntimeError(f"IPv4 connect to {host} failed: " + "; ".join(errors))

def _proxy_connect(proxy_url, target_host, target_port, timeout):
    from urllib.parse import unquote
    p = urlparse(proxy_url if "://" in proxy_url else "http://" + proxy_url)
    raw = socket.create_connection((p.hostname, p.port or 3128), timeout=timeout)
    auth = ""
    if p.username:
        cred = f"{unquote(p.username)}:{unquote(p.password or '')}"
        auth = ("Proxy-Authorization: Basic "
                + base64.b64encode(cred.encode()).decode() + "\r\n")
    raw.sendall((f"CONNECT {target_host}:{target_port} HTTP/1.1\r\n"
                 f"Host: {target_host}:{target_port}\r\n{auth}"
                 "Proxy-Connection: Keep-Alive\r\n\r\n").encode())
    resp = b""
    while b"\r\n\r\n" not in resp and len(resp) < 16384:
        chunk = raw.recv(4096)
        if not chunk:
            break
        resp += chunk
    status = resp.split(b"\r\n", 1)[0].decode("utf-8", "replace")
    if " 200" not in status:
        raw.close()
        raise RuntimeError(f"proxy CONNECT {target_host}:{target_port} -> {status}")
    return raw

def _https_open_ipv4(url, headers, timeout):
    """Open an HTTPS GET over IPv4. Returns (response, conn, diag).

    Follows redirects (each hop re-resolves IPv4). Raises RuntimeError
    with the HTTP status on 4xx/5xx so callers can log e.g. 403.
    """
    current = url
    for _hop in range(6):
        parsed = urlparse(current)
        if parsed.scheme not in ("https", "http"):
            raise RuntimeError(f"unsupported scheme in {current[:80]}")
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        hdrs = dict(headers)
        hdrs["Host"] = parsed.netloc
        hdrs.setdefault("Accept-Encoding", "identity")
        hdrs.setdefault("Connection", "close")
        if parsed.scheme == "https":
            tls, diag = _connect_tls_ipv4(host, port, min(timeout, 15))
            tls.settimeout(timeout)
            conn = http.client.HTTPSConnection(host, port, timeout=timeout)
            conn.sock = tls
        else:
            ips, source = resolve_ipv4(host)
            if not ips:
                raise RuntimeError(f"no A record for {host}")
            sock = socket.create_connection((ips[0], port), timeout=timeout)
            diag = {"host": host, "ipv4": ips[0], "ipv4_all": ips,
                    "resolve_source": source, "via": "ipv4-direct", "sni": None}
            _LAST_HTTP_DIAG[host] = diag
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
            conn.sock = sock
        try:
            conn.request("GET", path, headers=hdrs)
            resp = conn.getresponse()
        except Exception:
            conn.close()
            raise
        if resp.status in (301, 302, 303, 307, 308) and resp.getheader("Location"):
            from urllib.parse import urljoin
            current = urljoin(current, resp.getheader("Location"))
            resp.read()
            conn.close()
            continue
        if resp.status >= 400:
            snippet = resp.read(200).decode("utf-8", "replace").strip()
            conn.close()
            raise RuntimeError(f"HTTP {resp.status} from {host} "
                               f"(ipv4 {diag.get('ipv4')}) {snippet[:120]}")
        return resp, conn, diag
    raise RuntimeError(f"too many redirects for {url[:80]}")

def _https_get_ipv4(url, headers, timeout=20):
    """IPv4-forced GET, whole body. Returns (status, headers, body, diag)."""
    for attempt in range(3):
        resp, conn, diag = _https_open_ipv4(url, headers, timeout)
        try:
            try:
                body = resp.read()
            except http.client.IncompleteRead as e:
                # Socket closed mid-body (seen via proxy CONNECT <ipv4>).
                # Retry once on a fresh connection; keep the partial
                # only if it is all we can get.
                body = e.partial or b""
                expected = e.expected or 0
                log.warning("incomplete read url=%s bytes=%d expected~%d",
                            url[:100], len(body), expected)
                if attempt < 2:
                    continue
            if (resp.getheader("Content-Encoding") or "").lower() == "gzip":
                body = gzip.decompress(body)
            return resp.status, dict(resp.getheaders()), body, diag
        finally:
            conn.close()

def _http_get_json(url, timeout=20):
    headers = dict(BROWSER_HEADERS)
    parsed = urlparse(url)
    headers["Referer"] = f"{parsed.scheme}://{parsed.netloc}/"
    # IPv4 first: Render has no IPv6 route and these hosts are dual-stack
    # (Errno 101). Plain urllib remains as fallback for networks where
    # direct IPv4 is blocked but the normal path works (e.g. sandbox
    # egress proxy, some laptops).
    try:
        _status, _hdrs, body, _diag = _https_get_ipv4(url, headers, timeout)
        return json.loads(body.decode("utf-8", "replace"))
    except RuntimeError as e:
        if str(e).startswith("HTTP "):
            raise  # real HTTP answer (403 etc.): no point retrying blind
        log.warning("ipv4 json fetch failed url=%s err=%s; urllib fallback",
                    url[:100], e)
    except Exception as e:
        log.warning("ipv4 json fetch failed url=%s err=%s; urllib fallback",
                    url[:100], e)
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        snippet = ""
        try:
            snippet = e.read(200).decode("utf-8", "replace").strip()
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} from {parsed.netloc} {snippet[:120]}") from e
    except Exception as e:
        if "timed out" in str(e).lower() or "timeout" in str(e).lower():
            raise RuntimeError(f"{type(e).__name__}: {e}") from e
        try:
            import certifi
            ctx = ssl.create_default_context(cafile=certifi.where())
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
                body = r.read()
        except Exception:
            raise RuntimeError(f"{type(e).__name__}: {e}") from e
    return json.loads(body.decode("utf-8", "replace"))

_INSTANCE_CACHE = {"at": 0, "list": None}

def _invidious_instances():
    env = os.environ.get("INVIDIOUS_INSTANCES", "").strip()
    if env:
        return [x.strip().rstrip("/") for x in env.split(",") if x.strip()]
    now = time.time()
    if _INSTANCE_CACHE["list"] and now - _INSTANCE_CACHE["at"] < 1800:
        return list(_INSTANCE_CACHE["list"])
    instances = list(DEFAULT_INVIDIOUS)
    try:
        data = _http_get_json(
            "https://api.invidious.io/instances.json?sort_by=health", timeout=10)
        for _name, meta in data:
            if meta.get("type") == "https" and meta.get("api") and meta.get("uri"):
                uri = meta["uri"].rstrip("/")
                if uri not in instances:
                    instances.insert(1, uri)  # dynamic api-open instances near front
        log.info("invidious instances: %s", instances)
    except Exception as e:
        log.warning("invidious instance list fetch failed: %s", e)
    _INSTANCE_CACHE.update(at=now, list=list(instances))
    return instances

def _parse_invidious_format(f):
    typ = f.get("type") or ""
    mime = typ.split(";")[0].strip()
    codecs = ""
    m = re.search(r'codecs="([^"]+)"', typ)
    if m:
        codecs = m.group(1)
    is_video = mime.startswith("video/")
    is_audio = mime.startswith("audio/")
    width = height = None
    size = f.get("size") or ""
    m = re.fullmatch(r"(\d+)x(\d+)", size)
    if m:
        width, height = int(m.group(1)), int(m.group(2))
    elif f.get("qualityLabel"):
        m = re.match(r"(\d+)p", str(f["qualityLabel"]))
        if m:
            height = int(m.group(1)); width = height
    # formatStreams are combined audio+video
    combined = bool(f.get("_combined"))
    return {
        "format_id": str(f.get("itag") or ""),
        "url": f.get("url"),
        "ext": f.get("container") or (mime.split("/")[-1] if "/" in mime else "mp4"),
        "width": width, "height": height, "fps": f.get("fps"),
        "vcodec": (codecs if is_video else "none") if not combined else (codecs or "avc1"),
        "acodec": (codecs if is_audio else "none") if not combined else "mp4a",
        "tbr": int(f["bitrate"]) / 1000 if str(f.get("bitrate", "")).isdigit() else None,
        "protocol": "https",
    }


def _invidious_one(base, vid):
    d = _http_get_json(f"{base}/api/v1/videos/{vid}", timeout=15)
    if not isinstance(d, dict) or not d.get("title") or not (
            d.get("adaptiveFormats") or d.get("formatStreams")):
        raise ValueError(f"empty Invidious response from {base}: "
                         f"{str(d)[:160]}")
    formats = []
    for f in d.get("formatStreams") or []:
        f = dict(f); f["_combined"] = True
        formats.append(_parse_invidious_format(f))
    for f in d.get("adaptiveFormats") or []:
        formats.append(_parse_invidious_format(f))
    formats = [f for f in formats if f["url"]]
    if not formats:
        raise ValueError(f"no stream URLs from {base}")
    thumbs = [{"url": t.get("url"), "width": t.get("width"),
               "height": t.get("height")}
              for t in d.get("videoThumbnails") or [] if t.get("url")]
    subtitles = {}
    for c in d.get("captions") or []:
        curl = c.get("url") or ""
        if curl.startswith("/"):
            curl = base + curl
        if curl:
            lang = c.get("language_code") or "en"
            subtitles.setdefault(lang, []).append({"url": curl, "ext": "vtt"})
    log.info("invidious OK %s video=%s formats=%d", base, vid, len(formats))
    return {
        "id": vid, "title": d.get("title"),
        "uploader": d.get("author"), "channel": d.get("author"),
        "duration": d.get("lengthSeconds"),
        "thumbnail": thumbs[0]["url"] if thumbs else None,
        "thumbnails": thumbs, "formats": formats,
        "subtitles": subtitles, "automatic_captions": {},
        "extractor_key": "InvidiousFallback",
        "_fallback_source": base,
        "_ipv4_diag": _LAST_HTTP_DIAG.get(urlparse(base).hostname),
    }

def _piped_instances():
    env = os.environ.get("PIPED_INSTANCES", "").strip()
    if env:
        return [x.strip().rstrip("/") for x in env.split(",") if x.strip()]
    return list(DEFAULT_PIPED)

def _piped_one(base, vid):
    d = _http_get_json(f"{base}/streams/{vid}", timeout=15)
    if not isinstance(d, dict) or not d.get("title") or d.get("error"):
        raise ValueError(f"empty Piped response from {base}: {str(d)[:160]}")
    formats = []
    for f in d.get("videoStreams") or []:
        if not f.get("url"):
            continue
        codec = f.get("codec") or ""
        formats.append({
            "format_id": str(f.get("itag") or f.get("quality") or ""),
            "url": f["url"], "ext": (f.get("format") or "mp4").lower(),
            "width": f.get("width"), "height": f.get("height"),
            "fps": f.get("fps"),
            "vcodec": codec or "avc1",
            "acodec": "none" if f.get("videoOnly") else "mp4a",
            "tbr": (f.get("bitrate") or 0) / 1000 or None,
            "protocol": "https"})
    for f in d.get("audioStreams") or []:
        if not f.get("url"):
            continue
        formats.append({
            "format_id": str(f.get("itag") or f.get("quality") or ""),
            "url": f["url"], "ext": (f.get("format") or "m4a").lower(),
            "width": None, "height": None, "fps": None,
            "vcodec": "none", "acodec": f.get("codec") or "mp4a",
            "tbr": (f.get("bitrate") or 0) / 1000 or None,
            "protocol": "https"})
    if not formats:
        raise ValueError(f"no stream URLs from {base}")
    subtitles = {}
    for c in d.get("subtitles") or []:
        if c.get("url"):
            lang = c.get("code") or "en"
            subtitles.setdefault(lang, []).append(
                {"url": c["url"], "ext": "vtt"})
    thumb = d.get("thumbnailUrl")
    log.info("piped OK %s video=%s formats=%d", base, vid, len(formats))
    return {
        "id": vid, "title": d.get("title"),
        "uploader": d.get("uploader"), "channel": d.get("uploader"),
        "duration": d.get("duration"),
        "thumbnail": thumb,
        "thumbnails": [{"url": thumb, "width": None, "height": None}]
                       if thumb else [],
        "formats": formats,
        "subtitles": subtitles, "automatic_captions": {},
        "extractor_key": "PipedFallback",
        "_fallback_source": base,
        "_ipv4_diag": _LAST_HTTP_DIAG.get(urlparse(base).hostname),
    }

def invidious_info(url, timeout=12):
    """Race public Invidious instances in parallel; first success wins.

    Every failure is logged (Render logs) instead of swallowed, so a live
    block can be diagnosed: 403 = instance blocks datacenter IP,
    timeout = instance slow/down, empty = instance bot-blocked by YouTube.
    """
    vid = youtube_video_id(url)
    if not vid:
        raise ValueError("Could not read YouTube video ID from link")
    racers = ([(_invidious_one, b) for b in _invidious_instances()]
              + [(_piped_one, b) for b in _piped_instances()])
    errors = []
    pool = ThreadPoolExecutor(max_workers=min(3, len(racers)))  # free-tier RAM
    try:
        futures = {pool.submit(fn, base, vid): base for fn, base in racers}
        for fut in as_completed(futures, timeout=timeout):
            base = futures[fut]
            try:
                return fut.result()
            except Exception as e:
                errors.append(f"{base}: {e}")
                log.warning("invidious FAIL %s video=%s err=%s", base, vid, e)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    raise RuntimeError("Invidious fallback failed on all instances: "
                       + " | ".join(errors))


def _duration_seconds(info):
    """Duration in whole seconds from any extractor shape: numeric,
    numeric string, lengthSeconds, or duration_string h:mm:ss."""
    if not info:
        return None
    for key in ("duration", "lengthSeconds", "duration_seconds"):
        val = info.get(key)
        if val is None or val == "":
            continue
        try:
            secs = int(float(val))
            if secs > 0:
                return secs
        except (TypeError, ValueError):
            pass
    text = str(info.get("duration_string") or "").strip()
    if text:
        parts = text.split(":")
        try:
            secs = 0
            for part in parts:
                secs = secs * 60 + int(float(part))
            if secs > 0:
                return secs
        except ValueError:
            pass
    return None

_ITAG_HEIGHTS = {18: 360, 22: 720, 37: 1080, 38: 3072, 43: 360,
                 44: 480, 45: 720, 46: 1080, 59: 480, 78: 480,
                 133: 240, 134: 360, 135: 480, 136: 720, 137: 1080,
                 138: 2160, 160: 144, 242: 240, 243: 360, 244: 480,
                 247: 720, 248: 1080, 264: 1440, 266: 2160, 271: 1440,
                 272: 2160, 278: 144, 298: 720, 299: 1080, 302: 720,
                 303: 1080, 308: 1440, 313: 2160, 315: 2160, 394: 144,
                 395: 240, 396: 360, 397: 480, 398: 720, 399: 1080,
                 400: 1440, 401: 2160, 571: 4320}

def _format_dimensions(f):
    """(width, height) from any format shape, else (None, None).
    Formats exist but qualities were hidden when height arrived as a
    string, only in resolution/format_note, or only as a known itag."""
    def _num(v):
        try:
            n = int(float(v))
            return n if n > 0 else None
        except (TypeError, ValueError):
            return None
    w, h = _num(f.get("width")), _num(f.get("height"))
    if h:
        return w or h, h
    for text in (f.get("resolution"), f.get("format_note"),
                 f.get("qualityLabel"), f.get("quality")):
        text = str(text or "")
        m = re.search(r"(\d{3,5})\s*x\s*(\d{3,5})", text)
        if m:
            return int(m.group(1)), int(m.group(2))
        m = re.search(r"\b(\d{3,4})p\b", text)
        if m:
            h = int(m.group(1))
            return w or h, h
    m = re.search(r"mp4-(\d+)p", f.get("url") or "")
    if m:
        h = int(m.group(1))
        return w or h, h
    fid = str(f.get("format_id") or "").split("-")[0]
    if fid.isdigit() and int(fid) in _ITAG_HEIGHTS:
        h = _ITAG_HEIGHTS[int(fid)]
        return w or h, h
    if w:
        return w, w
    return None, None

def _video_format_selector(fid="", height=""):
    """Format selector that prefers a PROGRESSIVE combined format
    (video+audio in one file, e.g. YouTube format 18 at 360p) so no
    ffmpeg merge runs at all - merging was what OOM-killed the Render
    free instance on a 360p download. The old selector
    "<fid>+bestaudio" merged even when <fid> already had sound.
    "best[format_id=X][acodec!=none]" only matches when X really is
    combined (unknown-codec progressive MP4, e.g. Instagram, also
    passes); a video-only X falls through to X+bestaudio, preferring
    m4a audio so the merge is a plain stream copy into MP4.
    For a chosen height, a combined format is only preferred at
    exactly that height - never silently downgrade HD to 360p just
    to avoid merging; HD merges with the low-memory ffmpeg args in
    apply_yt_dlp_common_opts instead."""
    if fid:
        return (f"best[format_id={fid}][acodec!=none][vcodec!=none]/"
                f"{fid}+bestaudio[ext=m4a]/{fid}+bestaudio/best")
    if height:
        return (f"best[height={height}][acodec!=none][vcodec!=none][ext=mp4]/"
                f"best[height={height}][acodec!=none][vcodec!=none]/"
                f"bestvideo[height<={height}][vcodec^=avc1]+bestaudio[ext=m4a]/"
                f"bestvideo[height<={height}]+bestaudio/best[height<={height}]")
    return "bestvideo[vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"

def _send_file_chunked(path, download_name=None):
    """Stream a downloaded file to the client in 64 KB chunks from
    disk (never loaded into RAM), then delete it. The file is first
    moved into a private per-request directory so a concurrent
    same-title download cannot overwrite it mid-stream."""
    download_name = download_name or os.path.basename(path)
    tmpdir = tempfile.mkdtemp(prefix="send-", dir=DOWNLOAD_DIR)
    staged = os.path.join(tmpdir, download_name)
    try:
        os.replace(path, staged)
    except OSError:
        shutil.copyfile(path, staged)
        os.remove(path)
    size = os.path.getsize(staged)
    ext = os.path.splitext(download_name)[1].lower()
    mimetype = {".mp4": "video/mp4", ".mp3": "audio/mpeg",
                ".webm": "video/webm", ".m4a": "audio/mp4"}.get(
                    ext, "application/octet-stream")
    def generate():
        try:
            with open(staged, "rb") as fh:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    yield chunk
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
    return Response(generate(), mimetype=mimetype, headers={
        "Content-Length": str(size),
        "Content-Disposition":
            f"attachment; filename*=UTF-8''{quote(download_name)}",
        "Cache-Control": "no-store"})

def _download_to(url, path):
    # Stream hosts (googlevideo, Invidious proxy) are dual-stack too:
    # same Render Errno 101 risk, so stream over forced IPv4 first.
    src = None
    conn = None
    try:
        src, conn, diag = _https_open_ipv4(
            url, {"User-Agent": "Mozilla/5.0"}, timeout=60)
        log.info("stream download ipv4 host=%s ip=%s via=%s",
                 diag.get("host"), diag.get("ipv4"), diag.get("via"))
    except Exception as e:
        log.warning("stream ipv4 failed url=%s err=%s; urllib fallback",
                    url[:100], e)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            src = urllib.request.urlopen(req, timeout=60)
        except Exception:
            import certifi
            ctx = ssl.create_default_context(cafile=certifi.where())
            src = urllib.request.urlopen(req, timeout=60, context=ctx)
    try:
        fh = open(path, "wb")
    except Exception:
        if conn:
            conn.close()
        raise
    with src, fh:
        while True:
            try:
                chunk = src.read(65536)
            except http.client.IncompleteRead as e:
                if e.partial:
                    fh.write(e.partial)
                break
            if not chunk:
                break
            fh.write(chunk)
    if conn:
        conn.close()
    if os.path.getsize(path) < 1000:
        raise ValueError("downloaded stream too small")

def _download_stream(info, fmt, path):
    """Direct stream download; if that fails, via the Invidious
    instance's own proxy (/latest_version?local=true), which avoids a
    direct googlevideo connection from this server entirely."""
    try:
        _download_to(fmt["url"], path)
        return
    except Exception as e:
        base = info.get("_fallback_source") or ""
        if info.get("extractor_key") != "InvidiousFallback" or not base:
            raise
        proxy_url = (f"{base}/latest_version?id={info.get('id')}"
                     f"&itag={fmt.get('format_id')}&local=true")
        log.warning("direct stream failed (%s); trying instance proxy %s",
                    e, proxy_url)
        _download_to(proxy_url, path)

def invidious_download(url, base_opts):
    """Download via Invidious/Piped streams + ffmpeg merge. (info, path)."""
    info = invidious_info(url)
    fmt = str(base_opts.get("format") or "")
    title = re.sub(r"[\\/:*?\"<>|]+", " ", info.get("title") or "video")
    title = re.sub(r"\s+", " ", title).strip()[:80] or "video"
    formats = info["formats"]
    audios = [f for f in formats if f["vcodec"] == "none" and f["acodec"] != "none"]
    audios.sort(key=lambda f: (1 if str(f["acodec"]).startswith("mp4a") else 0,
                               f.get("tbr") or 0), reverse=True)
    if not audios:
        raise ValueError("no audio stream in fallback")
    tmpdir = tempfile.mkdtemp(prefix="yt-fallback-")
    try:
        if base_opts.get("postprocessors"):
            # Audio MP3 at requested quality (low-memory ffmpeg)
            quality = "192"
            for pp in base_opts["postprocessors"]:
                if pp.get("preferredquality"):
                    quality = str(pp["preferredquality"])
            src = os.path.join(tmpdir, "audio.in")
            _download_stream(info, audios[0], src)
            out = os.path.join(DOWNLOAD_DIR, f"{title}.mp3")
            subprocess.run(["ffmpeg", "-y", "-threads", "1", "-i", src,
                            "-vn", "-threads", "1", "-filter_threads", "1",
                            "-codec:a", "libmp3lame", "-b:a", f"{quality}k",
                            out],
                           check=True, capture_output=True, timeout=900)
            return info, out
        videos = [f for f in formats if f["vcodec"] != "none"]
        # Recover the UI's chosen format/height from the selector
        # built by _video_format_selector (older "+bestaudio" form too).
        fid_match = (re.search(r"format_id=([A-Za-z0-9._-]+)", fmt)
                     or re.match(r"([A-Za-z0-9._-]+)\+bestaudio", fmt))
        chosen = None
        if fid_match:
            chosen = next((f for f in videos
                           if f["format_id"] == fid_match.group(1)), None)
        if chosen is None:
            height = None
            m = re.search(r"height<=(\d+)", fmt) or re.search(
                r"height=(\d+)", fmt)
            if m:
                height = int(m.group(1))
            cands = [f for f in videos
                     if not height or (f.get("height") or 0) <= height]
            # Top height first; at that height a progressive combined
            # format (no merge) beats video-only, then H.264.
            cands.sort(key=lambda f: (
                f.get("height") or 0,
                1 if f["acodec"] != "none" else 0,
                1 if str(f["vcodec"]).startswith("avc1") else 0,
                f.get("tbr") or 0), reverse=True)
            if cands:
                chosen = cands[0]
        if chosen is None:
            raise ValueError("no video stream in fallback")
        # Video-only pick but a combined format exists at the same
        # height (e.g. 134 vs progressive 18 at 360p): take the
        # combined one and skip the ffmpeg merge entirely.
        if chosen["acodec"] == "none":
            combined = next(
                (f for f in videos
                 if f["acodec"] != "none"
                 and (f.get("height") or 0) == (chosen.get("height") or 0)),
                None)
            if combined is not None:
                chosen = combined
        out = os.path.join(DOWNLOAD_DIR, f"{title}.mp4")
        if chosen["acodec"] != "none":
            _download_stream(info, chosen, out)
            return info, out
        vpath = os.path.join(tmpdir, "video.in")
        apath = os.path.join(tmpdir, "audio.in")
        _download_stream(info, chosen, vpath)
        _download_stream(info, audios[0], apath)
        # Merge only when unavoidable, low-memory: one thread, small
        # muxing queue, no +faststart second pass over the file.
        subprocess.run(["ffmpeg", "-y", "-threads", "1", "-i", vpath,
                        "-threads", "1", "-i", apath,
                        "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
                        "-threads", "1", "-filter_threads", "1",
                        "-max_muxing_queue_size", "512", out],
                       check=True, capture_output=True, timeout=900)
        return info, out
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---- Cached-format direct stream (download recovery) ----
# Fetch/thumbnail/transcript pass but video/audio download fails with
# a false "not available": the download re-extracts from scratch and
# can hit a different (blocked) player client, or the format_id the
# UI picked no longer exists in that client's format list. Fetch
# already cached real format URLs though, so on download error we
# stream those directly. googlevideo URLs are bound to the egress IP
# that extracted them, so the stream goes through the same WARP
# tunnel first (direct only as fallback), never loaded into RAM.
def _download_to_via_warp(url, path, timeout=60, headers=None):
    """Stream url to path through the WARP SOCKS5 proxy. Raises on
    proxy down / HTTP >= 400 / too-small body; partial file removed
    by the caller."""
    proxy = _youtube_proxy(wait_seconds=10)
    if not proxy or urlparse(proxy).scheme not in ("socks5", "socks5h"):
        raise RuntimeError("WARP proxy not reachable for direct stream")
    from urllib.parse import urljoin
    current = url
    for _hop in range(5):
        parsed = urlparse(current)
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        req_path = parsed.path or "/"
        if parsed.query:
            req_path += "?" + parsed.query
        sock = _socks5_connect(proxy, host, port, timeout)
        if parsed.scheme == "https":
            sock = _tls_context().wrap_socket(sock, server_hostname=host)
        sock.settimeout(timeout)
        conn_cls = (http.client.HTTPSConnection
                    if parsed.scheme == "https"
                    else http.client.HTTPConnection)
        conn = conn_cls(host, port, timeout=timeout)
        conn.sock = sock
        try:
            hdrs = {"User-Agent": BROWSER_HEADERS["User-Agent"],
                    "Accept-Encoding": "identity",
                    "Connection": "close", "Host": parsed.netloc,
                    # googlevideo expects a Range request; a plain
                    # GET can 403 even for a fresh signed URL.
                    "Range": "bytes=0-"}
            for k, v in (headers or {}).items():
                if k.lower() not in ("host", "range", "accept-encoding"):
                    hdrs[k] = v
            conn.request("GET", req_path, headers=hdrs)
            resp = conn.getresponse()
            if resp.status in (301, 302, 303, 307, 308) \
                    and resp.getheader("Location"):
                resp.read()
                current = urljoin(current, resp.getheader("Location"))
                continue
            if resp.status >= 400:
                resp.read()
                raise RuntimeError(
                    f"HTTP {resp.status} via WARP from {host}")
            with open(path, "wb") as fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    fh.write(chunk)
            if os.path.getsize(path) < 1000:
                raise ValueError("downloaded stream too small")
            log.info("cached stream via WARP host=%s bytes=%s",
                     host, os.path.getsize(path))
            return
        finally:
            conn.close()
    raise RuntimeError("too many redirects via WARP")

def _download_cached_stream(fmt, path):
    """One cached format URL to disk: WARP first (IP-bound signed
    URLs), direct IPv4/urllib as fallback."""
    url = fmt.get("url") or ""
    if not url.startswith("http"):
        raise ValueError("cached format has no stream URL")
    headers = fmt.get("http_headers") or {}
    try:
        _download_to_via_warp(url, path, headers=headers)
        return
    except Exception as e:
        log.warning("cached stream via WARP failed (%s); direct next",
                    str(e)[:200])
        try:
            os.remove(path)
        except OSError:
            pass
    _download_to(url, path)

def _pick_cached_formats(info, kind, fid="", height=""):
    """(video_fmt, audio_fmt) from cached info formats.

    Stale format_id (not in this format list) falls back to the
    chosen height, then to best available: a missing fid must never
    turn into a false 'not available'. Combined progressive formats
    win at a height (no ffmpeg merge); audio-only + video-only pairs
    are returned for the low-memory merge."""
    formats = [f for f in (info or {}).get("formats") or []
               if f.get("url")
               and not str(f.get("protocol", "")).startswith(
                   ("m3u8", "http_dash"))]
    if not formats:
        raise ValueError("no cached formats")
    def _tbr(f):
        try:
            return float(f.get("tbr") or f.get("abr") or f.get("vbr") or 0)
        except (TypeError, ValueError):
            return 0
    audios = [f for f in formats
              if f.get("vcodec") == "none"
              and f.get("acodec") not in (None, "none")]
    audios.sort(key=lambda f: (
        1 if str(f.get("acodec", "")).startswith("mp4a") else 0,
        _tbr(f)), reverse=True)
    best_audio = audios[0] if audios else None
    videos = [f for f in formats if f.get("vcodec") != "none"
              and not (f.get("vcodec") is None
                       and (f.get("ext") or "").lower() in
                       ("m4a", "opus", "mp3", "aac", "ogg"))]
    def _combined(f):
        return (f.get("acodec") not in (None, "none")
                or (f.get("acodec") is None
                    and (f.get("ext") or "").lower()
                    in ("mp4", "webm", "mov")))
    if kind == "audio":
        if best_audio:
            return None, best_audio
        combined = [f for f in videos if _combined(f)]
        if combined:
            combined.sort(key=_tbr, reverse=True)
            return None, combined[0]
        raise ValueError("no cached audio format")
    if not videos:
        raise ValueError("no cached video format")
    chosen = None
    if fid:
        chosen = next((f for f in videos
                       if str(f.get("format_id")) == str(fid)), None)
        if chosen is None:
            log.warning("cached format_id=%s stale/missing; "
                        "falling back to height/best", fid)
    if chosen is None:
        want = int(height) if str(height).isdigit() else None
        def _label(f):
            w, h = _format_dimensions(f)
            return min(w, h) if w and h else 0
        def _score(f):
            return (1 if _combined(f) else 0,
                    1 if (f.get("ext") or "").lower() == "mp4" else 0,
                    1 if str(f.get("vcodec", "")).startswith("avc1") else 0,
                    _tbr(f))
        if want:
            exact = [f for f in videos if _label(f) == want]
            pool = exact or [f for f in videos if 0 < _label(f) <= want] \
                or videos
            if exact:
                chosen = max(pool, key=_score)
            else:
                top = max(_label(f) for f in pool)
                chosen = max([f for f in pool if _label(f) == top],
                             key=_score)
        else:
            top = max(_label(f) for f in videos)
            chosen = max([f for f in videos if _label(f) == top],
                         key=_score)
    if _combined(chosen):
        return chosen, None
    if best_audio is None:
        raise ValueError("cached video format has no audio pair")
    return chosen, best_audio

def _cached_direct_download(info, kind, quality="192", fid="",
                            height=""):
    """Download from cached format URLs. Returns (info, path).
    Queued on the same 1-wide semaphore as extraction so a merge
    never runs beside a yt-dlp JS engine on the free instance."""
    if not info or info.get("_blocked_fallback") \
            or not info.get("formats"):
        raise ValueError("no cached formats for direct stream")
    if not _EXTRACT_SEMAPHORE.acquire(timeout=60):
        raise BusyError("Server is busy with another download right now. "
                        "Please try again in a minute.")
    tmpdir = tempfile.mkdtemp(prefix="cached-dl-")
    out = None
    try:
        video_fmt, audio_fmt = _pick_cached_formats(
            info, kind, fid=fid, height=height)
        title = re.sub(r"[\\/:*?\"<>|]+", " ",
                       info.get("title") or "video")
        title = re.sub(r"\s+", " ", title).strip()[:80] or "video"
        if kind == "audio":
            src = os.path.join(tmpdir, "audio.in")
            _download_cached_stream(audio_fmt, src)
            out = os.path.join(DOWNLOAD_DIR, f"{title}.mp3")
            subprocess.run(
                ["ffmpeg", "-y", "-threads", "1", "-i", src, "-vn",
                 "-threads", "1", "-filter_threads", "1",
                 "-codec:a", "libmp3lame", "-b:a", f"{quality}k", out],
                check=True, capture_output=True, timeout=900)
            return info, out
        out = os.path.join(DOWNLOAD_DIR, f"{title}.mp4")
        if audio_fmt is None:
            _download_cached_stream(video_fmt, out)
            return info, out
        vpath = os.path.join(tmpdir, "video.in")
        apath = os.path.join(tmpdir, "audio.in")
        _download_cached_stream(video_fmt, vpath)
        _download_cached_stream(audio_fmt, apath)
        subprocess.run(
            ["ffmpeg", "-y", "-threads", "1", "-i", vpath,
             "-threads", "1", "-i", apath, "-map", "0:v:0",
             "-map", "1:a:0", "-c", "copy", "-threads", "1",
             "-filter_threads", "1", "-max_muxing_queue_size", "512",
             out],
            check=True, capture_output=True, timeout=900)
        return info, out
    except BaseException:
        if out:
            try:
                os.remove(out)
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        _EXTRACT_SEMAPHORE.release()

# ---- Speed: staggered parallel player-client race (info fetch only) ----
# Sequential clients meant a slow/blocked first client burned its full
# timeout before the next even started. Now the strongest client starts
# alone; only if it has not finished within YT_RACE_DELAY seconds does
# the second client start in parallel, and the first GOOD result wins
# (a 360p-only result never beats waiting for the other racer).
# Memory guardrails for Render free (~512 MB): race is info-only
# (downloads stay sequential), at most 2 racers, staggered so the
# common fast case spawns exactly one JS engine as before, and
# YT_RACE=0 disables it. A losing racer thread cannot be killed in
# Python; it is daemonised, bounded by the same socket timeouts, and
# its result is discarded. That is the honest trade-off for early win.
YT_RACE_ENABLED = os.environ.get("YT_RACE", "1") != "0"
YT_RACE_DELAY = float(os.environ.get("YT_RACE_DELAY", "2.5"))

def _info_heights(info):
    return [f.get("height") or 0 for f in (info or {}).get("formats") or []
            if f.get("vcodec") not in (None, "none")]

def _is_poor_info(info):
    heights = _info_heights(info)
    return bool(heights) and max(heights) == 360

def _youtube_attempt(url, base_opts, attempt, proxy, download):
    """One player-client attempt. Returns (info, filename)."""
    opts = apply_yt_dlp_common_opts(dict(base_opts), youtube=True)
    opts["proxy"] = proxy or ""
    extractor_args = {"youtube": {
        "player_client": attempt["player_client"],
        "skip": ["hls", "translated_subs"],
    }}
    pot_url = os.environ.get("BGUTIL_POT_URL", "").strip()
    if pot_url and (not proxy or os.environ.get("BGUTIL_ENABLED") == "1"):
        extractor_args["youtubepot-bgutilhttp"] = {"base_url": [pot_url]}
    opts["extractor_args"] = extractor_args
    if attempt.get("impersonate"):
        from yt_dlp.networking.impersonate import ImpersonateTarget
        opts["impersonate"] = ImpersonateTarget(client="chrome")
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=download)
        filename = ydl.prepare_filename(info) if download else None
    if isinstance(info, dict):
        # Remember WHICH client worked: fetch may win on android_vr
        # while download starting again from default hits a false
        # "not available". The cached client is tried first on
        # download (see preferred_client below).
        info["_yt_client"] = list(attempt["player_client"])
    return info, filename

def _race_youtube_clients(url, base_opts, attempts, proxy):
    """Race attempts[0] vs attempts[1] (staggered). Info fetch only.

    Returns dict: winner (info, attempt) or None, poor_info,
    last_error, proxy_error (bool), non_retryable (exception or None),
    tried (number of attempts consumed)."""
    import queue as _queue
    results = _queue.Queue()
    def run(idx):
        try:
            info, _fn = _youtube_attempt(url, base_opts, attempts[idx],
                                         proxy, False)
            results.put((idx, info, None))
        except Exception as e:
            results.put((idx, None, e))
    threads = {}
    def start(idx):
        t = threading.Thread(target=run, args=(idx,), daemon=True,
                             name=f"yt-race-{idx}")
        threads[idx] = t
        t.start()
    start(0)
    started = time.time()
    poor_info, last_error = None, None
    finished = 0
    while finished < len(threads) or len(threads) < 2:
        timeout = None
        if len(threads) == 1:
            timeout = max(0.0, YT_RACE_DELAY - (time.time() - started))
        try:
            idx, info, err = results.get(timeout=timeout)
        except _queue.Empty:
            if len(threads) == 1:
                log.info("youtube race: client=%s slow (>%ss), starting "
                         "client=%s in parallel",
                         attempts[0]["player_client"], YT_RACE_DELAY,
                         attempts[1]["player_client"])
                start(1)
                continue
            break
        finished += 1
        if err is None:
            if _is_poor_info(info):
                if poor_info is None:
                    poor_info = info
                log.info("youtube race client=%s only 360p, waiting for "
                         "other racer", attempts[idx]["player_client"])
                if len(threads) == 1:
                    start(1)
                continue
            log.info("youtube race WIN client=%s in %.1fs via=%s",
                     attempts[idx]["player_client"],
                     time.time() - started,
                     _mask_proxy(proxy) if proxy else "direct")
            return {"winner": (info, attempts[idx]), "poor_info": poor_info,
                    "last_error": last_error, "proxy_error": False,
                    "non_retryable": None, "tried": 2}
        last_error = err
        log.warning("youtube race FAIL client=%s via=%s err=%s",
                    attempts[idx]["player_client"],
                    _mask_proxy(proxy) if proxy else "direct",
                    str(err)[:220])
        if proxy and _is_proxy_error(err):
            return {"winner": None, "poor_info": poor_info,
                    "last_error": err, "proxy_error": True,
                    "non_retryable": None, "tried": 2}
        if not _is_retryable_youtube_error(err):
            return {"winner": None, "poor_info": poor_info,
                    "last_error": err, "proxy_error": False,
                    "non_retryable": err, "tried": 2}
        if len(threads) == 1:
            # First racer failed fast: start second immediately
            # instead of waiting out the stagger delay.
            start(1)
    return {"winner": None, "poor_info": poor_info,
            "last_error": last_error, "proxy_error": False,
            "non_retryable": None, "tried": 2}


def extract_with_fallback(url, base_opts, download=False,
                          preferred_client=None):
    """Queued extract: ONE job at a time (free-tier RAM), queue up to 60s."""
    if not _EXTRACT_SEMAPHORE.acquire(timeout=60):
        raise BusyError("Server is busy with another download right now. "
                        "Please try again in a minute.")
    try:
        return _extract_with_fallback_inner(
            url, base_opts, download=download,
            preferred_client=preferred_client)
    finally:
        _EXTRACT_SEMAPHORE.release()

def _order_attempts(attempts, preferred_client):
    """Winning fetch client first, rest in their usual order."""
    if not preferred_client:
        return list(attempts)
    pref = list(preferred_client)
    first = [a for a in attempts if a["player_client"] == pref]
    rest = [a for a in attempts if a["player_client"] != pref]
    if not first:
        attempt = {"player_client": pref}
        if pref == ["web_safari"]:
            attempt["impersonate"] = True
        first = [attempt]
    return first + rest

def _extract_with_fallback_inner(url, base_opts, download=False,
                                 preferred_client=None):
    """extract_info with YouTube player-client fallback; other platforms once."""
    if not is_youtube(detect_platform(url)):
        opts = apply_yt_dlp_common_opts(dict(base_opts))
        # Instagram/Pinterest/all other platforms: always direct, never
        # through the YouTube WARP proxy ("" = no proxy in yt-dlp, and it
        # also overrides any proxy environment variables).
        opts["proxy"] = ""
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=download)
            filename = ydl.prepare_filename(info) if download else None
        return info, filename
    last_error = None
    invidious_tried = False
    poor_info = None  # 360p-only result kept as last resort (see below)
    # YouTube only: WARP SOCKS5 proxy when YT_PROXY is set and reachable;
    # None (proxy down/unset) means direct connection. Wait up to 25s:
    # WARP starts in the background now, so on a fresh instance the
    # tunnel may still be handshaking when the first fetch arrives.
    proxy = _youtube_proxy(wait_seconds=12)
    if proxy:
        log.info("youtube via proxy %s", _mask_proxy(proxy))
    attempts = _order_attempts(
        YOUTUBE_ATTEMPTS_WARP if proxy else YOUTUBE_ATTEMPTS,
        preferred_client)
    rotated = False
    had_proxy = bool(proxy)
    saw_block = False  # any bot-block this request (download too)
    while True:
        attempt_index = 0
        # Speed: staggered parallel race of the 2 strongest clients
        # for info fetch (never for downloads). First good result
        # wins; on total race failure the remaining clients run
        # sequentially exactly as before.
        if not download and YT_RACE_ENABLED and len(attempts) >= 2:
            race = _race_youtube_clients(url, base_opts, attempts, proxy)
            if race["winner"]:
                return race["winner"][0], None
            if race["poor_info"] is not None and poor_info is None:
                poor_info = race["poor_info"]
            if race["proxy_error"]:
                log.warning("youtube proxy %s failed in race; falling "
                            "back to direct connection",
                            _mask_proxy(proxy))
                _invalidate_youtube_proxy()
                proxy = None
                attempts = _order_attempts(YOUTUBE_ATTEMPTS, preferred_client)
                continue
            if race["non_retryable"] is not None:
                raise race["non_retryable"]
            last_error = race["last_error"]
            if last_error is not None and _is_youtube_block_error(last_error):
                saw_block = True
            attempt_index = race["tried"]
            # No early Invidious race here: it burned up to 25s before
            # the remaining WARP clients / identity rotation even ran
            # (slow first fetch). Invidious is the final fallback,
            # after rotation, with a short cap.
        while attempt_index < len(attempts):
            attempt = attempts[attempt_index]
            try:
                info, filename = _youtube_attempt(
                    url, base_opts, attempt, proxy, download)
                # Quality gate: mweb/android_vr without a working PO token
                # often succeed with only format 18 (360p combined). Serving
                # that immediately would hide full qualities another client
                # can get, so keep it as a last resort and keep trying.
                if not download:
                    heights = [f.get("height") or 0 for f in info.get("formats") or []
                               if f.get("vcodec") not in (None, "none")]
                    # ==360 only: format-18-only result. A genuinely low-res
                    # video (max <360, e.g. 240p old uploads) is accepted at
                    # once instead of burning every client + fallback race.
                    if heights and max(heights) == 360 and attempt_index < len(attempts) - 1:
                        if poor_info is None:
                            poor_info = info
                        log.info("youtube client=%s only %sp, trying next client",
                                 attempt["player_client"], max(heights))
                        attempt_index += 1
                        continue
                log.info("youtube yt-dlp OK client=%s download=%s via=%s",
                         attempt["player_client"], download,
                         _mask_proxy(proxy) if proxy else "direct")
                return info, filename
            except Exception as e:
                if proxy and _is_proxy_error(e):
                    # WARP/wireproxy tunnel is down: drop the proxy and retry
                    # the same player client direct instead of failing.
                    log.warning("youtube proxy %s failed (%s); falling back "
                                "to direct connection",
                                _mask_proxy(proxy), str(e)[:220])
                    _invalidate_youtube_proxy()
                    proxy = None
                    attempts = _order_attempts(YOUTUBE_ATTEMPTS, preferred_client)
                    attempt_index = 0
                    continue
                last_error = e
                log.warning("youtube yt-dlp FAIL client=%s via=%s err=%s",
                            attempt["player_client"],
                            _mask_proxy(proxy) if proxy else "direct",
                            str(e)[:220])
                if _is_youtube_block_error(e):
                    saw_block = True
                if not _is_retryable_youtube_error(e):
                    raise
                attempt_index += 1
        # All clients bot-blocked via WARP: rotate the WARP identity
        # ONCE (fresh registration = new egress IP) and retry the
        # strongest clients. Sequential + cooldown-guarded, so RAM
        # stays flat. Direct (no proxy) never rotates.
        if (had_proxy and not rotated and saw_block
                and _rotate_warp_identity()):
            rotated = True
            proxy = _youtube_proxy(wait_seconds=10)
            attempts = _order_attempts(YOUTUBE_ATTEMPTS_WARP_ROTATED,
                                       preferred_client)
            log.info("youtube retrying after WARP rotation download=%s",
                     download)
            continue
        break
    if not invidious_tried:
        try:
            if download:
                return invidious_download(url, base_opts)
            return invidious_info(url, timeout=10), None
        except Exception as inv_e:
            log.warning("invidious fallback failed: %s", inv_e)
    if poor_info is not None and not download:
        log.info("youtube serving 360p-only last-resort result")
        return poor_info, None
    raise last_error


# ---- Info / transcript / thumbnail cache (memory + disk) ----
# Clicking Thumbnail or Transcript used to re-run the full yt-dlp
# extraction (JS engine, player clients, the 1-wide semaphore) even
# though Fetch had just extracted the same video seconds earlier.
# On Render free that heavy repeat, right after a download, is what
# tipped the instance into a restart and the user saw Render's 502
# page. Now Fetch caches a slim info dict (title, formats, caption
# tracks, thumbnail URLs) keyed by video id / URL hash, in memory
# and as JSON on disk (survives a worker restart). Thumbnail bytes
# and finished transcript TXT/SRT are cached the same way, so those
# clicks are served instantly with no extraction at all. Stream
# URLs inside cached formats expire after a few hours, hence the
# 30-minute TTL; video/audio downloads always extract fresh anyway.
INFO_CACHE_TTL = int(os.environ.get("INFO_CACHE_TTL", "1800"))
INFO_CACHE_MAX = 64
CACHE_DIR = os.environ.get(
    "CACHE_DIR",
    os.path.join(tempfile.gettempdir(), "social-video-downloader-cache"))
try:
    os.makedirs(CACHE_DIR, exist_ok=True)
except Exception:
    pass
_INFO_CACHE = OrderedDict()       # key -> (saved_at, slim_info)
_TRANSCRIPT_CACHE = OrderedDict()  # key -> (saved_at, dict)
_CACHE_LOCK = threading.Lock()

def _cache_key(url):
    vid = youtube_video_id(url) if is_youtube(detect_platform(url)) else None
    if vid:
        return "yt:" + vid
    return "url:" + hashlib.sha1(url.strip().encode("utf-8")).hexdigest()

def _cache_path(key, suffix):
    name = hashlib.sha1(key.encode("utf-8")).hexdigest() + suffix
    return os.path.join(CACHE_DIR, name)

def _prune_cache_dir():
    try:
        files = [(os.path.getmtime(os.path.join(CACHE_DIR, f)),
                  os.path.join(CACHE_DIR, f))
                 for f in os.listdir(CACHE_DIR)]
    except Exception:
        return
    now = time.time()
    files.sort()
    for mtime, path in files:
        if now - mtime > INFO_CACHE_TTL * 2 or len(files) > 96:
            try:
                os.remove(path)
                files.remove((mtime, path))
            except Exception:
                pass

def _slim_captions(tracks):
    slim, others = {}, 0
    for lang, formats in (tracks or {}).items():
        usable = [{"url": f["url"], "ext": f.get("ext")}
                  for f in (formats or []) if f.get("url")]
        if not usable:
            continue
        if _lang_rank(lang) < 2:
            slim[lang] = usable[:3]
        elif others < 3:
            slim[lang] = usable[:3]
            others += 1
    return slim

def _slim_info(info):
    fmt_keys = ("format_id", "ext", "url", "width", "height", "vcodec",
                "acodec", "protocol", "tbr", "abr", "filesize",
                "filesize_approx", "resolution", "format_note",
                "qualityLabel", "fps", "vbr", "http_headers")
    return {
        "id": info.get("id"), "title": info.get("title"),
        "uploader": info.get("uploader"), "channel": info.get("channel"),
        "duration": _duration_seconds(info),
        "duration_string": info.get("duration_string"),
        "_blocked_fallback": bool(info.get("_blocked_fallback")),
        "_yt_client": info.get("_yt_client"),
        "thumbnail": info.get("thumbnail"),
        "thumbnails": [{"url": t["url"], "width": t.get("width"),
                        "height": t.get("height")}
                       for t in (info.get("thumbnails") or [])
                       if t.get("url")][:8],
        "formats": [{k: f.get(k) for k in fmt_keys}
                    for f in (info.get("formats") or []) if f.get("url")],
        "subtitles": _slim_captions(info.get("subtitles")),
        "automatic_captions": _slim_captions(info.get("automatic_captions")),
        "extractor_key": info.get("extractor_key"),
        "_media_type": info.get("_media_type"),
        "_photo_url": info.get("_photo_url"),
        "_invidious_base": info.get("_invidious_base"),
    }

def _cache_put(cache, key, value, suffix):
    with _CACHE_LOCK:
        cache[key] = (time.time(), copy.deepcopy(value))
        cache.move_to_end(key)
        while len(cache) > INFO_CACHE_MAX:
            cache.popitem(last=False)
    try:
        path = _cache_path(key, suffix)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"saved": time.time(), "value": value}, fh)
        os.replace(tmp, path)
        _prune_cache_dir()
    except Exception as e:
        log.warning("cache write failed key=%s err=%s", key, e)

def _cache_get(cache, key, suffix):
    now = time.time()
    with _CACHE_LOCK:
        hit = cache.get(key)
        if hit and now - hit[0] < INFO_CACHE_TTL:
            cache.move_to_end(key)
            return copy.deepcopy(hit[1])
        if hit:
            cache.pop(key, None)
    try:
        with open(_cache_path(key, suffix), encoding="utf-8") as fh:
            disk = json.load(fh)
        if now - float(disk.get("saved") or 0) < INFO_CACHE_TTL:
            with _CACHE_LOCK:
                cache[key] = (float(disk["saved"]), disk["value"])
                while len(cache) > INFO_CACHE_MAX:
                    cache.popitem(last=False)
            return copy.deepcopy(disk["value"])
    except Exception:
        pass
    return None

def info_cache_get(url):
    return _cache_get(_INFO_CACHE, _cache_key(url), ".info.json")

def info_cache_put(url, info):
    if info:
        _cache_put(_INFO_CACHE, _cache_key(url), _slim_info(info),
                   ".info.json")

def transcript_cache_get(url):
    return _cache_get(_TRANSCRIPT_CACHE, _cache_key(url),
                      ".transcript.json")

def transcript_cache_put(url, title, language, cues):
    if cues:
        _cache_put(_TRANSCRIPT_CACHE, _cache_key(url), {
            "title": title, "language": language,
            "txt": transcript_txt(cues), "srt": transcript_srt(cues)},
            ".transcript.json")

def thumbnail_cache_get(url):
    try:
        path = _cache_path(_cache_key(url), ".thumb.jpg")
        if time.time() - os.path.getmtime(path) < INFO_CACHE_TTL:
            with open(path, "rb") as fh:
                data = fh.read()
            return data if len(data) > 2000 else None
    except Exception:
        pass
    return None

def thumbnail_cache_put(url, data):
    if not data or len(data) > 5 * 1024 * 1024:
        return
    try:
        path = _cache_path(_cache_key(url), ".thumb.jpg")
        with open(path + ".tmp", "wb") as fh:
            fh.write(data)
        os.replace(path + ".tmp", path)
        _prune_cache_dir()
    except Exception as e:
        log.warning("thumbnail cache write failed err=%s", e)

# Singleflight: concurrent fetches of the SAME link (double tap,
# paste-prefetch + Fetch click, two tabs) share one extraction
# instead of queueing duplicate yt-dlp runs behind the semaphore.
_INFLIGHT = {}
_INFLIGHT_LOCK = threading.Lock()

def _warm_thumbnail_transcript(url, info):
    """Background, light only: cache thumbnail bytes + transcript so
    those clicks are instant. Never extracts; failures are silent."""
    try:
        if thumbnail_cache_get(url) is None:
            vid = (youtube_video_id(url)
                   if is_youtube(detect_platform(url)) else None)
            cands = ([f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"]
                     if vid else best_thumbnails(info)[:1])
            for c in cands:
                try:
                    _st, _hd, data, _dg = _https_get_ipv4(
                        c, {"User-Agent": "Mozilla/5.0"}, timeout=10)
                    if len(data) > 2000:
                        thumbnail_cache_put(url, data)
                        break
                except Exception:
                    pass
        if transcript_cache_get(url) is None:
            track = pick_caption_track(info)
            if track:
                cues = parse_captions(
                    _fetch_text(track["format"]["url"]),
                    track["format"].get("ext"))
                transcript_cache_put(url, info.get("title"),
                                     track["language"], cues)
    except Exception:
        pass

def get_info(url, use_cache=True):
    if use_cache:
        cached = info_cache_get(url)
        if cached and not cached.get("_blocked_fallback"):
            # A cached blocked-fallback (no formats/qualities) must
            # never be served as real info for 30 minutes: that hid
            # qualities and enabled dead download buttons. Re-extract.
            if not (is_youtube(detect_platform(url))
                    and not cached.get("formats")):
                log.info("info cache hit key=%s", _cache_key(url))
                return cached
    key = _cache_key(url)
    with _INFLIGHT_LOCK:
        entry = _INFLIGHT.get(key)
        if entry is None:
            entry = {"event": threading.Event(), "info": None,
                     "error": None}
            _INFLIGHT[key] = entry
            leader = True
        else:
            leader = False
    if not leader:
        if entry["event"].wait(timeout=120):
            if entry["info"] is not None:
                log.info("info singleflight hit key=%s", key)
                return copy.deepcopy(entry["info"])
            if entry["error"] is not None:
                raise entry["error"]
        # Leader timed out/died: fall through and extract ourselves.
        return get_info(url, use_cache=False) if use_cache else _extract_info(url)
    try:
        info = _extract_info(url)
        entry["info"] = copy.deepcopy(info)
        threading.Thread(target=_warm_thumbnail_transcript,
                         args=(url, info), daemon=True,
                         name="warm-cache").start()
        return info
    except BaseException as e:
        entry["error"] = e
        raise
    finally:
        entry["event"].set()
        with _INFLIGHT_LOCK:
            _INFLIGHT.pop(key, None)

def _extract_info(url):
    opts = {"quiet": True, "no_warnings": True, "skip_download": True,
            "retries": 1, "fragment_retries": 1, "socket_timeout": 12}
    info, _ = extract_with_fallback(url, opts, download=False)
    if info.get("_type") == "playlist" and info.get("entries"):
        info = info["entries"][0]
    info_cache_put(url, info)
    return info

def _download_recovery(url, opts, kind, quality, fid, height,
                       first_error):
    """Download failed (false 'not available' / stale format_id /
    blocked client) although fetch worked. Layered recovery, each
    layer only on failure of the previous one:
    1. Cached format URL direct stream (same WARP egress IP that
       extracted it, so the signed googlevideo URL still matches).
    2. Fresh info extraction (other player clients, WARP rotation
       on block inside extract_with_fallback), then direct stream
       from the FRESH format URLs.
    3. Relaxed-selector download extraction: stale format_id
       dropped, height/best only, winning client first, rotation
       on block.
    4. One more fresh info + direct stream, in case layer 3 rotated
       the WARP identity (new egress IP needs newly signed URLs).
    Raises the last error if every layer fails."""
    last_error = first_error
    log.warning("download recovery start kind=%s first_err=%s",
                kind, str(first_error)[:220])
    cached = info_cache_get(url)
    if cached and cached.get("formats") \
            and not cached.get("_blocked_fallback"):
        try:
            result = _cached_direct_download(
                cached, kind, quality=quality, fid=fid, height=height)
            log.info("download recovery OK via cached format URL")
            return result
        except BusyError:
            raise
        except Exception as e:
            last_error = e
            log.warning("download recovery cached stream failed: %s",
                        str(e)[:220])
    fresh = None
    try:
        fresh = get_info(url, use_cache=False)
        if fresh and fresh.get("formats"):
            result = _cached_direct_download(
                fresh, kind, quality=quality, fid=fid, height=height)
            log.info("download recovery OK via fresh extraction "
                     "client=%s + direct stream",
                     fresh.get("_yt_client"))
            return result
    except BusyError:
        raise
    except Exception as e:
        last_error = e
        log.warning("download recovery fresh extraction/direct "
                    "failed: %s", str(e)[:220])
    relaxed = dict(opts)
    if kind != "audio":
        # Drop the possibly-stale format_id entirely.
        relaxed["format"] = _video_format_selector("", height)
    preferred = (fresh or cached or {}).get("_yt_client")
    try:
        result = extract_with_fallback(
            url, relaxed, download=True, preferred_client=preferred)
        log.info("download recovery OK via relaxed selector "
                 "preferred_client=%s", preferred)
        return result
    except BusyError:
        raise
    except Exception as e:
        last_error = e
        log.warning("download recovery relaxed download failed: %s",
                    str(e)[:220])
    try:
        fresh = get_info(url, use_cache=False)
        if fresh and fresh.get("formats"):
            result = _cached_direct_download(
                fresh, kind, quality=quality, fid=fid, height=height)
            log.info("download recovery OK via post-rotation fresh "
                     "extraction + direct stream")
            return result
    except BusyError:
        raise
    except Exception as e:
        last_error = e
        log.warning("download recovery final fresh/direct failed: %s",
                    str(e)[:220])
    raise last_error



# ---- YouTube blocked fallback: oEmbed + thumbnail + timedtext ----
# No API key needed. When yt-dlp/Invidious are bot-blocked on a datacenter
# IP, the user still gets: title/author via YouTube oEmbed, thumbnail JPG
# (maxresdefault, hqdefault fallback), an official iframe embed preview,
# and a transcript attempt via the timedtext captions endpoints.
# Video/audio download stays honestly marked blocked on this server.
def _fetch_text_direct(url, timeout=15):
    """youtube.com text via WARP first (direct datacenter IP is
    bot-blocked: empty timedtext bodies), then plain urllib, then
    IPv4-forced path as fallback for Render."""
    if _is_youtube_text_host(url):
        try:
            text = _fetch_text_via_warp(url, timeout=min(timeout, 12))
            if text and text.strip():
                return text
            log.warning("youtube text via WARP empty url=%s; direct next",
                        url[:100])
        except Exception as e:
            log.warning("youtube text via WARP failed url=%s err=%s; "
                        "direct next", url[:100], str(e)[:160])
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:
        try:
            import certifi
            ctx = ssl.create_default_context(cafile=certifi.where())
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
                return r.read().decode("utf-8", "replace")
        except Exception:
            return _fetch_text(url)

def _youtube_oembed(url):
    oembed_url = ("https://www.youtube.com/oembed?url="
                  + quote(url, safe="") + "&format=json")
    try:
        return json.loads(_fetch_text_direct(oembed_url))
    except Exception as e:
        log.warning("youtube oembed failed url=%s err=%s", url[:100], e)
        return {}

def _timedtext_tracks(vid):
    """Caption tracks from timedtext type=list; [] if none/blocked."""
    try:
        raw = _fetch_text_direct(
            f"https://www.youtube.com/api/timedtext?v={vid}&type=list", timeout=10)
    except Exception as e:
        log.warning("timedtext list failed vid=%s err=%s", vid, e)
        return []
    tracks = []
    for m in re.finditer(r"<track\b([^>]*)/?>", raw or ""):
        attrs = m.group(1)
        def _a(name):
            mm = re.search(name + r'="([^"]*)"', attrs)
            return html.unescape(mm.group(1)) if mm else ""
        lang = _a("lang_code")
        if lang:
            tracks.append({"language": lang, "name": _a("name"),
                           "kind": _a("kind")})
    return tracks

def _timedtext_cues(vid, lang, kind="", name=""):
    from urllib.parse import urlencode
    params = {"v": vid, "lang": lang, "fmt": "json3"}
    if kind:
        params["kind"] = kind
    if name:
        params["name"] = name
    url = "https://www.youtube.com/api/timedtext?" + urlencode(params)
    try:
        raw = _fetch_text_direct(url, timeout=10)
    except Exception as e:
        log.warning("timedtext fetch failed vid=%s lang=%s err=%s", vid, lang, e)
        return []
    if not (raw or "").strip():
        return []
    return parse_captions(raw, "json3")

def youtube_timedtext_transcript(vid, allow_rotate=True):
    """Best timedtext transcript: English, then Hindi, then any track.

    Returns (cues, language, source) or ([], None, None). Verifies by
    actually fetching cues, so transcript_available is never claimed
    when YouTube returns an empty timedtext body (seen Dec 2026).
    On an empty/blocked result via WARP, rotates the WARP identity
    once (cooldown-guarded) and retries: transcript clicks get the
    same fresh-IP chance downloads already had."""
    cues, lang, source = _timedtext_transcript_once(vid)
    if cues or not allow_rotate:
        return cues, lang, source
    if _youtube_proxy() and _rotate_warp_identity():
        log.info("transcript retrying after WARP rotation vid=%s", vid)
        return _timedtext_transcript_once(vid)
    return cues, lang, source

def _timedtext_transcript_once(vid):
    tracks = _timedtext_tracks(vid)
    attempts = []
    if tracks:
        tracks.sort(key=lambda t: (_lang_rank(t["language"]),
                                   1 if t["kind"] == "asr" else 0))
        attempts = [(t["language"], t["kind"], t["name"]) for t in tracks]
    else:
        # List endpoint empty/blocked: still try the common languages.
        attempts = [("en", "", ""), ("en", "asr", ""),
                    ("hi", "", ""), ("hi", "asr", "")]
    for lang, kind, name in attempts[:4]:
        cues = _timedtext_cues(vid, lang, kind, name)
        if cues:
            source = "Auto captions" if kind == "asr" else "Subtitles"
            return cues, lang, source
    return [], None, None

def youtube_blocked_fallback(url, platform):
    """Usable result even when YouTube blocks this server's IP."""
    vid = youtube_video_id(url)
    if not vid:
        return None
    # oEmbed and timedtext are independent light calls: run them in
    # parallel instead of paying both latencies back to back.
    with ThreadPoolExecutor(max_workers=2) as _pool:
        _f_oembed = _pool.submit(_youtube_oembed, url)
        _f_cues = _pool.submit(youtube_timedtext_transcript, vid)
        oembed = _f_oembed.result()
        cues, lang, source = _f_cues.result()
    note = ("YouTube is blocking video and audio downloads from this "
            "server right now, so video/audio download is not available "
            "here at the moment. Thumbnail, preview and transcript "
            "(where captions exist) still work below. YouTube video "
            "download works in the laptop version.")
    return {
        "id": vid,
        "title": oembed.get("title") or "YouTube video",
        "uploader": oembed.get("author_name"),
        "duration": None,
        "thumbnail": f"https://img.youtube.com/vi/{vid}/hqdefault.jpg",
        "thumbnail_maxres": f"https://img.youtube.com/vi/{vid}/maxresdefault.jpg",
        "thumbnail_hq": f"https://img.youtube.com/vi/{vid}/hqdefault.jpg",
        "embed_url": f"https://www.youtube.com/embed/{vid}",
        "preview_url": None,
        "preview_label": "YouTube preview",
        "qualities": [],
        "platform": platform,
        "cover_label": "Thumbnail",
        "download_blocked": True,
        "blocked_note": note,
        "transcript_available": bool(cues),
        "transcript_language": lang,
        "transcript_source": source,
        "_fallback": "youtube-oembed-timedtext",
        "_blocked_fallback": True,
        "_transcript_cues": cues,
    }


# ---- Generic any-website photo/video fallback (incl. Pinterest photos) ----
# yt-dlp's Pinterest extractor only returns video pins ("No video formats
# found" for photo pins) and generic sites may expose only og:image /
# og:video. This fallback reads public page metadata only: direct media
# URLs, og:video, og:image, twitter:image. No login, no DRM bypass.
_MEDIA_EXTS = {".mp4": "video", ".webm": "video", ".mov": "video",
               ".m4v": "video", ".jpg": "photo", ".jpeg": "photo",
               ".png": "photo", ".webp": "photo", ".gif": "photo"}

def _meta_content(page, prop):
    for m in re.finditer(r"<meta\b[^>]*>", page, re.I):
        tag = m.group(0)
        if re.search(r'(?:property|name)\s*=\s*["\']' + re.escape(prop) + r'["\']', tag, re.I):
            cm = re.search(r'content\s*=\s*["\']([^"\']*)["\']', tag, re.I)
            if cm:
                return html.unescape(cm.group(1)).strip()
    return None

def _upgrade_pinimg(url):
    # Pinterest og:image is usually 736x; originals is the full photo.
    if url and "i.pinimg.com" in url:
        return re.sub(r"i\.pinimg\.com/\d+x/", "i.pinimg.com/originals/", url)
    return url

def generic_media_info(url, platform):
    """Synthetic info dict from direct media URL or og: metadata, or None."""
    path = (urlparse(url).path or "").lower()
    ext = next((e for e in _MEDIA_EXTS if path.endswith(e)), None)
    if ext:
        kind = _MEDIA_EXTS[ext]
        name = os.path.basename(urlparse(url).path) or "media"
        info = {"id": None, "title": name, "uploader": None, "duration": None,
                "thumbnail": url if kind == "photo" else None,
                "thumbnails": [{"url": url}] if kind == "photo" else [],
                "formats": [], "extractor_key": "DirectMedia",
                "_media_type": kind, "_photo_url": url if kind == "photo" else None}
        if kind == "video":
            info["formats"] = [{"format_id": "direct", "ext": ext[1:],
                                "url": url, "vcodec": None, "acodec": None,
                                "protocol": "https"}]
        return info
    try:
        page = _fetch_text_direct(url, timeout=20)[:2000000]
    except Exception as e:
        log.warning("generic fallback fetch failed url=%s err=%s", url[:100], e)
        return None
    if not page:
        return None
    from urllib.parse import urljoin
    title = _meta_content(page, "og:title") or _meta_content(page, "twitter:title")
    if not title:
        tm = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
        title = html.unescape(re.sub(r"\s+", " ", tm.group(1)).strip()) if tm else None
    image = (_meta_content(page, "og:image") or _meta_content(page, "twitter:image")
             or _meta_content(page, "twitter:image:src"))
    video = (_meta_content(page, "og:video:secure_url")
             or _meta_content(page, "og:video:url")
             or _meta_content(page, "og:video")
             or _meta_content(page, "twitter:player:stream"))
    image = _upgrade_pinimg(urljoin(url, image)) if image else None
    video = urljoin(url, video) if video else None
    if not image and not video:
        return None
    formats = []
    if video:
        vext = next((e[1:] for e in (".mp4", ".webm", ".mov", ".m4v")
                     if urlparse(video).path.lower().endswith(e)), "mp4")
        formats = [{"format_id": "og-video", "ext": vext, "url": video,
                    "vcodec": None, "acodec": None, "protocol": "https"}]
    return {"id": None, "title": title or f"{platform} media",
            "uploader": None, "duration": None, "thumbnail": image,
            "thumbnails": [{"url": image}] if image else [],
            "formats": formats, "extractor_key": "GenericMeta",
            "_media_type": "video" if video else "photo",
            "_photo_url": image}

def _json_error(message, status=400, platform=None):
    body = {"error": message}
    if platform:
        body["platform"] = platform
    return jsonify(**body), status

@app.errorhandler(404)
@app.errorhandler(405)
@app.errorhandler(500)
@app.errorhandler(502)
@app.errorhandler(503)
def _api_error_handler(e):
    # API callers always get JSON, never an HTML error page (the old
    # HTML 502 broke the page's r.json() parse when the instance died).
    if request.path.startswith("/api/"):
        status = getattr(e, "code", 500) or 500
        msg = ("Server is busy right now. Please try again in a minute."
               if status == 503 else
               "Server could not finish this request. Please try again.")
        return _json_error(msg, status)
    return e

@app.route("/api/diag/youtube")
def api_diag_youtube():
    """Live diagnosis: which Invidious instances answer from THIS server IP."""
    vid = (request.args.get("v") or "jNQXAC9IVRw").strip()
    results = []
    racers = ([("invidious", _invidious_one, b)
               for b in _invidious_instances()]
              + [("piped", _piped_one, b) for b in _piped_instances()])
    for kind, fn, base in racers:
        host = urlparse(base).hostname
        started = time.time()
        try:
            info = fn(base, vid)
            results.append({"instance": base, "kind": kind, "ok": True,
                            "seconds": round(time.time() - started, 1),
                            "title": info.get("title"),
                            "formats": len(info.get("formats") or []),
                            "ipv4": info.get("_ipv4_diag")})
        except Exception as e:
            ips, source = resolve_ipv4(host)
            results.append({"instance": base, "kind": kind, "ok": False,
                            "seconds": round(time.time() - started, 1),
                            "error": str(e)[:240],
                            "ipv4": _LAST_HTTP_DIAG.get(host) or {
                                "host": host, "ipv4_all": ips,
                                "resolve_source": source}})
    yt_proxy = _youtube_proxy()
    return jsonify(video=vid, bgutil_pot_url=bool(
        os.environ.get("BGUTIL_POT_URL")),
        yt_proxy_configured=bool(os.environ.get("YT_PROXY", "").strip()),
        yt_proxy_reachable=bool(yt_proxy),
        yt_proxy=_mask_proxy(yt_proxy) if yt_proxy else None,
        yt_dlp_version=yt_dlp.version.__version__,
        js_runtimes={k: v.get("path") for k, v in js_runtimes_opt().items()},
        youtube_attempts=[a["player_client"] for a in (YOUTUBE_ATTEMPTS_WARP if yt_proxy else YOUTUBE_ATTEMPTS)],
        bgutil_enabled=bool(os.environ.get("BGUTIL_POT_URL")) and (not yt_proxy or os.environ.get("BGUTIL_ENABLED") == "1"),
        note="ipv4.via=ipv4-direct means A-record connect with hostname "
             "SNI/Host (Render has no IPv6 route; dual-stack hosts "
             "otherwise fail Errno 101)",
        results=results)

# GitHub Pages frontend (https://errajanyadav.github.io/social-video-downloader/)
# calls this Render backend cross-origin; allow that one origin only.
_CORS_ORIGIN = "https://errajanyadav.github.io"

@app.after_request
def _cors_headers(response):
    if request.headers.get("Origin") == _CORS_ORIGIN:
        response.headers["Access-Control-Allow-Origin"] = _CORS_ORIGIN
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Access-Control-Expose-Headers"] = \
            "Content-Disposition"
    # Gzip text responses (page, JSON, transcript). Never compress
    # file downloads, preview/video streams or images: they are
    # already compressed and streaming must stay streaming.
    ctype = (response.content_type or "").lower()
    compressible = ctype.startswith(
        ("text/html", "text/plain", "application/json", "text/css",
         "application/javascript"))
    if (compressible and response.status_code == 200
            and "gzip" in (request.headers.get("Accept-Encoding") or "")
            and not response.headers.get("Content-Encoding")
            and not response.direct_passthrough):
        body = response.get_data()
        if len(body) >= 256:
            response.set_data(gzip.compress(body, 6))
            response.headers["Content-Encoding"] = "gzip"
            response.headers["Content-Length"] = str(
                len(response.get_data()))
    vary = response.headers.get("Vary", "")
    parts = [v.strip() for v in vary.split(",") if v.strip()]
    for v in ("Origin", "Accept-Encoding"):
        if v not in parts:
            parts.append(v)
    response.headers["Vary"] = ", ".join(parts)
    return response

@app.route("/api/health")
def api_health():
    """Instant liveness check: never waits for WARP or extraction,
    so it answers even while the tunnel is still handshaking."""
    resp = jsonify(ok=True, yt_proxy_reachable=bool(_youtube_proxy()),
                   info_cache_entries=len(_INFO_CACHE))
    resp.headers["Cache-Control"] = "no-store"
    return resp

@app.route("/api/ping")
@app.route("/ping")
def api_ping():
    """Keep-alive ping: smallest possible response for external
    pingers (and the page itself) to keep the free instance awake.
    No proxy check, no extraction, no cache."""
    return Response("ok", mimetype="text/plain",
                    headers={"Cache-Control": "no-store"})

@app.route("/")
def home():
    # Pre-minified page + strong ETag: repeat visits revalidate with
    # a tiny 304 instead of re-downloading the whole page, and the
    # gzip handler above shrinks first visits ~3x.
    if request.headers.get("If-None-Match") == PAGE_ETAG:
        return Response(status=304, headers={
            "ETag": PAGE_ETAG,
            "Cache-Control": "public, max-age=300, "
                             "stale-while-revalidate=86400"})
    return Response(PAGE_MIN, mimetype="text/html", headers={
        "ETag": PAGE_ETAG,
        "Cache-Control": "public, max-age=300, "
                         "stale-while-revalidate=86400"})

@app.route("/googlef3d4d3f0fffb661f.html")
def google_verification():
    return Response(
        "google-site-verification: googlef3d4d3f0fffb661f.html",
        mimetype="text/html",
        headers={"Cache-Control": "public, max-age=3600"})

@app.route("/api/info", methods=["POST"])
def api_info():
    url = (request.json or {}).get("url", "").strip()
    if not url.startswith("http"):
        return jsonify(error="Paste a valid video link first."), 400
    platform = detect_platform(url)
    if (info_cache_get(url) is None
            and info_rate_limited(request.remote_addr or "unknown")):
        return jsonify(error="Please wait a second and try again.",
                       platform=platform), 429
    try:
        info = get_info(url)
    except BusyError as e:
        return _json_error(str(e), 503, platform)
    except Exception as e:
        if not is_youtube(platform):
            info = generic_media_info(url, platform)
            if not info:
                return jsonify(error=clean_error(e, url), platform=platform), 400
            log.info("generic media fallback platform=%s type=%s",
                     platform, info.get("_media_type"))
            info_cache_put(url, info)
        elif is_youtube(platform):
            fb = youtube_blocked_fallback(url, platform)
            if fb:
                # Cache what the fallback already fetched so the
                # Thumbnail/Transcript clicks need no extraction.
                info_cache_put(url, fb)
                transcript_cache_put(url, fb.get("title"),
                                     fb.get("transcript_language"),
                                     fb.get("_transcript_cues"))
                log.warning("youtube blocked fallback served vid=%s", fb["id"])
                return jsonify(**{k: v for k, v in fb.items()
                                  if not k.startswith("_")})
            return jsonify(error=clean_error(e, url), platform=platform), 400
    # One entry per quality label. Dimensions may arrive as strings,
    # only in resolution/format_note, or only as a known YouTube itag:
    # _format_dimensions recovers them so qualities show whenever
    # formats exist. Dedupe by label (portrait 720x1280 and landscape
    # 1280x720 are both "720p", not two buttons).
    by_label = {}
    for f in info.get("formats") or []:
        if f.get("vcodec") == "none":
            continue  # audio-only
        if (f.get("vcodec") is None
                and (f.get("ext") or "").lower() in
                ("m4a", "opus", "mp3", "aac", "ogg")):
            continue  # audio-only, codec unknown
        w, h = _format_dimensions(f)
        if not h:
            continue
        label = min(w, h)
        # Prefer a progressive combined format at this size (e.g.
        # YouTube 18 over video-only 134 at 360p): downloading it
        # needs no ffmpeg merge, which is what OOM-killed the free
        # instance. Then H.264 (plays everywhere), then bitrate.
        combined_rank = (2 if f.get("acodec") not in (None, "none")
                         else 1 if f.get("acodec") is None else 0)
        try:
            tbr = float(f.get("tbr") or f.get("vbr") or 0)
        except (TypeError, ValueError):
            tbr = 0
        score = (combined_rank,
                 1 if str(f.get("vcodec", "")).startswith("avc1") else 0,
                 tbr)
        cur = by_label.get(label)
        if cur is None or score > cur["_score"]:
            by_label[label] = {"label": label, "width": w, "height": h,
                               "format_id": f.get("format_id"),
                               "ext": f.get("ext"), "_score": score}
    qualities = sorted(by_label.values(), key=lambda q: q["label"])
    for q in qualities:
        q.pop("_score", None)
    # Preview stream: direct playable URL WITH SOUND. Never pick a known
    # video-only format (acodec == "none"): Instagram/YouTube DASH video
    # formats are silent, which is exactly the bug Raj Sir reported
    # (reel preview playing with no voice). Instagram's progressive MP4
    # formats (vcodec/acodec unknown, format_id 1/2/3) are combined
    # H.264 + AAC, verified with ffprobe, so unknown-codec progressive
    # MP4 is allowed and preferred over any video-only stream. If no
    # combined candidate exists, preview_url stays None and the UI
    # falls back to the cover image instead of a silent preview.
    preview_url, preview_label = None, None
    cands = []
    for f in info.get("formats") or []:
        if f.get("vcodec") == "none" or not f.get("url"):
            continue
        if f.get("acodec") == "none":
            continue  # video-only DASH stream: no sound, never preview
        if f.get("vcodec") is None and f.get("ext") not in ("mp4", "webm", "mov"):
            continue
        if str(f.get("protocol", "")).startswith(("m3u8", "http_dash")):
            continue
        _w, h = _format_dimensions(f)
        h = h or 0
        # Known combined (audio codec named) first, then unknown-codec
        # progressive (Instagram combined MP4), then quality near 480p.
        audio_rank = 2 if f.get("acodec") not in (None, "none") else 1
        score = (audio_rank,
                 1 if f.get("ext") == "mp4" else 0,
                 1 if str(f.get("vcodec", "")).startswith("avc1") else 0,
                 -abs(min(h, 720) - 480) if h else -999)
        cands.append((score, f))
    if cands:
        cands.sort(key=lambda x: x[0], reverse=True)
        pf = cands[0][1]
        preview_url = pf["url"]
        if pf.get("width") and pf.get("height"):
            preview_label = f"{min(pf['width'], pf['height'])}p preview"
        else:
            m = re.search(r"mp4-(\d+)p", pf.get("url") or "")
            if m:
                preview_label = f"{m.group(1)}p preview"
    else:
        # No combined stream (typical YouTube: separate video-only and
        # audio-only formats). Preview via our merge endpoint, which
        # remuxes video+audio with ffmpeg, so preview still has sound.
        vids = [f for f in info.get("formats") or []
                if f.get("vcodec") not in (None, "none")
                and f.get("acodec") == "none" and f.get("url")
                and not str(f.get("protocol", "")).startswith(("m3u8", "http_dash"))]
        auds = [f for f in info.get("formats") or []
                if f.get("vcodec") == "none"
                and f.get("acodec") not in (None, "none") and f.get("url")]
        if vids and auds:
            vids.sort(key=lambda f: (1 if str(f.get("vcodec", "")).startswith("avc1") else 0,
                                     -abs(min(f.get("height") or 480, 720) - 480)),
                      reverse=True)
            preview_url = "/api/preview?url=" + quote(url, safe="")
            vh = vids[0].get("height")
            if vh:
                preview_label = f"{min(vids[0].get('width') or vh, vh)}p preview"
    thumbs = best_thumbnails(info)
    thumb = thumbs[0] if thumbs else None
    if is_youtube(platform) and info.get("id"):
        thumb = f"https://i.ytimg.com/vi/{info['id']}/hqdefault.jpg"
    return jsonify(
        title=info.get("title"), thumbnail=thumb,
        duration=_duration_seconds(info), uploader=info.get("uploader") or info.get("channel"),
        extractor=info.get("extractor_key"), qualities=qualities,
        platform=platform, cover_label=cover_label(platform),
        preview_url=preview_url, preview_label=preview_label,
        embed_url=(f"https://www.youtube.com/embed/{info['id']}"
                   if is_youtube(platform) and info.get("id") else None),
        download_blocked=False, blocked_note=None,
        media_type=info.get("_media_type") or ("video" if qualities else "photo"),
        photo_url=info.get("_photo_url") or thumb,
        **transcript_meta(info),
    )

@app.route("/api/preview")
def api_preview():
    """Preview WITH SOUND when only separate video/audio streams exist
    (YouTube). Remuxes best ~480p video + best audio via ffmpeg and
    streams fragmented MP4 to the browser player."""
    url = request.args.get("url", "").strip()
    if not url.startswith("http"):
        return _json_error("Paste a valid video link first.", 400)
    platform = detect_platform(url)
    try:
        info = get_info(url)
    except BusyError as e:
        return _json_error(str(e), 503, platform)
    except Exception as e:
        return _json_error(clean_error(e, url), 400, platform)
    formats = info.get("formats") or []
    vids = [f for f in formats if f.get("vcodec") not in (None, "none")
            and f.get("acodec") == "none" and f.get("url")
            and not str(f.get("protocol", "")).startswith(("m3u8", "http_dash"))]
    auds = [f for f in formats if f.get("vcodec") == "none"
            and f.get("acodec") not in (None, "none") and f.get("url")
            and not str(f.get("protocol", "")).startswith(("m3u8", "http_dash"))]
    if not vids or not auds:
        return _json_error("Preview with sound is not available for this video.", 404)
    vids.sort(key=lambda f: (1 if str(f.get("vcodec", "")).startswith("avc1") else 0,
                             -abs(min(f.get("height") or 480, 720) - 480)),
              reverse=True)
    auds.sort(key=lambda f: (1 if str(f.get("acodec", "")).startswith("mp4a") else 0,
                             f.get("abr") or f.get("tbr") or 0), reverse=True)
    cmd = ["ffmpeg", "-v", "error", "-threads", "1", "-i", vids[0]["url"],
           "-threads", "1", "-i", auds[0]["url"],
           "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
           "-threads", "1", "-filter_threads", "1",
           "-max_muxing_queue_size", "512",
           "-movflags", "frag_keyframe+empty_moov+default_base_moof",
           "-f", "mp4", "pipe:1"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    def generate():
        try:
            while True:
                chunk = proc.stdout.read(32768)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                proc.kill()
            except Exception:
                pass
    return Response(generate(), mimetype="video/mp4",
                    headers={"Cache-Control": "no-store"})

@app.route("/api/download")
def api_download():
    url = request.args.get("url", "").strip()
    kind = request.args.get("kind", "video")
    if not url.startswith("http"):
        return _json_error("Paste a valid video link first.", 400)
    platform = detect_platform(url)
    if kind == "transcript":
        fmt = request.args.get("format", "txt").lower()
        if fmt not in ("txt", "srt"):
            fmt = "txt"

        def _transcript_response(content, title, lang):
            title = re.sub(r"[\\/:*?\"<>|]+", " ", title or "video")
            title = re.sub(r"\s+", " ", title).strip()[:80] or "video"
            fname = f"{title} transcript ({lang}).{fmt}"
            return Response(content, mimetype="text/plain; charset=utf-8",
                            headers={"Content-Disposition":
                                     f"attachment; filename*=UTF-8''{quote(fname)}"})

        # 1) Finished transcript cached by Fetch / a previous click:
        #    serve it with NO extraction (this click used to re-run
        #    yt-dlp and could tip the free instance into a 502).
        cached = transcript_cache_get(url)
        if cached and cached.get(fmt):
            log.info("transcript cache hit key=%s", _cache_key(url))
            return _transcript_response(cached[fmt], cached.get("title"),
                                        cached.get("language"))
        # 2) Cached info from Fetch: caption track URL is already
        #    known, just fetch the caption file itself (light).
        info = info_cache_get(url)
        # 3) YouTube with nothing cached: light timedtext endpoints
        #    before any heavy extraction.
        if not info and is_youtube(platform) and youtube_video_id(url):
            cues, lang, _src = youtube_timedtext_transcript(
                youtube_video_id(url))
            if cues:
                title = (_youtube_oembed(url).get("title") or "video")
                transcript_cache_put(url, title, lang, cues)
                return _transcript_response(
                    transcript_srt(cues) if fmt == "srt"
                    else transcript_txt(cues), title, lang)
        # 4) Last resort: extract (get_info caches for next time).
        if not info:
            try:
                info = get_info(url)
            except BusyError as e:
                return _json_error(str(e), 503, platform)
            except Exception as e:
                if is_youtube(platform) and youtube_video_id(url):
                    return _json_error(
                        "No transcript or captions are available for this "
                        "video. Transcript works when the video has "
                        "subtitles or automatic captions.", 404)
                return _json_error(clean_error(e, url), 400, platform)
        track = pick_caption_track(info)
        if not track:
            # Cached info may be the blocked-fallback shape (no
            # caption tracks in it): one light timedtext attempt.
            if is_youtube(platform) and youtube_video_id(url):
                cues, lang, _src = youtube_timedtext_transcript(
                    youtube_video_id(url))
                if cues:
                    transcript_cache_put(url, info.get("title"), lang, cues)
                    return _transcript_response(
                        transcript_srt(cues) if fmt == "srt"
                        else transcript_txt(cues), info.get("title"), lang)
            return _json_error(
                "No transcript or captions are available for this video. "
                "Transcript works when the video has subtitles or automatic "
                "captions, which many YouTube videos have.", 404)
        try:
            raw = _fetch_text(track["format"]["url"])
            cues = parse_captions(raw, track["format"].get("ext"))
        except Exception:
            cues = []
        if not cues and is_youtube(platform) and youtube_video_id(url):
            # Caption file blocked/empty: timedtext via WARP, with
            # identity rotation on block, before giving up.
            cues, lang, _src = youtube_timedtext_transcript(
                youtube_video_id(url))
            if cues:
                transcript_cache_put(url, info.get("title"), lang, cues)
                return _transcript_response(
                    transcript_srt(cues) if fmt == "srt"
                    else transcript_txt(cues), info.get("title"), lang)
        if not cues:
            return _json_error(
                "Transcript could not be downloaded for this video. "
                "Please try again, or try another video with captions.", 502)
        transcript_cache_put(url, info.get("title"),
                             track["language"], cues)
        return _transcript_response(
            transcript_srt(cues) if fmt == "srt" else transcript_txt(cues),
            info.get("title"), track["language"])
    if kind in ("thumbnail", "cover", "photo"):
        fname = ("reel-cover.jpg" if platform == "Instagram"
                 else "photo.jpg" if kind == "photo" or platform == "Pinterest"
                 else "thumbnail.jpg")
        inline = request.args.get("inline") == "1"

        def _image_response(data):
            headers = {"Cache-Control": "private, max-age=1800"}
            if not inline:
                headers["Content-Disposition"] = (
                    f"attachment; filename*=UTF-8''{quote(fname)}")
            return Response(data, mimetype="image/jpeg", headers=headers)

        try:
            # 1) Cached image bytes: instant, no extraction. (This
            #    click used to re-run yt-dlp right after Fetch.)
            data = thumbnail_cache_get(url)
            if data:
                log.info("thumbnail cache hit key=%s", _cache_key(url))
                return _image_response(data)
            # 2) Candidate URLs without heavy extraction where
            #    possible: YouTube thumbnails are a fixed URL per
            #    video id; other platforms use the info Fetch
            #    already cached. Extraction is the last resort.
            candidates = []
            vid = youtube_video_id(url) if is_youtube(platform) else None
            if vid:
                candidates = [
                    f"https://i.ytimg.com/vi/{vid}/maxresdefault.jpg",
                    f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"]
            info = info_cache_get(url)
            if info:
                candidates += [c for c in best_thumbnails(info)
                               if c not in candidates]
            if not candidates:
                try:
                    info = get_info(url)
                except Exception:
                    info = generic_media_info(url, platform)
                    if not info:
                        raise
                    info_cache_put(url, info)
                # Instagram: yt-dlp thumbnail list, biggest first.
                candidates = best_thumbnails(info)
            if not candidates:
                return _json_error("No cover image found for this link.", 404)
            data = None
            for c in candidates:
                try:
                    try:
                        _st, _hd, data, _dg = _https_get_ipv4(
                            c, {"User-Agent": "Mozilla/5.0"}, timeout=20)
                    except Exception:
                        req = urllib.request.Request(c, headers={"User-Agent": "Mozilla/5.0"})
                        with urllib.request.urlopen(req, timeout=20) as r:
                            data = r.read()
                    if len(data) > 2000:
                        break
                    data = None
                except Exception:
                    continue
            if not data:
                return _json_error("Cover image download failed. Please try again.", 502)
            thumbnail_cache_put(url, data)
            return _image_response(data)
        except Exception as e:
            return _json_error(clean_error(e, url), 400, platform)

    quality = request.args.get("quality", "192")
    if quality not in ("320", "192", "128", "64"):
        quality = "192"
    out = os.path.join(DOWNLOAD_DIR, "%(title).80s.%(ext)s")
    fid = height = ""
    if kind == "audio":
        opts = {"format": "bestaudio/best", "outtmpl": out, "quiet": True, "no_warnings": True,
                "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                                    "preferredquality": str(quality)}]}
    else:
        height = request.args.get("height", "")
        fid = request.args.get("format_id", "")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", fid or ""):
            fid = ""
        if not height.isdigit():
            height = ""
        if not height and request.args.get("label", "").isdigit():
            # UI quality buttons send label+format_id; keep the
            # height so recovery can fall back to it if the
            # format_id went stale between fetch and download.
            height = request.args.get("label", "")
        # Progressive combined format first (no ffmpeg merge = no
        # OOM on Render free); merge only when the chosen quality
        # has no combined format. See _video_format_selector.
        fmt = _video_format_selector(fid, height)
        opts = {"format": fmt, "merge_output_format": "mp4",
                "outtmpl": out, "quiet": True, "no_warnings": True}
    # More retries for the actual file transfer (memory-neutral:
    # yt-dlp resumes from the .part file on disk).
    opts.update({"retries": 5, "fragment_retries": 5})
    # Client that won the fetch goes first on download; starting
    # again from a blocked client is what produced the false
    # "not available" while fetch/thumbnail/transcript passed.
    cached_info = info_cache_get(url)
    preferred_client = (cached_info or {}).get("_yt_client")
    try:
        try:
            info, path = extract_with_fallback(
                url, opts, download=True,
                preferred_client=preferred_client)
        except BusyError:
            raise
        except Exception as first_error:
            # Fresh extraction other clients / WARP rotation /
            # cached format URL direct stream (see _download_recovery).
            info, path = _download_recovery(
                url, opts, kind, quality, fid, height, first_error)
        # Display name only; the file itself is staged into a private
        # directory and streamed in chunks by _send_file_chunked, so
        # no same-title rename collisions and nothing loads into RAM.
        if kind == "audio":
            base = os.path.splitext(path)[0]
            if not os.path.exists(path) and os.path.exists(base + ".mp3"):
                path = base + ".mp3"
            display_name = f"{os.path.basename(base)} {quality}kbps.mp3"
        else:
            if not os.path.exists(path):
                path = os.path.splitext(path)[0] + ".mp4"
            label = request.args.get("label", "")
            if not label.isdigit():
                label = height
            display_name = os.path.basename(path)
            if label.isdigit():
                display_name = (f"{os.path.splitext(display_name)[0]} "
                                f"{label}p.mp4")
        if not os.path.exists(path):
            return _json_error("Download finished but file was not found.", 500)
        log.info("download ready kind=%s file=%s bytes=%s",
                 kind, display_name, os.path.getsize(path))
        return _send_file_chunked(path, display_name)
    except BusyError as e:
        return _json_error(str(e), 503, platform)
    except Exception as e:
        return _json_error(clean_error(e, url), 400, platform)

PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"><meta name="theme-color" content="#0d1126">
<link rel="preconnect" href="https://i.ytimg.com" crossorigin>
<link rel="dns-prefetch" href="https://www.youtube.com">
<title>Social Video Downloader - Free Video, Audio, Thumbnail and Transcript</title>
<meta name="description" content="Paste a YouTube, Instagram Reel, Pinterest, TikTok, LinkedIn, X or any public photo/video link. Preview with sound and download video qualities, MP3 audio, photo, thumbnail or cover, and transcript TXT or SRT. Free, no ads.">
<style>
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;font-family:"Segoe UI",system-ui,-apple-system,Arial,sans-serif;background:#f6f7f4;color:#14201a;line-height:1.55}
a{color:inherit}
.wrap{max-width:1160px;margin:0 auto;padding:0 24px}
/* Header */
header{position:sticky;top:0;z-index:20;background:rgba(255,255,255,.92);backdrop-filter:blur(10px);border-bottom:1px solid #e4e8df}
.nav{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:14px 0}
.logo{display:flex;align-items:center;gap:11px;text-decoration:none;font-weight:800;font-size:18px;letter-spacing:-.3px}
.logo-mark{width:38px;height:38px;border-radius:11px;background:#14201a;color:#c6f21a;display:flex;align-items:center;justify-content:center;font-size:17px;font-weight:800}
.logo small{display:block;font-size:11px;font-weight:600;color:#6b776d;letter-spacing:.6px;text-transform:uppercase}
.nav-links{display:flex;gap:26px;font-size:14.5px;font-weight:600;color:#3d4a40}
.nav-links a{text-decoration:none}
.nav-links a:hover{color:#0d7a3e}
.nav-cta{background:#14201a;color:#fff!important;padding:10px 18px;border-radius:999px}
/* Hero */
.hero{padding:64px 0 54px;text-align:center;background:radial-gradient(720px 340px at 50% -60px,#e3f7b8 0%,rgba(227,247,184,0) 70%),linear-gradient(180deg,#fbfcfa,#f6f7f4)}
.badge{display:inline-flex;gap:8px;align-items:center;background:#fff;border:1px solid #dfe6d8;border-radius:999px;padding:7px 15px;font-size:13px;font-weight:700;color:#0d7a3e;box-shadow:0 4px 16px rgba(20,32,26,.06)}
.badge i{width:8px;height:8px;border-radius:50%;background:#22c55e;display:inline-block}
h1{font-size:52px;line-height:1.08;letter-spacing:-1.2px;margin:22px auto 14px;max-width:820px}
h1 .hl{color:#0d7a3e}
h1 .hl2{position:relative;white-space:nowrap}
h1 .hl2:after{content:"";position:absolute;left:0;right:0;bottom:4px;height:10px;background:#c6f21a;z-index:-1;border-radius:3px}
.sub{color:#55645a;font-size:17.5px;max-width:720px;margin:0 auto 30px}
/* Paste box */
.paste-card{max-width:880px;margin:0 auto;background:#fff;border:1px solid #e2e8dc;border-radius:22px;padding:18px;box-shadow:0 24px 60px rgba(20,32,26,.10);text-align:left}
.row{display:flex;gap:10px}
.input-box{flex:1;display:flex;align-items:center;gap:6px;border:2px solid #e2e8dc;border-radius:15px;padding:0 8px 0 18px;background:#fbfcfa;min-width:0}
.input-box:focus-within{border-color:#22c55e;background:#fff}
.input-box svg{flex:none;color:#8a978d}
input{flex:1;min-width:0;border:0;outline:none;background:transparent;font-size:16.5px;padding:19px 4px;color:#14201a;font-family:inherit}
.paste-btn{flex:none;border:1px solid #dfe6d8;background:#fff;color:#14201a;font-weight:700;font-size:14px;padding:10px 16px;border-radius:10px;cursor:pointer;font-family:inherit}
.paste-btn:hover{background:#f0f6e8}
#fetch{flex:none;border:0;border-radius:15px;background:#0d7a3e;color:#fff;font-weight:800;font-size:16.5px;padding:0 36px;cursor:pointer;font-family:inherit;box-shadow:0 10px 24px rgba(13,122,62,.28)}
#fetch:hover{background:#0a6834}
#fetch:disabled{opacity:.6;cursor:wait}
.platforms{display:flex;gap:8px;flex-wrap:wrap;justify-content:center;margin:20px auto 0;max-width:880px}
.platforms span{border:1px solid #dfe6d8;border-radius:999px;padding:7px 14px;font-size:13px;font-weight:700;color:#3d4a40;background:#fff}
#platform:empty{display:none}
#platform{margin-top:14px;text-align:center;color:#0d7a3e;font-weight:700;font-size:14.5px;min-height:22px}
.err{max-width:880px;margin:14px auto 0;color:#b3261e;background:#fdecea;border:1px solid #f5c6c2;border-radius:14px;padding:14px 18px;display:none;font-size:15px;text-align:left}
.trust{display:flex;gap:12px;justify-content:center;flex-wrap:wrap;margin-top:26px;color:#55645a;font-size:14px;font-weight:600}
.trust span{display:inline-flex;align-items:center;gap:7px}
.trust b{color:#0d7a3e}
/* Result card */
.card{max-width:1080px;margin:34px auto 0;border:1px solid #e2e8dc;border-radius:24px;padding:28px;display:none;background:#fff;box-shadow:0 24px 60px rgba(20,32,26,.10);text-align:left}
.result-grid{display:grid;grid-template-columns:minmax(0,5fr) minmax(0,6fr);gap:30px;align-items:start}
.preview-side{position:sticky;top:92px}
.prevlabel{color:#0d7a3e;font-size:12.5px;font-weight:800;margin:0 0 10px;text-transform:uppercase;letter-spacing:1.3px}
.card img{width:100%;aspect-ratio:16/9;max-height:70vh;object-fit:contain;border-radius:16px;background:#0c120e}
.card video{width:100%;aspect-ratio:16/9;max-height:70vh;object-fit:contain;border-radius:16px;background:#0c120e;display:none}
.card h2{font-size:21px;line-height:1.35;margin:16px 0 5px;letter-spacing:-.3px}
.meta{color:#6b776d;font-size:14px}
.group{margin-top:20px}
.group:first-child{margin-top:0}
.group h3{font-size:12.5px;margin:0 0 10px;color:#6b776d;text-transform:uppercase;letter-spacing:1.4px;font-weight:800}
.btns{display:grid;grid-template-columns:repeat(auto-fit,minmax(132px,1fr));gap:10px}
.btns a{display:flex;align-items:center;justify-content:center;text-align:center;padding:14px 10px;border-radius:12px;text-decoration:none;font-weight:800;font-size:15.5px;line-height:1.25;min-height:52px;transition:transform .12s,filter .12s}
.btns a:hover{filter:brightness(1.05);transform:translateY(-1px)}
.v{background:#0d7a3e;color:#fff}
.a{background:#14201a;color:#fff}
.t{border:2px solid #0d7a3e;color:#0d7a3e;grid-column:1/-1;background:#f2fbf4}
#transcriptMeta{margin-bottom:10px}
/* Sections */
section{padding:64px 0 8px}
.sec-head{text-align:center;max-width:680px;margin:0 auto 36px}
.sec-head .kicker{color:#0d7a3e;font-weight:800;font-size:12.5px;letter-spacing:1.6px;text-transform:uppercase}
.sec-head h2{font-size:34px;letter-spacing:-.7px;margin:10px 0 10px;line-height:1.15}
.sec-head p{color:#55645a;margin:0;font-size:16px}
.features{display:grid;grid-template-columns:repeat(3,1fr);gap:18px}
.feature{background:#fff;border:1px solid #e4e8df;border-radius:20px;padding:26px;box-shadow:0 8px 26px rgba(20,32,26,.05)}
.feature .icon{width:48px;height:48px;border-radius:14px;background:#eaf7dc;color:#0d7a3e;display:flex;align-items:center;justify-content:center;margin-bottom:16px}
.feature h3{margin:0 0 8px;font-size:17.5px}
.feature p{margin:0;color:#55645a;font-size:14.5px}
.steps{display:grid;grid-template-columns:repeat(3,1fr);gap:18px}
.step{background:#14201a;color:#eef3ec;border-radius:20px;padding:28px;position:relative;overflow:hidden}
.step .num{font-size:46px;font-weight:800;color:#c6f21a;line-height:1;margin-bottom:14px}
.step h3{margin:0 0 8px;font-size:17.5px;color:#fff}
.step p{margin:0;color:#b9c4ba;font-size:14.5px}
.supported{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}
.supported div{background:#fff;border:1px solid #e4e8df;border-radius:16px;padding:20px;text-align:center}
.supported b{display:block;font-size:16px;margin-bottom:4px}
.supported span{color:#6b776d;font-size:13px}
.faq{max-width:820px;margin:0 auto}
.faq details{background:#fff;border:1px solid #e4e8df;border-radius:16px;padding:18px 22px;margin-bottom:12px}
.faq summary{font-weight:800;cursor:pointer;font-size:16px;list-style:none}
.faq summary::-webkit-details-marker{display:none}
.faq summary:after{content:"+";float:right;color:#0d7a3e;font-size:20px;line-height:1}
.faq details[open] summary:after{content:"-"}
.faq p{color:#55645a;margin:12px 0 2px;font-size:15px}
.note{max-width:820px;margin:34px auto 0;color:#8a978d;font-size:13px;line-height:1.65;text-align:center}
footer{margin-top:70px;background:#14201a;color:#b9c4ba;padding:44px 0 34px}
.foot{display:flex;justify-content:space-between;gap:28px;flex-wrap:wrap}
.foot .logo{color:#fff}
.foot p{max-width:420px;font-size:14px;margin:12px 0 0}
.foot-links{display:flex;gap:44px;font-size:14px}
.foot-links b{color:#fff;display:block;margin-bottom:10px}
.foot-links a{display:block;text-decoration:none;margin-bottom:8px}
.foot-links a:hover{color:#c6f21a}
.copy{border-top:1px solid #2a3830;margin-top:32px;padding-top:20px;font-size:13px;color:#8a978d;display:flex;justify-content:space-between;gap:14px;flex-wrap:wrap}
@media(max-width:900px){
 .features{grid-template-columns:repeat(2,1fr)}
 .supported{grid-template-columns:repeat(2,1fr)}
 .result-grid{grid-template-columns:1fr}
 .preview-side{position:static}
}
@media(max-width:640px){
 .wrap{padding:0 16px}
 .nav-links a:not(.nav-cta){display:none}
 .logo{font-size:15px;white-space:nowrap}
 .logo small{font-size:9.5px}
 .nav-cta{white-space:nowrap;padding:9px 14px;font-size:13.5px}
 .hero{padding:40px 0 42px}
 h1{font-size:34px;letter-spacing:-.7px}
 .sub{font-size:15.5px}
 .paste-card{padding:14px;border-radius:18px}
 .row{flex-direction:column}
 .input-box{padding-left:14px}
 input{padding:16px 4px;font-size:15.5px}
 #fetch{padding:17px 24px;width:100%}
 .card{padding:18px;border-radius:18px}
 .btns{grid-template-columns:repeat(2,1fr)}
 .features,.steps{grid-template-columns:1fr}
 section{padding:46px 0 4px}
 .sec-head h2{font-size:27px}
}

/* Browser compat fallbacks */
:focus{outline:3px solid #d9a441;outline-offset:2px}
html,body{overflow-x:hidden}
a,button,select,input{min-height:44px}
img,video,iframe{max-width:100%}
@supports not (aspect-ratio:16/9){img,video,iframe{height:auto}}
</style></head><body>
<header><div class="wrap nav">
<a class="logo" href="#top"><span class="logo-mark">S</span><span>Social Video Downloader<small>Free - No Ads</small></span></a>
<nav class="nav-links">
<a href="#features">Features</a>
<a href="#how">How It Works</a>
<a href="#platforms">Platforms</a>
<a href="#faq">FAQ</a>
<a class="nav-cta" href="#top">Download Now</a>
</nav>
</div></header>

<div class="hero" id="top"><div class="wrap">
<span class="badge"><i></i> Free, unlimited downloads, no ads</span>
<h1>Download Videos, Audio, Thumbnail and <span class="hl">Transcript</span> in <span class="hl2">One Click</span></h1>
<p class="sub">Paste a YouTube, Instagram Reel, Pinterest pin, TikTok, LinkedIn, X or any public photo/video link. The platform is detected automatically, preview plays with sound, and you choose the quality you want.</p>

<div class="paste-card">
<div class="row">
<div class="input-box">
<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>
<input id="url" placeholder="Paste your video or photo link here" oninput="showPlatform()" onkeydown="if(event.key==='Enter')fetchInfo()">
<button class="paste-btn" type="button" onclick="pasteLink()">Paste</button>
</div>
<button id="fetch" onclick="fetchInfo()">Fetch Video</button>
</div>
<div id="platform"></div>
</div>
<div class="err" id="err"></div>

<div class="platforms">
<span>YouTube</span><span>YouTube Shorts</span><span>Instagram Reels</span><span>TikTok</span><span>X (Twitter)</span><span>LinkedIn</span><span>Pinterest</span><span>Any Website Photo/Video</span>
</div>
<div class="trust">
<span><b>&#10003;</b> No sign up</span>
<span><b>&#10003;</b> No ads, no paywall</span>
<span><b>&#10003;</b> Works on mobile and laptop</span>
<span><b>&#10003;</b> Preview with sound</span>
</div>

<div class="card" id="card">
<div class="result-grid">
<div class="preview-side">
<div class="prevlabel" id="prevlabel">Preview</div>
<video id="preview" controls playsinline preload="metadata"></video>
<iframe id="embed" title="YouTube preview" allowfullscreen referrerpolicy="strict-origin-when-cross-origin" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture" style="display:none;width:100%;aspect-ratio:16/9;max-height:70vh;border:0;border-radius:16px;background:#0c120e"></iframe>
<img id="thumb" alt="Video Thumbnail">
<h2 id="title"></h2><div class="meta" id="meta"></div>
</div>
<div>
<div class="err" id="blockedNote" style="margin:0 0 18px"></div>
<div class="group"><h3 id="videoGroupTitle">Video Quality</h3>
<div class="btns" id="videoBtns"></div></div>
<div class="group"><h3 id="audioGroupTitle">Audio Quality</h3>
<div class="btns">
<a class="a" id="dlAudio320" href="#">MP3 320 kbps</a>
<a class="a" id="dlAudio192" href="#">MP3 192 kbps</a>
<a class="a" id="dlAudio128" href="#">MP3 128 kbps</a>
<a class="a" id="dlAudio64" href="#">MP3 64 kbps</a>
</div></div>
<div class="group"><h3 id="coverGroupTitle">Cover</h3>
<div class="btns"><a class="t" id="dlThumb" href="#">Download Thumbnail</a></div></div>
<div class="group"><h3>Transcript</h3>
<div class="meta" id="transcriptMeta"></div>
<div class="btns">
<a class="a" id="dlTranscriptTxt" href="#">Download Transcript TXT</a>
<a class="a" id="dlTranscriptSrt" href="#">Download Transcript SRT</a>
</div></div>
</div>
</div>
</div>
</div></div>

<section id="features"><div class="wrap">
<div class="sec-head"><div class="kicker">Features</div>
<h2>Everything from one link</h2>
<p>One paste gives you the video, the sound, the cover image and the words of the video, each as a separate clean file.</p></div>
<div class="features">
<div class="feature"><div class="icon"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="6 3 20 12 6 21 6 3" fill="currentColor" stroke="none"/></svg></div>
<h3>Video in Every Quality</h3><p>Best Quality or pick your size, from low data-saving quality up to full HD and above where the video offers it. Sound is merged in.</p></div>
<div class="feature"><div class="icon"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg></div>
<h3>Separate MP3 Audio</h3><p>Only the voice or music, as MP3 in 320, 192, 128 or 64 kbps. Perfect for songs, lectures and reel audio.</p></div>
<div class="feature"><div class="icon"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/></svg></div>
<h3>Thumbnail and Reel Cover</h3><p>YouTube thumbnail in highest quality, or the Instagram reel cover image, as a clean JPG file.</p></div>
<div class="feature"><div class="icon"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M16 13H8M16 17H8"/></svg></div>
<h3>Transcript File</h3><p>Download the words of the video as plain TXT, or SRT with timestamps, wherever subtitles or auto captions exist.</p></div>
<div class="feature"><div class="icon"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="4" width="20" height="16" rx="3"/><polygon points="10 9 15 12 10 15" fill="currentColor" stroke="none"/></svg></div>
<h3>Preview With Sound</h3><p>Watch and hear the video right here before downloading, so you always save the right file.</p></div>
<div class="feature"><div class="icon"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="10"/><path d="M2 12h20M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg></div>
<h3>Auto Platform Detection</h3><p>Paste any supported link and the site recognises YouTube, Shorts, Instagram, Pinterest, TikTok, LinkedIn, X and other websites by itself.</p></div>
</div>
</div></section>

<section id="how"><div class="wrap">
<div class="sec-head"><div class="kicker">How It Works</div>
<h2>Download in 3 simple steps</h2>
<p>No account, no software to install. It works in your phone or laptop browser.</p></div>
<div class="steps">
<div class="step"><div class="num">1</div><h3>Copy the link</h3><p>Open the video or reel, tap Share, then Copy Link.</p></div>
<div class="step"><div class="num">2</div><h3>Paste and fetch</h3><p>Paste the link in the box above and press Fetch Video. Preview, qualities and options appear.</p></div>
<div class="step"><div class="num">3</div><h3>Choose and download</h3><p>Pick video quality, MP3 audio, thumbnail or transcript. Your file starts downloading.</p></div>
</div>
</div></section>

<section id="platforms"><div class="wrap">
<div class="sec-head"><div class="kicker">Supported Platforms</div>
<h2>One downloader for your apps</h2>
<p>Public videos and reels work best. Private, login-only and DRM-protected content cannot be downloaded.</p></div>
<div class="supported">
<div><b>YouTube</b><span>Video, MP3, thumbnail, transcript</span></div>
<div><b>YouTube Shorts</b><span>Video, MP3, thumbnail, transcript</span></div>
<div><b>Instagram Reels</b><span>Reel video, MP3, reel cover</span></div>
<div><b>TikTok</b><span>Video, MP3, cover</span></div>
<div><b>LinkedIn</b><span>Public video, MP3, cover</span></div>
<div><b>X (Twitter)</b><span>Video, MP3, cover</span></div>
<div><b>Pinterest</b><span>Photo and video pins, MP3, photo</span></div>
<div><b>Any Website</b><span>Public photo/video where available, incl. VFX sites</span></div>
</div>
</div></section>

<section id="faq"><div class="wrap">
<div class="sec-head"><div class="kicker">FAQ</div>
<h2>Common questions</h2></div>
<div class="faq">
<details><summary>Is this downloader really free?</summary><p>Yes. Downloads are free and unlimited, with no ads, no paywall and no sign up.</p></details>
<details><summary>How do I download only the audio?</summary><p>Paste the link, press Fetch Video, then choose MP3 320, 192, 128 or 64 kbps under Audio Quality. 320 kbps is the clearest sound, 64 kbps is the smallest file.</p></details>
<details><summary>How do I get the transcript of a video?</summary><p>After fetching, use Download Transcript TXT for plain text or SRT for subtitles with timestamps. Transcript works when the video has subtitles or automatic captions, which many YouTube videos have.</p></details>
<details><summary>Why did my link not work?</summary><p>Private videos, age-restricted videos, login-only posts and DRM-protected videos cannot be downloaded. Try a public link, and check the link is copied fully.</p></details>
<details><summary>Does it work on my phone?</summary><p>Yes. Open this page in your phone browser, paste the link, and download. No app installation is needed.</p></details>
<details><summary>What should I download?</summary><p>Download only your own videos or content you have permission to download. Respect the creator and the platform rules.</p></details>
</div>
<p class="note">Note: Download only your own videos or content you have permission to download. Private, age-restricted, login-only and DRM-protected videos cannot be downloaded. LinkedIn, Instagram or Pinterest may ask for login on some content. Large videos take time, please wait after clicking download.</p>
</div></section>

<footer><div class="wrap">
<div class="foot">
<div>
<a class="logo" href="#top"><span class="logo-mark">S</span><span>Social Video Downloader</span></a>
<p>Free video, MP3 audio, thumbnail and transcript downloader for YouTube, Instagram Reels, Pinterest, TikTok, LinkedIn, X and any public photo/video link.</p>
</div>
<div class="foot-links">
<div><b>Site</b><a href="#features">Features</a><a href="#how">How It Works</a><a href="#platforms">Platforms</a><a href="#faq">FAQ</a></div>
<div><b>Download</b><a href="#top">Video Quality</a><a href="#top">MP3 Audio</a><a href="#top">Thumbnail</a><a href="#top">Transcript</a></div>
</div>
</div>
<div class="copy"><span>Social Video Downloader</span><span>Free, unlimited, no ads. Download only content you own or have permission for.</span></div>
</div></footer>

<script>
let current="";
function fmtDur(s){s=Math.floor(Number(s)||0);if(!s)return '';var h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=s%60;return (h?h+':'+String(m).padStart(2,'0'):m)+':'+String(x).padStart(2,'0');}
function detectPlatform(u){
 try{var x=new URL(u),h=x.hostname.toLowerCase();}catch(e){return "";}
 if((h==='youtube.com'||h.endsWith('.youtube.com'))||h.endsWith('youtu.be'))return x.pathname.indexOf('/shorts/')===0?'YouTube Shorts':'YouTube';
 if((h==='instagram.com'||h.endsWith('.instagram.com')))return 'Instagram';
 if((h==='pinterest.com'||h.endsWith('.pinterest.com'))||h==='pin.it'||h.indexOf('.pinterest.')>-1)return 'Pinterest';
 if((h==='x.com'||h.endsWith('.x.com'))||h.endsWith('twitter.com'))return 'X (Twitter)';
 if((h==='tiktok.com'||h.endsWith('.tiktok.com')))return 'TikTok';
 if((h==='linkedin.com'||h.endsWith('.linkedin.com')))return 'LinkedIn';
 if(h.endsWith('vimeo.com'))return 'Vimeo';
 if(h.endsWith('dailymotion.com'))return 'Dailymotion';
 if(h.endsWith('reddit.com'))return 'Reddit';
 return 'Other Website';
}
var prefetchTimer=null,prefetchUrl='',prefetchPromise=null;
function schedulePrefetch(){
 var u=document.getElementById('url').value.trim();
 if(!/^https?:\/\//.test(u)||u===prefetchUrl)return;
 clearTimeout(prefetchTimer);
 prefetchTimer=setTimeout(function(){
  prefetchUrl=u;
  // Warm the server cache while the user reads the page: Fetch
  // then answers from cache/singleflight instead of starting cold.
  prefetchPromise=fetch('/api/info',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url:u})}).catch(function(){return null;});
 },300);
}
function showPlatform(){
 var u=document.getElementById('url').value.trim(),p=u?detectPlatform(u):'';
 schedulePrefetch();
 document.getElementById('platform').textContent=p?('Platform detected: '+p+(p==='Instagram'?' (Reel video + audio + reel cover)':(p==='YouTube'||p==='YouTube Shorts')?' (video + audio + thumbnail + transcript)':p==='Pinterest'?' (photo + video pins)':p==='Other Website'?' (public photo/video, if available)':'')):'';
}
async function pasteLink(){
 try{
  if(!navigator.clipboard||!navigator.clipboard.readText)throw new Error('no clipboard');var t=await navigator.clipboard.readText();
  if(t){document.getElementById('url').value=t.trim();showPlatform();}
 }catch(e){document.getElementById('url').focus();}
}
// Thumbnail/transcript are small files: download via fetch so a
// busy/restarting server shows a message here and retries, instead
// of navigating the whole page to a 502 error screen.
async function smallDownload(ev){
 var a=ev.currentTarget,href=a.getAttribute('href');
 if(!href||href==='#')return;
 ev.preventDefault();
 var err=document.getElementById('err'),old=a.textContent;
 a.style.pointerEvents='none';a.textContent='Downloading...';
 try{
  for(var attempt=0;attempt<4;attempt++){
   try{
    var r=await fetch(href);
    if(r.status===502||r.status===503){await new Promise(function(s){setTimeout(s,4000);});continue;}
    if(!r.ok){var d=await r.json().catch(function(){return{};});var be=new Error(d.error||'Download failed. Please try again.');be.final=true;throw be;}
    var blob=await r.blob(),name='download';
    var cd=r.headers.get('Content-Disposition')||'';
    var m=cd.match(/filename\*=UTF-8''([^;]+)/)||cd.match(/filename="?([^";]+)"?/);
    if(m)name=decodeURIComponent(m[1]);
    var u=URL.createObjectURL(blob),t=document.createElement('a');
    t.href=u;t.download=name;document.body.appendChild(t);t.click();t.remove();
    setTimeout(function(){URL.revokeObjectURL(u);},4000);
    err.style.display='none';return;
   }catch(e){
    if(e&&e.final)throw e;
    if(attempt===3)throw new Error('Server is busy or restarting. Please wait a minute and tap again.');
    await new Promise(function(s){setTimeout(s,4000);});
   }
  }
  throw new Error('Server is busy or restarting. Please wait a minute and tap again.');
 }catch(e){err.textContent=e.message;err.style.display='block';}
 finally{a.style.pointerEvents='';a.textContent=old;}
}
['dlThumb','dlTranscriptTxt','dlTranscriptSrt'].forEach(function(id){
 var el=document.getElementById(id);if(el)el.addEventListener('click',smallDownload);
});
async function fetchInfo(){
 const url=document.getElementById('url').value.trim();
 const err=document.getElementById('err'),card=document.getElementById('card'),btn=document.getElementById('fetch');
 err.style.display='none';card.style.display='none';btn.disabled=true;btn.textContent='Fetching Video...';
 try{
  var r=null;
  if(prefetchPromise&&prefetchUrl===url){r=await prefetchPromise;prefetchPromise=null;}
  if(!r)r=await fetch('/api/info',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url})});
  const d=await r.json().catch(function(){return{error:'Server is busy or restarting. Please wait a minute and try again.'};});
  if(!r.ok)throw new Error(d.error||'Failed');
  current=url;
  var platform=d.platform||detectPlatform(url), ig=platform==='Instagram';
  document.getElementById('platform').textContent='Platform detected: '+platform;
  var cover='/api/download?url='+encodeURIComponent(url)+'&kind=cover&inline=1';
  var img=document.getElementById('thumb'),vid=document.getElementById('preview'),emb=document.getElementById('embed');
  img.src=d.thumbnail||cover;img.style.display='block';
  vid.pause();vid.removeAttribute('src');vid.style.display='none';vid.poster=cover;
  emb.removeAttribute('src');emb.style.display='none';
  var bn=document.getElementById('blockedNote');
  if(d.download_blocked&&d.blocked_note){bn.textContent=d.blocked_note;bn.style.display='block';}else{bn.style.display='none';}
  document.getElementById('prevlabel').textContent=(ig?'Reel Preview':'Video Preview')+(d.preview_label?' - '+d.preview_label.replace(' preview',''):'');
  if(d.preview_url){
    vid.muted=false;vid.volume=1;vid.src=d.preview_url;vid.style.display='block';img.style.display='none';
    vid.onerror=function(){vid.style.display='none';img.style.display='block';};
  }else if(d.embed_url){
    emb.src=d.embed_url;emb.style.display='block';img.style.display='none';
  }
  document.getElementById('title').textContent=d.title||'Video';
  const mins=d.duration?fmtDur(d.duration):'';
  var qs=d.qualities||[];
  document.getElementById('meta').textContent=[platform,d.uploader,mins,qs.length?'Up to '+qs[qs.length-1].label+'p':''].filter(Boolean).join('  |  ');
  const q='?url='+encodeURIComponent(url);
  document.getElementById('videoGroupTitle').textContent=ig?'Reel Video Quality':'Video Quality';
  document.getElementById('audioGroupTitle').textContent=ig?'Reel Audio Quality':'Audio Quality';
  document.getElementById('coverGroupTitle').textContent=d.cover_label||(ig?'Reel Cover':'Thumbnail');
  var vb=document.getElementById('videoBtns');vb.innerHTML='';
  var isPhoto=d.media_type==='photo';
  if(isPhoto){
    document.getElementById('videoGroupTitle').textContent='Photo';
    var pa=document.createElement('a');pa.className='v';pa.textContent='Download Photo';pa.title='Download photo in full quality';pa.href='/api/download'+q+'&kind=photo';pa.style.gridColumn='1/-1';vb.appendChild(pa);
  }else if(d.download_blocked){
    var na=document.createElement('a');na.className='v';na.textContent='Video download blocked on this server';na.href='#';na.style.opacity='.45';na.style.pointerEvents='none';na.style.gridColumn='1/-1';vb.appendChild(na);
  }else{
    var best=document.createElement('a');best.className='v';best.textContent='Best Quality';best.title='Download video in best quality';best.href='/api/download'+q+'&kind=video';vb.appendChild(best);
    qs.slice().reverse().forEach(function(item){var a=document.createElement('a');a.className='v';a.textContent=item.label+'p';a.title='Download video '+item.label+'p';a.href='/api/download'+q+'&kind=video&label='+item.label+(item.format_id?'&format_id='+encodeURIComponent(item.format_id):'&height='+item.label);vb.appendChild(a);});
  }
  [320,192,128,64].forEach(function(k){var el=document.getElementById('dlAudio'+k);el.textContent='MP3 '+k+' kbps';el.title='Download audio MP3 '+k+' kbps';el.href='/api/download'+q+'&kind=audio&quality='+k;el.style.opacity=(d.download_blocked||isPhoto)?'.45':'';el.style.pointerEvents=(d.download_blocked||isPhoto)?'none':'';});
  var th=document.getElementById('dlThumb');th.textContent='Download '+(d.cover_label||'Thumbnail');th.href='/api/download'+q+'&kind=cover';
  var tm=document.getElementById('transcriptMeta');
  var tt=document.getElementById('dlTranscriptTxt'),ts=document.getElementById('dlTranscriptSrt');
  tt.href='/api/download'+q+'&kind=transcript&format=txt';
  ts.href='/api/download'+q+'&kind=transcript&format=srt';
  if(d.transcript_available){
    tm.textContent='Transcript available: '+(d.transcript_language||'')+' ('+(d.transcript_source||'Captions')+')';
    tt.style.opacity='';tt.style.pointerEvents='';ts.style.opacity='';ts.style.pointerEvents='';
  }else{
    tm.textContent=isPhoto?'Transcript is for videos with captions.':'No transcript or captions are available for this video.';
    tt.style.opacity='.45';tt.style.pointerEvents='none';ts.style.opacity='.45';ts.style.pointerEvents='none';
  }
  card.style.display='block';
  card.scrollIntoView({behavior:'smooth',block:'nearest'});
 }catch(e){err.textContent=e.message;err.style.display='block';}
 btn.disabled=false;btn.textContent='Fetch Video';
}
// Keep-alive: while this page is open, ping every 4 minutes so the
// free server does not fall asleep between paste and download.
setInterval(function(){if(!document.hidden)fetch('/api/ping').catch(function(){});},240000);
</script></body></html>"""

def _minify_page(page):
    """Conservative page-weight cut: strip CSS comments and collapse
    CSS/HTML whitespace OUTSIDE <script> (JS is left byte-identical,
    so behaviour cannot change). Gzip does the rest."""
    def _css(m):
        css = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S)
        css = re.sub(r"\s+", " ", css)
        css = re.sub(r"\s*([{}:;,>])\s*", r"\1", css)
        css = css.replace(";}", "}")
        return "<style>" + css.strip() + "</style>"
    page = re.sub(r"<style>(.*?)</style>", _css, page, flags=re.S)
    head, sep, tail = page.partition("<script>")
    head = re.sub(r">\s+<", "><", head)
    head = re.sub(r"\n\s*", "\n", head)
    tail = re.sub(r"\n[ \t]+", "\n", tail)
    tail = re.sub(r"\n{2,}", "\n", tail)
    return head + sep + tail

PAGE_MIN = _minify_page(PAGE)
PAGE_ETAG = '"' + hashlib.sha256(PAGE_MIN.encode()).hexdigest()[:20] + '"'
log.info("page bytes=%s minified=%s gzip=%s", len(PAGE.encode()),
         len(PAGE_MIN.encode()),
         len(gzip.compress(PAGE_MIN.encode(), 6)))

if __name__ == "__main__":
    print("Open http://127.0.0.1:5000 in your browser")
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
