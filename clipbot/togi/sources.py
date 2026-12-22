"""Fuentes de momentos de TOGI.

- YouTube (TOGI @ShaneStoffer y TOGIEXTRAS): el heatmap de "momentos más repetidos" que trae `yt-dlp -j`
  (100 puntos por video). Cada pico es un candidato. Primero videos nuevos, luego el catálogo viejo
  ordenado por vistas (hay meses de material de 1-6 M de vistas).
- Kick (`togi`): clips más vistos del día y picos de chat del stream en vivo. TOGI en Kick solo transmite
  "Slots & Casino", así que todo lo de Kick se marca como casino (solo va a YouTube).

Todos los candidatos tienen la misma forma:
{"kind", "key", "platform", "score", "context", "moment_ts", ...datos para bajar el video}
"""
import json
import os
import subprocess
import time

from datetime import datetime, timezone

from .. import kick
from . import dropbox as DBX


def _ytdlp(cfg):
    """Argumentos comunes de yt-dlp (cookies: YouTube suele pedir "confirma que no eres un bot" a IPs de VPS)."""
    yc = cfg.get("youtube_source") or {}
    a = ["yt-dlp", "--no-warnings", "--ignore-config"]
    if yc.get("cookies") and os.path.exists(yc["cookies"]):
        a += ["--cookies", yc["cookies"]]
    return a


def list_videos(cfg, channel_url, n):
    """Últimos `n` videos largos del canal: [{id, title, views, duration}] (sin bajar nada)."""
    r = subprocess.run(_ytdlp(cfg) + ["--flat-playlist", "-J", "--playlist-end", str(n), channel_url.rstrip("/") + "/videos"],
                       capture_output=True, text=True, timeout=300)
    if r.returncode:
        raise RuntimeError(f"yt-dlp {channel_url}: {r.stderr.strip()[-300:]}")
    out = []
    for e in (json.loads(r.stdout).get("entries") or []):
        if e.get("id"):
            out.append({"id": e["id"], "title": e.get("title") or "", "views": int(e.get("view_count") or 0),
                        "duration": e.get("duration") or 0})
    return out


def video_info(cfg, vid):
    """Metadatos completos del video (incluye `heatmap` y `timestamp`)."""
    r = subprocess.run(_ytdlp(cfg) + ["-j", "--skip-download", f"https://www.youtube.com/watch?v={vid}"],
                       capture_output=True, text=True, timeout=300)
    if r.returncode:
        raise RuntimeError(f"yt-dlp {vid}: {r.stderr.strip()[-300:]}")
    return json.loads(r.stdout)


def heatmap_peaks(info, top=4, min_gap=150, min_value=0.35):
    """Picos del heatmap: [(segundo_del_pico, valor_0_1)], ordenados por valor.

    - Se ignora el primer 3 % del video (la intro siempre se repite) y los últimos 30 s (outro).
    - Un pico es un máximo local; entre dos picos hay al menos `min_gap` segundos.
    """
    hm = info.get("heatmap") or []
    dur = info.get("duration") or (hm[-1]["end_time"] if hm else 0)
    if len(hm) < 10 or not dur:
        return []
    pts = [((h["start_time"] + h["end_time"]) / 2, float(h["value"])) for h in hm]
    lo, hi = max(60.0, dur * 0.03), dur - 30
    cand = [(t, v) for i, (t, v) in enumerate(pts)
            if lo <= t <= hi and v >= min_value
            and v >= pts[max(0, i - 1)][1] and v >= pts[min(len(pts) - 1, i + 1)][1]]
    cand.sort(key=lambda x: -x[1])
    out = []
    for t, v in cand:
        if all(abs(t - u) >= min_gap for u, _ in out):
            out.append((t, v))
        if len(out) >= top:
            break
    return out


def youtube_candidates(cfg, db_used):
    """Candidatos de los canales de YouTube de TOGI. `db_used(key)` -> True si ya se usó."""
    yc = cfg["youtube_source"]
    out = []
    for ch in yc["channels"]:
        try:
            vids = list_videos(cfg, ch["url"], yc.get("scan_videos", 40))
        except Exception as e:
            print("youtube:", e, flush=True)
            continue
        for rank, v in enumerate(vids):
            if (v["duration"] or 0) < 300:  # sin Shorts ni trailers
                continue
            # solo se piden metadatos (heatmap) de los videos que aún tienen picos sin usar
            if db_used(f"ytdone:{v['id']}"):
                continue
            out.append({"channel": ch["name"], "credit": ch["url"], "rank": rank, **v})
    # nuevos primero (los 3 más recientes de cada canal), luego catálogo por vistas
    new = [v for v in out if v["rank"] < yc.get("new_videos", 3)]
    old = sorted([v for v in out if v["rank"] >= yc.get("new_videos", 3)], key=lambda v: -v["views"])
    cands = []
    for v in (new + old)[:yc.get("videos_per_run", 3)]:
        try:
            info = video_info(cfg, v["id"])
        except Exception as e:
            print("youtube:", e, flush=True)
            continue
        peaks = heatmap_peaks(info, top=yc.get("peaks_per_video", 4))
        free = [(t, val) for t, val in peaks if not db_used(f"yt:{v['id']}:{int(t // 60)}")]
        if not free:
            cands.append({"kind": "ytdone", "key": f"ytdone:{v['id']}"})  # el bot lo marca y no lo vuelve a pedir
            continue
        up = info.get("timestamp") or 0
        for t, val in free:
            boost = 2.0 if v["rank"] < yc.get("new_videos", 3) else 1.0
            cands.append({
                "kind": "heatmap", "key": f"yt:{v['id']}:{int(t // 60)}", "platform": "youtube",
                "video_id": v["id"], "video_title": info.get("title") or v["title"], "peak": t,
                "heatmap": info.get("heatmap") or [],
                "duration": info.get("duration"), "channel": v["channel"], "credit": v["credit"],
                "moment_ts": up + t if up else None,
                "score": val * boost * (1 + min(info.get("view_count") or 0, 6_000_000) / 6_000_000),
                "context": f"Video de YouTube '{info.get('title')}' ({v['channel']}, "
                           f"{(info.get('view_count') or 0):,} vistas). Momento más repetido del video "
                           f"(heatmap {val:.2f}) en {int(t // 60)}:{int(t % 60):02d}."})
    return cands


