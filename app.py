import os, re, tempfile, urllib.request
from urllib.parse import urlparse
from flask import Flask, request, jsonify, send_file, Response
import yt_dlp

def detect_platform(url):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.endswith("youtube.com") or host.endswith("youtu.be"):
        if "/shorts/" in (parsed.path or ""):
            return "YouTube Shorts"
        return "YouTube"
    if host.endswith("instagram.com"):
        return "Instagram"
    if host.endswith("facebook.com") or host.endswith("fb.watch"):
        return "Facebook"
    if host.endswith("x.com") or host.endswith("twitter.com"):
        return "X (Twitter)"
    if host.endswith("tiktok.com"):
        return "TikTok"
    if host.endswith("linkedin.com"):
        return "LinkedIn"
    if host.endswith("mxplayer.in") or host.endswith("mxplay.com"):
        return "MX Player"
    return "Other"

def is_youtube(platform):
    return platform in ("YouTube", "YouTube Shorts")

def cover_label(platform):
    if platform == "Instagram":
        return "Reel Cover"
    if is_youtube(platform):
        return "Thumbnail"
    return "Cover / Thumbnail"

def best_thumbnails(info):
    thumbs = [t for t in (info.get("thumbnails") or []) if t.get("url")]
    thumbs.sort(key=lambda t: (t.get("width") or 0) * (t.get("height") or 0), reverse=True)
    urls = [t["url"] for t in thumbs]
    if info.get("thumbnail") and info["thumbnail"] not in urls:
        urls.insert(0, info["thumbnail"])
    return urls

app = Flask(__name__)
DOWNLOAD_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "downloads")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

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
    if is_youtube(detect_platform(url)) and "no video formats" in low:
        return ("YouTube did not return any downloadable format for this link from "
                "this server. Please try again after some time, or try another link.")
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
    if detect_platform(url) == "MX Player":
        return ("MX Player videos are usually DRM-protected or login-only, so they cannot be "
                "downloaded here. If this is a free public MX Player video without DRM, try again; "
                "otherwise this link cannot be downloaded.")
    if detect_platform(url) == "LinkedIn" and any(s in low for s in (
            "login", "log in", "cookies", "sign in", "403", "429", "not available")):
        return ("LinkedIn is asking for login for this video, so it cannot be downloaded here. "
                "Public LinkedIn videos sometimes work; login-only videos cannot be downloaded.")
    if "drm" in low:
        return "This video is DRM-protected, so it cannot be downloaded."
    if "Unsupported URL" in msg:
        return ("This link is not supported. Paste a YouTube, YouTube Shorts, Instagram, TikTok, "
                "X (Twitter), LinkedIn, Facebook, or MX Player video link.")
    return ("Could not fetch this link. Check that the link is correct and public, "
            "then try again.")

# YouTube sometimes bot-blocks datacenter IPs for some player clients but not
# others. Try clients one by one (no cookies/account) until one works.
# Locally verified 2026-12-15: default and tv_embedded return full formats;
# android/ios/tv/web_safari/mweb alone got the bot error on this network,
# but they can behave differently on another IP, so they stay as fallbacks.
# android_vr works but usually only low quality, so it is near the end.
YOUTUBE_ATTEMPTS = [
    {"player_client": ["default", "tv_embedded"]},
    {"player_client": ["tv_embedded"]},
    {"player_client": ["tv"]},
    {"player_client": ["android"]},
    {"player_client": ["ios"]},
    {"player_client": ["web_safari"]},
    {"player_client": ["mweb"]},
    {"player_client": ["android_vr"]},
    {"player_client": ["web_safari"], "impersonate": True},
    {"player_client": ["tv_embedded"], "impersonate": True},
]

def _is_retryable_youtube_error(e):
    low = str(e).lower()
    return any(s in low for s in (
        "sign in to confirm", "not a bot", "no video formats",
        "page needs to be reloaded", "drm protected", "403", "429"))

