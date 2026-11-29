# Awnsh Grab

A personal YouTube / TikTok / Instagram to **MP3** or **MP4** converter that runs entirely on your own computer.

## Run it

Double-click `start.bat`, or:

```
pip install -r requirements.txt
python app.py
```

It opens http://127.0.0.1:8765 in your browser. Files are saved to the `downloads` folder.

## Put it online (Render)

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/awnsh/awnsh-grab)

1. Click the button and sign in to Render with GitHub.
2. Enter a **GRAB_PASSWORD**. The site is locked behind it.
3. Click **Deploy Blueprint**. After a few minutes it's live at `https://awnsh-grab.onrender.com` (or similar).

Every push to `main` redeploys automatically. On Render's free plan the site sleeps when idle, so the first visit takes about a minute to wake it. Hosted files are deleted after an hour.
For a permanent Instagram login, add your `cookies.txt` under the service's **Environment > Secret Files** with the filename `cookies.txt`.
YouTube sometimes blocks cloud servers ("confirm you're not a bot"). TikTok and Instagram are more reliable there.

## Needs

- Python 3.10+
- [ffmpeg](https://ffmpeg.org) on your PATH (`winget install Gyan.FFmpeg`)

## Notes

- TikTok needs the `curl-cffi` extra (included in `requirements.txt`) so requests look like a real browser.
- If a site stops working, update the downloader: `pip install -U yt-dlp` (`start.bat` does this for you).
- **Age-restricted, sensitive or login-only videos** need you signed in. Open **Accounts** on the page and add a `cookies.txt` exported with the *Get cookies.txt LOCALLY* Chrome extension while signed in to YouTube, TikTok and/or Instagram (one file per site is fine, they're merged). The account must be 18+. For YouTube, export from an Incognito window and close it afterwards. The file stays next to `app.py`, is git-ignored, and works like a password.
- Only download content you have the rights to.