def download_section(cfg, vid, a, b, out):
    """Baja SOLO [a, b] segundos del video a la MÁXIMA calidad (hasta 2160p, más fps y más bitrate primero),
    con cortes exactos. El recorte 1:1/9:16 de una fuente 4K queda mucho más nítido que de 1080p."""
    if vid.startswith(("http", "/scl/")):  # archivo del Dropbox de TOGI
        return DBX.download_section(vid, a, b, out, (cfg.get("dropbox_source") or {}).get("max_side", 1440))
    cmd = _ytdlp(cfg) + ["-f", "bv*+ba/b", "-S", "res:2160,fps,vbr,abr", "--merge-output-format", "mkv", "--download-sections", f"*{a:.1f}-{b:.1f}",
                         "--force-keyframes-at-cuts",
                         # al cortar en cuadros exactos yt-dlp recodifica con ffmpeg; sin esto usa crf 23 por defecto
                         # (4K quedaba a ~6 Mb/s, la mitad del original). crf 12 = casi sin pérdida
                         "--downloader-args", "ffmpeg_o:-c:v libx264 -crf 12 -preset veryfast -c:a copy",
                         "-o", out, "--force-overwrites",
                         f"https://www.youtube.com/watch?v={vid}"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1200)
    if r.returncode or not os.path.exists(out):
        raise RuntimeError(f"yt-dlp sección {vid}: {r.stderr.strip()[-300:]}")
    return out


# ---------------------------------------------------------------- Dropbox
def _dbx_heat(cfg, f, cache_dir):
    """Heatmap (de audio o repartido) de un archivo del Dropbox, en caché: leer el audio baja el archivo entero."""
    dc = cfg["dropbox_source"]
    import hashlib
    hp = os.path.join(cache_dir, hashlib.sha1(f["path"].encode()).hexdigest()[:16] + ".json")
    if os.path.exists(hp):
        with open(hp, encoding="utf-8") as fh:
            return json.load(fh)
    dur = DBX.probe(f["href"])
    hm, how = None, "spread"
    if f["bytes"] <= dc.get("scan_max_gb", 3) * 1e9:
        try:
            hm, how = DBX.audio_heatmap(f["href"], dur), "audio"
        except Exception as e:
            print("dropbox audio:", f["path"], e, flush=True)
    info = {"duration": dur, "heatmap": hm or DBX.spread_heatmap(dur), "how": how}
    with open(hp, "w", encoding="utf-8") as fh:
        json.dump(info, fh)
    return info


