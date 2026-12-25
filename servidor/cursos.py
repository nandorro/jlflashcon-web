"""Buscador de cursos de jlflashcon: un curso es una SERIE (lista de reproduccion) de YouTube.

buscar_series("python") -> lista de series ordenadas de la mas moderna a la mas antigua, cada una con
    {"id", "title", "channel", "count", "date" ("2026-02-09" o ""), "url"}
La fecha es la de la ultima actualizacion de la serie (la unica que da YouTube para una lista).
"""
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

import yt_dlp

FLAT = {"extract_flat": "in_playlist", "quiet": True, "no_warnings": True, "skip_download": True}
ORDENES = ("reciente", "antiguo", "videos", "az")
NOMBRES_ORDEN = {"reciente": "Más reciente primero", "antiguo": "Más antiguo primero",
                 "videos": "Más vídeos primero", "az": "Título A-Z"}


def _llano(s):
    s = unicodedata.normalize("NFD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).casefold()


def fecha(yyyymmdd):
    m = re.match(r"^(\d{4})(\d{2})(\d{2})$", yyyymmdd or "")
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""


def consulta(tema):
    """«python» -> «curso python»; si ya dice curso/tutorial se deja tal cual."""
    t = tema.strip()
    return t if re.search(r"\b(curso|cursos|tutorial|course)\b", _llano(t)) else f"curso {t}"


def _detalle(entrada):
    """Pide a YouTube el numero de videos y la fecha de una serie."""
    url = f"https://www.youtube.com/playlist?list={entrada['id']}"
    try:
        with yt_dlp.YoutubeDL({**FLAT, "playlistend": 1}) as y:
            d = y.extract_info(url, download=False)
    except Exception:  # noqa: BLE001
        return None
    return {"id": entrada["id"], "title": d.get("title") or entrada.get("title") or entrada["id"],
            "channel": d.get("channel") or d.get("uploader") or entrada.get("channel") or "",
            "count": int(d.get("playlist_count") or 0), "date": fecha(d.get("modified_date")), "url": url}


def ordenar(series, orden="reciente"):
    if orden == "antiguo":
        return sorted(series, key=lambda s: (s["date"] == "", s["date"]))
    if orden == "videos":
        return sorted(series, key=lambda s: -s["count"])
    if orden == "az":
        return sorted(series, key=lambda s: _llano(s["title"]))
    # reciente: fechas de mayor a menor y, al final, las series sin fecha
    return sorted([s for s in series if s["date"]], key=lambda s: s["date"], reverse=True) + [s for s in series if not s["date"]]


def buscar_series(tema, n=30, minimo=2, orden="reciente", avisar=lambda t: None):
    avisar(f"Buscando cursos de «{tema}»…")
    url = f"https://www.youtube.com/results?search_query={quote(consulta(tema))}&sp=EgIQAw%3D%3D"  # solo listas
    with yt_dlp.YoutubeDL({**FLAT, "playlistend": max(10, n * 2)}) as y:
        info = y.extract_info(url, download=False)
    entradas, vistos = [], set()
    for e in info.get("entries") or []:
        i = (e or {}).get("id") or ""
        if re.match(r"^PL[\w-]{10,}$", i) and i not in vistos:
            vistos.add(i)
            entradas.append(e)
    entradas = entradas[: max(10, n * 2)]
    avisar(f"{len(entradas)} series encontradas; mirando fechas y vídeos…")
    with ThreadPoolExecutor(8) as pool:
        series = [d for d in pool.map(_detalle, entradas) if d and d["count"] >= minimo]
    return ordenar(series, orden)[:n]


def videos_de_serie(serie_id):
    """[(id, titulo, segundos)] de la serie, en su orden."""
    with yt_dlp.YoutubeDL(FLAT) as y:
        info = y.extract_info(f"https://www.youtube.com/playlist?list={serie_id}", download=False)
    res = []
    for e in info.get("entries") or []:
        i = (e or {}).get("id") or ""
        t = e.get("title") or i
        if re.match(r"^[\w-]{11}$", i) and not t.startswith(("[Private", "[Deleted", "[Unavailable")):
            res.append((i, t, int(e.get("duration") or 0)))
    return info.get("title") or "serie", res


def nombre_seguro(s):
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", s or "").strip(" .")[:80] or "Serie"
