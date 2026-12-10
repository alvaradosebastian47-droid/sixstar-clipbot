#!/usr/bin/env python3
"""Render de VIDEOS LARGOS de SIX STAR (guías 16:9, 1920x1080 a 30 fps), manejado por un job.json.

python -m clipbot.shorts.render_long job.json --bg | --part i n | --mux n | --stills | --thumb
"""
import json
import math
import os
import random
import subprocess
import sys
import wave

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter

JOB = json.load(open(sys.argv[1], encoding="utf-8"))
K, OUTD = JOB["kit"], JOB["dir"]
OUT = os.path.join(OUTD, "long.mp4")
W, H, FPS, SR = 1920, 1080, 30, 48000
FB = os.path.join(K, "fonts", "Montserrat-BlackItalic.ttf")
FBo = os.path.join(K, "fonts", "Montserrat-Bold.ttf")
FM = os.path.join(K, "fonts", "SpaceMono-Bold.ttf")
GREEN = (61, 240, 110); RED = (255, 59, 59); WHITE = (255, 255, 255); YEL = (255, 222, 40)
ES = JOB["lang"] == "es"
random.seed(11)
_F = {}


def F(p, s):
    k = (p, int(s))
    if k not in _F:
        _F[k] = ImageFont.truetype(p, max(6, int(s)))
    return _F[k]


def ease(x):
    x = max(0., min(1., x)); return 1 - (1 - x) ** 3


def eback(x):
    x = max(0., min(1., x)); c = 1.9; return 1 + (c + 1) * (x - 1) ** 3 + c * (x - 1) ** 2


WORDS = [tuple(w[:3]) for w in JOB["words"]]
TOTAL = JOB["total"]
PARTS = JOB["parts"]  # [{kind: intro|chapter|outro, start, end, header_end, n, heading, emoji, graphic, ...}]
CHAPS = [p for p in PARTS if p["kind"] == "chapter"]


def fit(s, fp, size, maxw):
    d = ImageDraw.Draw(Image.new("L", (1, 1)))
    while size > 18 and d.textlength(s, font=F(fp, size)) > maxw:
        size -= 2
    return size


def shadow_text(img, xy, s, f, fill, anchor="mm", sh=0.7, blur=8, off=(0, 5), alpha=1.0, stroke=0):
    if alpha <= 0 or not s:
        return
    d = ImageDraw.Draw(img)
    l, t_, r, b = d.textbbox((xy[0] + off[0], xy[1] + off[1]), s, font=f, anchor=anchor, stroke_width=stroke)
    pad = blur * 3; bx0, by0 = int(l - pad), int(t_ - pad)
    m = Image.new("L", (int(r - l + 2 * pad), int(b - t_ + 2 * pad)), 0)
    ImageDraw.Draw(m).text((xy[0] + off[0] - bx0, xy[1] + off[1] - by0), s, font=f, fill=int(255 * sh * alpha),
                           anchor=anchor, stroke_width=stroke, stroke_fill=int(255 * sh * alpha))
    img.paste((0, 0, 0, 255), (bx0, by0), m.filter(ImageFilter.GaussianBlur(blur)))
    ImageDraw.Draw(img).text(xy, s, font=f, fill=fill + (int(255 * alpha),), anchor=anchor,
                             stroke_width=stroke, stroke_fill=(0, 0, 0, int(255 * alpha)))


def mono_label(d, xy, s, k=1.0, anchor="mm", col=GREEN, size=26, box=False):
    f = F(FM, size)
    if box:
        l, t_, r, b = d.textbbox(xy, s, font=f, anchor=anchor)
        d.rounded_rectangle([l - 12, t_ - 8, r + 12, b + 8], radius=8, fill=(10, 12, 14, int(230 * k)),
                            outline=(255, 255, 255, int(90 * k)), width=2)
    d.text(xy, s, font=f, fill=col + (int(255 * k),), anchor=anchor)


EMO = {}


def emo(name, size):
    k = (name, size)
    if k not in EMO:
        p = os.path.join(K, "emo", name)
        if not os.path.exists(p):
            p = os.path.join(K, "emo", "bullseye_3d.png")
        EMO[k] = Image.open(p).convert("RGBA").resize((size, size), Image.LANCZOS)
    return EMO[k]


_LOGO = {}


