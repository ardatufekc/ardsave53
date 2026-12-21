"""ArdSAVE53 — linki kopyala, seçtiğin klasöre kayıpsız insin.

YouTube, Instagram, TikTok, X, Facebook, Vimeo, Google Drive, Google
arama linkleri ve yt-dlp'nin desteklediği 1000+ site. Windows + macOS.
"""
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from urllib.parse import parse_qs, unquote, urlparse

import webview

APP_NAME = "ArdSAVE53"
VERSION = "1.0"
DATA_DIR = os.path.join(os.path.expanduser("~"), ".ardsave53")
PREFS_PATH = os.path.join(DATA_DIR, "prefs.json")
LIB_PATH = os.path.join(DATA_DIR, "library.json")
WORKERS = 2


# ------------------------------------------------------------------ yardımcı
def res_dir():
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def setup_bundled_tools():
    """Pakete gömülü deno'yu (YouTube için gerekli) PATH'e ekler."""
    bin_dir = os.path.join(res_dir(), "bin")
    if os.path.isdir(bin_dir):
        os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")
        if os.name != "nt":
            for n in os.listdir(bin_dir):
                p = os.path.join(bin_dir, n)
                try:
                    os.chmod(p, os.stat(p).st_mode | 0o111)
                except OSError:
                    pass


def find_ffmpeg():
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path, data):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def default_folder():
    for c in ("Downloads", "İndirilenler"):
        p = os.path.join(os.path.expanduser("~"), c)
        if os.path.isdir(p):
            return p
    return os.path.expanduser("~")


def normalize_url(url):
    """Google arama/yönlendirme linklerini asıl adrese çevirir."""
    url = url.strip()
    try:
        p = urlparse(url)
        host = p.netloc.lower()
        if "google." in host and p.path in ("/url", "/imgres", "/aclk"):
            q = parse_qs(p.query)
            for k in ("q", "url", "imgrefurl", "adurl"):
                if k in q and q[k][0].startswith("http"):
                    return unquote(q[k][0])
        if host.endswith("youtube.com") and p.path.startswith("/shorts/"):
            return url
    except Exception:
        pass
    return url


def extract_urls(text):
    import re

    return [normalize_url(u) for u in re.findall(r"https?://[^\s<>\"']+", text or "")]


def friendly_error(msg):
    m = (msg or "").lower()
    if any(k in m for k in ("login", "sign in", "cookies", "private", "rate-limit")):
        return "Giriş gerekiyor: Ayarlar'dan tarayıcı çerezini seç"
    if "unsupported url" in m:
        return "Bu linkte video bulunamadı"
    if "404" in m or "not found" in m or "removed" in m:
        return "Video bulunamadı (silinmiş olabilir)"
    if "geo" in m or "not available in your country" in m:
        return "Bu video bölgende kapalı"
    if "timed out" in m or "network" in m or "connection" in m:
        return "İnternet bağlantısı sorunu"
    return (msg or "Bilinmeyen hata").replace("ERROR: ", "")[:180]


def open_path(path, reveal=False):
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path] if reveal else ["open", path])
        elif os.name == "nt":
            if reveal:
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            else:
                os.startfile(path)  # noqa
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path) if reveal else path])
    except Exception:
        pass


class _Logger:
    def __init__(self):
        self.err = ""

    def debug(self, m):
        pass

    def info(self, m):
        pass

    def warning(self, m):
        pass

    def error(self, m):
        self.err = m


