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
VERSION = "1.4"
DATA_DIR = os.path.join(os.path.expanduser("~"), ".ardsave53")
PREFS_PATH = os.path.join(DATA_DIR, "prefs.json")
LIB_PATH = os.path.join(DATA_DIR, "library.json")
LOG_PATH = os.path.join(DATA_DIR, "ardsave53.log")


def log(msg):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 2_000_000:
            os.replace(LOG_PATH, LOG_PATH + ".old")
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
    except Exception:
        pass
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


def find_deno():
    name = "deno.exe" if os.name == "nt" else "deno"
    p = os.path.join(res_dir(), "bin", name)
    return p if os.path.exists(p) else shutil.which("deno")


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


def is_bot_check(msg):
    m = (msg or "").lower()
    return "not a bot" in m or "sign in to confirm" in m or "login required" in m \
        or "requires authentication" in m or "rate-limit" in m


def friendly_error(msg):
    m = (msg or "").lower()
    if "binarycookies" in m or ("operation not permitted" in m and "safari" in m):
        return "Safari çerezi okunamadı: Ayarlar > Tarayıcı çerezi'ni 'Yok' ya da 'Chrome' yap"
    if is_bot_check(m):
        return "Site giriş istedi: Ayarlar > Tarayıcı çerezi'nden giriş yaptığın tarayıcıyı seç"
    if "unsupported url" in m:
        return "Bu linkte video bulunamadı"
    if "http error 404" in m or "video unavailable" in m or "has been removed" in m:
        return "Video bulunamadı (silinmiş ya da gizli olabilir)"
    if "not available in your country" in m or "geo" in m:
        return "Bu video bölgende kapalı"
    if "timed out" in m or "network is unreachable" in m or "connection" in m:
        return "İnternet bağlantısı sorunu"
    msg = (msg or "Bilinmeyen hata").replace("ERROR: ", "")
    return msg.split(" Use --cookies")[0][:200]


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


def _nowin():
    """Windows'ta ffmpeg için siyah konsol penceresi açılmasın."""
    if os.name == "nt":
        return {"creationflags": 0x08000000}
    return {}


class _Logger:
    def __init__(self, tag=""):
        self.err = ""
        self.tag = tag

    def debug(self, m):
        if not m.startswith("[download]"):
            log(f"{self.tag} {m}")

    def info(self, m):
        log(f"{self.tag} {m}")

    def warning(self, m):
        log(f"{self.tag} WARNING {m}")

    def error(self, m):
        self.err = m
        log(f"{self.tag} {m}")


