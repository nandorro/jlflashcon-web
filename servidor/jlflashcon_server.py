#!/usr/bin/env python3
"""jlflashcon - servidor de descargas y busqueda para la version web.

La web (GitHub Pages) no puede descargar de YouTube por si sola: este servidor usa yt-dlp + ffmpeg en TU
ordenador (o en un servidor tuyo) y la web le pide las busquedas, las listas y las descargas.

    pip install yt-dlp          (y ffmpeg en el PATH, o en una carpeta ffmpeg/bin junto a este archivo)
    python jlflashcon_server.py                  # solo este ordenador: http://localhost:8765
    python jlflashcon_server.py --host 0.0.0.0   # tambien desde el movil/otros equipos de tu red

Por seguridad solo acepta peticiones de la web de jlflashcon y de localhost (ver --allow-origin).
"""
import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

try:
    import yt_dlp
except ImportError:  # pragma: no cover
    sys.exit("Falta yt-dlp:  pip install yt-dlp")

HERE = Path(__file__).resolve().parent
for cand in (HERE / "ffmpeg" / "bin", HERE.parent.parent / "ejecucion" / "ffmpeg" / "bin"):
    if cand.is_dir():
        os.environ["PATH"] = str(cand) + os.pathsep + os.environ.get("PATH", "")

ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
PL_RE = re.compile(r"^(PL|UU|OL|FL|LL|RD)[A-Za-z0-9_-]{10,}$")
PL_PREFIXES = ("PL", "UU", "OL", "FL", "LL", "RD")
MAX_RESULTS = 50
CLIP_SECONDS = 29  # boton iPhone: MP3 de 29 segundos desde el minuto/segundo que elija el usuario
DEFAULT_ORIGINS = {"https://nandorro.github.io"}
ALLOWED = set(DEFAULT_ORIGINS)

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
FRIENDLY = [
    ("country", "vídeo no disponible en tu país"),
    ("private video", "vídeo privado"),
    ("confirm your age", "vídeo con restricción de edad (YouTube pide iniciar sesión)"),
    ("not a bot", "YouTube pide verificar que no eres un robot (inténtalo más tarde)"),
    ("429", "demasiadas peticiones a YouTube: espera unos minutos"),
    ("unavailable", "vídeo no disponible (borrado, privado o bloqueado)"),
    ("copyright", "vídeo bloqueado por derechos de autor"),
]


def clean_error(msg) -> str:
    text = ANSI_RE.sub("", str(msg))
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    errs = [ln for ln in lines if "ERROR:" in ln] or lines
    m = errs[-1] if errs else ""
    m = re.sub(r"^.*?ERROR:\s*", "", m)
    m = re.sub(r"^\[[\w:]+\]\s*[\w-]{11}:\s*", "", m)
    low = m.lower()
    for key, text in FRIENDLY:
        if key in low:
            return text
    return m[:200]


def norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in t if not unicodedata.combining(c)).casefold()


# ---------------------------------------------------------------- busqueda (misma logica que la app de escritorio)

def flat_opts():
    return {"extract_flat": "in_playlist", "quiet": True, "no_warnings": True, "skip_download": True}


def find_channels(ydl, author):
    a = author.strip()
    if a.startswith("@") and " " not in a:
        return [(f"https://www.youtube.com/{a}", a)]
    info = ydl.extract_info(f"https://www.youtube.com/results?search_query={quote(a)}&sp=EgIQAg%3D%3D",
                            download=False)
    want = norm(a).lstrip("@").replace(" ", "")
    cands = []
    for e in info.get("entries") or []:
        if not e:
            continue
        cid = e.get("id") or ""
        name = e.get("title") or e.get("channel") or e.get("uploader") or ""
        curl = e.get("url") or e.get("channel_url") or (f"https://www.youtube.com/channel/{cid}" if cid else "")
        if curl:
            cands.append((norm(name).replace(" ", ""), norm(e.get("uploader_id") or "").lstrip("@"), curl, name))
    ranked = [(c[2], c[3]) for c in cands if want in (c[0], c[1])]
    ranked += [(c[2], c[3]) for c in cands if want and want in c[0]]
    ranked += [(c[2], c[3]) for c in cands]
    seen, out = set(), []
    for curl, name in ranked:
        if curl not in seen:
            seen.add(curl)
            out.append((curl, name))
    return out[:3]


