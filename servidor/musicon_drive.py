"""Boton Musicon de jlflashcon: Drive con el remoto `gdrive` de rclone (sin token en el proyecto).
La clase Drive es copia de Musicon/drive.py."""
import configparser
import gzip
import hashlib
import io
import json
import os
import re
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
CARPETA = "application/vnd.google-apps.folder"
TROZO = 8 * 1024 * 1024


def _q(s):
    return s.replace("\\", "\\\\").replace("'", "\\'")


class _Contado(io.BytesIO):
    """Trozo que avisa de cuanto se ha enviado ya."""

    def __init__(self, datos, avisar):
        super().__init__(datos)
        self._avisar = avisar

    def read(self, n=-1):
        r = super().read(n)
        self._avisar(self.tell())
        return r


class Drive:
    def __init__(self, remoto="gdrive"):
        conf = configparser.ConfigParser(interpolation=None)
        ruta = Path(os.environ.get("RCLONE_CONFIG") or Path(os.environ.get("APPDATA", "")) / "rclone" / "rclone.conf")
        conf.read(ruta, encoding="utf-8")
        if remoto not in conf:
            raise RuntimeError(f"Falta el remoto '{remoto}' de rclone en {ruta}")
        sec = conf[remoto]
        self._cred = {
            "client_id": sec.get("client_id", ""),
            "client_secret": sec.get("client_secret", ""),
            "refresh_token": json.loads(sec["token"])["refresh_token"],
            "grant_type": "refresh_token",
        }
        self._tok, self._hasta = None, 0
        self._cerrojo = threading.Lock()
        self._carpetas = {}

    def token(self):
        with self._cerrojo:
            if not self._tok or time.time() > self._hasta:
                datos = urllib.parse.urlencode(self._cred).encode()
                with urllib.request.urlopen("https://oauth2.googleapis.com/token", datos, timeout=30) as r:
                    j = json.load(r)
                self._tok, self._hasta = j["access_token"], time.time() + j.get("expires_in", 3600) - 120
            return self._tok

    def _pedir(self, metodo, url, datos=None, cabeceras=None, intentos=5):
        """Devuelve (codigo, cabeceras, cuerpo). Reintenta cortes de red y errores pasajeros."""
        for n in range(intentos):
            h = {"Authorization": "Bearer " + self.token(), **(cabeceras or {})}
            try:
                if hasattr(datos, "seek"):
                    datos.seek(0)                      # en un reintento se envia desde el principio
                req = urllib.request.Request(url, data=datos, headers=h, method=metodo)
                with urllib.request.urlopen(req, timeout=120) as r:
                    return r.status, r.headers, r.read()
            except urllib.error.HTTPError as e:
                if e.code == 308:                      # subida reanudable: falta el siguiente trozo
                    return 308, e.headers, b""
                if e.code == 401:
                    self._tok = None
                if e.code not in (401, 403, 429, 500, 502, 503) or n == intentos - 1:
                    raise
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if n == intentos - 1:
                    raise
            time.sleep(2 ** n)

    def _json(self, metodo, url, cuerpo=None):
        datos = None if cuerpo is None else json.dumps(cuerpo).encode("utf-8")
        _, _, r = self._pedir(metodo, url, datos, {"Content-Type": "application/json; charset=UTF-8"})
        return json.loads(r) if r else {}

    # ---------------------------------------------------------- consultas
    def listar(self, q, campos="id,name"):
        res, pagina = [], None
        while True:
            p = {"q": q, "pageSize": 1000, "fields": f"nextPageToken,files({campos})"}
            if pagina:
                p["pageToken"] = pagina
            j = self._json("GET", API + "?" + urllib.parse.urlencode(p))
            res += j.get("files", [])
            pagina = j.get("nextPageToken")
            if not pagina:
                return res

    def hijos(self, padre, campos="id,name"):
        return self.listar(f"'{padre}' in parents and trashed=false", campos)

    def carpeta(self, padre, nombre):
        """Id de la subcarpeta, creandola si no existe."""
        clave = (padre, nombre)
        if clave not in self._carpetas:
            l = self.listar(f"'{padre}' in parents and name='{_q(nombre)}' and mimeType='{CARPETA}' and trashed=false")
            if l:
                self._carpetas[clave] = l[0]["id"]
            else:
                meta = {"name": nombre, "mimeType": CARPETA, "parents": [padre]}
                self._carpetas[clave] = self._json("POST", API + "?fields=id", meta)["id"]
        return self._carpetas[clave]

    def bajados(self):
        """{id del tema: id en Drive} de todo lo que ya esta subido."""
        q = "appProperties has { key='app' and value='musicon' } and trashed=false"
        return {f["appProperties"]["mid"]: f["id"] for f in self.listar(q, "id,appProperties")}

    def buscar_tema(self, mid):
        l = self.listar(f"(appProperties has {{ key='mid' and value='{_q(mid)}' }} or "
                        f"appProperties has {{ key='m_{_q(mid)}' and value='1' }}) and trashed=false", "id")
        return l[0]["id"] if l else None

    def buscar_cancion(self, clave, segundos):
        """Fichero que ya es esta cancion, aunque se subiera desde otro sitio."""
        if not clave:
            return None
        for f in self.listar(f"appProperties has {{ key='cancion' and value='{clave}' }} and trashed=false",
                             "id,appProperties"):
            if parecidas(int(f["appProperties"].get("seg") or 0), segundos):
                return f["id"]
        return None

    # ---------------------------------------------------------- escritura
    def guardar(self, padre, nombre, datos, mime="application/json"):
        """Crea o actualiza un fichero pequeno (catalogo, estado)."""
        l = self.listar(f"'{padre}' in parents and name='{_q(nombre)}' and trashed=false", "id")
        fid = l[0]["id"] if l else self._json("POST", API + "?fields=id", {"name": nombre, "parents": [padre]})["id"]
        self._pedir("PATCH", f"{UPLOAD}/{fid}?uploadType=media", datos, {"Content-Type": mime})
        return fid

    def subir(self, ruta, nombre, padre, propiedades, mime, avance=None):
        total = os.path.getsize(ruta)
        meta = json.dumps({"name": nombre, "parents": [padre], "appProperties": propiedades}).encode("utf-8")
        _, h, _ = self._pedir("POST", UPLOAD + "?uploadType=resumable&fields=id", meta, {
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(total)})
        sesion, pos = h["Location"], 0
        with open(ruta, "rb") as f:
            while True:
                f.seek(pos)
                trozo = f.read(TROZO)
                rango = f"bytes {pos}-{pos + len(trozo) - 1}/{total}" if total else "bytes */0"
                cabeceras = {"Content-Range": rango, "Content-Length": str(len(trozo))}
                if avance:
                    trozo = _Contado(trozo, lambda n, base=pos: avance(base + n, total))
                cod, h, cuerpo = self._pedir("PUT", sesion, trozo, cabeceras)
                if cod in (200, 201):
                    return json.loads(cuerpo)["id"]
                r = h.get("Range")
                pos = int(r.rsplit("-", 1)[1]) + 1 if r else 0

    def propiedades(self, fid, props):
        self._json("PATCH", f"{API}/{fid}?fields=id", {"appProperties": props})

    def borrar(self, fid):
        """Solo para las peticiones (ficheros vacios de control creados por la APK)."""
        try:
            self._pedir("DELETE", f"{API}/{fid}")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise


# ======================================================================
# Boton "Musicon": video de YouTube -> MP3 -> Drive (musicon/Biblioteca/Artista/Album)
# y alta en el catalogo que lee la APK de Musicon (_sistema/catalogo_jlflashcon.json.gz)

EQUIPO = "jlflashcon"
RAIZ_DRIVE = "m\u00fasicon"
RUIDO = re.compile(r"\s*[\(\[](?![^\)\]]*\b(live|directo|en vivo|acoustic|ac[u\u00fa]stico|remix|unplugged)\b)"
                   r"[^\)\]]*\b(official|oficial|video|videoclip|v\u00eddeo|audio|lyrics?|letra|"
                   r"visualizer|remaster(ed|izado)?|hd|4k|mv)\b[^\)\]]*[\)\]]", re.I)
_cerrojo_catalogo = threading.Lock()

# ---------- misma cancion = un solo fichero en Drive (regla copiada de Musicon/duplicados.py)
MARGEN = 7                       # segundos de diferencia que aun se consideran la misma grabacion
_RUIDO_CLAVE = re.compile(r"[\(\[][^\)\]]*\b(official|oficial|video|videoclip|audio|lyrics?|letra|visualizer|"
                    r"remaster(ed|izado)?|hd|4k|mv|feat|ft|featuring)\b[^\)\]]*[\)\]]")
_OTRA_VERSION = re.compile(r"\b(live|directo|en vivo|unplugged|concert|concierto|acoustic|acustico|demos?|"
                           r"remix(es|ed)?|beeb|karaoke|instrumental)\b")
_SIN_ARTISTA = {"artistadesconocido", "variosartistas", "unknownartist", "variousartists", "desconocido", "unknown"}
_SIN_TITULO = re.compile(r"(track|pista|audiotrack|audio|untitled|sintitulo)?\d*")
_SIN_ALBUM = {"", "sueltas", "sinalbum", "unknownalbum", "albumdesconocido"}