# ------------------------------------------------------------------ API (JS'e açık)
class Api:
    def __init__(self):
        self._win = None
        self._ffmpeg = find_ffmpeg()
        self._lock = threading.Lock()
        self._q = queue.Queue()
        self._prefs = {
            "folder": default_folder(), "mode": "video", "quality": "best",
            "audio": "mp3", "auto": True, "cookies": "", "theme": "light",
        }
        self._prefs.update(read_json(PREFS_PATH, {}))
        self._items = {it["id"]: it for it in read_json(LIB_PATH, []) if "id" in it}
        self._last_clip = None
        self._seen = set()
        for _ in range(WORKERS):
            threading.Thread(target=self._worker, daemon=True).start()
        threading.Thread(target=self._clip_loop, daemon=True).start()

    # ---- durum
    def init(self):
        items = sorted(self._items.values(), key=lambda x: x.get("ts", 0), reverse=True)
        return {"prefs": self._prefs, "items": items, "version": VERSION,
                "platform": sys.platform, "ffmpeg": bool(self._ffmpeg)}

    def set_pref(self, key, value):
        if key in self._prefs:
            self._prefs[key] = value
            if key == "auto" and value:
                self._last_clip = self._clip()
            write_json(PREFS_PATH, self._prefs)
        return self._prefs

    def pick_folder(self):
        try:
            r = self._win.create_file_dialog(webview.FOLDER_DIALOG,
                                             directory=self._prefs["folder"])
        except Exception:
            r = None
        if r:
            self.set_pref("folder", r[0] if isinstance(r, (list, tuple)) else r)
        return self._prefs["folder"]

    # ---- indirme
    def paste(self):
        return self._clip()

    def download(self, text):
        urls = extract_urls(text)
        for u in urls:
            self._enqueue(u)
        return len(urls)

    def retry(self, iid):
        it = self._items.get(iid)
        if it:
            self._enqueue(it["url"], it.get("mode"), it.get("quality"), it.get("audio"), iid)

    def remove(self, iid, delete_file=False):
        it = self._items.pop(iid, None)
        if it and delete_file and it.get("file") and os.path.exists(it["file"]):
            try:
                os.remove(it["file"])
            except OSError:
                pass
        self._save_lib()

    def clear_failed(self):
        for k in [k for k, v in self._items.items() if v["status"] == "error"]:
            del self._items[k]
        self._save_lib()

    def open_file(self, iid):
        it = self._items.get(iid)
        if it and it.get("file") and os.path.exists(it["file"]):
            open_path(it["file"])

    def reveal(self, iid):
        it = self._items.get(iid)
        if it and it.get("file") and os.path.exists(it["file"]):
            open_path(it["file"], reveal=True)
        else:
            open_path(self._prefs["folder"])

    def open_folder(self):
        open_path(self._prefs["folder"])

    def open_url(self, url):
        webbrowser.open(url)

    # ---- iç işler
    def _clip(self):
        try:
            import pyperclip

            return pyperclip.paste() or ""
        except Exception:
            return ""

    def _clip_loop(self):
        time.sleep(1.5)
        self._last_clip = self._clip()
        while True:
            time.sleep(0.8)
            if not self._prefs.get("auto"):
                continue
            t = self._clip()
            if t and t != self._last_clip:
                self._last_clip = t
                for u in extract_urls(t):
                    if u not in self._seen:
                        self._enqueue(u)

    def _enqueue(self, url, mode=None, quality=None, audio=None, iid=None):
        self._seen.add(url)
        iid = iid or f"{int(time.time() * 1000)}{len(self._items)}"
        it = {
            "id": iid, "url": url, "title": url, "uploader": "", "thumb": "",
            "duration": 0, "site": urlparse(url).netloc.replace("www.", ""),
            "mode": mode or self._prefs["mode"], "quality": quality or self._prefs["quality"],
            "audio": audio or self._prefs["audio"], "folder": self._prefs["folder"],
            "cookies": self._prefs.get("cookies", ""), "status": "queued", "pct": 0,
            "speed": "", "eta": "", "file": "", "size": 0, "ext": "", "height": 0,
            "error": "", "ts": time.time(), "date": datetime.now().strftime("%d.%m.%Y"),
        }
        self._items[iid] = it
        self._push(it)
        self._q.put(iid)

    def _push(self, it):
        if self._win:
            try:
                self._win.evaluate_js(f"window.onItem && window.onItem({json.dumps(it)})")
            except Exception:
                pass

    def _save_lib(self):
        keep = [v for v in self._items.values() if v["status"] in ("done", "error")]
        write_json(LIB_PATH, keep)

    def _worker(self):
        while True:
            iid = self._q.get()
            it = self._items.get(iid)
            if not it:
                continue
            try:
                self._run(it)
            except Exception as e:  # noqa
                it.update(status="error", error=friendly_error(str(e)))
            self._push(it)
            with self._lock:
                self._save_lib()

    def _opts(self, it, logger, hook, pphook):
        o = {
            "outtmpl": os.path.join(it["folder"], "%(title).150B.%(ext)s"),
            "windowsfilenames": True, "noplaylist": True, "quiet": True,
            "no_warnings": True, "noprogress": True, "logger": logger,
            "progress_hooks": [hook], "postprocessor_hooks": [pphook],
            "retries": 10, "fragment_retries": 10, "overwrites": False,
            "concurrent_fragment_downloads": 4,
        }
        if self._ffmpeg:
            o["ffmpeg_location"] = self._ffmpeg
        if it.get("cookies"):
            o["cookiesfrombrowser"] = (it["cookies"],)
        if it["mode"] == "audio":
            # Ses ayrı geçici klasöre iner; aynı adlı videon varsa ona dokunulmaz
            o["outtmpl"] = os.path.join(self._tmp(it), "%(title).150B.%(ext)s")
            if it["audio"] == "mp3":
                o["format"] = "ba/b"
                o["postprocessors"] = [{"key": "FFmpegExtractAudio",
                                        "preferredcodec": "mp3", "preferredquality": "320"}]
            else:  # orijinal ses, dönüştürme yok = kayıpsız
                o["format"] = "ba/b"
        else:
            q = it["quality"]
            if q == "premiere":
                o["format"] = "bv*+ba/b"
                o["format_sort"] = ["vcodec:h264", "res", "acodec:aac"]
                o["merge_output_format"] = "mp4"
            elif q in ("2160", "1440", "1080", "720", "480"):
                o["format"] = f"bv*[height<={q}]+ba/b[height<={q}]/bv*+ba/b"
                o["merge_output_format"] = "mp4/mkv"
            else:  # en iyi: yeniden kodlama yok, sadece birleştirme
                o["format"] = "bv*+ba/b"
                o["merge_output_format"] = "mp4/mkv"
        return o

    def _tmp(self, it):
        return os.path.join(it["folder"], ".ardsave53-tmp", str(it["id"]))

    def _cleanup(self, it):
        shutil.rmtree(self._tmp(it), ignore_errors=True)
        try:
            os.rmdir(os.path.dirname(self._tmp(it)))  # boşsa sil
        except OSError:
            pass

    def _move_out(self, it, path):
        if not path or not os.path.exists(path):
            return path
        base, ext = os.path.splitext(os.path.basename(path))
        dest = os.path.join(it["folder"], base + ext)
        n = 2
        while os.path.exists(dest):
            dest = os.path.join(it["folder"], f"{base} ({n}){ext}")
            n += 1
        shutil.move(path, dest)
        self._cleanup(it)
        return dest

    def _run(self, it):
        import yt_dlp

        it.update(status="running", pct=0, error="", speed="", eta="")
        self._push(it)
        log = _Logger()
        last = {"t": 0, "part": 0}

        def meta(info):
            if not info:
                return
            it["title"] = info.get("title") or it["title"]
            it["uploader"] = info.get("uploader") or info.get("channel") or it["uploader"]
            it["thumb"] = info.get("thumbnail") or it["thumb"]
            it["duration"] = info.get("duration") or it["duration"]
            it["site"] = info.get("extractor_key") or it["site"]

        def hook(d):
            meta(d.get("info_dict"))
            if d["status"] == "downloading":
                now = time.time()
                if now - last["t"] < 0.25:
                    return
                last["t"] = now
                tot = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                got = d.get("downloaded_bytes") or 0
                it["pct"] = round(got * 100 / tot, 1) if tot else it["pct"]
                sp = d.get("speed")
                it["speed"] = f"{sp / 1048576:.1f} MB/sn" if sp else ""
                eta = d.get("eta")
                it["eta"] = f"{int(eta) // 60}:{int(eta) % 60:02d}" if eta else ""
                it["part"] = last["part"] + 1
                self._push(it)
            elif d["status"] == "finished":
                last["part"] += 1

        def pphook(d):
            if d["status"] == "started":
                n = d.get("postprocessor", "")
                it["status"] = "converting" if "ExtractAudio" in n else "merging"
                self._push(it)

        with yt_dlp.YoutubeDL(self._opts(it, log, hook, pphook)) as ydl:
            try:
                info = ydl.extract_info(it["url"], download=True)
            except yt_dlp.utils.DownloadError as e:
                it.update(status="error", error=friendly_error(log.err or str(e)))
                if it["mode"] == "audio":
                    self._cleanup(it)
                return
        if info and info.get("entries"):
            info = next((x for x in info["entries"] if x), info)
        meta(info)
        path = ""
        if info:
            reqs = info.get("requested_downloads") or []
            if reqs:
                path = reqs[-1].get("filepath") or ""
            path = path or info.get("filepath") or ""
        if it["mode"] == "audio":
            path = self._move_out(it, path)
        it.update(status="done", pct=100, file=path, speed="", eta="",
                  ext=os.path.splitext(path)[1].lstrip(".").upper() if path else "",
                  height=(info or {}).get("height") or 0,
                  size=os.path.getsize(path) if path and os.path.exists(path) else 0)


def main():
    setup_bundled_tools()
    api = Api()
    html = os.path.join(res_dir(), "ui", "index.html")
    win = webview.create_window(APP_NAME, html, js_api=api, width=1180, height=780,
                                min_size=(860, 560), background_color="#F3F7F5")
    api._win = win
    webview.start(debug=False)


if __name__ == "__main__":
    main()
