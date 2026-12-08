"""Formato "edit" de TOGI (el que funciona en el nicho): TOGI hablando + música de fondo + caption arriba,
y en el drop de la canción, montaje rápido de clips suyos al beat + tarjeta TOGIVERSE.

Estructura:
  [0 .. T)      TOGI hablando (9:16 con seguimiento de cara). Música ~10 dB debajo de la voz; 2 s antes del
                drop la música sube gradual (nunca un salto).
  [T .. T+M)    drop: flash blanco y cortes de 1-2 beats de otros momentos fuertes del MISMO video, con un
                zoom leve; solo música (+3 dB).
  [T+M .. +1 s) tarjeta TOGIVERSE en negro.
Master a -14 LUFS.

Música: carpeta `edit.music_dir` con mp3/m4a/wav. BPM y segundo del drop se detectan solos; se pueden fijar en
`edit.tracks` ({file, bpm, drop}). Rota por la menos usada.
"""
import glob
import json
import os
import subprocess

import numpy as np

from .. import media
from ..config import ASSETS
from ..db import open_db
from . import render

W, H = 1080, 1920
SIZES = {"1:1": (1440, 1440), "9:16": (1440, 2560), "4:5": (1440, 1800)}  # 1440: YouTube le da mejor códec y TikTok/IG reducen desde más nitidez


def size_of(cfg):
    return SIZES.get(str((cfg.get("edit") or {}).get("aspect", "1:1")), (1440, 1440))
MFONT = os.path.join(ASSETS, "fonts", "Montserrat-ExtraBold.ttf")


