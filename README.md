# Social Video Downloader

Paste a social media / YouTube link, then download:
- Video in best quality (MP4)
- Audio (MP3)
- Thumbnail (JPG, highest quality for YouTube)

Free of cost, unlimited downloads, no ads, no paywall.

Works for YouTube first, and other platforms yt-dlp supports (Instagram, Facebook, X, TikTok and more). Private and age-restricted videos cannot be downloaded. Platforms can still rate-limit or block some downloads from their side.

Download only your own videos or content you have permission to download.

## Run on Windows laptop

1. Install Python from https://www.python.org/downloads/ and tick "Add Python to PATH" during install.
2. Install ffmpeg (needed for MP3 audio and merging high quality video):
   - Open PowerShell and run: `winget install ffmpeg`
   - Close and reopen PowerShell after install.
3. Unzip this folder anywhere, for example Desktop.
4. Double-click `run.bat`. First time it installs Flask and yt-dlp automatically (needs internet, 1-2 minutes).
5. Open browser: http://127.0.0.1:5000
6. Paste video link, click Fetch, then click Download Video / Audio / Thumbnail.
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
- Instagram/Facebook login-only posts may fail.
- Update yt-dlp: `venv\Scripts\pip install -U yt-dlp`