def extract_with_fallback(url, base_opts, download=False):
    """extract_info with YouTube player-client fallback; other platforms once."""
    if not is_youtube(detect_platform(url)):
        with yt_dlp.YoutubeDL(base_opts) as ydl:
            info = ydl.extract_info(url, download=download)
            filename = ydl.prepare_filename(info) if download else None
        return info, filename
    last_error = None
    for attempt in YOUTUBE_ATTEMPTS:
        opts = dict(base_opts)
        opts["extractor_args"] = {"youtube": {
            "player_client": attempt["player_client"]}}
        if attempt.get("impersonate"):
            try:
                from yt_dlp.networking.impersonate import ImpersonateTarget
                opts["impersonate"] = ImpersonateTarget(client="chrome")
            except Exception:
                continue
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=download)
                # prepare_filename needs the ydl; caller uses returned filename
                filename = ydl.prepare_filename(info) if download else None
            return info, filename
        except Exception as e:
            last_error = e
            if not _is_retryable_youtube_error(e):
                raise
    raise last_error

def get_info(url):
    opts = {"quiet": True, "no_warnings": True, "skip_download": True,
            "retries": 3, "fragment_retries": 3}
    info, _ = extract_with_fallback(url, opts, download=False)
    if info.get("_type") == "playlist" and info.get("entries"):
        info = info["entries"][0]
    return info

@app.route("/")
def home():
    return Response(PAGE, mimetype="text/html")