def paste_logo(img, name, cx, cy, w, alpha=1.0):
    if alpha <= 0.01 or w < 8:
        return
    if name not in _LOGO:
        _LOGO[name] = Image.open(os.path.join(K, name)).convert("RGBA")
    L = _LOGO[name]; h = int(L.size[1] * w / L.size[0]); lg = L.resize((w, h), Image.LANCZOS)
    if alpha < 1:
        lg.putalpha(lg.getchannel("A").point(lambda v: int(v * alpha)))
    img.alpha_composite(lg, (int(cx - w / 2), int(cy - h / 2)))


def star(cx, cy, r):
    return [(cx + (r if i % 2 == 0 else r * .42) * math.cos(math.radians(-90 + i * 36)),
             cy + (r if i % 2 == 0 else r * .42) * math.sin(math.radians(-90 + i * 36))) for i in range(10)]


# ---------------- subtítulos (abajo) ----------------
def _norm(w):
    return w.lower().strip("¿?¡!.,…:;\"'()")


GREEN_W = {_norm(x) for p in JOB.get("green", []) for x in p.split()}
RED_W = {_norm(x) for p in JOB.get("red", []) for x in p.split()}
STOP = {"de", "la", "el", "en", "y", "a", "que", "the", "of", "and", "to", "in", "un", "una", "los", "las", "con"}


def kind(w):
    k = _norm(w)
    return WHITE if k in STOP else GREEN if k in GREEN_W else RED if k in RED_W else WHITE


PHR, cur = [], []
for j, w in enumerate(WORDS):
    cur.append(j)
    if (w[2][-1] in ".?!,:" and len(cur) >= 3) or len(cur) >= 8 or w[2][-1] in ".?!":
        PHR.append(cur); cur = []
if cur:
    PHR.append(cur)
CAP_F, CAP_MAXW = 58, 1500


def captions(t, img):
    for pi, ph in enumerate(PHR):
        a = WORDS[ph[0]][0]; b = WORDS[ph[-1]][1] + 0.2
        if pi + 1 < len(PHR):
            b = min(b + 0.3, WORDS[PHR[pi + 1][0]][0])
        if not (a <= t < b):
            continue
        f = F(FB, CAP_F); d = ImageDraw.Draw(img); sp = d.textlength(" ", font=f)
        lines, lw = [[]], 0
        for j in ph:
            tw = d.textlength(WORDS[j][2].upper(), font=f)
            if lines[-1] and lw + sp + tw > CAP_MAXW:
                lines.append([]); lw = 0
            lines[-1].append(j); lw += (sp if lw else 0) + tw
        y = 975 - (len(lines) - 1) * CAP_F * 1.1
        for line in lines:
            tot = sum(d.textlength(WORDS[j][2].upper(), font=f) for j in line) + sp * (len(line) - 1)
            x = W / 2 - tot / 2
            for j in line:
                s = WORDS[j][2].upper(); tw = d.textlength(s, font=f)
                if WORDS[j][0] <= t:
                    shadow_text(img, (x + tw / 2, y), s, f, kind(WORDS[j][2]), sh=0.8, blur=6, off=(0, 4), stroke=3)
                x += tw + sp
            y += CAP_F * 1.1
        return


# ---------------- tomas ----------------
SHOTS = []  # (t0, path, inpoint, speed)
SHOT_LEN = 4 * 60 / 78.0  # 4 beats ≈ 3,1 s


def build_shots():
    for p in PARTS:
        pool, t, k = p["shots"], p["start"], 0
        end = p["end"]
        while t < end - 0.3:
            path, d = pool[k % len(pool)]; rnd = k // len(pool); k += 1
            dd = min(SHOT_LEN * random.choice([1, 1, 1.5]), max(1.0, d - 0.2))
            if end - (t + dd) < 1.0:
                dd = end - t
            inp = min(max(0.0, d - dd - 0.1), 0.05 + 2.2 * rnd)
            spd = 1.0 if dd + inp <= d else max(0.5, (d - inp - 0.05) / dd)
            SHOTS.append((t, path, inp, spd)); t += dd
    SHOTS.sort(key=lambda s: s[0])


build_shots()
SH_T = [s[0] for s in SHOTS] + [TOTAL + 1]
BGF = os.path.join(OUTD, "bg30.mp4")