def collect(kind, entries, chan_name, chan_url, words, who="", urls=None):
    out = []
    for e in entries or []:
        if not e:
            continue
        vid, title = e.get("id") or "", e.get("title") or e.get("id") or ""
        if title.startswith(("[Private", "[Deleted", "[Unavailable")):
            continue
        if kind == "video" and not ID_RE.match(vid):
            continue
        if kind == "playlist" and not vid.startswith(PL_PREFIXES):
            continue
        author = chan_name or e.get("channel") or e.get("uploader") or ""
        curl = chan_url or e.get("channel_url") or e.get("uploader_url") or ""
        if who and who not in norm(author) and who not in norm(e.get("uploader_id") or ""):
            continue
        if words and not all(w in norm(title) for w in words):
            continue
        if author and curl and urls is not None:
            urls.setdefault(author, curl)
        out.append({"id": vid, "title": title, "author": author, "authorUrl": curl})
    return out


def search(kind, title, author, channel_url=""):
    title, author = title.strip(), author.strip()
    words = norm(title).split()
    out, urls = [], {}
    with yt_dlp.YoutubeDL(flat_opts()) as ydl:
        if author:
            try:
                channels = [(channel_url, author)] if channel_url else find_channels(ydl, author)
            except Exception:  # noqa: BLE001
                channels = []
            seen = set()
            for curl, cname in channels:
                try:
                    if kind == "video":
                        url = f"{curl}/search?query={quote(title)}" if title else f"{curl}/videos"
                    else:
                        url = f"{curl}/playlists"
                    info = ydl.extract_info(url, download=False)
                    for r in collect(kind, info.get("entries"), cname, curl, words if kind == "playlist" else [],
                                     urls=urls):
                        if r["id"] not in seen:
                            seen.add(r["id"])
                            out.append(r)
                except Exception:  # noqa: BLE001
                    continue
            if not out:  # plan B: busqueda general filtrada por autor
                q = f"{title} {author}".strip()
                url = (f"ytsearch50:{q}" if kind == "video"
                       else f"https://www.youtube.com/results?search_query={quote(q)}&sp=EgIQAw%3D%3D")
                info = ydl.extract_info(url, download=False)
                out = collect(kind, info.get("entries"), "", "", words, who=norm(author).lstrip("@"), urls=urls)
        else:
            url = (f"ytsearch{MAX_RESULTS}:{title}" if kind == "video"
                   else f"https://www.youtube.com/results?search_query={quote(title)}&sp=EgIQAw%3D%3D")
            info = ydl.extract_info(url, download=False)
            out = collect(kind, info.get("entries"), "", "", [], urls=urls)
    return out if author else out[:MAX_RESULTS]


def playlist(pid):
    with yt_dlp.YoutubeDL(flat_opts()) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/playlist?list={pid}", download=False)
    default = info.get("channel") or info.get("uploader") or ""
    default_url = info.get("channel_url") or info.get("uploader_url") or ""
    entries = []
    for e in info.get("entries") or []:
        vid = (e or {}).get("id", "")
        title = e.get("title") or vid if e else ""
        if ID_RE.match(vid) and not title.startswith(("[Private", "[Deleted", "[Unavailable")):
            entries.append({"id": vid, "title": title,
                            "author": e.get("channel") or e.get("uploader") or default,
                            "authorUrl": e.get("channel_url") or e.get("uploader_url") or default_url})
    return {"title": info.get("title") or "lista", "entries": entries}


def channel_videos(url):
    """Todos los videos de un canal (para el comparador)."""
    host = (urlparse(url).hostname or "").lower()
    if not (host == "youtube.com" or host.endswith(".youtube.com")):
        raise ValueError("Solo se admiten canales de YouTube")
    if not re.search(r"/(videos|streams|shorts|playlists)/?$", url):
        url = url.rstrip("/") + "/videos"
    with yt_dlp.YoutubeDL({**flat_opts(), "ignoreerrors": True}) as ydl:
        info = ydl.extract_info(url, download=False) or {}
    seen, vids = set(), []
    for e in info.get("entries") or []:
        vid = (e or {}).get("id", "")
        if ID_RE.match(vid) and vid not in seen:
            seen.add(vid)
            vids.append({"id": vid, "title": e.get("title") or vid})
    if not vids:
        raise RuntimeError("No encontré vídeos en ese canal (¿URL correcta?)")
    return {"channel": info.get("channel") or info.get("title") or "", "videos": vids}


