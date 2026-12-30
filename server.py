#!/usr/bin/env python3
"""
CineHub - Lightweight local NAS video player backend for Termux + OpenList.
Zero third-party Python dependencies (uses stdlib only).

Features:
- Serves the VidHub-style mobile PWA (index.html, manifest.json, sw.js)
- Proxies OpenList API (/api/openlist/*) to avoid browser CORS issues
- Streams OpenList files directly (/stream?path=...) with HTTP Range support
- Optional on-the-fly ffmpeg remuxing (/remux?path=...) for MKV/AVI/FLV -> fragmented MP4
- Optional thumbnail extraction (/thumb?path=...) when ffmpeg is installed
- Persists watch progress, favorites, and settings in data.json
"""

from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, quote, unquote
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
import json
import os
import shutil
import subprocess
import sys
import hashlib
import mimetypes
import threading
import time

PORT = int(os.environ.get("PORT", "8090"))
OPENLIST_URL = os.environ.get("OPENLIST_URL", "http://127.0.0.1:5244").rstrip("/")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE_DIR, "data.json")
THUMB_DIR = os.path.join(BASE_DIR, ".thumbs")
FFMPEG_BIN = shutil.which("ffmpeg")

URL_CACHE_TTL = 120
URL_CACHE_MAX = 256
_URL_CACHE = {}
_URL_CACHE_LOCK = threading.Lock()

os.makedirs(THUMB_DIR, exist_ok=True)


def load_data():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"progress": {}, "favorites": [], "history": [], "settings": {}}


def save_data(data):
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_FILE)