def build_bg():
    """Une las tomas en tandas para no abrir cientos de archivos a la vez."""
    ends = [s[0] for s in SHOTS[1:]] + [TOTAL + 0.05]
    pieces = []
    for b0 in range(0, len(SHOTS), 40):
        ins, fc = [], []
        chunk = list(zip(SHOTS, ends))[b0:b0 + 40]
        for k, ((t0, path, inp, spd), t1) in enumerate(chunk):
            ins += ["-i", path]; dur = t1 - t0; src = dur * spd
            fc.append(f"[{k}:v]trim=start={inp:.3f}:duration={src + 0.05:.3f},setpts=(PTS-STARTPTS)/{spd},fps={FPS},"
                      f"scale={W}:{H}:flags=lanczos,setsar=1,tpad=stop_mode=clone:stop_duration=5,"
                      f"trim=duration={dur:.4f},setpts=PTS-STARTPTS,format=yuv420p[v{k}]")
        fc.append("".join(f"[v{k}]" for k in range(len(chunk))) + f"concat=n={len(chunk)}:v=1:a=0[out]")
        piece = os.path.join(OUTD, f"bg_{b0:04d}.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-y"] + ins + ["-filter_complex", ";".join(fc), "-map", "[out]",
                        "-c:v", "libx264", "-preset", "fast", "-crf", "17", "-r", str(FPS), piece], check=True)
        pieces.append(piece)
    lst = os.path.join(OUTD, "bg.list")
    with open(lst, "w") as f:
        f.write("".join(f"file '{p}'\n" for p in pieces))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", BGF], check=True)
    for p in pieces:
        os.remove(p)


