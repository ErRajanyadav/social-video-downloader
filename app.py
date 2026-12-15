import os, re, tempfile, urllib.request
from urllib.parse import urlparse
from flask import Flask, request, jsonify, send_file, Response
import yt_dlp

def detect_platform(url):
    host = (urlparse(url).hostname or "").lower()
    if host.endswith("youtube.com") or host.endswith("youtu.be"):
        return "YouTube"
    if host.endswith("instagram.com"):
        return "Instagram"
    if host.endswith("facebook.com") or host.endswith("fb.watch"):
        return "Facebook"
    if host.endswith("x.com") or host.endswith("twitter.com"):
        return "X"
    if host.endswith("tiktok.com"):
        return "TikTok"
    return "Other"

def cover_label(platform):
    if platform == "Instagram":
        return "Reel Cover"
    if platform == "YouTube":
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
    if detect_platform(url) == "Instagram" and any(s in low for s in (
            "login", "log in", "cookies", "checkpoint", "empty media response",
            "rate-limit", "rate limit", "429", "403", "not available for anonymous")):
        return ("Instagram is asking for login for this reel, so it cannot be downloaded here. "
                "Public reels usually work; private-account reels cannot be downloaded.")
    if "Private video" in msg or "private" in msg.lower():
        return "This video is private, so it cannot be downloaded."
    if "age" in msg.lower() and ("confirm" in msg.lower() or "restrict" in msg.lower()):
        return "This video is age-restricted and needs sign-in, so it cannot be downloaded here."
    if "not available" in msg.lower() or "unavailable" in msg.lower():
        return "This video is not available (removed, region-blocked, or wrong link)."
    if "Unsupported URL" in msg:
        return "This link is not supported. Paste a YouTube, Instagram, Facebook, X, or TikTok video link."
    return "Could not fetch this link. Check the link and try again. Detail: " + msg[:300]

