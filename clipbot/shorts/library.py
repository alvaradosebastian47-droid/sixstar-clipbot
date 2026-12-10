"""Biblioteca de tomas verticales 1080x1920 a 60 fps para los Shorts de tips.

- Tomas de los tráilers oficiales (kit): etiquetadas una sola vez.
- Gameplay real de GTA 6 sacado de las grabaciones en vivo del bot: se recorta SOLO la pantalla
  del juego (lejos de la cámara del streamer), Claude revisa que no tenga chat/alertas/menús y la etiqueta.
"""
import base64
import glob
import json
import os
import random
import re
import sqlite3
import subprocess
import time

import anthropic

from .. import media
from ..db import DB, open_db

KIT = os.environ.get("SHORTS_KIT", "/opt/shorts_kit/kit")
LIB = os.environ.get("SHORTS_LIB", "/opt/clipbot/shorts_lib")
MAX_GAMEPLAY = 700

TAGS = ["money", "bank", "robbery", "store", "atm", "cars", "supercar", "driving", "motorcycle", "boat", "plane",
        "helicopter", "police", "chase", "wanted", "shooting", "weapons", "explosion", "crash", "city", "beach",
        "night", "nature", "swamp", "animals", "water", "character", "jason", "lucia", "interior", "house",
        "nightlife", "club", "phone", "map", "mission", "clothes", "gym", "food", "action", "calm", "scenic"]
# tomas del kit que no sirven (negras, con texto quemado o títulos)
BAD_TRAILER = {"s000", "s020", "s021", "s046", "s051", "s069", "s073", "s074", "s075"}


def conn():
    return open_db("""create table if not exists footage(id text primary key, path text, source text, tags text,
                 dur real, ts real, uses integer default 0, last_used real default 0)""")


def _probe_dur(p):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def _frames_b64(path, times, width=360):
    out = []
    for t in times:
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", path, "-frames:v", "1",
                            "-vf", f"scale={width}:-2", "-q:v", "5", "-f", "image2", "-vcodec", "mjpeg", "-"],
                           capture_output=True)
        if r.stdout:
            out.append(base64.b64encode(r.stdout).decode())
    return out


def _vision(cfg, imgs, gameplay=True):
    """Claude mira los cuadros: ¿sirve como toma limpia de GTA 6? y etiquetas del vocabulario."""
    client = anthropic.Anthropic(api_key=cfg["keys"]["anthropic_api_key"])
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b}} for b in imgs]
    rule = ("Es un recorte vertical de un stream de GTA 6. Debe ser gameplay limpio: SIN cámara/cara del "
            "streamer, SIN chat, alertas, donaciones, logos o textos del stream, SIN menús, pantallas de carga, "
            "mapa del menú, pausa o negro. SIN desnudos, ropa interior/strip club, contenido sexual ni gore "
            "(YouTube lo castiga). SIN subtítulos de diálogo ni instrucciones del juego en pantalla "
            "(ej. 'Get in a vehicle'). El HUD normal del juego (minimapa, dinero) se permite."
            if gameplay else "Es una toma de un tráiler oficial de GTA 6 (o GTA 5 si se ve más vieja).")
    content.append({"type": "text", "text": (
        f"{rule}\nResponde SOLO JSON: {{\"clean\": true|false, \"why\": \"...\", \"tags\": [...]}}. "
        f"tags: 2 a 6 etiquetas SOLO de esta lista, las que se VEN claramente: {', '.join(TAGS)}.")})
    msg = client.messages.create(model=cfg.get("shorts", {}).get("vision_model", "claude-opus-5-5"),
                                 max_tokens=1500, output_config={"effort": "low"},
                                 messages=[{"role": "user", "content": content}])
    txt = "".join(b.text for b in msg.content if b.type == "text")
    m = re.search(r"\{.*\}", txt, re.S)
    try:
        j = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        j = {}
    return bool(j.get("clean")), [t for t in j.get("tags", []) if t in TAGS], j.get("why", "")