@app.route("/api/info", methods=["POST"])
def api_info():
    url = (request.json or {}).get("url", "").strip()
    if not url.startswith("http"):
        return jsonify(error="Paste a valid video link first."), 400
    platform = detect_platform(url)
    try:
        info = get_info(url)
    except Exception as e:
        return jsonify(error=clean_error(e, url), platform=platform), 400
    # One entry per resolution, prefer H.264 (plays everywhere) at same size.
    by_size = {}
    for f in info.get("formats") or []:
        if f.get("vcodec") == "none":
            continue
        h = f.get("height")
        if not h:
            # LinkedIn formats carry no dimensions; resolution is in the URL.
            m = re.search(r"mp4-(\d+)p", f.get("url") or "")
            if not m:
                continue
            h = int(m.group(1))
        w = f.get("width") or h
        label = min(w, h)
        cur = by_size.get((w, h))
        if cur is None or str(f.get("vcodec", "")).startswith("avc1"):
            by_size[(w, h)] = {"label": label, "width": w, "height": h,
                                "format_id": f.get("format_id"), "ext": f.get("ext")}
    qualities = sorted(by_size.values(), key=lambda q: q["label"])
    # Preview stream: direct playable URL, prefer combined mp4 (video+audio)
    # up to 720p so it loads fast on phone; combined audio+video preferred
    # so preview plays WITH sound when user presses play.
    preview_url, preview_label = None, None
    cands = []
    for f in info.get("formats") or []:
        if f.get("vcodec") == "none" or not f.get("url"):
            continue
        if f.get("vcodec") is None and f.get("ext") not in ("mp4", "webm", "mov"):
            continue
        if str(f.get("protocol", "")).startswith(("m3u8", "http_dash")):
            continue
        h = f.get("height") or 0
        if not h:
            m = re.search(r"mp4-(\d+)p", f.get("url") or "")
            h = int(m.group(1)) if m else 0
        score = (1 if f.get("acodec") not in (None, "none") else 0,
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
    thumbs = best_thumbnails(info)
    thumb = thumbs[0] if thumbs else None
    if is_youtube(platform) and info.get("id"):
        thumb = f"https://i.ytimg.com/vi/{info['id']}/hqdefault.jpg"
    return jsonify(
        title=info.get("title"), thumbnail=thumb,
        duration=info.get("duration"), uploader=info.get("uploader") or info.get("channel"),
        extractor=info.get("extractor_key"), qualities=qualities,
        platform=platform, cover_label=cover_label(platform),
        preview_url=preview_url, preview_label=preview_label,
    )

@app.route("/api/download")
def api_download():
    url = request.args.get("url", "").strip()
    kind = request.args.get("kind", "video")
    if not url.startswith("http"):
        return "Paste a valid video link first.", 400
    platform = detect_platform(url)
    if kind in ("thumbnail", "cover"):
        try:
            info = get_info(url)
            # Instagram: yt-dlp thumbnail list, biggest (reel cover) first.
            candidates = best_thumbnails(info)
            if not candidates:
                return "No cover image found for this link.", 404
            # YouTube: try highest quality thumbnail first
            vid = info.get("id")
            if is_youtube(platform) and vid:
                candidates = [f"https://i.ytimg.com/vi/{vid}/maxresdefault.jpg",
                              f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"] + candidates
            data = None
            for c in candidates:
                try:
                    req = urllib.request.Request(c, headers={"User-Agent": "Mozilla/5.0"})
                    with urllib.request.urlopen(req, timeout=20) as r:
                        data = r.read()
                    if len(data) > 2000:
                        break
                except Exception:
                    continue
            if not data:
                return "Cover image download failed.", 502
            fname = "reel-cover.jpg" if platform == "Instagram" else "thumbnail.jpg"
            tmp = os.path.join(tempfile.gettempdir(), fname)
            with open(tmp, "wb") as fh:
                fh.write(data)
            inline = request.args.get("inline") == "1"
            return send_file(tmp, as_attachment=not inline, download_name=fname)
        except Exception as e:
            return clean_error(e, url), 400

    quality = request.args.get("quality", "192")
    if quality not in ("320", "192", "128", "64"):
        quality = "192"
    out = os.path.join(DOWNLOAD_DIR, "%(title).80s.%(ext)s")
    if kind == "audio":
        opts = {"format": "bestaudio/best", "outtmpl": out, "quiet": True, "no_warnings": True,
                "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                                    "preferredquality": str(quality)}]}
    else:
        height = request.args.get("height", "")
        fid = request.args.get("format_id", "")
        if re.fullmatch(r"[A-Za-z0-9._-]{1,80}", fid or ""):
            # Exact format chosen in UI (correct for portrait reels too), plus audio.
            fmt = f"{fid}+bestaudio/best"
        elif height.isdigit():
            fmt = (f"bestvideo[height<={height}][vcodec^=avc1]+bestaudio[ext=m4a]/"
                   f"bestvideo[height<={height}]+bestaudio/best[height<={height}]")
        else:
            fmt = "bestvideo[vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"
        opts = {"format": fmt, "merge_output_format": "mp4",
                "outtmpl": out, "quiet": True, "no_warnings": True}
    opts.update({"retries": 3, "fragment_retries": 3})
    try:
        info, path = extract_with_fallback(url, opts, download=True)
        if kind == "audio":
            base = os.path.splitext(path)[0]
            qpath = f"{base} {quality}kbps.mp3"
            if os.path.exists(base + ".mp3") and not os.path.exists(qpath):
                os.replace(base + ".mp3", qpath)
            path = qpath
        else:
            if not os.path.exists(path):
                path = os.path.splitext(path)[0] + ".mp4"
            label = request.args.get("label", "")
            if not label.isdigit():
                label = height
            if label.isdigit() and os.path.exists(path):
                hpath = f"{os.path.splitext(path)[0]} {label}p.mp4"
                if not os.path.exists(hpath):
                    os.replace(path, hpath)
                path = hpath
        if not os.path.exists(path):
            return "Download finished but file was not found.", 500
        return send_file(path, as_attachment=True)
    except Exception as e:
        return clean_error(e, url), 400

PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Social Video Downloader</title>
<style>
*{box-sizing:border-box}body{margin:0;font-family:Segoe UI,Arial,sans-serif;background:#0a0a09;color:#f2ede3}
.wrap{max-width:1080px;margin:0 auto;padding:56px 28px 64px}
h1{font-size:42px;line-height:1.1;letter-spacing:-.5px;margin:0 0 10px}h1 span{color:#c6f21a}
p.sub{color:#a8a29a;margin:0 0 16px;line-height:1.65}
.platforms{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 24px}
.platforms span{border:1px solid #333;border-radius:999px;padding:7px 13px;font-size:13px;font-weight:600;color:#d8d2c6;background:#151512}
.row{display:flex;gap:10px;flex-wrap:wrap}
input{flex:1;min-width:280px;padding:19px 20px;border-radius:14px;border:1px solid #333;background:#151512;color:#f2ede3;font-size:17px;outline:none}
input:focus{border-color:#c6f21a}
button{padding:19px 34px;border:0;border-radius:14px;background:#c6f21a;color:#111;font-weight:700;font-size:17px;cursor:pointer;white-space:nowrap}
button:hover{filter:brightness(1.06)}button:disabled{opacity:.55;cursor:wait}
.card{margin-top:32px;border:1px solid #2a2a26;border-radius:20px;padding:30px;display:none;background:#121210;box-shadow:0 18px 50px rgba(0,0,0,.35)}
.group{margin-top:22px}.group h3{font-size:13px;margin:0 0 10px;color:#a8a29a;text-transform:uppercase;letter-spacing:1.4px;font-weight:700}
@media(max-width:640px){.wrap{padding:34px 16px 48px}h1{font-size:34px}.row button{width:100%;padding:17px 24px}input{min-width:0;width:100%;padding:17px 16px}.card{padding:18px}.btns{grid-template-columns:repeat(2,1fr)}}
.card img{width:100%;aspect-ratio:16/9;max-height:78vh;object-fit:contain;border-radius:14px;background:#000}
.card video{width:100%;aspect-ratio:16/9;max-height:78vh;object-fit:contain;border-radius:14px;background:#000;display:none}
.prevlabel{color:#c6f21a;font-size:13px;font-weight:700;margin:0 0 8px;text-transform:uppercase;letter-spacing:1px}
.card h2{font-size:20px;margin:14px 0 4px}
.meta{color:#a8a29a;font-size:14px}
.btns{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px}
.btns a{display:flex;align-items:center;justify-content:center;text-align:center;padding:15px 10px;border-radius:12px;text-decoration:none;font-weight:700;font-size:16px;line-height:1.25;min-height:52px}
.btns a:hover{filter:brightness(1.06)}
.v{background:#c6f21a;color:#111}.a{background:#f2ede3;color:#111}.t{border:1px solid #c6f21a;color:#c6f21a;grid-column:1/-1}
.err{margin-top:18px;color:#ff8a8a;display:none}
.note{margin-top:30px;color:#8a857c;font-size:13px;line-height:1.6}
</style></head><body><div class="wrap">
<h1>Social Video <span>Downloader.</span></h1>
<p class="sub">Paste a video link and the platform is detected automatically. Download video in different qualities, separate MP3 audio, and thumbnail or cover image. Free, unlimited downloads, no ads.</p>
<div class="platforms"><span>YouTube</span><span>YouTube Shorts</span><span>Instagram Reels</span><span>TikTok</span><span>X (Twitter)</span><span>LinkedIn</span><span>Facebook</span><span>MX Player</span></div>
<div class="row"><input id="url" placeholder="Paste a YouTube, Instagram Reel, TikTok, LinkedIn or MX Player link" oninput="showPlatform()">
<button id="fetch" onclick="fetchInfo()">Fetch Video</button></div>
<div class="meta" id="platform" style="margin-top:12px"></div>
<div class="err" id="err"></div>
<div class="card" id="card">
<div class="prevlabel" id="prevlabel">Preview</div>
<video id="preview" controls playsinline preload="metadata"></video>
<img id="thumb" alt="Video Thumbnail">
<h2 id="title"></h2><div class="meta" id="meta"></div>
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
</div>
<p class="note">Note: Download only your own videos or content you have permission to download. Private, age-restricted, login-only and DRM-protected videos cannot be downloaded. MX Player videos are usually DRM-protected, and LinkedIn or Instagram may ask for login on some videos. Large videos take time, please wait after clicking download.</p>
</div><script>
let current="";
function detectPlatform(u){
 try{var x=new URL(u),h=x.hostname.toLowerCase();}catch(e){return "";}
 if(h.endsWith('youtube.com')||h.endsWith('youtu.be'))return x.pathname.indexOf('/shorts/')===0?'YouTube Shorts':'YouTube';
 if(h.endsWith('instagram.com'))return 'Instagram';
 if(h.endsWith('facebook.com')||h.endsWith('fb.watch'))return 'Facebook';
 if(h.endsWith('x.com')||h.endsWith('twitter.com'))return 'X (Twitter)';
 if(h.endsWith('tiktok.com'))return 'TikTok';
 if(h.endsWith('linkedin.com'))return 'LinkedIn';
 if(h.endsWith('mxplayer.in')||h.endsWith('mxplay.com'))return 'MX Player';
 return 'Other';
}
function showPlatform(){
 var u=document.getElementById('url').value.trim(),p=u?detectPlatform(u):'';
 document.getElementById('platform').textContent=p?('Platform detected: '+p+(p==='Instagram'?' (Reel video + audio + reel cover)':(p==='YouTube'||p==='YouTube Shorts')?' (video + audio + thumbnail)':p==='MX Player'?' (DRM or login videos cannot be downloaded)':'')):'';
}
async function fetchInfo(){
 const url=document.getElementById('url').value.trim();
 const err=document.getElementById('err'),card=document.getElementById('card'),btn=document.getElementById('fetch');
 err.style.display='none';card.style.display='none';btn.disabled=true;btn.textContent='Fetching Video...';
 try{
  const r=await fetch('/api/info',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url})});
  const d=await r.json();
  if(!r.ok)throw new Error(d.error||'Failed');
  current=url;
  var platform=d.platform||detectPlatform(url), ig=platform==='Instagram';
  document.getElementById('platform').textContent='Platform detected: '+platform;
  var cover='/api/download?url='+encodeURIComponent(url)+'&kind=cover&inline=1';
  var img=document.getElementById('thumb'),vid=document.getElementById('preview');
  img.src=cover;img.style.display='block';
  vid.pause();vid.removeAttribute('src');vid.style.display='none';vid.poster=cover;
  document.getElementById('prevlabel').textContent=(ig?'Reel Preview':'Video Preview')+(d.preview_label?' · '+d.preview_label.replace(' preview',''):'');
  if(d.preview_url){
    vid.muted=false;vid.volume=1;vid.src=d.preview_url;vid.style.display='block';img.style.display='none';
    vid.onerror=function(){vid.style.display='none';img.style.display='block';};
  }
  document.getElementById('title').textContent=d.title||'Video';
  const mins=d.duration?Math.floor(d.duration/60)+':'+String(d.duration%60).padStart(2,'0'):'';
  var qs=d.qualities||[];
  document.getElementById('meta').textContent=[platform,d.uploader,mins,qs.length?'Up to '+qs[qs.length-1].label+'p':''].filter(Boolean).join('  |  ');
  const q='?url='+encodeURIComponent(url);
  document.getElementById('videoGroupTitle').textContent=ig?'Reel Video Quality':'Video Quality';
  document.getElementById('audioGroupTitle').textContent=ig?'Reel Audio Quality':'Audio Quality';
  document.getElementById('coverGroupTitle').textContent=ig?'Reel Cover':'Thumbnail';
  var vb=document.getElementById('videoBtns');vb.innerHTML='';
  var best=document.createElement('a');best.className='v';best.textContent='Best Quality';best.title='Download video in best quality';best.href='/api/download'+q+'&kind=video';vb.appendChild(best);
  qs.slice().reverse().forEach(function(item){var a=document.createElement('a');a.className='v';a.textContent=item.label+'p';a.title='Download video '+item.label+'p';a.href='/api/download'+q+'&kind=video&label='+item.label+(item.format_id?'&format_id='+encodeURIComponent(item.format_id):'&height='+item.height);vb.appendChild(a);});
  [320,192,128,64].forEach(function(k){var el=document.getElementById('dlAudio'+k);el.textContent='MP3 '+k+' kbps';el.title='Download audio MP3 '+k+' kbps';el.href='/api/download'+q+'&kind=audio&quality='+k;});
  var th=document.getElementById('dlThumb');th.textContent='Download '+(d.cover_label||'Thumbnail');th.href='/api/download'+q+'&kind=cover';
  card.style.display='block';
 }catch(e){err.textContent=e.message;err.style.display='block';}
 btn.disabled=false;btn.textContent='Fetch Video';
}
</script></body></html>"""

if __name__ == "__main__":
    print("Open http://127.0.0.1:5000 in your browser")
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