def get_info(url):
    opts = {"quiet": True, "no_warnings": True, "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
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
        if f.get("vcodec") in (None, "none") or not f.get("height"):
            continue
        w, h = f.get("width") or f["height"], f["height"]
        label = min(w, h)
        cur = by_size.get((w, h))
        if cur is None or str(f.get("vcodec", "")).startswith("avc1"):
            by_size[(w, h)] = {"label": label, "width": w, "height": h,
                                "format_id": f.get("format_id"), "ext": f.get("ext")}
    qualities = sorted(by_size.values(), key=lambda q: q["label"])
    # Preview stream: direct playable URL, prefer combined mp4 (video+audio)
    # up to 720p so it loads fast on phone; video-only is fine (muted preview).
    preview_url, preview_label = None, None
    cands = []
    for f in info.get("formats") or []:
        if f.get("vcodec") in (None, "none") or not f.get("url"):
            continue
        if str(f.get("protocol", "")).startswith(("m3u8", "http_dash")):
            continue
        h = f.get("height") or 0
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
    thumbs = best_thumbnails(info)
    thumb = thumbs[0] if thumbs else None
    if platform == "YouTube" and info.get("id"):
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
            if platform == "YouTube" and vid:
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
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            path = ydl.prepare_filename(info)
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
.wrap{max-width:760px;margin:0 auto;padding:40px 20px}
h1{font-size:42px;margin:0 0 6px}h1 span{color:#c6f21a}
p.sub{color:#a8a29a;margin:0 0 28px}
.row{display:flex;gap:10px;flex-wrap:wrap}
input{flex:1;min-width:260px;padding:15px 16px;border-radius:12px;border:1px solid #333;background:#151512;color:#f2ede3;font-size:16px}
button{padding:15px 22px;border:0;border-radius:12px;background:#c6f21a;color:#111;font-weight:700;font-size:16px;cursor:pointer}
button:disabled{opacity:.5}
.card{margin-top:26px;border:1px solid #2a2a26;border-radius:16px;padding:18px;display:none;background:#121210}
.card img{width:100%;border-radius:12px}
.card video{width:100%;max-height:70vh;border-radius:12px;background:#000;display:none}
.prevlabel{color:#c6f21a;font-size:13px;font-weight:700;margin:0 0 8px;text-transform:uppercase;letter-spacing:1px}
.card h2{font-size:20px;margin:14px 0 4px}
.meta{color:#a8a29a;font-size:14px}
.btns{display:flex;gap:10px;flex-wrap:wrap;margin-top:16px}
.btns a{flex:1;text-align:center;padding:14px 10px;border-radius:12px;text-decoration:none;font-weight:700}
.v{background:#c6f21a;color:#111}.a{background:#f2ede3;color:#111}.t{border:1px solid #c6f21a;color:#c6f21a}
.err{margin-top:18px;color:#ff8a8a;display:none}
.note{margin-top:30px;color:#8a857c;font-size:13px;line-height:1.6}
</style></head><body><div class="wrap">
<h1>Social Video <span>Downloader.</span></h1>
<p class="sub">Paste a YouTube video or Instagram Reel link (Facebook, X and TikTok also work). The platform is detected automatically. YouTube: video qualities, MP3 audio qualities and thumbnail. Instagram: full reel video, separate MP3 audio and reel cover image. Free, unlimited downloads, no ads.</p>
<div class="row"><input id="url" placeholder="Paste YouTube or Instagram Reel link here..." oninput="showPlatform()">
<button id="fetch" onclick="fetchInfo()">Fetch</button></div>
<div class="meta" id="platform" style="margin-top:12px"></div>
<div class="err" id="err"></div>
<div class="card" id="card">
<div class="prevlabel" id="prevlabel">Preview before download</div>
<video id="preview" controls muted playsinline preload="metadata"></video>
<img id="thumb" alt="Cover / Thumbnail">
<h2 id="title"></h2><div class="meta" id="meta"></div>
<div class="btns">
<span id="videoBtns" style="display:contents"></span>
<a class="a" id="dlAudio320" href="#">Audio MP3 320 kbps</a>
<a class="a" id="dlAudio192" href="#">Audio MP3 192 kbps</a>
<a class="a" id="dlAudio128" href="#">Audio MP3 128 kbps</a>
<a class="a" id="dlAudio64" href="#">Audio MP3 64 kbps</a>
<a class="t" id="dlThumb" href="#">Download Thumbnail</a>
</div></div>
<p class="note">Note: Download only your own videos or content you have permission to download. Private and age-restricted videos cannot be downloaded. Instagram reels from private accounts, or reels Instagram asks login for, cannot be downloaded. Large videos take time, please wait after clicking download.</p>
</div><script>
let current="";
function detectPlatform(u){
 try{var h=new URL(u).hostname.toLowerCase();}catch(e){return "";}
 if(h.endsWith('youtube.com')||h.endsWith('youtu.be'))return 'YouTube';
 if(h.endsWith('instagram.com'))return 'Instagram';
 if(h.endsWith('facebook.com')||h.endsWith('fb.watch'))return 'Facebook';
 if(h.endsWith('x.com')||h.endsWith('twitter.com'))return 'X';
 if(h.endsWith('tiktok.com'))return 'TikTok';
 return 'Other';
}
function showPlatform(){
 var u=document.getElementById('url').value.trim(),p=u?detectPlatform(u):'';
 document.getElementById('platform').textContent=p?('Platform detected: '+p+(p==='Instagram'?' (Reel video + audio + reel cover)':p==='YouTube'?' (video + audio + thumbnail)':'')):'';
}
async function fetchInfo(){
 const url=document.getElementById('url').value.trim();
 const err=document.getElementById('err'),card=document.getElementById('card'),btn=document.getElementById('fetch');
 err.style.display='none';card.style.display='none';btn.disabled=true;btn.textContent='Fetching...';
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
  document.getElementById('prevlabel').textContent=(ig?'Reel preview':'Video preview')+' before download'+(d.preview_label?' ('+d.preview_label+')':'');
  if(d.preview_url){
    vid.src=d.preview_url;vid.style.display='block';img.style.display='none';
    vid.onerror=function(){vid.style.display='none';img.style.display='block';};
  }
  document.getElementById('title').textContent=d.title||'Video';
  const mins=d.duration?Math.floor(d.duration/60)+':'+String(d.duration%60).padStart(2,'0'):'';
  var qs=d.qualities||[];
  document.getElementById('meta').textContent=[platform,d.uploader,mins,qs.length?'Up to '+qs[qs.length-1].label+'p':''].filter(Boolean).join('  |  ');
  const q='?url='+encodeURIComponent(url);
  var vname=ig?'Reel Video':'Video', aname=ig?'Reel Audio MP3':'Audio MP3';
  var vb=document.getElementById('videoBtns');vb.innerHTML='';
  var best=document.createElement('a');best.className='v';best.textContent=vname+' Best Quality';best.href='/api/download'+q+'&kind=video';vb.appendChild(best);
  qs.forEach(function(item){var a=document.createElement('a');a.className='v';a.textContent=vname+' '+item.label+'p';a.href='/api/download'+q+'&kind=video&label='+item.label+(item.format_id?'&format_id='+encodeURIComponent(item.format_id):'&height='+item.height);vb.appendChild(a);});
  [320,192,128,64].forEach(function(k){var el=document.getElementById('dlAudio'+k);el.textContent=aname+' '+k+' kbps';el.href='/api/download'+q+'&kind=audio&quality='+k;});
  var th=document.getElementById('dlThumb');th.textContent='Download '+(d.cover_label||'Thumbnail');th.href='/api/download'+q+'&kind=cover';
  card.style.display='block';
 }catch(e){err.textContent=e.message;err.style.display='block';}
 btn.disabled=false;btn.textContent='Fetch';
}
</script></body></html>"""

if __name__ == "__main__":
    print("Open http://127.0.0.1:5000 in your browser")
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
