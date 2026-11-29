"""
Grab - a personal TikTok / YouTube / Instagram -> MP3 / MP4 converter.

Runs a tiny local web server (no internet-facing ports) on http://127.0.0.1:8765
and uses yt-dlp + ffmpeg to do the actual work.

    python app.py
"""

import hashlib
import hmac
import json
import re
import os
import shutil
import threading
import time
import uuid
import webbrowser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import yt_dlp

# Local: http://127.0.0.1:8765.  Hosted (Render sets $PORT): listens on 0.0.0.0, password required.
SERVER_MODE = "PORT" in os.environ
PORT = int(os.environ.get("PORT", 8765))
HOST = "0.0.0.0" if SERVER_MODE else "127.0.0.1"
PASSWORD = os.environ.get("GRAB_PASSWORD", "")
AUTH_TOKEN = hashlib.sha256(f"awnsh-grab:{PASSWORD}".encode()).hexdigest() if PASSWORD else ""
MAX_PARALLEL = threading.BoundedSemaphore(2 if SERVER_MODE else 4)
ROOT = Path(__file__).resolve().parent
DOWNLOADS = ROOT / "downloads"
DOWNLOADS.mkdir(exist_ok=True)
INDEX_HTML = ROOT / "index.html"
LOGIN_HTML = ROOT / "login.html"
STATIC = ROOT / "static"
COOKIES = ROOT / "cookies.txt"  # your own login cookies - git-ignored, never committed
RENDER_SECRET_COOKIES = Path("/etc/secrets/cookies.txt")  # optional Render "Secret File"
if RENDER_SECRET_COOKIES.exists() and not COOKIES.exists():
    shutil.copyfile(RENDER_SECRET_COOKIES, COOKIES)  # yt-dlp needs a writable copy

FFMPEG = shutil.which("ffmpeg")
JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()


# ---------------------------------------------------------------- helpers

def detect_platform(url: str) -> str | None:
    host = (urlparse(url).hostname or "").lower()
    if host.endswith(("youtube.com", "youtu.be")):
        return "youtube"
    if host.endswith("tiktok.com"):
        return "tiktok"
    if host.endswith(("instagram.com", "instagr.am")):
        return "instagram"
    return None


def base_opts(cookies_browser: str | None = None) -> dict:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "windowsfilenames": True,
        "restrictfilenames": False,
        "outtmpl": str(DOWNLOADS / "%(title).100B [%(id)s].%(ext)s"),
    }
    if FFMPEG:
        opts["ffmpeg_location"] = str(Path(FFMPEG).parent)
    if cookies_browser:
        opts["cookiesfrombrowser"] = (cookies_browser,)
    elif COOKIES.exists():
        opts["cookiefile"] = str(COOKIES)
    return opts


# Which cookies prove you're signed in to each site.
SESSION_COOKIES = {
    "youtube": ("youtube.com", {"LOGIN_INFO", "SID", "__Secure-1PSID", "__Secure-3PSID"}),
    "tiktok": ("tiktok.com", {"sessionid", "sessionid_ss", "sid_tt"}),
    "instagram": ("instagram.com", {"sessionid"}),
}
NAMES = {"youtube": "YouTube", "tiktok": "TikTok", "instagram": "Instagram"}


def cookie_rows(text: str) -> list[list[str]]:
    rows = []
    for line in text.splitlines():
        if line.startswith("#HttpOnly_"):  # HttpOnly cookies are written with this prefix
            line = line[len("#HttpOnly_"):]
        elif not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7:
            rows.append(parts)
    return rows


def connected_accounts() -> dict[str, bool]:
    """Which sites cookies.txt is signed in to."""
    rows = cookie_rows(COOKIES.read_text(encoding="utf-8", errors="ignore")) if COOKIES.exists() else []
    return {
        site: any(domain in r[0] and r[5] in names for r in rows)
        for site, (domain, names) in SESSION_COOKIES.items()
    }


def instagram_logged_in() -> bool:
    return connected_accounts()["instagram"]


def merge_cookies(new_text: str) -> None:
    """Add a cookies.txt export to the saved one (newer values win), so each site can be added separately."""
    keep = {}
    for source in ((COOKIES.read_text(encoding="utf-8", errors="ignore") if COOKIES.exists() else ""), new_text):
        for line in source.splitlines():
            raw = line[len("#HttpOnly_"):] if line.startswith("#HttpOnly_") else line
            parts = raw.split("\t")
            if len(parts) >= 7 and not raw.startswith("#"):
                keep[(parts[0], parts[2], parts[5])] = line
    COOKIES.write_text("# Netscape HTTP Cookie File\n" + "\n".join(keep.values()) + "\n", encoding="utf-8")