# ---------------------------------------------------------------- música
def _pcm(path, sr=11025, ss=0, t=None):
    cmd = ["ffmpeg", "-v", "error", "-ss", str(ss)] + (["-t", str(t)] if t else []) + \
          ["-i", path, "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
    return np.frombuffer(subprocess.run(cmd, capture_output=True).stdout, np.int16).astype(np.float32) / 32768


def analyze(path, sr=11025, search=None):
    """(bpm, drop_s): BPM por autocorrelación del onset; drop = mayor subida de energía sostenida.

    El drop se busca donde antes hay al menos 18 s de música (no silencio ni diálogo de videoclip),
    para que la parte hablada tenga canción de fondo reconocible. `search` = (desde, hasta) en s para fijarlo a mano."""
    a = _pcm(path, sr)
    hop = 256
    n = len(a) // hop
    if n < 200:
        return 120.0, 8.0
    fr = a[:n * hop].reshape(n, hop)
    e = np.sqrt((fr ** 2).mean(axis=1)) + 1e-6
    fps = sr / hop
    # BPM: autocorrelación de la novedad (subidas de energía log)
    nov = np.maximum(0, np.diff(np.log(e)))
    nov = nov - nov.mean()
    ac = np.correlate(nov, nov, "full")[len(nov) - 1:]
    lags = np.arange(len(ac))
    bpm_of = lambda L: 60 * fps / L
    ok = (lags > 0) & (bpm_of(np.maximum(lags, 1)) >= 85) & (bpm_of(np.maximum(lags, 1)) <= 145)
    L = int(lags[ok][np.argmax(ac[ok])])
    if 0 < L < len(ac) - 1:  # interpolación parabólica: el lag real casi nunca es entero
        y0, y1, y2 = ac[L - 1], ac[L], ac[L + 1]
        den = y0 - 2 * y1 + y2
        L = L + (0.5 * (y0 - y2) / den if den else 0)
    bpm = float(bpm_of(L))
    # drop: ventana de 1 s cuya energía sube más respecto de los 4 s anteriores, y se sostiene 3 s
    win = int(fps)
    sm = np.convolve(e, np.ones(win) / win, "same")
    best, drop = -1, 8.0
    loud = np.percentile(sm, 90)
    a_, b_ = search or (18, len(sm) / fps - 3)
    for i in range(int(a_ * fps), min(len(sm) - int(3 * fps), int(b_ * fps))):
        if search is None and sm[max(0, i - int(18 * fps)):i].min() < 0.08 * loud:
            continue  # antes del drop hay silencio o diálogo: no sirve de fondo
        before = sm[max(0, i - int(4 * fps)):i].mean()
        after = sm[i:i + int(3 * fps)].mean()
        r = after / before
        if r > best:
            best, drop = r, i / fps
    # se ajusta al beat más cercano (con fase del onset más fuerte cerca)
    beat = 60 / bpm
    j0 = int(max(0, (drop - beat) * fps))
    j1 = int(min(len(nov), (drop + beat) * fps))
    if j1 > j0:
        drop = (j0 + int(np.argmax(nov[j0:j1]))) / fps
    return round(bpm, 2), round(drop, 2)


def mconn():
    return open_db("create table if not exists togi_music(file text primary key, bpm real, drop_s real, used integer, last real)")


def pick_track(cfg, min_drop):
    """La canción menos usada cuyo drop llega después de `min_drop` s (o cualquiera si ninguna)."""
    e = cfg.get("edit") or {}
    d = e.get("music_dir")
    files = sorted(sum((glob.glob(os.path.join(d, x)) for x in ("*.mp3", "*.m4a", "*.wav", "*.aac")), [])) if d else []
    if not files:
        return None
    fixed = {t["file"]: t for t in (e.get("tracks") or [])}
    rows = []
    with mconn() as c:
        for f in files:
            r = c.execute("select bpm, drop_s, used from togi_music where file=?", (f,)).fetchone()
            fx = fixed.get(os.path.basename(f)) or {}
            if not r:
                bpm, drop = (fx["bpm"], fx["drop"]) if "bpm" in fx and "drop" in fx else analyze(f)
                bpm, drop = fx.get("bpm", bpm), fx.get("drop", drop)
                c.execute("insert into togi_music values(?,?,?,0,0)", (f, bpm, drop))
                r = (bpm, drop, 0)
            elif fx:  # lo fijado a mano en config.togi.yaml manda siempre
                r = (fx.get("bpm", r[0]), fx.get("drop", r[1]), r[2])
            rows.append((f, *r))
    good = [x for x in rows if x[2] >= min_drop] or rows
    f, bpm, drop, _ = min(good, key=lambda x: (x[3], -x[2]))
    return {"file": f, "bpm": bpm, "drop": drop}


def mark_used(f):
    import time
    with mconn() as c:
        c.execute("update togi_music set used=used+1, last=? where file=?", (time.time(), f))


# ---------------------------------------------------------------- cortes del montaje
def pick_cut_times(heatmap, avoid, n, min_gap=25, duration=None):
    """Segundos de los momentos más repetidos del video fuera de la parte hablada `avoid` (a, b)."""
    pts = sorted(((h["start_time"] + h["end_time"]) / 2, h["value"]) for h in heatmap or [])
    lo = max(30.0, (duration or 0) * 0.02)
    hi = (duration or 1e9) - 20
    cand = sorted([(t, v) for t, v in pts if lo <= t <= hi and not (avoid[0] - 20 <= t <= avoid[1] + 20)],
                  key=lambda x: -x[1])
    out = []
    for t, v in cand:
        if all(abs(t - u) >= min_gap for u in out):
            out.append(t)
        if len(out) >= n:
            break
    return sorted(out)  # en orden cronológico: cuenta la historia del video


def face_crop_x(path, t, info, crop_w):
    img = media._read_frame(path, t, info["w"], info["h"])
    cx = info["w"] / 2
    if img is not None:
        fs = media._faces(img)
        if fs:
            f = max(fs, key=lambda f: f[2])
            cx = f[0] + f[2] / 2
    return int(min(max(0, cx - crop_w / 2), info["w"] - crop_w))


def cut_clip(src, ss, dur, out, fps, flash=False, zoom=0.0, size=(W, H)):
    """Un corte de `dur` s desde `ss` (encuadre fijo en la cara, zoom leve hacia adentro)."""
    W, H = size
    info = media.probe(src)
    crop_w = min(info["w"], int(info["h"] * W / H)) // 2 * 2
    x = face_crop_x(src, ss + dur / 2, info, crop_w) if crop_w < info["w"] else 0
    nfr = max(1, int(round(dur * fps)))
    interp = render.interp_filter(info["fps"])
    vf = f"crop={crop_w}:{info['h'] // 2 * 2}:{x}:0,scale={W}:{H}:flags=lanczos,{interp}setsar=1"
    if zoom:
        vf += f",zoompan=z='1+{zoom}*on/{nfr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={W}x{H}:fps={fps}"
    if flash:
        vf += ",fade=in:st=0:d=0.25:color=white"
    # se lee 1 s extra para que la interpolación tenga cuadros de sobra
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(ss), "-i", src, "-t", f"{dur + 1:.3f}", "-vf", vf,
                    "-an", "-frames:v", str(nfr), *render.venc(12), out], check=True, timeout=3600)
    return out


