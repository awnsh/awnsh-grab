# Awnsh Grab

A personal YouTube / TikTok / Instagram to **MP3** or **MP4** converter that runs entirely on your own computer.

## Run it

Double-click `start.bat`, or:

```
pip install -r requirements.txt
python app.py
```

It opens http://127.0.0.1:8765 in your browser. Files are saved to the `downloads` folder.

## Needs

- Python 3.10+
- [ffmpeg](https://ffmpeg.org) on your PATH (`winget install Gyan.FFmpeg`)

## Notes

- TikTok needs the `curl-cffi` extra (included in `requirements.txt`) so requests look like a real browser.
- If a site stops working, update the downloader: `pip install -U yt-dlp` (`start.bat` does this for you).
- Private or login-only posts: open **Advanced** and pick the browser you're logged in with.
- Only download content you have the rights to.