def _llano(s):
    s = unicodedata.normalize("NFD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower().strip()


def compacto(s):
    return "".join(c for c in _llano(s) if c.isalpha() or c.isdecimal())


def clave_cancion(artista, titulo, album=""):
    """Clave de artista + titulo, o "" si no hay datos para saber si es la misma cancion.
    En un directo, remezcla, etc. entra tambien el album: es otra grabacion."""
    a, t = _llano(artista), _llano(titulo)
    a = re.split(r"\s+(?:feat|ft|featuring)\b\.?", a)[0].strip()
    if a and t.startswith(a + " - "):
        t = t[len(a) + 3:]
    notas = " ".join(re.findall(r"[\(\[][^\)\]]*[\)\]]|\s-\s.*$", t))
    otra = _OTRA_VERSION.search(_llano(album) + " " + notas)
    t = _RUIDO_CLAVE.sub("", t)
    t = re.sub(r"\s(?:feat\.|ft\.|feat|featuring)\s.*$", "", t)
    t = re.sub(r"\s*\(\d{1,2}\)\s*$", "", t)                      # copia: "tema (1)"
    t = re.sub(r"^\s*(?:\d{1,3}\s*[-._)]+\s*(?=\D)|0\d\s+)", "", t)  # "04 - tema", "04 tema"
    a = re.sub(r"^(?:the|los|las|el|la)\s+", "", a)
    a = re.sub(r"&|\+|\band\b|\by\b", "", a)
    a, t = compacto(a), compacto(t)
    if not a or not t or a in _SIN_ARTISTA or _SIN_TITULO.fullmatch(t):
        return ""
    version = "x" + compacto(album) if otra else ""
    return hashlib.sha1(f"{a}|{t}|{version}".encode("utf-8")).hexdigest()[:16]


def parecidas(seg1, seg2):
    return not seg1 or not seg2 or abs(seg1 - seg2) <= MARGEN


def _limpio(s):
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", s or "").strip(" .")[:100] or "Sin nombre"


def datos_tema(info):
    """(artista, titulo, album) a partir de los datos del video."""
    titulo, artista = info.get("track"), info.get("artist") or info.get("creator")
    if not (titulo and artista):
        limpio = RUIDO.sub("", info.get("title") or "").strip() or info.get("title") or "Sin titulo"
        partes = re.split(r"\s+[-\u2013\u2014|]\s+", limpio, maxsplit=1)
        if len(partes) == 2:
            artista, titulo = partes
        else:
            titulo = limpio
            canal = info.get("channel") or info.get("uploader") or ""
            artista = re.sub(r"\s*-\s*Topic$|\s*VEVO$|\s*Official$", "", canal, flags=re.I)
    if not re.search(r"&| and ", artista):              # "Earth, Wind & Fire" es un solo grupo
        artista = artista.split(",")[0]
    artista = artista.strip() or "Artista desconocido"
    return _limpio(artista), _limpio(titulo.strip().strip('"')), _limpio(info.get("album") or "Sueltas")


def _carpeta_parecida(drive, padre, nombre):
    """Usa la carpeta que ya exista aunque cambien mayusculas o tildes; si no, la crea."""
    hay = drive.listar(f"'{padre}' in parents and mimeType='{CARPETA}' and trashed=false")
    for f in hay:
        if _llano(f["name"]) == _llano(nombre):
            return f["id"], f["name"]
    for f in hay:                        # "Denmark Winter" vale para "Denmark + Winter", sin cambiar el nombre
        if clave_artista(nombre) and clave_artista(f["name"]) == clave_artista(nombre):
            return f["id"], nombre
    return drive.carpeta(padre, nombre), nombre


def clave_artista(a):
    """"Denmark + Winter", "Denmark Winter" y "Denmark & Winter" son el mismo artista."""
    a = re.split(r"\s+(?:feat|ft|featuring)\b\.?", _llano(a))[0].strip()
    a = re.sub(r"^(?:the|los|las|el|la)\s+", "", a)
    return compacto(re.sub(r"&|\+|\band\b|\by\b", "", a))


def ajustar_artista(drive, sistema, artista, titulo):
    """(artista, titulo) con el nombre que el artista ya tiene en Musicon, para que no salga suelto."""
    clave, veces, fusiones = clave_artista(artista), {}, {}
    for f in drive.listar(f"'{sistema}' in parents and trashed=false", "id,name"):
        n = f["name"]
        if n != "artistas.json" and not (n.startswith("catalogo_") and n != f"catalogo_{EQUIPO}.json.gz"):
            continue
        cuerpo = drive._pedir("GET", f"{API}/{f['id']}?alt=media")[2]
        if not cuerpo:
            continue
        if n == "artistas.json":
            fusiones = json.loads(cuerpo).get("fusiones", {})
        else:
            for t in json.loads(gzip.decompress(cuerpo)).get("temas", []):
                if clave and clave_artista(t[2]) == clave:
                    veces[t[2]] = veces.get(t[2], 0) + 1
    nombre = max(veces, key=veces.get) if veces else artista
    nombre = fusiones.get(_llano(nombre), nombre)           # los artistas fusionados desde la APK
    cola = re.search(r"\s+by\s+(.+)$", titulo, re.I)          # "Silver Bells by Denmark + Winter"
    if cola and clave_artista(cola.group(1)) == clave_artista(artista):
        titulo = titulo[:cola.start()].strip() or titulo
    return _limpio(nombre), titulo


def _anotar_en_catalogo(drive, sistema, fila):
    nombre = f"catalogo_{EQUIPO}.json.gz"
    with _cerrojo_catalogo:
        filas = []
        ya = drive.listar(f"'{sistema}' in parents and name='{nombre}' and trashed=false", "id")
        if ya:
            _, _, cuerpo = drive._pedir("GET", f"{API}/{ya[0]['id']}?alt=media")
            if cuerpo:
                filas = json.loads(gzip.decompress(cuerpo)).get("temas", [])
        filas = [f for f in filas if f[0] != fila[0]] + [fila]
        datos = json.dumps({"equipo": EQUIPO, "temas": filas}, ensure_ascii=False, separators=(",", ":"))
        drive.guardar(sistema, nombre, gzip.compress(datos.encode("utf-8")), "application/gzip")


def subir_a_musicon(vid, avisar=lambda texto, pct: None, ffmpeg_dir=None):
    """Sube el video `vid` como MP3 a Musicon. Devuelve el mensaje para mostrar."""
    import yt_dlp
    try:
        drive = Drive()
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"No puedo entrar en tu Drive: {e}") from e
    mid = f"yt-{vid}"
    avisar("Mirando el video...", 2)
    url = f"https://www.youtube.com/watch?v={vid}"
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True}) as y:
        info = y.extract_info(url, download=False)
    artista, titulo, album = datos_tema(info)
    base = drive.carpeta("root", RAIZ_DRIVE)
    sistema = drive.carpeta(base, "_sistema")
    artista, titulo = ajustar_artista(drive, sistema, artista, titulo)
    fila = [mid, titulo, artista, album, EQUIPO, 0, int(info.get("duration") or 0)]
    clave = clave_cancion(artista, titulo, album)
    ya = drive.buscar_tema(mid)
    if not ya:
        ya = drive.buscar_cancion(clave, fila[6])
        if ya:                                     # esta con otro tema: se apunta y no se sube
            drive.propiedades(ya, {"m_" + mid: "1"})
    if ya:
        _anotar_en_catalogo(drive, sistema, fila)
        return f"Ya estaba en M\u00fasicon: {artista} - {titulo}"

    with tempfile.TemporaryDirectory(prefix="jlflash_mus_") as tmp:
        def gancho(d):
            if d["status"] == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                if total:
                    p = d["downloaded_bytes"] * 100 // total
                    avisar(f"Bajando el audio... {p}%", 5 + p * 45 // 100)
            elif d["status"] == "finished":
                avisar("Convirtiendo a MP3...", 55)

        opciones = {"quiet": True, "no_warnings": True, "noplaylist": True, "format": "bestaudio/best",
                    "outtmpl": str(Path(tmp) / "audio.%(ext)s"), "progress_hooks": [gancho],
                    "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                                        "preferredquality": "192"}],
                    "postprocessor_args": {"extractaudio": ["-metadata", f"artist={artista}",
                                                            "-metadata", f"title={titulo}",
                                                            "-metadata", f"album={album}"]}}
        if ffmpeg_dir:
            opciones["ffmpeg_location"] = str(ffmpeg_dir)
        with yt_dlp.YoutubeDL(opciones) as y:
            y.download([url])
        mp3 = Path(tmp) / "audio.mp3"
        if not mp3.is_file():
            raise RuntimeError("No se ha creado el MP3")
        biblio = drive.carpeta(base, "Biblioteca")
        c_art, artista = _carpeta_parecida(drive, biblio, artista)
        c_alb, album = _carpeta_parecida(drive, c_art, album)
        fid = drive.subir(mp3, f"{titulo}.mp3", c_alb, {"app": "musicon", "mid": mid, "equipo": EQUIPO,
                                                       "cancion": clave, "seg": str(fila[6])}, "audio/mpeg", lambda n, t: avisar(f"Subiendo a Drive... {n * 100 // max(1, t)}%",
                                                            60 + n * 38 // max(1, t)))
    fila[2], fila[3] = artista, album
    try:
        _anotar_en_catalogo(drive, sistema, fila)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"Subido a Drive, pero no pude anotarlo en el catalogo ({fid}): {e}") from e
    avisar("Listo", 100)
    return f"En M\u00fasicon: {artista} / {album} / {titulo}"