def remove_site_cookies(site: str) -> None:
    if not COOKIES.exists():
        return
    domain = SESSION_COOKIES[site][0]
    lines = [l for l in COOKIES.read_text(encoding="utf-8", errors="ignore").splitlines()
             if domain not in l.split("\t")[0]]
    if cookie_rows("\n".join(lines)):
        COOKIES.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        COOKIES.unlink()


def clean_error(e: Exception, url: str = "") -> str:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e).replace("ERROR: ", "")).strip()
    low = msg.lower()
    site = detect_platform(url)
    name = NAMES.get(site, "This site")
    signed_in = bool(site) and connected_accounts()[site]

    if any(k in low for k in ("decrypt", "cookie database", "could not copy", "cookies from browser")):
        return ("Couldn't read that browser's cookies (Chrome and Edge lock them). "
                "Add a cookies.txt file under 'Accounts' instead.")

    # Bot check (mostly YouTube on busy networks / servers)
    if "not a bot" in low:
        return (f"{name} wants to check you're not a bot. Connecting your {name} account under "
                "'Accounts' usually fixes this.")

    # Age-restricted / sensitive / login-only content
    gated = ("confirm your age", "age-restricted", "age restricted", "inappropriate", "sensitive",
             "comfortable for some", "login required", "log in", "sign in", "logged-in",
             "empty media response", "requested content", "private")
    if site and any(k in low for k in gated):
        if signed_in:
            return (f"{name} still blocked this video with your login. Check that account is 18+ "
                    f"(age-verified) and can open the video in your browser. If it can, your login has "
                    f"probably expired, so export a fresh cookies.txt.")
        return (f"{name} only shows this video to signed-in adults (age-restricted or sensitive). "
                f"Connect your {name} account under 'Accounts' below. The account must be 18+.")
    if site == "instagram" and any(k in low for k in ("rate-limit", "not available")):
        return "Instagram refused this post. Connect your Instagram account under 'Accounts' below."

    if any(k in low for k in ("does not contain any stream", "no audio", "audio codec")):
        msg = "This video has no audio track, so it can't be made into an MP3."
        if site == "instagram" and not signed_in:
            msg += " Instagram strips audio for logged-out downloads. Connect Instagram under 'Accounts'."
        return msg
    return msg


def update_job(job_id: str, **kw):
    with JOBS_LOCK:
        JOBS[job_id].update(kw)


# ---------------------------------------------------------------- workers

def get_info(url: str, cookies_browser: str | None) -> dict:
    with yt_dlp.YoutubeDL({**base_opts(cookies_browser), "skip_download": True}) as ydl:
        info = ydl.extract_info(url, download=False)
    if info.get("_type") == "playlist" and info.get("entries"):
        info = next(e for e in info["entries"] if e)

    heights = sorted(
        {f.get("height") for f in info.get("formats") or [] if f.get("height") and f.get("vcodec") != "none"},
        reverse=True,
    )
    fmts = info.get("formats") or []
    return {
        "has_audio": not fmts or any(f.get("acodec") != "none" for f in fmts),
        "title": info.get("title") or info.get("description", "")[:80] or "Untitled",
        "uploader": info.get("uploader") or info.get("channel") or info.get("uploader_id"),
        "thumbnail": info.get("thumbnail"),
        "duration": info.get("duration"),
        "views": info.get("view_count"),
        "heights": heights,
        "platform": detect_platform(url) or info.get("extractor_key", "").lower(),
    }


