#!/usr/bin/env python3
"""Renderizador genérico del formato SIX STAR "N cosas" (estilo COLETHEMAN), manejado por un job.json.

python -m clipbot.shorts.render job.json --bg            # fondo (tomas cortadas al beat)
python -m clipbot.shorts.render job.json --part i n      # cuadros [i/n]
python -m clipbot.shorts.render job.json --mux n         # audio (voz + SFX + música) y unión final
python -m clipbot.shorts.render job.json --stills        # hoja de control

Reglas fijas del formato: 60 fps, solo "thump" en los cortes (nunca whoosh), música synthwave a nivel
constante (-15 dB vs la voz) con fade-out de 1,5 s, gancho brillante desde el frame 1 con punch-in,
push-in de 4,5 % por toma, cortes al beat (78 BPM), cierre en loop con la toma del gancho, -14 LUFS.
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
K = JOB["kit"]
OUTD = JOB["dir"]
OUT = os.path.join(OUTD, "short.mp4")
W, H, FPS, SR = 1080, 1920, 60, 48000
FB = os.path.join(K, "fonts", "Montserrat-BlackItalic.ttf")
FBo = os.path.join(K, "fonts", "Montserrat-Bold.ttf")
FM = os.path.join(K, "fonts", "SpaceMono-Bold.ttf")
GREEN = (61, 240, 110); RED = (255, 59, 59); WHITE = (255, 255, 255); YEL = (232, 240, 60)
ES = JOB["lang"] == "es"
random.seed(JOB.get("seed", 7))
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


# ---------------- tiempos ----------------
WORDS = [tuple(w[:3]) for w in JOB["words"]]
TOTAL = JOB["total"]
HOOK_END = JOB["hook_end"]
SECS = JOB["sections"]
CTA = JOB["cta_start"]
SEC_T = [0.0] + [s["start"] for s in SECS] + [CTA]

# ---------------- subtítulos ----------------
def _norm(w):
    return w.lower().strip("¿?¡!.,…:;\"'()")


GREEN_W = {_norm(x) for p in JOB.get("green", []) for x in p.split()}
RED_W = {_norm(x) for p in JOB.get("red", []) for x in p.split()}
STOP = {"de", "la", "el", "en", "y", "a", "que", "the", "of", "and", "to", "in", "un", "una", "los", "las", "con"}


def kind(w):
    k = _norm(w)
    if k in STOP:
        return WHITE
    return GREEN if k in GREEN_W else RED if k in RED_W else WHITE


skip = set()
for j, (s, e, w) in enumerate(WORDS):
    if e <= HOOK_END + 1e-6:
        skip.add(j)
    for sec in SECS:
        if sec["start"] - 1e-6 <= s and e <= sec["header_end"] + 1e-6:
            skip.add(j)
PHR, cur = [], []
for j, w in enumerate(WORDS):
    if j in skip:
        if cur: PHR.append(cur); cur = []
        continue
    cur.append(j)
    if (w[2][-1] in ".?!,:" and len(cur) >= 3) or len(cur) >= 7 or w[2][-1] in ".?!":
        PHR.append(cur); cur = []
if cur:
    PHR.append(cur)
CAP_F, CAP_MAXW = 72, 660


def layout(ws):
    f = F(FB, CAP_F); d = ImageDraw.Draw(Image.new("L", (1, 1))); sp = d.textlength(" ", font=f)
    lines = [[]]; lw = 0
    for w in ws:
        tw = d.textlength(w.upper(), font=f)
        if lines[-1] and lw + sp + tw > CAP_MAXW:
            lines.append([]); lw = 0
        lines[-1].append(w); lw += (sp if lw else 0) + tw
    return lines


# ---------------- plan de tomas (cortes al beat) ----------------
BEAT, PH = 60 / 78.0, 0.029


def snap(t0, tgt, maxd):
    k = round((tgt - PH) / BEAT); b = PH + k * BEAT
    if b - t0 < 0.55: b += BEAT
    if b - t0 > maxd + 0.35 and b - BEAT - t0 >= 0.55: b -= BEAT
    return b


SHOTS = []  # (t0, path, inpoint, speed, dur_clip)


def build_shots():
    bounds = [(0.0, SECS[0]["start"], JOB["hook_shots"], True)]
    for i, s in enumerate(SECS):
        bounds.append((s["start"], SECS[i + 1]["start"] if i + 1 < len(SECS) else CTA, s["shots"], False))
    bounds.append((CTA, TOTAL + 1, [JOB["hook_shots"][0]], None))
    for a, b, pool, hook in bounds:
        t, k = a, 0
        if hook is None:  # CTA: la misma toma que abre el video (loop)
            p, d = pool[0]; SHOTS.append((a, p, 0.05, max(0.2, (d - 0.1) / max(0.5, b - a)), d)); continue
        while t < b - 0.25:
            p, d = pool[k % len(pool)]; k += 1
            d0 = BEAT if hook else min(2.0, d - 0.05)
            dd = snap(t, t + d0, d - 0.05) - t
            if b - (t + dd) < 0.6: dd = b - t
            inp = 0.03 if k <= len(pool) else min(max(0.03, d - dd - 0.05), 0.03 + 0.6 * (k // len(pool)))
            SHOTS.append((t, p, inp, 1.0 if dd + inp <= d else max(0.4, (d - inp - 0.05) / dd), d)); t += dd


build_shots()
CUT_T = [s[0] for s in SHOTS[1:]]
SH_T = [s[0] for s in SHOTS] + [TOTAL + 1]
BGF = os.path.join(OUTD, "bg60.mp4")


def build_bg():
    ins, fc = [], []
    ends = [sh[0] for sh in SHOTS[1:]] + [TOTAL + 0.05]
    for k, ((t0, p, inp, spd, _), t1) in enumerate(zip(SHOTS, ends)):
        ins += ["-i", p]
        dur = t1 - t0; src = dur * spd
        fc.append(f"[{k}:v]trim=start={inp}:duration={src + 0.05:.3f},setpts=(PTS-STARTPTS)/{spd},fps={FPS},"
                  f"scale={W}:{H}:flags=lanczos,setsar=1,tpad=stop_mode=clone:stop_duration=4,trim=duration={dur:.4f},"
                  f"setpts=PTS-STARTPTS,format=yuv420p[v{k}]")
    fc.append("".join(f"[v{k}]" for k in range(len(SHOTS))) + f"concat=n={len(SHOTS)}:v=1:a=0[out]")
    subprocess.run(["ffmpeg", "-v", "error", "-y"] + ins + ["-filter_complex", ";".join(fc), "-map", "[out]",
                    "-c:v", "libx264", "-preset", "fast", "-crf", "15", "-r", str(FPS), BGF], check=True)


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


# ---------------- dibujo ----------------
EMO = {}


def emo(name, size):
    k = (name, size)
    if k not in EMO:
        p = os.path.join(K, "emo", name)
        if not os.path.exists(p):
            p = os.path.join(K, "emo", "bullseye_3d.png")
        EMO[k] = Image.open(p).convert("RGBA").resize((size, size), Image.LANCZOS)
    return EMO[k]


def shadow_text(img, xy, s, f, fill, anchor="mm", sh=0.65, blur=7, off=(0, 4), alpha=1.0):
    """Texto con sombra suave (la sombra se calcula solo en la zona del texto: rápido)."""
    if alpha <= 0 or not s:
        return
    d = ImageDraw.Draw(img)
    l, t_, r, b = d.textbbox((xy[0] + off[0], xy[1] + off[1]), s, font=f, anchor=anchor)
    pad = blur * 3
    bx0, by0 = int(l - pad), int(t_ - pad)
    m = Image.new("L", (int(r - l + 2 * pad), int(b - t_ + 2 * pad)), 0)
    ImageDraw.Draw(m).text((xy[0] + off[0] - bx0, xy[1] + off[1] - by0), s, font=f, fill=int(255 * sh * alpha),
                           anchor=anchor)
    img.paste((0, 0, 0, 255), (bx0, by0), m.filter(ImageFilter.GaussianBlur(blur)))
    ImageDraw.Draw(img).text(xy, s, font=f, fill=fill + (int(255 * alpha),), anchor=anchor)


def fit(s, font_path, size, maxw):
    d = ImageDraw.Draw(Image.new("L", (1, 1)))
    while size > 20 and d.textlength(s, font=F(font_path, size)) > maxw:
        size -= 2
    return size


def mono_label(d, xy, s, k=1.0, anchor="mm", col=GREEN, size=26, box=False):
    f = F(FM, size)
    if box:
        l, t_, r, b = d.textbbox(xy, s, font=f, anchor=anchor)
        d.rounded_rectangle([l - 12, t_ - 8, r + 12, b + 8], radius=8, fill=(10, 12, 14, int(230 * k)),
                            outline=(255, 255, 255, int(90 * k)), width=2)
    d.text(xy, s, font=f, fill=col + (int(255 * k),), anchor=anchor)


def star(cx, cy, r):
    return [(cx + (r if i % 2 == 0 else r * .42) * math.cos(math.radians(-90 + i * 36)),
             cy + (r if i % 2 == 0 else r * .42) * math.sin(math.radians(-90 + i * 36))) for i in range(10)]


_LOGO = {}


def paste_logo(img, name, cx, cy, w, alpha):
    if alpha <= 0.01 or w < 8:
        return
    if name not in _LOGO:
        _LOGO[name] = Image.open(os.path.join(K, name)).convert("RGBA")
    L = _LOGO[name]; h = int(L.size[1] * w / L.size[0]); lg = L.resize((w, h), Image.LANCZOS)
    a = lg.getchannel("A")
    sh = Image.new("RGBA", (w + 60, h + 60), (0, 0, 0, 0)); sa = Image.new("L", sh.size, 0); sa.paste(a, (30, 36))
    sh.putalpha(sa.filter(ImageFilter.GaussianBlur(14)).point(lambda v: int(v * 0.55 * alpha)))
    img.alpha_composite(sh, (int(cx - w / 2 - 30), int(cy - h / 2 - 30)))
    if alpha < 1:
        lg.putalpha(a.point(lambda v: int(v * alpha)))
    img.alpha_composite(lg, (int(cx - w / 2), int(cy - h / 2)))


MAP = None


def map_illustration(w, h, seed=3):
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    land = np.zeros((h, w), np.float32)
    for _ in range(14):
        cx, cy, r = rng.uniform(0.25, 0.85) * w, rng.uniform(0.1, 0.95) * h, rng.uniform(0.08, 0.22) * w
        land += np.exp(-(((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * r * r)))
    noise = np.asarray(Image.fromarray((rng.random((h // 16, w // 16)) * 255).astype(np.uint8)).resize((w, h), Image.BICUBIC), np.float32) / 255
    land = land + 0.35 * noise
    water = np.array([38, 110, 170], np.float32); sand = np.array([214, 206, 120], np.float32); green_ = np.array([120, 170, 100], np.float32)
    img = np.where((land > 0.95)[..., None], np.where((land > 1.25)[..., None], green_, sand), water * (0.85 + 0.15 * noise[..., None]))
    im = Image.fromarray(img.astype(np.uint8)).convert("RGBA"); d = ImageDraw.Draw(im)
    for _ in range(26):
        x0, y0 = rng.uniform(0.2, 0.9) * w, rng.uniform(0, 1) * h
        d.line([(x0, y0), (x0 + rng.uniform(-200, 200), y0 + rng.uniform(-260, 260))], fill=(90, 96, 92, 200), width=3)
    return im


# ventana de cada gráfico: desde el final del título de la sección hasta el final de la sección
EV = []
for i, s in enumerate(SECS):
    end = SECS[i + 1]["start"] if i + 1 < len(SECS) else CTA
    g = s.get("graphic") or {}
    if g.get("kind", "none") != "none":
        EV.append((s["header_end"] + 0.1, end - 0.15, s))
UNCONF = "SEGÚN JUGADORES · SIN CONFIRMAR" if ES else "PLAYER REPORTS · UNCONFIRMED"


def k_in(t, a, b, fade=0.12):
    if t < a or t > b:
        return 0.0
    return min(eback((t - a) / 0.28), 1 - ease((t - (b - fade)) / fade))


def draw_graphic(t, img, a, b, sec):
    global MAP
    k = k_in(t, a, b)
    if k <= 0:
        return
    al = min(1, k); d = ImageDraw.Draw(img); g = sec["graphic"]; kd = g["kind"]; cx = W / 2
    lab = (g.get("label") or "").upper()[:26]
    items = [x.upper()[:24] for x in (g.get("items") or [])][:3]
    foot_y = 860
    if kd in ("logo_gta5", "logo_gta6"):
        paste_logo(img, "logo5.png" if kd == "logo_gta5" else "logo6.png", cx, 330,
                   int((360 if kd == "logo_gta5" else 340) * (0.8 + 0.2 * min(1.05, k))), al)
        foot_y = 470
    elif kd == "counter":
        cy = 620; n0 = max(0, int(g.get("number") or 0))
        d.rounded_rectangle([cx - 330, cy - 170, cx + 330, cy + 170], radius=30, fill=(14, 20, 18, int(185 * al)))
        rr = 1.0 if t > a + 0.35 else ease((t - a) / 0.35)
        d.ellipse([cx - 310 * rr, cy - 150 * rr, cx + 310 * rr, cy + 150 * rr], outline=GREEN + (int(230 * al),), width=5)
        n = min(n0, int(n0 * ease((t - a) / 0.9)))
        s = (g.get("prefix") or "") + f"{n:,}"
        if lab:
            mono_label(d, (cx, cy - 100), lab, al, size=28)
        f = F(FBo, fit(s, FBo, 140, 600))
        m = Image.new("L", (W, H), 0); ImageDraw.Draw(m).text((cx, cy + 10), s, font=f, fill=int(255 * al), anchor="mm")
        img.paste(GREEN + (255,), (0, 0), m.filter(ImageFilter.GaussianBlur(10)).point(lambda v: int(v * 0.6)))
        ImageDraw.Draw(img).text((cx, cy + 10), s, font=f, fill=GREEN + (int(255 * al),), anchor="mm")
        d = ImageDraw.Draw(img); foot_y = cy + 215
    elif kd == "stars":
        tint = Image.new("RGBA", (W, H), (0, 0, 0, 0)); td = ImageDraw.Draw(tint)
        for y in range(0, 760, 8):
            a_ = int(110 * al * (1 - y / 760) ** 1.5)
            td.rectangle([0, y, W / 2, y + 8], fill=(220, 20, 40, a_)); td.rectangle([W / 2, y, W, y + 8], fill=(30, 60, 230, a_))
        img.alpha_composite(tint.filter(ImageFilter.GaussianBlur(40))); d = ImageDraw.Draw(img)
        cy = 640; on = max(1, min(6, int(g.get("number") or 6)))
        for j in range(6):
            kk = min(1, eback((t - a - 0.12 * j) / 0.2)) * al
            if kk > 0:
                d.polygon(star(cx - 5 * 95 / 2 + j * 95, cy, 40 * kk),
                          fill=(255, 255, 255, int(255 * kk)) if j < on else (255, 255, 255, int(70 * kk)))
        if lab:
            mono_label(d, (cx, cy + 90), lab, al, col=WHITE, size=26, box=True)
        foot_y = cy + 170
    elif kd == "buttons":
        rows = items or [lab or "?"]
        cy = 600; hh = 60 + 95 * len(rows)
        d.rounded_rectangle([cx - 330, cy - hh / 2, cx + 330, cy + hh / 2], radius=22, fill=(14, 16, 18, int(215 * al)),
                            outline=GREEN + (int(160 * al),), width=3)
        for j, s in enumerate(rows):
            kk = min(1, eback((t - a - 0.15 * j) / 0.25)) * al
            if kk <= 0:
                continue
            y = cy - hh / 2 + 75 + j * 95; x = cx - 260
            d.ellipse([x - 30, y - 30, x + 30, y + 30], fill=GREEN + (int(255 * kk),))
            d.text((x, y), str(j + 1), font=F(FBo, 34), fill=(10, 14, 12, int(255 * kk)), anchor="mm")
            d.text((x + 55, y), s, font=F(FBo, fit(s, FBo, 44, 500)), fill=(255, 255, 255, int(255 * kk)), anchor="lm")
        foot_y = cy + hh / 2 + 45
    elif kd == "pills":
        rows = items or [lab]
        y0 = 560 - (len(rows) - 1) * 55
        for j, s in enumerate(rows):
            kk = min(1, eback((t - a - 0.14 * j) / 0.25)) * al
            if kk <= 0:
                continue
            f = F(FBo, fit(s, FBo, 46, 700)); tw = d.textlength(s, font=f); y = y0 + j * 110
            d.rounded_rectangle([cx - tw / 2 - 34, y - 44, cx + tw / 2 + 34, y + 44], radius=44,
                                fill=(12, 26, 18, int(225 * kk)), outline=GREEN + (int(230 * kk),), width=4)
            d.text((cx, y), s, font=f, fill=(255, 255, 255, int(255 * kk)), anchor="mm")
        foot_y = y0 + len(rows) * 110 + 10
    elif kd == "map":
        if MAP is None:
            MAP = map_illustration(600, 700)
        s_ = 0.85 + 0.15 * min(1.05, k); mw, mh = int(560 * s_), int(620 * s_); cy = 720  # debajo del título y el emoji
        m = MAP.resize((mw, mh)); md = ImageDraw.Draw(m)
        px, py = mw * 0.58, mh * 0.5; pr = 22 + 10 * (0.5 + 0.5 * math.sin(t * 8))
        md.ellipse([px - pr * 2, py - pr * 2, px + pr * 2, py + pr * 2], fill=(60, 140, 255, 90))
        md.ellipse([px - 14, py - 14, px + 14, py + 14], fill=(255, 255, 255, 255), outline=(20, 90, 220, 255), width=5)
        if lab:
            mono_label(md, (px + 26, py - 54), lab, 1, anchor="lm", col=WHITE, size=24, box=True)
        mono_label(md, (24, 26), "ILUSTRACIÓN" if ES else "ILLUSTRATION", 1, anchor="lm", col=WHITE, size=22, box=True)
        mask = Image.new("L", (mw, mh), 0); ImageDraw.Draw(mask).rounded_rectangle([0, 0, mw - 1, mh - 1], radius=26, fill=int(255 * al))
        x0, y0 = int(cx - mw / 2), int(cy - mh / 2)
        img.paste(m, (x0, y0), mask); d = ImageDraw.Draw(img)
        foot_y = y0 + mh + 40
    if sec.get("unconfirmed"):
        mono_label(d, (cx, foot_y), UNCONF, al, col=(225, 225, 225), size=22, box=True)
    elif sec.get("source") and kd in ("counter", "pills", "buttons"):
        mono_label(d, (cx, foot_y), ("FUENTE: " if ES else "SOURCE: ") + sec["source"].upper()[:30], al,
                   col=(225, 225, 225), size=22, box=True)


def graphics(t, img):
    d = ImageDraw.Draw(img)
    if t < HOOK_END + 0.25:  # gancho: logo GTA VI + título desde el frame 1 con punch-in
        k = 1 + 0.45 * (1 - ease(t / 0.22)); a = 1 - ease((t - HOOK_END) / 0.25); z = 0.8 + 0.2 * min(1.05, k)
        paste_logo(img, "logo6.png", W / 2, 285, int(400 * z), a)
        l1, l2 = JOB["hook_lines"]
        shadow_text(img, (W / 2, 520), l1, F(FB, int(fit(l1, FB, 96, 960) * z)), WHITE, alpha=a)
        shadow_text(img, (W / 2, 625), l2, F(FB, int(fit(l2, FB, 96, 960) * z)), GREEN, alpha=a)
    for n, s in enumerate(SECS):  # títulos "N. TEMA" + emoji 3D
        a0 = s["start"]; b0 = s["header_end"] + 0.9
        for ea, eb, es in EV:
            if es is s and es["graphic"]["kind"] in ("logo_gta5", "logo_gta6"):
                b0 = min(b0, ea - 0.05)
        if a0 - 0.05 <= t <= b0:
            k = eback((t - a0) / 0.28); out = 1 - ease((t - (b0 - 0.15)) / 0.15); al = min(1, k) * out
            num, ttl = f"{n + 1}.", s["heading"].upper()
            f = F(FB, int(fit(num + " " + ttl, FB, 60, 980) * (0.8 + 0.2 * min(1.05, k))))
            wn = d.textlength(num + " ", font=f); wt = d.textlength(ttl, font=f); x0 = W / 2 - (wn + wt) / 2
            shadow_text(img, (x0, 210), num + " ", f, GREEN, anchor="lm", alpha=al)
            shadow_text(img, (x0 + wn, 210), ttl, f, WHITE, anchor="lm", alpha=al)
            ke = eback((t - a0 - 0.12) / 0.3) * out
            if ke > 0.05:
                sz = int(130 * min(1.1, ke)); e = emo(s["emoji"], max(8, sz))
                if al < 1:
                    e = e.copy(); e.putalpha(e.getchannel("A").point(lambda v: int(v * al)))
                img.alpha_composite(e, (int(W / 2 - sz / 2), int(300 - sz / 2 + 40)))
    for a, b, s in EV:
        draw_graphic(t, img, a, b, s)


def captions(t, img):
    for pi, ph in enumerate(PHR):
        a = WORDS[ph[0]][0]; b = WORDS[ph[-1]][1] + 0.18
        if pi + 1 < len(PHR):
            b = min(b + 0.25, WORDS[PHR[pi + 1][0]][0])
        if not (a <= t < b):
            continue
        ws = [WORDS[j][2] for j in ph]
        lines = layout(ws); f = F(FB, CAP_F); d = ImageDraw.Draw(img); sp = d.textlength(" ", font=f)
        y = 1170; idx = 0
        for line in lines:
            lw = sum(d.textlength(w.upper(), font=f) for w in line) + sp * (len(line) - 1)
            x = W / 2 - lw / 2
            for w in line:
                j = ph[idx]; idx += 1
                tw = d.textlength(w.upper(), font=f)
                if WORDS[j][0] <= t:
                    k = eback((t - WORDS[j][0]) / 0.1); fs = F(FB, CAP_F * (0.85 + 0.15 * min(1.1, k)))
                    shadow_text(img, (x + tw / 2, y), w.upper(), fs, kind(w), anchor="mm", sh=0.75, blur=6, off=(0, 4))
                x += tw + sp
            y += CAP_F * 1.08
        return


# ---------------- SFX ----------------
SFX = []


def sfx(t, k, v=1.0):
    SFX.append((max(0.0, t), k, v))


for c in CUT_T:
    sfx(c, "thump", 0.7)
sfx(0.0, "thump", 1.0); sfx(0.05, "pop", 0.9)
for s in SECS:
    sfx(s["start"], "pop", 1.0); sfx(s["start"] + 0.12, "pop2", 0.8)
SHAKES = [0.0] + [s["start"] for s in SECS[1:]]
for a, b, s in EV:
    kd = s["graphic"]["kind"]
    sfx(a, "pop", 0.85)
    if kd == "counter":
        for q in range(18): sfx(a + q * 0.05, "tick", 0.5)
        sfx(a + 0.9, "ding", 0.7)
    elif kd == "stars":
        for j in range(6): sfx(a + 0.12 * j, "tick", 0.8)
        sfx(a + 0.8, "boom", 0.9); SHAKES.append(a + 0.8)
    elif kd in ("buttons", "pills"):
        for j in range(len(s["graphic"].get("items") or [1])): sfx(a + 0.15 * j, "pop2", 0.7)
    elif kd == "map":
        sfx(a + 0.3, "ding", 0.5)


def synth(k):
    rng = np.random.default_rng(abs(hash(k)) % 999)
    if k == "thump":
        n = int(0.35 * SR); tt = np.arange(n) / SR; f = 55 + 70 * np.exp(-tt * 30)
        return 0.9 * np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-tt * 11)
    if k in ("pop", "pop2"):
        n = int(0.08 * SR); tt = np.arange(n) / SR; f0 = 1100 if k == "pop" else 1500
        return 0.55 * np.sin(2 * np.pi * np.cumsum(f0 - 6000 * tt) / SR) * np.exp(-tt * 50)
    if k == "tick":
        n = int(0.03 * SR); tt = np.arange(n) / SR
        return 0.35 * np.sin(2 * np.pi * 3200 * tt) * np.exp(-tt * 160)
    if k == "ding":
        n = int(0.7 * SR); tt = np.arange(n) / SR
        return 0.3 * (np.sin(2 * np.pi * 1568 * tt) + 0.4 * np.sin(2 * np.pi * 2352 * tt)) * np.exp(-tt * 6)
    if k == "boom":
        n = int(1.2 * SR); tt = np.arange(n) / SR; f = 34 + 110 * np.exp(-tt * 14)
        sub = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-tt * 3.2); tr = rng.normal(0, 1, n) * np.exp(-tt * 40) * 0.6
        return 0.95 * np.tanh(1.8 * (sub + tr))
    return np.zeros(1)


MUSIC_DB = -15.0


def load(p):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", p, "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32).astype(np.float64)


def audio(path):
    v = load(JOB["voice"]); n = int(TOTAL * SR) + SR
    out = np.zeros(n); out[:min(n, len(v))] += v[:n]
    fx = np.zeros(n); cache = {}
    for t0, k, vol in SFX:
        x = cache.setdefault(k, synth(k)); i = int(t0 * SR)
        if i < n:
            fx[i:i + len(x)] += vol * x[: n - i]
    mus = load(os.path.join(K, "music.mp3"))[:n]; m = np.zeros(n); m[:len(mus)] = mus
    vr = np.sqrt(np.mean(out[out != 0] ** 2)); mr = np.sqrt(np.mean(m[:len(mus)] ** 2))
    m *= vr / max(mr, 1e-9) * 10 ** (MUSIC_DB / 20)
    fo = int(1.5 * SR); e = int(TOTAL * SR); m[e - fo:e] *= np.linspace(1, 0, fo); m[e:] = 0
    mix = np.nan_to_num(out + 0.30 * fx + m)[: int(TOTAL * SR)]
    pcm = (np.clip(mix / max(1e-9, np.abs(mix).max()) * 0.9, -1, 1) * 32767).astype(np.int16)
    tmp = path + ".raw.wav"
    with wave.open(tmp, "wb") as w_:
        w_.setnchannels(1); w_.setsampwidth(2); w_.setframerate(SR); w_.writeframes(pcm.tobytes())
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", tmp, "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-ar", str(SR),
                    "-ac", "2", path], check=True)
    os.remove(tmp)


def compose(t):
    fr = bg(t)
    j = max(i for i in range(len(SHOTS)) if SH_T[i] <= t + 1e-6)
    z = 1 + 0.045 * min(1, (t - SH_T[j]) / max(0.3, min(TOTAL, SH_T[j + 1]) - SH_T[j]))
    img = Image.fromarray(fr.astype(np.uint8))
    if z > 1.001:
        zw, zh = int(W * z), int(H * z)
        img = img.resize((zw, zh), Image.BILINEAR).crop(((zw - W) // 2, (zh - H) // 2, (zw - W) // 2 + W, (zh - H) // 2 + H))
    img = img.convert("RGBA")
    lay = Image.new("RGBA", (W, H), (0, 0, 0, 0)); graphics(t, lay)
    img.alpha_composite(lay); captions(t, img)
    hs = [s for s in SHAKES if 0 <= t - s < 0.35]
    if hs:
        amp = 22 * (1 - (t - hs[0]) / 0.35); dx, dy = int(random.uniform(-amp, amp)), int(random.uniform(-amp, amp))
        img = img.resize((int(W * 1.04), int(H * 1.04))).crop((int(W * .02) + dx, int(H * .02) + dy, int(W * .02) + dx + W, int(H * .02) + dy + H))
    return img.convert("RGB")


if __name__ == "__main__":
    a = sys.argv
    if "--bg" in a:
        build_bg(); print("bg ok", len(SHOTS), "tomas"); sys.exit()
    if "--stills" in a:
        ts = [0.05, 1.0] + [s["header_end"] + 0.2 for s in SECS] + [e[0] + 1.0 for e in EV] + [CTA + 0.5, TOTAL - 0.1]
        ims = []
        for x in ts[:12]:
            _BG.clear(); ims.append(compose(x).resize((270, 480)))
        S = Image.new("RGB", (270 * 6, 480 * ((len(ims) + 5) // 6)))
        for j, im in enumerate(ims):
            S.paste(im, ((j % 6) * 270, (j // 6) * 480))
        S.save(os.path.join(OUTD, "sheet.jpg"), quality=82); print("stills ok"); sys.exit()
    NF = int(TOTAL * FPS)
    if "--part" in a:
        i, n = int(a[a.index("--part") + 1]), int(a[a.index("--part") + 2])
        f0, f1 = NF * i // n, NF * (i + 1) // n
        vt = OUT + f".part{i}.mp4"
        p = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
                              "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "medium", "-crf", "19",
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
                        "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-shortest", "-movflags",
                        "+faststart", OUT], check=True)
        print("OK", OUT); sys.exit()