class BGReader:
    def __init__(self, start):
        self.p = subprocess.Popen(["ffmpeg", "-v", "error", "-ss", f"{start:.4f}", "-i", BGF, "-f", "rawvideo",
                                   "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
        self.last = np.zeros((H, W, 3), np.uint8)

    def next(self):
        b = self.p.stdout.read(W * H * 3)
        if len(b) == W * H * 3:
            self.last = np.frombuffer(b, np.uint8).reshape(H, W, 3)
        return self.last


_BG = {}


def bg(t):
    if "r" not in _BG:
        _BG["r"] = BGReader(t)
    return _BG["r"].next()


# ---------------- gráficos ----------------
UNCONF = "SEGÚN JUGADORES · SIN CONFIRMAR" if ES else "PLAYER REPORTS · UNCONFIRMED"


def k_in(t, a, b, fade=0.2):
    if t < a or t > b:
        return 0.0
    return min(eback((t - a) / 0.3), 1 - ease((t - (b - fade)) / fade))


def draw_graphic(t, img, a, b, p):
    k = k_in(t, a, b)
    if k <= 0:
        return
    al = min(1, k); d = ImageDraw.Draw(img); g = p["graphic"]; kd = g["kind"]
    cx, cy = W * 0.74, 470  # a la derecha, sobre el fondo
    lab = (g.get("label") or "").upper()[:26]
    items = [x.upper()[:26] for x in (g.get("items") or [])][:3]
    foot = cy + 200
    if kd in ("logo_gta5", "logo_gta6"):
        paste_logo(img, "logo5.png" if kd == "logo_gta5" else "logo6.png", cx, cy, int(380 * (0.85 + 0.15 * min(1, k))), al)
        foot = cy + 170
    elif kd == "counter":
        n0 = max(0, int(g.get("number") or 0)); n = min(n0, int(n0 * ease((t - a) / 1.0)))
        s = (g.get("prefix") or "") + f"{n:,}"
        d.rounded_rectangle([cx - 330, cy - 150, cx + 330, cy + 150], radius=30, fill=(14, 20, 18, int(200 * al)),
                            outline=GREEN + (int(220 * al),), width=4)
        if lab:
            mono_label(d, (cx, cy - 95), lab, al, size=28)
        f = F(FBo, fit(s, FBo, 130, 580))
        d.text((cx, cy + 15), s, font=f, fill=GREEN + (int(255 * al),), anchor="mm")
        foot = cy + 195
    elif kd == "stars":
        on = max(1, min(6, int(g.get("number") or 6)))
        d.rounded_rectangle([cx - 320, cy - 90, cx + 320, cy + 90], radius=26, fill=(14, 16, 22, int(200 * al)))
        for j in range(6):
            kk = min(1, eback((t - a - 0.12 * j) / 0.2)) * al
            if kk > 0:
                d.polygon(star(cx - 5 * 100 / 2 + j * 100, cy, 40 * kk),
                          fill=(255, 255, 255, int(255 * kk)) if j < on else (255, 255, 255, int(70 * kk)))
        if lab:
            mono_label(d, (cx, cy + 125), lab, al, col=WHITE, size=26, box=True)
        foot = cy + 185
    elif kd == "buttons":
        rows = items or [lab or "?"]; hh = 60 + 90 * len(rows)
        d.rounded_rectangle([cx - 360, cy - hh / 2, cx + 360, cy + hh / 2], radius=22, fill=(14, 16, 18, int(220 * al)),
                            outline=GREEN + (int(170 * al),), width=3)
        for j, s in enumerate(rows):
            kk = min(1, eback((t - a - 0.15 * j) / 0.25)) * al
            if kk <= 0:
                continue
            y = cy - hh / 2 + 75 + j * 90; x = cx - 290
            d.ellipse([x - 28, y - 28, x + 28, y + 28], fill=GREEN + (int(255 * kk),))
            d.text((x, y), str(j + 1), font=F(FBo, 32), fill=(10, 14, 12, int(255 * kk)), anchor="mm")
            d.text((x + 52, y), s, font=F(FBo, fit(s, FBo, 42, 560)), fill=(255, 255, 255, int(255 * kk)), anchor="lm")
        foot = cy + hh / 2 + 45
    elif kd in ("pills", "map"):
        rows = items or [lab]
        if kd == "map":
            rows = [("📍 " if False else "") + (lab or (items[0] if items else ""))]
            emo_img = emo("round_pushpin_3d.png", int(110 * min(1, k)))
            img.alpha_composite(emo_img, (int(cx - emo_img.size[0] / 2), int(cy - 160)))
        y0 = cy - (len(rows) - 1) * 52
        for j, s in enumerate(rows):
            kk = min(1, eback((t - a - 0.14 * j) / 0.25)) * al
            if kk <= 0 or not s:
                continue
            f = F(FBo, fit(s, FBo, 46, 640)); tw = d.textlength(s, font=f); y = y0 + j * 104
            d.rounded_rectangle([cx - tw / 2 - 34, y - 42, cx + tw / 2 + 34, y + 42], radius=42,
                                fill=(12, 26, 18, int(230 * kk)), outline=GREEN + (int(230 * kk),), width=4)
            d.text((cx, y), s, font=f, fill=(255, 255, 255, int(255 * kk)), anchor="mm")
        foot = y0 + len(rows) * 104
    if p.get("unconfirmed"):
        mono_label(d, (cx, foot), UNCONF, al, col=(225, 225, 225), size=22, box=True)
    elif p.get("source") and kd in ("counter", "pills", "buttons"):
        mono_label(d, (cx, foot), ("FUENTE: " if ES else "SOURCE: ") + p["source"].upper()[:30], al,
                   col=(225, 225, 225), size=22, box=True)


def overlays(t, img):
    d = ImageDraw.Draw(img)
    intro = PARTS[0]
    # portada: logo GTA VI + título grande al inicio
    if t < min(5.0, intro["end"]):
        k = 1 + 0.4 * (1 - ease(t / 0.25)); a = 1 - ease((t - 4.4) / 0.5); z = 0.85 + 0.15 * min(1.05, k)
        dark = Image.new("RGBA", (W, H), (0, 0, 0, int(110 * a))); img.alpha_composite(dark); d = ImageDraw.Draw(img)
        paste_logo(img, "logo6.png", W / 2, 250, int(330 * z), a)
        l1, l2 = JOB["title_lines"]
        shadow_text(img, (W / 2, 520), l1, F(FB, int(fit(l1, FB, 150, 1700) * z)), WHITE, alpha=a, stroke=2)
        shadow_text(img, (W / 2, 690), l2, F(FB, int(fit(l2, FB, 150, 1700) * z)), GREEN, alpha=a, stroke=2)
    for p in CHAPS:
        a0, he = p["start"], p["header_end"]
        # tarjeta grande al empezar el capítulo
        if a0 - 0.05 <= t <= he + 1.2:
            k = eback((t - a0) / 0.3); out = 1 - ease((t - (he + 0.9)) / 0.3); al = min(1, k) * out
            band = Image.new("RGBA", (W, H), (0, 0, 0, 0)); bd = ImageDraw.Draw(band)
            bd.rectangle([0, 300, W, 760], fill=(6, 10, 8, int(170 * al)))
            img.alpha_composite(band.filter(ImageFilter.GaussianBlur(30)))
            mono_label(ImageDraw.Draw(img), (W / 2, 380), (f"CAPÍTULO {p['n']}" if ES else f"CHAPTER {p['n']}"), al, size=34)
            e = emo(p["emoji"], int(150 * min(1.1, k)))
            if al < 1:
                e = e.copy(); e.putalpha(e.getchannel("A").point(lambda v: int(v * al)))
            img.alpha_composite(e, (int(W / 2 - e.size[0] / 2), 420))
            ttl = p["heading"].upper()
            shadow_text(img, (W / 2, 660), ttl, F(FB, fit(ttl, FB, 110, 1700)), WHITE, alpha=al, stroke=2)
        # etiqueta del capítulo arriba a la izquierda
        elif he + 1.2 < t < p["end"]:
            al = min(1, ease((t - he - 1.2) / 0.3)) * (1 - ease((t - (p["end"] - 0.3)) / 0.3))
            s = f"{p['n']} · {p['heading'].upper()}"; f = F(FBo, 34); tw = ImageDraw.Draw(img).textlength(s, font=f)
            e = emo(p["emoji"], 50)
            ImageDraw.Draw(img).rounded_rectangle([40, 36, 40 + tw + 110, 106], radius=35, fill=(8, 12, 10, int(190 * al)),
                                                  outline=GREEN + (int(200 * al),), width=3)
            if al > 0.05:
                img.alpha_composite(e, (56, 46))
            ImageDraw.Draw(img).text((118, 71), s, font=f, fill=WHITE + (int(255 * al),), anchor="lm")
            g = p.get("graphic") or {}
            if g.get("kind", "none") != "none":
                draw_graphic(t, img, he + 1.4, min(p["end"] - 0.3, he + 9.0), p)
    out = PARTS[-1]
    if out["kind"] == "outro" and out["start"] <= t:
        al = min(1, eback((t - out["start"]) / 0.4))
        s = "SUSCRÍBETE PARA MÁS GUÍAS" if ES else "SUBSCRIBE FOR MORE GUIDES"
        f = F(FB, 64); tw = ImageDraw.Draw(img).textlength(s, font=f)
        ImageDraw.Draw(img).rounded_rectangle([W / 2 - tw / 2 - 50, 330, W / 2 + tw / 2 + 50, 450], radius=60,
                                              fill=(200, 20, 30, int(235 * al)))
        shadow_text(img, (W / 2, 392), s, f, WHITE, alpha=al, sh=0.4)


def compose(t):
    fr = bg(t)
    j = max(i for i in range(len(SHOTS)) if SH_T[i] <= t + 1e-6)
    z = 1 + 0.03 * min(1, (t - SH_T[j]) / max(0.5, min(TOTAL, SH_T[j + 1]) - SH_T[j]))
    img = Image.fromarray(fr.astype(np.uint8))
    if z > 1.001:
        zw, zh = int(W * z), int(H * z)
        img = img.resize((zw, zh), Image.BILINEAR).crop(((zw - W) // 2, (zh - H) // 2, (zw - W) // 2 + W, (zh - H) // 2 + H))
    img = img.convert("RGBA")
    overlays(t, img)
    captions(t, img)
    return img.convert("RGB")


# ---------------- audio ----------------
def load(p):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", p, "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32).astype(np.float64)


def synth(k):
    if k == "thump":
        n = int(0.35 * SR); tt = np.arange(n) / SR; f = 55 + 70 * np.exp(-tt * 30)
        return 0.9 * np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-tt * 11)
    if k == "pop":
        n = int(0.08 * SR); tt = np.arange(n) / SR
        return 0.55 * np.sin(2 * np.pi * np.cumsum(1100 - 6000 * tt) / SR) * np.exp(-tt * 50)
    return np.zeros(1)


def audio(path):
    v = load(JOB["voice"]); n = int(TOTAL * SR) + SR
    out = np.zeros(n); out[:min(n, len(v))] += v[:n]
    fx = np.zeros(n)
    for p in CHAPS:
        for t0, kk, vol in ((p["start"], "thump", 0.8), (p["start"] + 0.05, "pop", 0.7), (p["header_end"] + 1.4, "pop", 0.5)):
            x = synth(kk); i = int(t0 * SR)
            if i < n:
                fx[i:i + len(x)] += vol * x[: n - i]
    mus = load(os.path.join(K, "music.mp3"))
    xf = int(2.0 * SR); loop = []
    while sum(len(a) for a in loop) < n + SR:  # música en loop con fundido entre vueltas
        loop.append(mus.copy())
    m = loop[0]
    for nxt in loop[1:]:
        head = m[:-xf]; tail = m[-xf:] * np.linspace(1, 0, xf) + nxt[:xf] * np.linspace(0, 1, xf)
        m = np.concatenate([head, tail, nxt[xf:]])
    m = m[:n]
    vr = np.sqrt(np.mean(out[out != 0] ** 2)); mr = np.sqrt(np.mean(m ** 2))
    m *= vr / max(mr, 1e-9) * 10 ** (-21.0 / 20)
    fo = int(2.5 * SR); e = int(TOTAL * SR); m[e - fo:e] *= np.linspace(1, 0, fo); m[e:] = 0
    mix = np.nan_to_num(out + 0.25 * fx + m)[: int(TOTAL * SR)]
    pcm = (np.clip(mix / max(1e-9, np.abs(mix).max()) * 0.9, -1, 1) * 32767).astype(np.int16)
    tmp = path + ".raw.wav"
    with wave.open(tmp, "wb") as w_:
        w_.setnchannels(1); w_.setsampwidth(2); w_.setframerate(SR); w_.writeframes(pcm.tobytes())
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", tmp, "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-ar", str(SR),
                    "-ac", "2", path], check=True)
    os.remove(tmp)