# ---------------------------------------------------------------- textos
def caption_png(text, out, accent=(255, 200, 0), y=440, end_card=False, brand="TOGIVERSE", size=(W, H)):
    """Caption de gancho arriba (cajas blancas, texto negro) o la tarjeta final."""
    from PIL import Image, ImageDraw, ImageFont
    W, H = size
    if end_card:
        im = Image.new("RGBA", (W, H), (0, 0, 0, 255))
        d = ImageDraw.Draw(im)
        f = ImageFont.truetype(MFONT, 120)
        d.text((W / 2, H / 2), brand, font=f, fill=(255, 255, 255), anchor="mm")
        im.save(out)
        return out
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    S = 62
    f = ImageFont.truetype(MFONT, S)
    words, lines, cur = (text or "").split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if d.textlength(t, font=f) > 900 and cur:
            lines.append(cur)
            cur = w
        else:
            cur = t
    if cur:
        lines.append(cur)
    LH = int(S * 1.3)
    for i, ln in enumerate(lines[:4]):
        lw = d.textlength(ln, font=f)
        yc = y + i * LH
        d.rounded_rectangle([(W - lw) / 2 - 24, yc - LH / 2, (W + lw) / 2 + 24, yc + LH / 2], radius=18,
                            fill=(255, 255, 255, 245))
        d.text((W / 2, yc + 2), ln, font=f, fill=(0, 0, 0), anchor="mm")
    im.save(out)
    return out


def lufs(path, ss=0.0, t=None):
    """Sonoridad integrada (LUFS) de un tramo; -70 si es silencio."""
    import re
    cmd = ["ffmpeg", "-hide_banner", "-ss", str(ss)] + (["-t", str(t)] if t else []) + \
          ["-i", path, "-af", "ebur128", "-f", "null", "-"]
    r = subprocess.run(cmd, capture_output=True, text=True).stderr
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", r)
    return float(m[-1]) if m else -70.0