# ------------------------------------------------------------------ API (JS'e açık)
class Api:
    def __init__(self):
        self._win = None
        self._ffmpeg = find_ffmpeg()
        self._deno = find_deno()
        self._lock = threading.Lock()
        self._q = queue.Queue()
        self._prefs = {
            "folder": default_folder(), "mode": "video", "quality": "best",
            "audio": "mp3", "auto": True, "cookies": "", "theme": "light",
        }
        self._prefs.update(read_json(PREFS_PATH, {}))
        if self._prefs.get("quality") not in ("best", "2160", "1440", "1080", "720"):
            self._prefs["quality"] = "best"
        if self._prefs.get("audio") not in ("mp3", "wav"):
            self._prefs["audio"] = "mp3"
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
            "concurrent_fragment_downloads": 8,
            # YouTube tek parça indirmeyi yavaşlatıyor; 10 MB'lık parçalar hız sınırını aşar
            "http_chunk_size": 10 * 1024 * 1024,
        }
        if self._ffmpeg:
            o["ffmpeg_location"] = self._ffmpeg
        if self._deno:
            o["js_runtimes"] = {"deno": {"path": self._deno}}
        if it.get("cookies"):
            o["cookiesfrombrowser"] = (it["cookies"],)
        if it["mode"] == "audio":
            # Ses ayrı geçici klasöre iner; aynı adlı videon varsa ona dokunulmaz
            o["outtmpl"] = os.path.join(self._tmp(it), "%(title).150B.%(ext)s")
            o["format"] = "ba/b"
            codec = "wav" if it["audio"] == "wav" else "mp3"
            pp = {"key": "FFmpegExtractAudio", "preferredcodec": codec}
            if codec == "mp3":
                pp["preferredquality"] = "320"
            o["postprocessors"] = [pp]
        else:
            q = it["quality"]
            if q in ("2160", "1440", "1080", "720"):
                o["format"] = f"bv*[height<={q}]+ba/b[height<={q}]/bv*+ba/b"
            else:  # en iyi, 4K'ya kadar (8K'yı da alır)
                o["format"] = "bv*+ba/b"
            # Aynı çözünürlükte H.264/AAC varsa onu seç: dönüştürmeye gerek kalmaz
            o["format_sort"] = ["res", "fps", "vcodec:h264", "acodec:aac"]
            o["merge_output_format"] = "mp4"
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

    # ---- Premiere uyumu: her video H.264/HEVC + AAC .mp4 olarak biter
    def _probe(self, path):
        try:
            r = subprocess.run([self._ffmpeg, "-hide_banner", "-i", path], capture_output=True,
                               text=True, errors="ignore", **_nowin())
            import re

            v = re.search(r"Video: (\w+)", r.stderr)
            a = re.search(r"Audio: (\w+)", r.stderr)
            h = re.search(r"Video: .*?, (\d{3,5})x(\d{3,5})", r.stderr)
            return (v.group(1) if v else ""), (a.group(1) if a else ""), (int(h.group(2)) if h else 0)
        except Exception:
            return "", "", 0

    def _encoders(self):
        if not hasattr(self, "_enc_cache"):
            try:
                r = subprocess.run([self._ffmpeg, "-hide_banner", "-encoders"], capture_output=True,
                                   text=True, errors="ignore", **_nowin())
                self._enc_cache = r.stdout
            except Exception:
                self._enc_cache = ""
        return self._enc_cache

    def _make_premiere_ready(self, it, path, duration):
        if not self._ffmpeg or not path or not os.path.exists(path):
            return path
        vc, ac, h = self._probe(path)
        log(f"[{it['id']}] codec video={vc} audio={ac} height={h}")
        v_ok = vc in ("h264", "hevc")
        a_ok = ac in ("aac", "mp3", "")
        if v_ok and a_ok and path.lower().endswith(".mp4"):
            return path
        out = os.path.splitext(path)[0] + ".ardsave-tmp.mp4"
        mbps = 50 if h >= 2000 else 28 if h >= 1400 else 14 if h >= 1000 else 8
        if v_ok:
            vargs = [["-c:v", "copy"]]
        else:
            enc = self._encoders()
            vargs = []
            if "h264_videotoolbox" in enc:
                vargs.append(["-c:v", "h264_videotoolbox", "-b:v", f"{mbps}M", "-maxrate", f"{mbps * 2}M"])
            if "h264_nvenc" in enc:
                vargs.append(["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "18", "-b:v", "0"])
            if "h264_qsv" in enc:
                vargs.append(["-c:v", "h264_qsv", "-global_quality", "18"])
            if "h264_amf" in enc:
                vargs.append(["-c:v", "h264_amf", "-quality", "quality", "-rc", "cqp", "-qp_i", "18", "-qp_p", "18"])
            vargs.append(["-c:v", "libx264", "-preset", "veryfast", "-crf", "17"])
        it["status"] = "converting_video"
        it["pct"] = 0
        self._push(it)
        for va in vargs:
            cmd = [self._ffmpeg, "-hide_banner", "-y", "-i", path, "-map", "0:v:0", "-map", "0:a:0?",
                   *va, "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "320k",
                   "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", out]
            if va[1] == "copy":
                cmd[cmd.index("-pix_fmt"):cmd.index("-pix_fmt") + 2] = []
            log(f"[{it['id']}] ffmpeg {' '.join(va)}")
            try:
                pr = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                      errors="ignore", **_nowin())
                last = 0
                for line in pr.stdout:
                    if line.startswith("out_time_us=") and duration:
                        try:
                            sec = int(line.split("=")[1]) / 1e6
                        except ValueError:
                            continue
                        if time.time() - last > 0.5:
                            last = time.time()
                            it["pct"] = round(min(sec / duration * 100, 99.9), 1)
                            self._push(it)
                err = pr.stderr.read()
                if pr.wait() == 0 and os.path.exists(out) and os.path.getsize(out) > 0:
                    final = os.path.splitext(path)[0] + ".mp4"
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                    os.replace(out, final)
                    return final
                log(f"[{it['id']}] ffmpeg failed: {err[-400:]}")
            except Exception as e:  # noqa
                log(f"[{it['id']}] ffmpeg error: {e}")
        try:
            os.remove(out)
        except OSError:
            pass
        return path

    def _run(self, it):
        import yt_dlp

        it.update(status="running", pct=0, error="", speed="", eta="")
        self._push(it)
        lg = _Logger(f"[{it['id']}]")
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
                el = d.get("elapsed") or 0
                sz = d.get("total_bytes") or d.get("downloaded_bytes") or 0
                if el:
                    log(f"[{it['id']}] parça bitti: {sz / 1048576:.1f} MB, {el:.1f} sn, "
                        f"{sz / 1048576 / el:.1f} MB/sn")

        def pphook(d):
            if d["status"] == "started":
                n = d.get("postprocessor", "")
                it["status"] = "converting" if "ExtractAudio" in n else "merging"
                it["pct"] = 100
                self._push(it)

        # Önce çerezsiz dene; olmazsa seçilen tarayıcı, sonra diğerleri.
        # Safari çerezleri macOS'ta Tam Disk Erişimi istediği için en sona kalır.
        order = ["chrome", "firefox", "edge", "brave", "safari"] if sys.platform == "darwin" \
            else ["chrome", "edge", "firefox", "brave"]
        chosen = it.get("cookies") or ""
        tries = [""] + ([chosen] if chosen else []) + [b for b in order if b != chosen]
        info, err, first_err = None, "", ""
        for ck in tries:
            lg.err = ""
            if ck:
                it["status"] = "running"
                it["speed"] = f"{ck.capitalize()} çereziyle deneniyor…"
                self._push(it)
            o = self._opts(dict(it, cookies=ck), lg, hook, pphook)
            log(f"[{it['id']}] {it['url']} mode={it['mode']} q={it['quality']} cookies={ck or '-'}")
            try:
                with yt_dlp.YoutubeDL(o) as ydl:
                    info = ydl.extract_info(it["url"], download=True)
                err = ""
                break
            except Exception as e:  # noqa
                err = lg.err or str(e)
                log(f"[{it['id']}] FAILED: {err}")
                if not ("cookie" in err.lower() or "operation not permitted" in err.lower()):
                    first_err = first_err or err
                cookie_problem = "cookie" in err.lower() or "operation not permitted" in err.lower() \
                    or "keyring" in err.lower() or "keychain" in err.lower()
                if ck and cookie_problem:
                    continue  # bu tarayıcının çerezi okunamadı, sıradakine geç
                if not is_bot_check(err):
                    break
        if err:
            err = first_err or err
            it.update(status="error", error=friendly_error(err), error_raw=err[:600], speed="")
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
        else:
            path = self._make_premiere_ready(it, path, (info or {}).get("duration") or 0)
        it.update(status="done", pct=100, file=path, speed="", eta="",
                  ext=os.path.splitext(path)[1].lstrip(".").upper() if path else "",
                  height=(info or {}).get("height") or 0,
                  size=os.path.getsize(path) if path and os.path.exists(path) else 0)


def main():
    setup_bundled_tools()
    try:
        import yt_dlp

        log(f"ArdSAVE53 {VERSION} başladı | yt-dlp {yt_dlp.version.__version__} | "
            f"deno={find_deno()} | ffmpeg={find_ffmpeg()} | {sys.platform}")
    except Exception as e:  # noqa
        log(f"başlangıç hatası: {e}")
    api = Api()
    html = os.path.join(res_dir(), "ui", "index.html")
    win = webview.create_window(APP_NAME, html, js_api=api, width=1180, height=780,
                                min_size=(860, 560), background_color="#F3F7F5")
    api._win = win
    webview.start(debug=False)


if __name__ == "__main__":
    main()
