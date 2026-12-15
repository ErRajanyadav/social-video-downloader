import os, re, tempfile, urllib.request
from flask import Flask, request, jsonify, send_file, Response
import yt_dlp

app = Flask(__name__)
DOWNLOAD_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "downloads")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

def clean_error(e):
    msg = str(e)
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
    try:
        info = get_info(url)
    except Exception as e:
        return jsonify(error=clean_error(e)), 400
    formats = []
    for f in info.get("formats") or []:
        if f.get("vcodec") not in (None, "none") and f.get("height"):
            formats.append({"height": f["height"], "ext": f.get("ext")})
    heights = sorted({f["height"] for f in formats}, reverse=True)
    thumb = info.get("thumbnail")
    if info.get("extractor_key") == "Youtube" and info.get("id"):
        thumb = f"https://i.ytimg.com/vi/{info['id']}/hqdefault.jpg"
    return jsonify(
        title=info.get("title"), thumbnail=thumb,
        duration=info.get("duration"), uploader=info.get("uploader"),
        extractor=info.get("extractor_key"), qualities=heights,
    )

@app.route("/api/download")
def api_download():
    url = request.args.get("url", "").strip()
    kind = request.args.get("kind", "video")
    if not url.startswith("http"):
        return "Paste a valid video link first.", 400
    if kind == "thumbnail":
        try:
            info = get_info(url)
            thumb = info.get("thumbnail")
            if not thumb:
                return "No thumbnail found for this link.", 404
            # YouTube: try highest quality thumbnail first
            vid = info.get("id")
            candidates = []
            if info.get("extractor_key") == "Youtube" and vid:
                candidates = [f"https://i.ytimg.com/vi/{vid}/maxresdefault.jpg",
                              f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"]
            candidates.append(thumb)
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
                return "Thumbnail download failed.", 502
            tmp = os.path.join(tempfile.gettempdir(), "thumbnail.jpg")
            with open(tmp, "wb") as fh:
                fh.write(data)
            inline = request.args.get("inline") == "1"
            return send_file(tmp, as_attachment=not inline, download_name="thumbnail.jpg")
        except Exception as e:
            return clean_error(e), 400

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
        if height.isdigit():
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
            if height.isdigit() and os.path.exists(path):
                hpath = f"{os.path.splitext(path)[0]} {height}p.mp4"
                if not os.path.exists(hpath):
                    os.replace(path, hpath)
                path = hpath
        if not os.path.exists(path):
            return "Download finished but file was not found.", 500
        return send_file(path, as_attachment=True)
    except Exception as e:
        return clean_error(e), 400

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
.card h2{font-size:20px;margin:14px 0 4px}
.meta{color:#a8a29a;font-size:14px}
.btns{display:flex;gap:10px;flex-wrap:wrap;margin-top:16px}
.btns a{flex:1;text-align:center;padding:14px 10px;border-radius:12px;text-decoration:none;font-weight:700}
.v{background:#c6f21a;color:#111}.a{background:#f2ede3;color:#111}.t{border:1px solid #c6f21a;color:#c6f21a}
.err{margin-top:18px;color:#ff8a8a;display:none}
.note{margin-top:30px;color:#8a857c;font-size:13px;line-height:1.6}
</style></head><body><div class="wrap">
<h1>Social Video <span>Downloader.</span></h1>
<p class="sub">Paste a YouTube, Instagram, Facebook, X or TikTok link. Download video in your chosen quality (low to high, with audio), audio as MP3 in 320, 192, 128 or 64 kbps, or the thumbnail. Free, unlimited downloads, no ads.</p>
<div class="row"><input id="url" placeholder="Paste video link here...">
<button id="fetch" onclick="fetchInfo()">Fetch</button></div>
<div class="err" id="err"></div>
<div class="card" id="card">
<img id="thumb" alt="Thumbnail">
<h2 id="title"></h2><div class="meta" id="meta"></div>
<div class="btns">
<span id="videoBtns" style="display:contents"></span>
<a class="a" id="dlAudio320" href="#">Audio MP3 320 kbps</a>
<a class="a" id="dlAudio192" href="#">Audio MP3 192 kbps</a>
<a class="a" id="dlAudio128" href="#">Audio MP3 128 kbps</a>
<a class="a" id="dlAudio64" href="#">Audio MP3 64 kbps</a>
<a class="t" id="dlThumb" href="#">Download Thumbnail</a>
</div></div>
<p class="note">Note: Download only your own videos or content you have permission to download. Private and age-restricted videos cannot be downloaded. Large videos take time, please wait after clicking download.</p>
</div><script>
let current="";
async function fetchInfo(){
 const url=document.getElementById('url').value.trim();
 const err=document.getElementById('err'),card=document.getElementById('card'),btn=document.getElementById('fetch');
 err.style.display='none';card.style.display='none';btn.disabled=true;btn.textContent='Fetching...';
 try{
  const r=await fetch('/api/info',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url})});
  const d=await r.json();
  if(!r.ok)throw new Error(d.error||'Failed');
  current=url;
  document.getElementById('thumb').src='/api/download?url='+encodeURIComponent(url)+'&kind=thumbnail&inline=1';
  document.getElementById('title').textContent=d.title||'Video';
  const mins=d.duration?Math.floor(d.duration/60)+':'+String(d.duration%60).padStart(2,'0'):'';
  document.getElementById('meta').textContent=[d.uploader,mins,d.qualities&&d.qualities.length?'Up to '+d.qualities[0]+'p':''].filter(Boolean).join('  |  ');
  const q='?url='+encodeURIComponent(url);
  var vb=document.getElementById('videoBtns');vb.innerHTML='';
  var best=document.createElement('a');best.className='v';best.textContent='Video Best Quality';best.href='/api/download'+q+'&kind=video';vb.appendChild(best);
  (d.qualities||[]).slice().sort(function(a,b){return a-b;}).forEach(function(h){var a=document.createElement('a');a.className='v';a.textContent='Video '+h+'p';a.href='/api/download'+q+'&kind=video&height='+h;vb.appendChild(a);});
  [320,192,128,64].forEach(function(k){document.getElementById('dlAudio'+k).href='/api/download'+q+'&kind=audio&quality='+k;});
  document.getElementById('dlThumb').href='/api/download'+q+'&kind=thumbnail';
  card.style.display='block';
 }catch(e){err.textContent=e.message;err.style.display='block';}
 btn.disabled=false;btn.textContent='Fetch';
}
</script></body></html>"""

if __name__ == "__main__":
    print("Open http://127.0.0.1:5000 in your browser")
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