# ---------------- miniatura ----------------
def thumbnail(path):
    _BG.clear()
    best, bt = None, 0
    for t in [x * TOTAL / 12 for x in range(1, 11)]:  # el cuadro más brillante y con color
        _BG.clear(); fr = bg(t).astype(np.float32)
        score = fr.mean() + fr.std(axis=2).mean()
        if score > bt:
            best, bt = fr, score
    _BG.clear()
    img = Image.fromarray(best.astype(np.uint8)).resize((W, H)).convert("RGBA")
    grad = Image.new("L", (W, H), 0); gd = ImageDraw.Draw(grad)
    for x in range(W):
        gd.line([(x, 0), (x, H)], fill=int(220 * max(0, 1 - x / (W * 0.62))))
    img.paste((0, 0, 0, 255), (0, 0), grad)
    paste_logo(img, "logo6.png", 230, 150, 300)
    l1, l2 = JOB["thumb_lines"]
    shadow_text(img, (90, 520), l1, F(FB, fit(l1, FB, 230, 1100)), WHITE, anchor="lm", stroke=6, blur=12)
    shadow_text(img, (90, 760), l2, F(FB, fit(l2, FB, 230, 1100)), YEL, anchor="lm", stroke=6, blur=12)
    e = emo(JOB["thumb_emoji"], 420)
    img.alpha_composite(e, (W - 520, H // 2 - 230))
    img.convert("RGB").resize((1280, 720), Image.LANCZOS).save(path, quality=92)


if __name__ == "__main__":
    a = sys.argv
    if "--bg" in a:
        build_bg(); print("bg ok", len(SHOTS), "tomas"); sys.exit()
    if "--thumb" in a:
        thumbnail(os.path.join(OUTD, "thumb.jpg")); print("thumb ok"); sys.exit()
    if "--stills" in a:
        ts = [0.5, 3.0] + [c["start"] + 0.8 for c in CHAPS[:3]] + [c["header_end"] + 3.0 for c in CHAPS[:4]] + [TOTAL - 3]
        ims = []
        for x in ts[:12]:
            _BG.clear(); ims.append(compose(x).resize((480, 270)))
        S = Image.new("RGB", (480 * 4, 270 * ((len(ims) + 3) // 4)))
        for j, im in enumerate(ims):
            S.paste(im, ((j % 4) * 480, (j // 4) * 270))
        S.save(os.path.join(OUTD, "sheet.jpg"), quality=85); print("stills ok"); sys.exit()
    NF = int(TOTAL * FPS)
    if "--part" in a:
        i, n = int(a[a.index("--part") + 1]), int(a[a.index("--part") + 2])
        f0, f1 = NF * i // n, NF * (i + 1) // n
        vt = OUT + f".part{i}.mp4"
        p = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
                              "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                              "-pix_fmt", "yuv420p", vt], stdin=subprocess.PIPE)
        _BG["r"] = BGReader(f0 / FPS)
        for fi in range(f0, f1):
            p.stdin.write(compose(fi / FPS).tobytes())
        p.stdin.close(); p.wait(); print("part ok", i); sys.exit()
    if "--mux" in a:
        n = int(a[a.index("--mux") + 1]); at = OUT + ".a.wav"; audio(at)
        lst = OUT + ".list.txt"
        with open(lst, "w") as f:
            f.write("".join(f"file '{OUT}.part{i}.mp4'\n" for i in range(n)))
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-i", at, "-map", "0:v",
                        "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags",
                        "+faststart", OUT], check=True)
        print("OK", OUT); sys.exit()