def dropbox_candidates(cfg, db_used):
    """Candidatos del Dropbox de TOGI: momentos con más energía de audio de sus videos (nuevos primero)."""
    dc = cfg.get("dropbox_source") or {}
    if not dc.get("enabled"):
        return []
    cache_dir = os.path.join(cfg["workdir"], "dropbox")
    os.makedirs(cache_dir, exist_ok=True)
    try:
        files = DBX.catalog(cfg, cache_dir)
    except Exception as e:
        print("dropbox lista:", e, flush=True)
        return []
    inc = [x.strip("/") + "/" for x in dc.get("folders", ["YouTube Videos", "Featuring TOGI"])]
    exc = [x.strip("/") + "/" for x in dc.get("exclude", [])]
    vids = [f for f in files if f["path"].lower().endswith(DBX.VIDEO_EXT)
            and any(f["path"].startswith(x) for x in inc) and not any(f["path"].startswith(x) for x in exc)
            and dc.get("min_mb", 50) * 1e6 <= f["bytes"] <= dc.get("max_gb", 40) * 1e9
            and not db_used(f"dbxdone:{f['path']}")]
    vids.sort(key=lambda f: -f["ts"])
    n_new = dc.get("new_videos", 5)
    new, old = vids[:n_new], vids[n_new:]
    # el catálogo viejo rota en orden fijo por día (no siempre los mismos)
    if old:
        k = int(time.time() // 86400) % len(old)
        old = old[k:] + old[:k]
    cands = []
    for rank, f in enumerate((new + old)[:dc.get("videos_per_run", 2)]):
        try:
            info = _dbx_heat(cfg, f, cache_dir)
        except Exception as e:
            print("dropbox:", f["path"], e, flush=True)
            cands.append({"kind": "ytdone", "key": f"dbxdone:{f['path']}"})  # no se puede leer: no insistir
            continue
        peaks = heatmap_peaks(info, top=dc.get("peaks_per_video", 4), min_value=0.2)
        free = [(t, val) for t, val in peaks if not db_used(f"dbx:{f['path']}:{int(t // 60)}")]
        if not free:
            cands.append({"kind": "ytdone", "key": f"dbxdone:{f['path']}"})
            continue
        name = os.path.splitext(os.path.basename(f["path"]))[0]
        folder = os.path.dirname(f["path"])
        for t, val in free:
            boost = 2.0 if f in new else 1.0
            cands.append({
                "kind": "heatmap", "key": f"dbx:{f['path']}:{int(t // 60)}", "platform": "dropbox",
                "video_id": f["href"], "video_title": name, "peak": t, "heatmap": info["heatmap"],
                "duration": info["duration"], "channel": "TOGI", "credit": "https://www.youtube.com/@ShaneStoffer",
                "moment_ts": f["ts"] + t if f["ts"] else None, "score": (0.3 + val) * boost,
                "context": f"Video de TOGI '{name}' (carpeta '{folder}' del Dropbox oficial). Momento en "
                           f"{int(t // 60)}:{int(t % 60):02d}" + (" donde el audio sube mucho (gritos, risas o golpe)."
                           if info["how"] == "audio" else " (punto al azar del video: juzga solo por lo que se dice).")})
    return cands


# ---------------------------------------------------------------- Kick
def kick_candidates(cfg, db_used):
    kc = cfg.get("kick_source") or {}
    slug = kc.get("channel")
    if not kc.get("enabled") or not slug:
        return []
    out = []
    now = datetime.now(timezone.utc)
    # A) clips más vistos del día (cualquier categoría)
    try:
        lst = (kick.get(f"/api/v2/channels/{slug}/clips?sort=view&time=day") or {}).get("clips") or []
    except Exception as e:
        print("kick clips:", e, flush=True)
        lst = []
    for c in lst:
        url = c.get("clip_url") or c.get("video_url")
        views = int(c.get("views") or c.get("view_count") or 0)
        key = f"kclip:{c['id']}"
        if not url or views < kc.get("min_clip_views", 150) or db_used(key):
            continue
        created = kick._ts(c["created_at"])
        age = (now - created).total_seconds() / 3600
        out.append({"kind": "kclip", "key": key, "platform": "kick", "clip_url": url, "casino": True,
                    "moment_ts": created.timestamp(), "score": views / max(age, 0.25) / 400,
                    "credit": f"https://kick.com/{slug}",
                    "context": f"Clip de Kick '{c.get('title') or ''}' con {views} vistas en {age:.1f} h "
                               f"(categoría {(c.get('category') or {}).get('name', '?')})."})
    # B) picos de chat del stream en vivo
    try:
        vod, peaks = kick.chat_peaks(slug, 30, 15, kc.get("chat_peak_min_x", 3.0))
    except Exception as e:
        print("kick chat:", e, flush=True)
        peaks = []
    for p in peaks or []:
        key = f"kvod:{p['vod']}:{p['t'] // 45}"
        if db_used(key):
            continue
        t0 = kick._ts(p["vod_created"]).timestamp()
        out.append({"kind": "kpeak", "key": key, "platform": "kick", "peak_data": p, "casino": True,
                    "moment_ts": t0 + p["t"], "score": p["x"], "credit": f"https://kick.com/{slug}",
                    "context": f"Pico de chat x{p['x']} hace {p['min_ago']} min en el stream de Kick. "
                               f"Chat: {' | '.join(p['msgs'][:6])}"})
    return out


def fetch(cfg, cand, wd):
    """Baja el material del candidato. Devuelve (archivo, segundo_del_pico_dentro_del_archivo)."""
    os.makedirs(wd, exist_ok=True)
    src = os.path.join(wd, "src.mkv" if cand["kind"] == "heatmap" else "src.mp4")
    if cand["kind"] == "heatmap":
        pre, post = cfg["clip"].get("fetch_before", 45), cfg["clip"].get("fetch_after", 25)
        a = max(0.0, cand["peak"] - pre)
        b = min(cand["duration"] or cand["peak"] + post, cand["peak"] + post)
        download_section(cfg, cand["video_id"], a, b, src)
        return src, cand["peak"] - a
    if cand["kind"] == "kclip":
        from .. import media
        kick.download_clip(cand["clip_url"], src)
        return src, media.loudest_moment(src)
    p = cand["peak_data"]
    a, b = max(0, p["t"] - 40), p["t"] + 12
    kick.vodcut(p["source"], a, b, src)
    return src, p["t"] - a