# ---------------------------------------------------------------- reproduccion sin anuncios

CACHE_DIR = Path(tempfile.gettempdir()) / "jlflash_cache"
_locks = {}
_locks_guard = threading.Lock()


def watch_file(vid, quality):
    """Descarga el video (mp4 con sonido) a una cache y devuelve (ruta, titulo). Se ve en un <video> normal de la web:
    no pasa por el reproductor de YouTube, asi que no hay anuncios. Repetir el mismo video es instantaneo."""
    h = re.sub(r"\D", "", quality) or "480"
    folder = CACHE_DIR / f"{vid}_{h}"
    with _locks_guard:
        lock = _locks.setdefault(folder.name, threading.Lock())
    with lock:
        files = list(folder.glob("*.mp4")) if folder.exists() else []
        if not files:
            folder.mkdir(parents=True, exist_ok=True)
            files = [download(vid, "mp4", h, str(folder))]
        return files[0]


# ---------------------------------------------------------------- descarga

def download(vid, kind, quality, folder, with_id=False, start=60, prefix=""):
    name = prefix.replace("%", "") + ("%(title).100s [%(id)s].%(ext)s" if with_id else "%(title).100s.%(ext)s")
    opts = {"outtmpl": str(Path(folder) / name), "noplaylist": True, "quiet": True,
            "no_warnings": True, "windowsfilenames": True}
    if kind in ("mp3", "iphone"):
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}]
        if kind == "iphone":  # boton iPhone: MP3 de solo 29 segundos desde `start` (segundos)
            ini = max(0, int(start))
            opts["download_ranges"] = yt_dlp.utils.download_range_func(None, [(ini, ini + CLIP_SECONDS)])
            opts["force_keyframes_at_cuts"] = True
            opts["outtmpl"] = str(Path(folder) / f"%(title).100s [iPhone {ini // 60}m{ini % 60:02d}s].%(ext)s")
    else:
        h = re.sub(r"\D", "", quality) or "1080"
        opts["format"] = (f"bestvideo[height<={h}][ext=mp4]+bestaudio[ext=m4a]/"
                          f"bestvideo[height<={h}]+bestaudio/best[height<={h}]/best")
        opts["merge_output_format"] = "mp4"
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([f"https://www.youtube.com/watch?v={vid}"])
    ext = "mp3" if kind in ("mp3", "iphone") else "mp4"
    files = [f for f in Path(folder).iterdir() if f.suffix.lower() == f".{ext}"]
    if not files:
        raise RuntimeError(f"No se generó el archivo .{ext}")
    return files[0]


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "jlflashcon"

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    def origin_ok(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True  # navegacion directa / curl
        host = urlparse(origin).hostname or ""
        return origin in ALLOWED or host in ("localhost", "127.0.0.1", "[::1]", "::1")

    def cors(self):
        origin = self.headers.get("Origin")
        if origin and self.origin_ok():
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Access-Control-Expose-Headers", "Content-Disposition, Content-Length, X-Filename")

    def json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        if not self.origin_ok():
            return self.json(403, {"error": "origen no permitido"})
        self.send_response(204)
        self.cors()
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def do_GET(self):
        if not self.origin_ok():
            return self.json(403, {"error": "origen no permitido (usa --allow-origin)"})
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == "/api/ping":
                return self.json(200, {"ok": True, "app": "jlflashcon", "yt_dlp": yt_dlp.version.__version__})
            if u.path == "/api/search":
                kind = "playlist" if q.get("kind") == "playlist" else "video"
                if not (q.get("title", "").strip() or q.get("author", "").strip()):
                    return self.json(400, {"error": "Escribe el título, el autor, o los dos"})
                return self.json(200, {"results": search(kind, q.get("title", ""), q.get("author", ""),
                                                         q.get("channel", ""))})
            if u.path == "/api/playlist":
                pid = q.get("id", "")
                if not PL_RE.match(pid):
                    return self.json(400, {"error": "Identificador de lista no válido"})
                return self.json(200, playlist(pid))
            if u.path == "/api/channel":
                return self.json(200, channel_videos(q.get("url", "")))
            if u.path in ("/api/watch", "/api/file"):
                if not ID_RE.match(q.get("id", "")):
                    return self.json(400, {"error": "petición no válida"})
                f = watch_file(q["id"], q.get("q", "480p"))
                if u.path == "/api/watch":
                    return self.json(200, {"url": f"/api/file?id={q['id']}&q={quote(q.get('q', '480p'))}",
                                           "title": f.stem})
                return self.send_ranged(f)
            if u.path == "/api/musicon":
                # escribe en tu Drive: solo si la peticion viene de la web (con Origin permitido)
                if not self.headers.get("Origin"):
                    return self.json(403, {"error": "solo desde la web de jlflashcon"})
                if not ID_RE.match(q.get("id", "")):
                    return self.json(400, {"error": "petición no válida"})
                import musicon_drive
                propio = Path(__file__).resolve().parent / "ffmpeg" / "bin"
                return self.json(200, {"message": musicon_drive.subir_a_musicon(
                    q["id"], ffmpeg_dir=propio if propio.exists() else None)})
            if u.path == "/api/cursos":
                import cursos
                tema = q.get("q", "").strip()
                if not tema:
                    return self.json(400, {"error": "Escribe el tipo de curso"})
                orden = q.get("orden", "reciente") if q.get("orden") in cursos.ORDENES else "reciente"
                return self.json(200, {"series": cursos.buscar_series(
                    tema, min(60, max(5, int(q.get("n", "30") or 30))), max(1, int(q.get("min", "3") or 3)), orden)})
            if u.path == "/api/serie":
                import cursos
                if not PL_RE.match(q.get("id", "")):
                    return self.json(400, {"error": "Identificador de serie no válido"})
                titulo, vids = cursos.videos_de_serie(q["id"])
                return self.json(200, {"title": titulo, "videos": [{"id": a, "title": b, "dur": c} for a, b, c in vids]})
            if u.path == "/api/download":
                return self.do_download(q)
            return self.json(404, {"error": "no existe"})
        except Exception as e:  # noqa: BLE001
            return self.json(500, {"error": clean_error(e)})

    def send_ranged(self, f):
        """Sirve un mp4 con soporte de Range (necesario para que <video> avance y retroceda)."""
        size = f.stat().st_size
        start, end, code = 0, size - 1, 200
        m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            code = 206
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        try:
            with open(f, "rb") as fh:
                fh.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = fh.read(min(65536, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_download(self, q):
        vid, kind = q.get("id", ""), q.get("kind", "mp4")
        if not ID_RE.match(vid) or kind not in ("mp3", "mp4", "iphone"):
            return self.json(400, {"error": "petición no válida"})
        tmp = tempfile.mkdtemp(prefix="jlflash_")
        try:
            f = download(vid, kind, q.get("q", "1080p"), tmp, with_id=q.get("named") == "1",
                         start=int(q.get("start", "60") or 60), prefix=q.get("prefix", "")[:12])
            size = f.stat().st_size
            self.send_response(200)
            self.cors()
            self.send_header("Content-Type", "audio/mpeg" if kind in ("mp3", "iphone") else "video/mp4")
            self.send_header("Content-Length", str(size))
            self.send_header("X-Filename", quote(f.name))
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(f.name)}")
            self.end_headers()
            with open(f, "rb") as fh:
                shutil.copyfileobj(fh, self.wfile, 1024 * 256)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001
            self.json(500, {"error": clean_error(e)})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description="Servidor de descargas de jlflashcon web")
    ap.add_argument("--host", default="127.0.0.1", help="127.0.0.1 (solo este equipo) o 0.0.0.0 (toda la red)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--allow-origin", action="append", default=[],
                    help="origen web adicional permitido, p. ej. https://miusuario.github.io")
    a = ap.parse_args()
    ALLOWED.update(a.allow_origin)
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f"jlflashcon servidor en http://{a.host}:{a.port}  (yt-dlp {yt_dlp.version.__version__})")
    print("Orígenes permitidos:", ", ".join(sorted(ALLOWED)), "+ localhost")
    print("Ctrl+C para parar.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nParado.")


if __name__ == "__main__":
    main()