def get_openlist_direct_url(path, sign="", token=""):
    """Resolve an OpenList raw_url via /api/fs/get with TTL cache, fallback to /d/<path>."""
    cache_key = (path, sign, token)
    now = time.monotonic()
    with _URL_CACHE_LOCK:
        cached = _URL_CACHE.get(cache_key)
        if cached and cached[1] > now:
            return cached[0]

    try:
        api_url = f"{OPENLIST_URL}/api/fs/get"
        body = json.dumps({"path": path, "password": ""}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = token
        req = Request(api_url, data=body, headers=headers, method="POST")
        with urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            data = payload.get("data") or {}
            if payload.get("code") == 200 and data.get("raw_url"):
                raw = data["raw_url"]
                if raw.startswith("/"):
                    raw = OPENLIST_URL + raw
                data_sign = data.get("sign") or ""
                if data_sign and "sign=" not in raw:
                    sep = "&" if "?" in raw else "?"
                    raw = f"{raw}{sep}sign={quote(data_sign)}"
                with _URL_CACHE_LOCK:
                    if len(_URL_CACHE) >= URL_CACHE_MAX:
                        expired = [k for k, v in _URL_CACHE.items() if v[1] <= now]
                        for k in expired:
                            _URL_CACHE.pop(k, None)
                        if len(_URL_CACHE) >= URL_CACHE_MAX:
                            _URL_CACHE.pop(next(iter(_URL_CACHE)), None)
                    _URL_CACHE[cache_key] = (raw, now + URL_CACHE_TTL)
                return raw
    except Exception:
        pass
    encoded = "/".join(quote(part) for part in path.split("/"))
    if not encoded.startswith("/"):
        encoded = "/" + encoded
    url = f"{OPENLIST_URL}/d{encoded}"
    if sign:
        url += f"?sign={quote(sign)}"
        with _URL_CACHE_LOCK:
            if len(_URL_CACHE) >= URL_CACHE_MAX:
                _URL_CACHE.pop(next(iter(_URL_CACHE)), None)
            _URL_CACHE[cache_key] = (url, now + URL_CACHE_TTL)
    return url


class CineHubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, format, *args):
        sys.stderr.write(f"[CineHub] {self.address_string()} - {format % args}\n")

    def send_cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, Range")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, POST, OPTIONS")

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_cors()
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_cors()
        self.end_headers()

    def do_HEAD(self):
        parsed = urlparse(self.path)
        if parsed.path == "/stream":
            return self.handle_stream(parse_qs(parsed.query), head_only=True)
        self.send_response(405)
        self.send_header("Content-Length", "0")
        self.send_cors()
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/health":
            return self.send_json({
                "ok": True,
                "openlist_url": OPENLIST_URL,
                "ffmpeg": bool(FFMPEG_BIN),
                "ffmpeg_path": FFMPEG_BIN or "",
            })

        if path == "/api/store":
            return self.send_json(load_data())

        if path == "/stream":
            return self.handle_stream(qs, head_only=False)

        if path == "/remux":
            return self.handle_remux(qs)

        if path == "/thumb":
            return self.handle_thumb(qs)

        return self.serve_static(path)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length > 0 else b""

        if path == "/api/store":
            try:
                incoming = json.loads(body.decode("utf-8"))
                current = load_data()
                for key in ("progress", "favorites", "history", "settings", "token"):
                    if key in incoming:
                        current[key] = incoming[key]
                save_data(current)
                return self.send_json({"ok": True})
            except Exception as e:
                return self.send_json({"ok": False, "error": str(e)}, 400)

        if path.startswith("/api/openlist/"):
            return self.proxy_openlist(path[len("/api/openlist"):], body)

        return self.send_json({"ok": False, "error": "Not found"}, 404)

    def resolve_token(self, qs):
        tok = qs.get("token", [""])[0]
        if tok:
            return tok
        return load_data().get("token", "")

    def _client_redirect_url(self, direct_url):
        if self.headers.get("X-Forwarded-Proto", "").lower() == "https" and direct_url.startswith("http://"):
            return None
        host_hdr = (self.headers.get("Host") or "").strip()
        if not host_hdr:
            return None
        if host_hdr.startswith("["):
            end = host_hdr.find("]")
            if end == -1:
                return None
            client_host = host_hdr[1:end]
        elif ":" in host_hdr:
            client_host = host_hdr.rsplit(":", 1)[0]
        else:
            client_host = host_hdr
        if not client_host:
            return None

        parsed = urlparse(direct_url)
        target_host = parsed.hostname or ""
        if target_host in ("127.0.0.1", "localhost", "0.0.0.0"):
            formatted_host = f"[{client_host}]" if ":" in client_host else client_host
            netloc = formatted_host
            if parsed.port is not None:
                netloc = f"{netloc}:{parsed.port}"
            if parsed.username is not None:
                userinfo = quote(parsed.username, safe="")
                if parsed.password is not None:
                    userinfo += ":" + quote(parsed.password, safe="")
                netloc = f"{userinfo}@{netloc}"
            return parsed._replace(netloc=netloc).geturl()
        if target_host == client_host:
            return direct_url
        return None

    def proxy_openlist(self, subpath, body):
        # Allow client to override target OpenList base URL via header if needed
        target_base = self.headers.get("X-OpenList-Target", OPENLIST_URL).rstrip("/")
        target_url = f"{target_base}/api{subpath}"
        headers = {"Content-Type": "application/json"}
        auth = self.headers.get("Authorization")
        if auth:
            headers["Authorization"] = auth
        req = Request(target_url, data=body, headers=headers, method="POST")
        try:
            with urlopen(req, timeout=20) as resp:
                resp_body = resp.read()
                self.send_response(resp.status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(resp_body)))
                self.send_cors()
                self.end_headers()
                self.wfile.write(resp_body)
        except HTTPError as e:
            err_body = e.read()
            self.send_response(e.code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(err_body)))
            self.send_cors()
            self.end_headers()
            self.wfile.write(err_body)
        except URLError as e:
            self.send_json({"code": 502, "message": f"无法连接 OpenList ({target_base}): {e.reason}"}, 502)

    def handle_stream(self, qs, head_only=False):
        file_path = unquote(qs.get("path", [""])[0])
        sign = qs.get("sign", [""])[0]
        force_proxy = qs.get("proxy", ["0"])[0] == "1"
        token = self.resolve_token(qs)
        if not file_path:
            return self.send_json({"error": "missing path"}, 400)
        direct_url = get_openlist_direct_url(file_path, sign=sign, token=token)
        if not force_proxy:
            redir = self._client_redirect_url(direct_url)
            if redir:
                self.send_response(302)
                self.send_header("Location", redir)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self.send_cors()
                self.end_headers()
                return
        headers = {}
        range_hdr = self.headers.get("Range")
        if range_hdr:
            headers["Range"] = range_hdr
        req = Request(direct_url, headers=headers, method="HEAD" if head_only else "GET")
        try:
            with urlopen(req, timeout=30) as resp:
                self.send_response(resp.status)
                for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
                    val = resp.headers.get(h)
                    if val:
                        self.send_header(h, val)
                if not resp.headers.get("Accept-Ranges"):
                    self.send_header("Accept-Ranges", "bytes")
                self.send_cors()
                self.end_headers()
                if head_only:
                    return
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except HTTPError as e:
            sys.stderr.write(f"[CineHub] stream HTTP {e.code} for {file_path}\n")
            try:
                self.send_json({"error": f"OpenList returned HTTP {e.code}"}, e.code if e.code in (401, 403, 404) else 502)
            except Exception:
                pass
        except Exception as e:
            try:
                self.send_json({"error": str(e)}, 502)
            except Exception:
                pass

    def handle_remux(self, qs):
        """Remux MKV/AVI/FLV -> fragmented MP4 (copy video, AAC audio) for iOS Safari."""
        if not FFMPEG_BIN:
            return self.send_json({"error": "Termux 未安装 ffmpeg，请执行 pkg install ffmpeg"}, 501)
        file_path = unquote(qs.get("path", [""])[0])
        sign = qs.get("sign", [""])[0]
        token = self.resolve_token(qs)
        start = qs.get("ss", ["0"])[0]
        if not file_path:
            return self.send_json({"error": "missing path"}, 400)
        direct_url = get_openlist_direct_url(file_path, sign=sign, token=token)
        cmd = [
            FFMPEG_BIN, "-hide_banner", "-loglevel", "error",
        ]
        try:
            ss_val = float(start)
            if ss_val > 0:
                cmd += ["-ss", str(ss_val)]
        except ValueError:
            pass
        cmd += [
            "-i", direct_url,
            "-map", "0:v:0", "-map", "0:a:0?",
            "-c:v", "copy",
            "-c:a", "aac", "-ac", "2", "-b:a", "160k",
            "-movflags", "frag_keyframe+empty_moov+default_base_moof",
            "-f", "mp4", "pipe:1",
        ]
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_cors()
        self.end_headers()
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            while True:
                chunk = proc.stdout.read(64 * 1024)
                if not chunk:
                    break
                self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii"))
                self.wfile.write(chunk)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                proc.kill()

    def handle_thumb(self, qs):
        if not FFMPEG_BIN:
            return self.send_json({"error": "ffmpeg not available"}, 404)
        file_path = unquote(qs.get("path", [""])[0])
        sign = qs.get("sign", [""])[0]
        token = self.resolve_token(qs)
        if not file_path:
            return self.send_json({"error": "missing path"}, 400)
        key = hashlib.md5(file_path.encode("utf-8")).hexdigest()
        thumb_file = os.path.join(THUMB_DIR, f"{key}.jpg")
        if not os.path.exists(thumb_file):
            direct_url = get_openlist_direct_url(file_path, sign=sign, token=token)
            cmd = [
                FFMPEG_BIN, "-hide_banner", "-loglevel", "error",
                "-ss", "10", "-i", direct_url,
                "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "5",
                "-y", thumb_file,
            ]
            try:
                subprocess.run(cmd, timeout=15, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                return self.send_json({"error": "thumb failed"}, 404)
        with open(thumb_file, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Cache-Control", "public, max-age=86400")
        self.send_header("Content-Length", str(len(data)))
        self.send_cors()
        self.end_headers()
        self.wfile.write(data)

    def serve_static(self, req_path):
        if req_path == "/" or req_path == "":
            req_path = "/index.html"
        safe_path = os.path.normpath(req_path).lstrip("/\\")
        full_path = os.path.join(BASE_DIR, safe_path)
        if not full_path.startswith(BASE_DIR) or not os.path.isfile(full_path):
            full_path = os.path.join(BASE_DIR, "index.html")
        mime, _ = mimetypes.guess_type(full_path)
        if not mime:
            mime = "application/octet-stream"
        if mime.startswith("text/") or mime in ("application/javascript", "application/json"):
            mime += "; charset=utf-8"
        with open(full_path, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_cors()
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", PORT), CineHubHandler)
    print(f"CineHub running at http://0.0.0.0:{PORT}")
    print(f"OpenList target: {OPENLIST_URL}")
    print(f"ffmpeg remux/thumbs: {'ENABLED (' + FFMPEG_BIN + ')' if FFMPEG_BIN else 'NOT INSTALLED (optional: pkg install ffmpeg)'}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