def run_download(job_id: str, url: str, fmt: str, quality: str, cookies_browser: str | None):
    stage = {"n": 0, "last_id": None}

    def progress_hook(d):
        if d["status"] == "downloading":
            fid = d.get("info_dict", {}).get("format_id")
            if fid != stage["last_id"]:
                stage["last_id"] = fid
                stage["n"] += 1
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            pct = (done / total * 100) if total else 0
            is_audio = d.get("info_dict", {}).get("vcodec") == "none"
            update_job(
                job_id,
                status="downloading",
                percent=round(pct, 1),
                speed=d.get("speed"),
                eta=d.get("eta"),
                stage=("Downloading audio" if is_audio else "Downloading video")
                + (f" (part {stage['n']})" if stage["n"] > 1 else ""),
            )
        elif d["status"] == "finished":
            update_job(job_id, percent=100, stage="Processing...")

    def pp_hook(d):
        if d["status"] == "started":
            names = {
                "FFmpegExtractAudio": "Converting to MP3",
                "FFmpegVideoRemuxer": "Packaging MP4",
                "FFmpegMerger": "Merging video + audio",
                "EmbedThumbnail": "Adding cover art",
                "FFmpegMetadata": "Writing tags",
            }
            update_job(job_id, status="processing", stage=names.get(d.get("postprocessor"), "Processing..."))

    opts = {
        **base_opts(cookies_browser),
        "progress_hooks": [progress_hook],
        "postprocessor_hooks": [pp_hook],
    }

    if fmt == "mp3":
        kbps = quality if quality in {"128", "192", "256", "320"} else "320"
        opts.update({
            "format": "bestaudio/best",
            "writethumbnail": True,
            "postprocessors": [
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": kbps},
                {"key": "FFmpegMetadata", "add_metadata": True},
                {"key": "EmbedThumbnail"},
            ],
        })
    else:
        sort = ["vcodec:h264", "acodec:aac", "ext:mp4:m4a"]
        if quality.isdigit():
            sort.insert(0, f"res:{quality}")
        opts.update({
            "format": "bv*+ba/b",
            "format_sort": sort,
            "merge_output_format": "mp4",
            "postprocessors": [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}],
        })

    try:
        with MAX_PARALLEL, yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
        if info.get("_type") == "playlist" and info.get("entries"):
            info = next(e for e in info["entries"] if e)
        path = Path(info["requested_downloads"][0]["filepath"])
        if not path.exists():
            # fall back: newest file in downloads with matching id
            matches = sorted(DOWNLOADS.glob(f"*[[]{info['id']}[]].*"), key=os.path.getmtime)
            path = matches[-1]
        update_job(job_id, status="done", percent=100, stage="Ready",
                   filename=path.name, size=path.stat().st_size)
    except Exception as e:  # noqa: BLE001
        update_job(job_id, status="error", error=clean_error(e, url))


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # keep console quiet
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def send_html(self, fp: Path):
        body = fp.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, to: str, cookie: str | None = None):
        self.send_response(303)
        self.send_header("Location", to)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # -- password lock (only when GRAB_PASSWORD is set)
    def authed(self) -> bool:
        if not PASSWORD:
            return True
        morsel = SimpleCookie(self.headers.get("Cookie", "")).get("grab_auth")
        return bool(morsel) and hmac.compare_digest(morsel.value, AUTH_TOKEN)

    def auth_cookie(self, value: str, max_age: int) -> str:
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
        return f"grab_auth={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax{secure}"

    def guard(self, path: str) -> bool:
        """Return True if the request may continue; otherwise answer it."""
        if self.authed() or path in ("/login", "/healthz") or path.startswith("/static/"):
            return True
        if path.startswith("/api/"):
            self.send_json({"error": "Locked - log in again."}, 401)
        else:
            self.redirect("/login")
        return False

    def handle_login(self):
        n = int(self.headers.get("Content-Length") or 0)
        given = parse_qs(self.rfile.read(n).decode("utf-8", "ignore")).get("password", [""])[0]
        if PASSWORD and hmac.compare_digest(given.encode(), PASSWORD.encode()):
            return self.redirect("/", self.auth_cookie(AUTH_TOKEN, 60 * 60 * 24 * 30))
        time.sleep(1.5)  # slow down guessing
        self.redirect("/login?e=1")

    # -- routes
    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/healthz":
            return self.send_json({"ok": True})
        if path == "/login":
            return self.redirect("/") if self.authed() else self.send_html(LOGIN_HTML)
        if path == "/logout":
            return self.redirect("/login", self.auth_cookie("", 0))
        if not self.guard(path):
            return
        if path in ("/", "/index.html"):
            self.send_html(INDEX_HTML)
        elif path.startswith("/static/"):
            fp = (STATIC / path[len("/static/"):]).resolve()
            if STATIC not in fp.parents or not fp.is_file():
                return self.send_error(404)
            types = {".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon", ".css": "text/css"}
            body = fp.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", types.get(fp.suffix, "application/octet-stream"))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path.startswith("/api/job/"):
            job = JOBS.get(path.rsplit("/", 1)[-1])
            self.send_json(job or {"status": "error", "error": "Unknown job"}, 200 if job else 404)
        elif path.startswith("/api/file/"):
            self.serve_file(path.rsplit("/", 1)[-1])
        elif path == "/api/status":
            self.send_json({"ffmpeg": bool(FFMPEG), "yt_dlp": yt_dlp.version.__version__,
                            "folder": str(DOWNLOADS), "cookies": COOKIES.exists(),
                            "server": SERVER_MODE, "auth": bool(PASSWORD),
                            "accounts": connected_accounts()})
        else:
            self.send_error(404)

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/login":
            return self.handle_login()
        if not self.guard(path):
            return
        try:
            data = self.read_json()
        except json.JSONDecodeError:
            return self.send_json({"error": "Bad JSON"}, 400)

        url = (data.get("url") or "").strip()
        cookies = None  # login comes from cookies.txt only

        if path in ("/api/info", "/api/download") and not url.startswith(("http://", "https://")):
            return self.send_json({"error": "Paste a full link starting with https://"}, 400)

        if path == "/api/info":
            try:
                self.send_json(get_info(url, cookies))
            except Exception as e:  # noqa: BLE001
                self.send_json({"error": clean_error(e, url)}, 400)

        elif path == "/api/download":
            fmt = "mp3" if data.get("format") == "mp3" else "mp4"
            quality = str(data.get("quality") or "")
            job_id = uuid.uuid4().hex[:12]
            with JOBS_LOCK:
                JOBS[job_id] = {"id": job_id, "status": "queued", "percent": 0,
                                "stage": "Starting...", "format": fmt, "created": time.time()}
            threading.Thread(target=run_download, args=(job_id, url, fmt, quality, cookies),
                             daemon=True).start()
            self.send_json({"id": job_id})

        elif path == "/api/cookies":
            text = data.get("text") or ""
            if not cookie_rows(text):
                return self.send_json({"error": "That isn't a cookies.txt file (Netscape format)."}, 400)
            merge_cookies(text)
            self.send_json({"ok": True, "accounts": connected_accounts()})

        elif path == "/api/cookies/remove":
            site = data.get("site")
            if site in SESSION_COOKIES:
                remove_site_cookies(site)
            else:
                COOKIES.unlink(missing_ok=True)
            self.send_json({"ok": True, "accounts": connected_accounts()})

        elif path == "/api/open-folder":
            if SERVER_MODE or not hasattr(os, "startfile"):
                return self.send_json({"error": "Not available on the hosted version"}, 400)
            os.startfile(DOWNLOADS)  # Windows only
            self.send_json({"ok": True})
        else:
            self.send_error(404)

    def serve_file(self, job_id: str):
        job = JOBS.get(job_id)
        if not job or job.get("status") != "done":
            return self.send_error(404)
        fp = (DOWNLOADS / job["filename"]).resolve()
        if DOWNLOADS not in fp.parents or not fp.exists():
            return self.send_error(404)
        ctype = "audio/mpeg" if fp.suffix == ".mp3" else "video/mp4"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(fp.stat().st_size))
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(fp.name)}")
        self.end_headers()
        with open(fp, "rb") as f:
            shutil.copyfileobj(f, self.wfile)


def cleanup_loop():
    """Hosted version: delete files and jobs older than an hour so the disk never fills."""
    while True:
        cutoff = time.time() - 3600
        for f in DOWNLOADS.iterdir():
            try:
                if f.is_file() and f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass
        with JOBS_LOCK:
            for jid in [j for j, v in JOBS.items() if v.get("created", 0) < cutoff]:
                JOBS.pop(jid, None)
        time.sleep(600)


def main():
    if SERVER_MODE and not PASSWORD:
        raise SystemExit("Refusing to start: set the GRAB_PASSWORD environment variable first.")
    if not FFMPEG:
        print("WARNING: ffmpeg not found on PATH - MP3 conversion and HD MP4 merging won't work.")
        print("         Install it with:  winget install Gyan.FFmpeg")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    url = f"http://{'127.0.0.1' if HOST == '0.0.0.0' else HOST}:{PORT}"
    print(f"Grab is running at {url}  (Ctrl+C to stop)", flush=True)
    print(f"Files are saved to {DOWNLOADS}", flush=True)
    if SERVER_MODE:
        threading.Thread(target=cleanup_loop, daemon=True).start()
    elif not os.environ.get("GRAB_NO_BROWSER"):
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBye!")


if __name__ == "__main__":
    main()
