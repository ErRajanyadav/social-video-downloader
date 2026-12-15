# Social Video Downloader

Paste a link; the platform is detected automatically (YouTube, YouTube Shorts, Instagram, TikTok, X (Twitter), LinkedIn, Facebook, MX Player, other) and buttons change accordingly:
- YouTube / YouTube Shorts: video qualities low to high (MP4, with audio), separate MP3 audio (320/192/128/64 kbps), thumbnail (JPG, highest quality)
- Instagram Reels: full reel video in available qualities, separate MP3 audio (320/192/128/64 kbps), reel cover image (JPG)
- TikTok / X (Twitter) / LinkedIn / Facebook / other: video qualities, MP3 audio, cover/thumbnail where available. Public LinkedIn videos work in many cases; login-only LinkedIn videos cannot be downloaded.
- MX Player: detected, but MX Player videos are usually DRM-protected or login-only and cannot be downloaded; the app shows a clear message.

After Fetch, a playable preview (reel/video player with cover poster) shows before download; if the stream is blocked, the cover/thumbnail image shows instead.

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
6. Paste video link, click Fetch Video, then choose a quality under Video Quality / Audio Quality, or download the thumbnail/cover.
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
