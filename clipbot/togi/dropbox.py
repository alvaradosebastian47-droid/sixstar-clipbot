"""Fuente Dropbox: el Dropbox oficial de material de TOGI (link público de la campaña de clipping).

Desde el VPS YouTube pide "confirma que no eres un bot", así que el material sale del Dropbox:
- Lista la carpeta compartida sin cuenta con el endpoint que usa la web de Dropbox
  (`list_shared_link_folder_entries`), recorriendo subcarpetas. La lista se guarda en caché 24 h.
- No hay heatmap: los "momentos" salen de la energía del audio (gritos, risas, golpes) en videos de hasta
  `scan_max_gb`; en los más grandes se toman puntos repartidos. El juez (Haiku) decide si vale.
- Se baja solo el trozo que hace falta (ffmpeg con -ss sobre el link dl=1; Dropbox acepta rangos).
"""
import json
import os
import subprocess
import time
from urllib.parse import unquote, urlsplit

import numpy as np
import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
VIDEO_EXT = (".mp4", ".mov", ".webm", ".ts", ".mkv", ".m4v")


def _parse_link(url):
    """https://www.dropbox.com/scl/fo/<link_key>/<hash>[/<ruta>]?rlkey=... -> (link_key, hash, sub_path, rlkey)."""
    u = urlsplit(url)
    parts = u.path.strip("/").split("/")  # scl, fo, link_key, hash, *ruta
    q = dict(p.split("=", 1) for p in u.query.split("&") if "=" in p)
    sub = "/" + unquote("/".join(parts[4:])) if len(parts) > 4 else ""
    return parts[2], parts[3], sub, q.get("rlkey", "")


def dl_url(href):
    """Link de descarga directa. Ojo: a ffmpeg se le pasa ESTE link (www.dropbox.com dl=1); la URL de
    dl.dropboxusercontent.com a la que redirige sirve una sola vez."""
    if href.startswith("/"):
        href = "https://www.dropbox.com" + href
    href = href.replace("dl=0", "dl=1")
    return href if "dl=1" in href else href + ("&" if "?" in href else "?") + "dl=1"


def _list_folder(s, root, t, link_key, secure_hash, sub_path, rlkey):
    out, voucher = [], None
    while True:
        data = {"is_xhr": "true", "t": t, "link_key": link_key, "link_type": "s", "secure_hash": secure_hash,
                "sub_path": sub_path, "rlkey": rlkey}
        if voucher:
            data["voucher"] = voucher
        r = s.post("https://www.dropbox.com/list_shared_link_folder_entries", data=data, timeout=60,
                   headers={"Referer": root, "X-Requested-With": "XMLHttpRequest"})
        r.raise_for_status()
        j = r.json()
        out += j.get("entries") or []
        voucher = j.get("next_request_voucher")
        if not j.get("has_more_entries") or not voucher:
            return out


def list_all(root):
    """Todos los archivos de la carpeta (recursivo): [{path, bytes, href, ts}]."""
    s = requests.Session()
    s.headers["User-Agent"] = UA
    s.get(root, timeout=60).raise_for_status()
    t = s.cookies.get("t")
    if not t:
        raise RuntimeError("dropbox: no llegó la cookie 't'")
    link_key, h, sub, rlkey = _parse_link(root)
    files, todo, seen = [], [(h, sub)], set()
    while todo:
        h, sub = todo.pop()
        if (h, sub) in seen:
            continue
        seen.add((h, sub))
        for e in _list_folder(s, root, t, link_key, h, sub, rlkey):
            href = e.get("href") or ""
            if e.get("is_dir"):
                _, h2, sub2, _ = _parse_link(href if href.startswith("http") else "https://www.dropbox.com" + href)
                todo.append((h2, sub2))
            else:
                files.append({"path": (sub.rstrip("/") + "/" + e["filename"]).lstrip("/"),
                              "bytes": int(e.get("bytes") or 0), "href": href, "ts": e.get("ts") or 0})
        time.sleep(0.3)
    return files


def catalog(cfg, workdir):
    """Lista en caché (se refresca cada `refresh_hours`)."""
    dc = cfg["dropbox_source"]
    path = os.path.join(workdir, "dropbox_files.json")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < dc.get("refresh_hours", 24) * 3600:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    files = list_all(dc["url"])
    os.makedirs(workdir, exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(files, f)
    os.replace(path + ".tmp", path)
    return files


def probe(href):
    r = subprocess.run(["ffprobe", "-v", "error", "-user_agent", UA, "-show_entries", "format=duration",
                        "-of", "json", dl_url(href)], capture_output=True, text=True, timeout=180)
    try:
        return float(json.loads(r.stdout)["format"]["duration"])
    except Exception:
        raise RuntimeError(f"ffprobe dropbox: {r.stderr.strip()[-200:]}")


def audio_heatmap(href, duration, points=100):
    """Heatmap estilo YouTube (100 puntos, 0-1) a partir de la energía del audio. Lee el archivo entero
    por la red (solo se usa en videos chicos)."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-user_agent", UA, "-i", dl_url(href), "-vn", "-ac", "1",
                          "-ar", "2000", "-f", "s16le", "-"], capture_output=True, timeout=1800).stdout
    a = np.frombuffer(raw, np.int16).astype(np.float32)
    if len(a) < 2000 * 60:
        raise RuntimeError("audio muy corto o no se pudo leer")
    step = duration / points
    seg = max(1, int(len(a) / points))
    rms = np.array([np.sqrt(np.mean(a[i * seg:(i + 1) * seg] ** 2) + 1e-9) for i in range(points)])
    # lo que importa es lo que sobresale de su entorno (un grito en una charla tranquila), no el volumen general
    base = np.convolve(rms, np.ones(9) / 9, "same")
    x = rms / (base + 1e-9)
    x = (x - x.min()) / (x.max() - x.min() + 1e-9)
    return [{"start_time": i * step, "end_time": (i + 1) * step, "value": float(v)} for i, v in enumerate(x)]


def spread_heatmap(duration, points=100):
    """Sin señal: valores al azar (fijos por video) para que los puntos caigan repartidos; el juez decide."""
    step = duration / points
    v = np.random.default_rng(int(duration)).uniform(0.3, 0.7, points)
    return [{"start_time": i * step, "end_time": (i + 1) * step, "value": float(x)} for i, x in enumerate(v)]


def download_section(href, a, b, out, max_side=1440):
    """Baja [a, b] s del archivo con cortes exactos. Se reescala para que el lado corto quede en <= max_side
    (el edit sale a 1440x1440: más no suma y un 4K AV1 tarda mucho en la CPU del VPS)."""
    vf = (f"scale='if(gt(iw,ih),-2,min(iw,{max_side}))':'if(gt(iw,ih),min(ih,{max_side}),-2)'")
    cmd = ["ffmpeg", "-v", "error", "-y", "-user_agent", UA, "-ss", f"{a:.2f}", "-i", dl_url(href),
           "-t", f"{b - a:.2f}", "-map", "0:v:0", "-map", "0:a:0?", "-vf", vf,
           "-c:v", "libx264", "-crf", "12", "-preset", "veryfast", "-c:a", "aac", "-b:a", "256k", out]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if r.returncode or not os.path.exists(out) or os.path.getsize(out) < 10000:
        raise RuntimeError(f"dropbox sección: {r.stderr.strip()[-300:]}")
    return out