# ---------------------------------------------------------------- armado
def build(cfg, wd, talk_mp4, cuts, track, caption, fps=None):
    """talk_mp4: parte hablada ya renderizada (1080x1920, voz a -14 LUFS). cuts: [(archivo, ss)] para el montaje.
    Devuelve el mp4 final."""
    e = cfg.get("edit") or {}
    fps = fps or render.BASE_FPS
    size = size_of(cfg)
    T = media.probe(talk_mp4)["dur"]
    beat = 60 / track["bpm"]
    pattern = e.get("beat_pattern", [2, 3, 2, 3, 2, 3])
    # montaje de `montage_seconds` (5-7 s en los edits que funcionan), redondeado a beats
    total_beats = e.get("montage_beats") or max(4, round(e.get("montage_seconds", 6) / beat))
    segs, acc, k = [], 0, 0
    while acc < total_beats and cuts and e.get("montage", True):
        nb = min(pattern[k % len(pattern)], total_beats - acc)
        segs.append((cuts[k % len(cuts)], nb * beat))
        acc += nb
        k += 1
    parts = []
    for i, ((src, ss), dur) in enumerate(segs):
        # si hay menos momentos que cortes, la segunda pasada usa otro tramo del mismo momento
        ss = min(ss + (i // len(cuts)) * 1.2, max(0.0, media.probe(src)["dur"] - dur - 0.05))
        parts.append(cut_clip(src, ss, dur, os.path.join(wd, f"cut{i:02d}.mp4"), fps, flash=(i == 0), size=size))
    M = sum(d for _, d in segs)
    ends = []
    endlen = float(e.get("end_card_seconds", 0.8)) if e.get("end_card", True) else 0.0
    if endlen:
        end = os.path.join(wd, "endcard.png")
        caption_png("", end, end_card=True, brand=(cfg.get("brand") or {}).get("name", "TOGIVERSE").upper(), size=size)
        endmp4 = os.path.join(wd, "endcard.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-i", end, "-t", str(endlen), "-r", str(fps),
                        "-vf", "fade=in:st=0:d=0.15,format=yuv420p", *render.venc(12), endmp4],
                       check=True)
        ends = [endmp4]
    cap = os.path.join(wd, "caption.png")
    caption_png(caption if e.get("top_caption", False) else "", cap, y=(440 if size[1] > 1500 else 150), size=size)
    # video: talk (con caption) + cortes + tarjeta
    talkv = os.path.join(wd, "talk_cap.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", talk_mp4, "-loop", "1", "-i", cap, "-filter_complex",
                    f"[0:v]fps={fps}[v];[v][1:v]overlay=0:0:shortest=1,format=yuv420p[o]", "-map", "[o]", "-an",
                    "-t", f"{T:.3f}", *render.venc(12), talkv],
                   check=True, timeout=3600)
    lst = os.path.join(wd, "concat.txt")
    with open(lst, "w") as f:
        for p in [talkv] + parts + ends:  # sin montaje: habla + tarjeta
            f.write(f"file '{p}'\n")
    vid = os.path.join(wd, "video_only.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", vid],
                   check=True)
    total = T + M + endlen
    # audio: voz (solo la parte hablada) + música alineada para que el drop caiga en T
    under = 10 ** (e.get("music_under_db", -10) / 20)
    drop_g = 10 ** (e.get("music_drop_db", 3) / 20)
    R = max(0.0, T - 2.0)
    mstart = track["drop"] - T
    delay_ms = int(max(0, -mstart) * 1000)
    vol = (f"volume='if(lt(t,{R:.3f}),{under:.4f},if(lt(t,{T:.3f}),{under:.4f}+({drop_g:.4f}-{under:.4f})*"
           f"pow((t-{R:.3f})/{max(0.01, T - R):.3f},2),{drop_g:.4f}))':eval=frame")
    fade_out = total - 0.6
    # ganancias lineales (sin compresor): la canción se lleva a -14 LUFS y la voz ya viene a -14 LUFS
    mg = -14 - lufs(track["file"], max(0, mstart), total)
    af = (f"[1:a]aresample=48000,aformat=channel_layouts=stereo,volume={mg:.2f}dB,"
          f"adelay={delay_ms}|{delay_ms},atrim=0:{total:.3f},asetpts=PTS-STARTPTS,{vol},"
          f"afade=t=out:st={fade_out:.3f}:d=0.6[m];"
          f"[0:a]aresample=48000,aformat=channel_layouts=stereo,apad=whole_dur={total:.3f}[v];"
          f"[v][m]amix=inputs=2:duration=longest:normalize=0,atrim=0:{total:.3f}[a]")
    mix = os.path.join(wd, "mix.wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", talk_mp4, "-ss", f"{max(0, mstart):.3f}", "-i", track["file"],
                    "-filter_complex", af, "-map", "[a]", "-c:a", "pcm_f32le", mix], check=True, timeout=3600)
    # master a -14 LUFS con ganancia fija (se conserva el salto del drop) + limitador de picos
    g = -14 - lufs(mix)
    out = os.path.join(wd, "clip_togi.mp4")
    base = ["ffmpeg", "-v", "error", "-y", "-i", vid, "-i", mix, "-filter_complex",
            f"[1:a]volume={g:.2f}dB,alimiter=limit=0.84:level=disabled[a]", "-map", "0:v", "-map", "[a]"]
    tail = ["-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-t", f"{total:.3f}", "-movflags", "+faststart", out]
    max_mb = e.get("max_mb")
    if max_mb and not render.GPU:
        # un solo encode final en 2 pasadas al bitrate exacto que cabe en `max_mb` (Telegram: 50 MB por archivo),
        # con techo de 45 Mb/s; a 1440p60 y 11-20 Mb/s no hay pérdida visible (CapCut vuelve a exportar igual)
        kbps = int(min(45000, (max_mb * 8 * 1000 * 0.97) / total - 256))
        vv = ["-c:v", "libx264", "-profile:v", "high", "-preset", "slow", "-b:v", f"{kbps}k",
              "-maxrate", f"{int(kbps * 1.6)}k", "-bufsize", f"{kbps * 3}k", "-pix_fmt", "yuv420p",
              "-passlogfile", os.path.join(wd, "x264pass")]
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", vid, *vv, "-pass", "1", "-an", "-t", f"{total:.3f}",
                        "-f", "null", os.devnull], check=True, timeout=7200)
        subprocess.run(base + vv + ["-pass", "2"] + tail, check=True, timeout=7200)
    else:
        subprocess.run(base + (["-c:v", "copy"] if render.GPU else render.venc(final=True)) + tail,
                       check=True, timeout=7200)
    with open(os.path.join(wd, "edit.json"), "w") as f:
        json.dump({"talk": T, "montage": M, "track": track, "cuts": [(s, d) for (_, s), d in segs]}, f)
    if render.GPU:
        render.rife60(out)  # 30 -> 60 fps en la GPU (NVIDIA) + NVENC
    return out