def index_trailer(cfg):
    """Etiqueta (una vez) las tomas de tráiler del kit."""
    with conn() as c:
        have = {r[0] for r in c.execute("select id from footage where source in ('trailer','gta5')")}
    for p in sorted(glob.glob(os.path.join(KIT, "shots60", "s*.mp4"))):
        sid = os.path.basename(p)[:-4]
        if sid in have or sid in BAD_TRAILER:
            continue
        dur = _probe_dur(p)
        gta5 = int(sid[1:]) >= 76
        _, tags, _ = _vision(cfg, _frames_b64(p, [dur * 0.3, dur * 0.7]), gameplay=False)
        with conn() as c:
            c.execute("insert or replace into footage values(?,?,?,?,?,?,0,0)",
                      (sid, p, "gta5" if gta5 else "trailer", json.dumps(tags + (["gta5"] if gta5 else [])),
                       dur, time.time()))
        print("tráiler", sid, tags)


def _crop_x(cam, W=1920, H=1080):
    """X del recorte 9:16 (608x1080) lo más lejos posible de la cámara del streamer."""
    cw = int(H * 9 / 16) // 2 * 2
    opts = [(W - cw) // 2, int(W * 0.08), W - cw - int(W * 0.08)]
    if not cam:
        return opts[0], cw
    x0, y0, w0, h0 = cam
    ok = [x for x in opts if x + cw <= x0 - 10 or x >= x0 + w0 + 10]
    return (ok[0], cw) if ok else (None, cw)


def capture_gameplay(cfg, workdir, max_new=2):
    """Saca hasta `max_new` tomas limpias de las grabaciones en vivo (una por stream y cada 10 min)."""
    os.makedirs(os.path.join(LIB, "gameplay"), exist_ok=True)
    made = 0
    dirs = [d for d in glob.glob(os.path.join(workdir, "live", "*")) if os.path.isdir(d)]
    random.shuffle(dirs)
    for d in dirs:
        if made >= max_new:
            break
        key = os.path.basename(d)
        with conn() as c:
            last = c.execute("select max(ts) from footage where id like ?", (f"g-{key}-%",)).fetchone()[0] or 0
        if time.time() - last < 600:
            continue
        segs = sorted(glob.glob(d + "/*.ts"))
        segs = [s for s in segs if time.time() - os.path.getmtime(s) > 15][-3:]  # segmentos ya cerrados
        if not segs:
            continue
        seg = random.choice(segs)
        try:
            info = media.probe(seg)
            if info["w"] < 1280:
                continue
            cam = media.find_facecam(seg, info, samples=6)
            x, cw = _crop_x(cam, info["w"], info["h"])
            if x is None:
                continue
            out = os.path.join(LIB, "gameplay", f"g-{key}-{int(time.time())}.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "1", "-i", seg, "-t", "6", "-an",
                            "-vf", f"crop={cw}:{info['h']}:{x}:0,scale=1080:1920:flags=lanczos,fps=60,setsar=1",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", out], check=True, timeout=300)
            clean, tags, why = _vision(cfg, _frames_b64(out, [0.5, 2.5, 4.8]))
            if not clean or not tags:
                os.remove(out)
                print("toma descartada", key, why[:80])
                continue
            with conn() as c:
                c.execute("insert into footage values(?,?,?,?,?,?,0,0)",
                          (os.path.basename(out)[:-4], out, "gameplay", json.dumps(tags), _probe_dur(out), time.time()))
            made += 1
            print("toma nueva", key, tags)
        except Exception as e:
            print("captura falló", key, str(e)[:120])
    prune()
    return made


def _box_x_y(cam, W, H, bw, bh):
    """Esquina/centro donde cabe un recuadro bw x bh sin tocar la cámara del streamer (o None)."""
    m = 12
    opts = [((W - bw) // 2, (H - bh) // 2), (W - bw, 0), (0, 0), (W - bw, H - bh), (0, H - bh)]
    if not cam:
        return opts[0]
    x0, y0, w0, h0 = cam
    for x, y in opts:
        if x + bw <= x0 - m or x >= x0 + w0 + m or y + bh <= y0 - m or y >= y0 + h0 + m:
            return x, y
    return None


def capture_gameplay_h(cfg, workdir, max_new=1):
    """Tomas HORIZONTALES 1920x1080 (para los videos largos): un 72 % del cuadro lejos de la cámara."""
    os.makedirs(os.path.join(LIB, "gameplay_h"), exist_ok=True)
    made = 0
    dirs = [d for d in glob.glob(os.path.join(workdir, "live", "*")) if os.path.isdir(d)]
    random.shuffle(dirs)
    for d in dirs:
        if made >= max_new:
            break
        key = os.path.basename(d)
        with conn() as c:
            last = c.execute("select max(ts) from footage where id like ?", (f"h-{key}-%",)).fetchone()[0] or 0
        if time.time() - last < 600:
            continue
        segs = [s for s in sorted(glob.glob(d + "/*.ts")) if time.time() - os.path.getmtime(s) > 15][-3:]
        if not segs:
            continue
        seg = random.choice(segs)
        try:
            info = media.probe(seg)
            if info["w"] < 1280:
                continue
            W, H = info["w"], info["h"]
            bw, bh = int(W * 0.72) // 2 * 2, int(H * 0.72) // 2 * 2
            cam = media.find_facecam(seg, info, samples=6)
            xy = _box_x_y(cam, W, H, bw, bh)
            if xy is None:
                continue
            out = os.path.join(LIB, "gameplay_h", f"h-{key}-{int(time.time())}.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "0.5", "-i", seg, "-t", "8", "-an",
                            "-vf", f"crop={bw}:{bh}:{xy[0]}:{xy[1]},scale=1920:1080:flags=lanczos,fps=30,setsar=1",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", out], check=True, timeout=300)
            clean, tags, why = _vision(cfg, _frames_b64(out, [0.5, 3.5, 7.0], width=480))
            if not clean or not tags:
                os.remove(out)
                print("toma H descartada", key, why[:80])
                continue
            with conn() as c:
                c.execute("insert into footage values(?,?,?,?,?,?,0,0)",
                          (os.path.basename(out)[:-4], out, "gameplay_h", json.dumps(tags), _probe_dur(out), time.time()))
            made += 1
            print("toma H nueva", key, tags)
        except Exception as e:
            print("captura H falló", key, str(e)[:120])
    prune()
    return made


def prune():
    """Mantiene la biblioteca de gameplay en un tamaño razonable (borra lo más viejo)."""
    with conn() as c:
        for src, cap in (("gameplay", MAX_GAMEPLAY), ("gameplay_h", MAX_GAMEPLAY)):
            rows = c.execute("select id, path from footage where source=? order by ts desc", (src,)).fetchall()
            for fid, p in rows[cap:]:
                try:
                    os.remove(p)
                except OSError:
                    pass
                c.execute("delete from footage where id=?", (fid,))


def pick(tags, n, exclude=(), gta5=False, horizontal=False):
    """`n` tomas que mejor ilustran `tags` (prefiere gameplay real y lo menos usado).
    horizontal=True: solo tomas 16:9 (videos largos); si no, solo verticales (Shorts)."""
    want = set(tags)
    with conn() as c:
        rows = c.execute("select id, path, source, tags, dur, uses, last_used from footage").fetchall()
    scored = []
    for fid, p, src, tg, dur, uses, last in rows:
        if fid in exclude or not os.path.exists(p) or dur < 1.0:
            continue
        if horizontal != (src == "gameplay_h"):
            continue
        if not horizontal and gta5 != (src == "gta5"):
            continue
        tg = set(json.loads(tg))
        s = 3 * len(want & tg) + (1.5 if src.startswith("gameplay") else 0) - 0.3 * uses + random.random()
        if time.time() - (last or 0) < 3 * 86400:
            s -= 2  # no repetir tomas de los últimos días
        scored.append((s, fid, p, dur))
    scored.sort(reverse=True)
    return [(fid, p, dur) for _, fid, p, dur in scored[:n]]


def mark_used(ids):
    with conn() as c:
        for fid in ids:
            c.execute("update footage set uses=uses+1, last_used=? where id=?", (time.time(), fid))


def stats():
    with conn() as c:
        return dict(c.execute("select source, count(*) from footage group by source").fetchall())


if __name__ == "__main__":
    import sys
    from .. import config as C
    cfg = C.load()
    if "trailer" in sys.argv:
        index_trailer(cfg)
    if "capture" in sys.argv:
        capture_gameplay(cfg, cfg["workdir"], max_new=4)
    if "captureh" in sys.argv:
        capture_gameplay_h(cfg, cfg["workdir"], max_new=4)
    print(stats())
