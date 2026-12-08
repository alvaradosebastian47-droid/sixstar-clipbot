"""Render vertical 9:16 de TOGI: recorte que sigue la cara + subtítulos grandes palabra por palabra + marca.

Los videos de TOGI son vlogs de cámara (no "webcam + juego"), así que en vez del diseño de SIX STAR
se recorta una franja vertical del cuadro que sigue a la cara principal:
- La cámara virtual se queda QUIETA mientras la cara esté dentro de la zona central (sin temblor).
- Si la cara se sale de esa zona, se desplaza suave (~0,5 s).
- En un cambio de toma (la cara salta de golpe) se corta directo, sin barrido.
- Sin cara (paisaje, carro, pantalla del casino): se queda en el centro o donde estaba.

python -m clipbot.togi.render cfg.json   ->  <dir>/clip_togi.mp4
cfg: dir, src, ss, to, accent[r,g,b], brand, subs(bool), lang, fps(opcional)
"""
import json
import os
import re
import subprocess
import sys

import numpy as np

from .. import media
from ..config import ASSETS

W, H = 1080, 1920
# GPU (PC de Sebastian, NVIDIA): CLIPBOT_GPU=1 -> todo se arma a 30 fps, al final RIFE (rife-ncnn-vulkan) lo lleva a
# 60 fps en la GPU y se codifica con NVENC. Sin GPU (VPS): minterpolate en CPU + libx264.
GPU = os.environ.get("CLIPBOT_GPU") == "1"
RIFE = os.environ.get("CLIPBOT_RIFE", "rife-ncnn-vulkan")
BASE_FPS = 30 if GPU else 60
MI = "minterpolate=fps=60:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1:scd=fdiff:scd_threshold=8"


def venc(crf=12, preset="slow", final=False):
    """Codificador de video. Intermedios casi sin pérdida (para no perder calidad en cada paso); el encode final
    a bitrate alto compatible con TikTok/IG/Shorts (~45-50 Mbps a 1440p60). NVENC en GPU, libx264 en CPU."""
    if GPU:
        if final:
            return ["-c:v", "h264_nvenc", "-preset", "p7", "-tune", "hq", "-rc", "vbr", "-cq", "14", "-b:v", "45M",
                    "-maxrate", "60M", "-bufsize", "90M", "-profile:v", "high", "-pix_fmt", "yuv420p"]
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "constqp", "-qp", "8", "-pix_fmt", "yuv420p"]
    if final:
        return ["-c:v", "libx264", "-profile:v", "high", "-preset", preset, "-crf", "14", "-maxrate", "60M",
                "-bufsize", "90M", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "fast", "-crf", "6", "-pix_fmt", "yuv420p"]


def interp_filter(src_fps):
    if GPU:
        return "fps=30,"  # RIFE lo duplica a 60 al final
    return f"{MI}," if (src_fps or 30) < 50 else "fps=60,"


def rife60(path):
    """Duplica los cuadros (30 -> 60 fps) con RIFE en la GPU y vuelve a codificar con NVENC. Reemplaza `path`."""
    import glob
    import shutil
    d = path + "_rife"
    shutil.rmtree(d, ignore_errors=True)
    din, dout = os.path.join(d, "in"), os.path.join(d, "out")
    os.makedirs(din)
    os.makedirs(dout)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", path, "-fps_mode", "passthrough",
                    os.path.join(din, "%08d.png")], check=True)
    n = len(glob.glob(os.path.join(din, "*.png")))
    model = os.environ.get("CLIPBOT_RIFE_MODEL", os.path.join(os.path.dirname(RIFE), "rife-v4.6"))
    subprocess.run([RIFE, "-i", din, "-o", dout, "-n", str(2 * n), "-m", model, "-f", "%08d.png"], check=True,
                   timeout=3600)
    tmp = path + ".60.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-framerate", "60", "-i", os.path.join(dout, "%08d.png"),
                    "-i", path, "-map", "0:v", "-map", "1:a?", "-c:a", "copy", *venc(final=True), "-r", "60",
                    "-shortest", "-movflags", "+faststart", tmp], check=True, timeout=3600)
    os.replace(tmp, path)
    shutil.rmtree(d, ignore_errors=True)
    return path


def track_face(src, info, ss, to, step=0.25):
    """Centro x (en píxeles de la fuente) de la cara principal cada `step` s: [(t_rel, cx o None)]."""
    out = []
    t = ss
    prev = None
    while t < to:
        img = media._read_frame(src, t, info["w"], info["h"])
        cx = None
        if img is not None:
            fs = [f for f in media._faces(img) if f[2] > info["w"] * 0.03]
            if fs:
                # la cara más grande; si hay varias parecidas, la más cercana a la anterior (no saltar entre personas)
                big = max(f[2] for f in fs)
                fs = [f for f in fs if f[2] >= big * 0.7]
                f = min(fs, key=lambda f: abs(f[0] + f[2] / 2 - prev)) if prev is not None else max(fs, key=lambda f: f[2])
                cx = f[0] + f[2] / 2
                prev = cx
        out.append((round(t - ss, 3), cx))
        t += step
    return out


def camera_path(track, src_w, crop_w, dead=0.18, pan_s=0.5, cut_jump=0.30):
    """Keyframes [(t, x_izquierda)] de la franja de ancho `crop_w`.

    dead: la cara puede moverse ±dead*crop_w del centro sin que la cámara se mueva.
    cut_jump: si la cara salta más de cut_jump*src_w entre dos muestras, es cambio de toma -> corte directo.
    """
    lim = lambda x: float(min(max(0, x), src_w - crop_w))
    # rellena huecos sin cara con el último valor conocido (o el centro)
    xs, last = [], None
    first = next((c for _, c in track if c is not None), src_w / 2)
    for t, c in track:
        last = c if c is not None else (last if last is not None else first)
        xs.append((t, last))
    # mediana móvil de 3 para quitar falsos positivos sueltos
    sm = []
    for i, (t, c) in enumerate(xs):
        w = [x for _, x in xs[max(0, i - 1):i + 2]]
        sm.append((t, float(np.median(w))))
    keys = []
    cam = lim(sm[0][1] - crop_w / 2) if sm else lim(src_w / 2 - crop_w / 2)
    keys.append((0.0, cam))
    prev_c = sm[0][1] if sm else None
    busy_until = -1.0
    for t, c in sm:
        if prev_c is not None and abs(c - prev_c) > cut_jump * src_w:
            # cambio de toma: corte directo
            new = lim(c - crop_w / 2)
            if new != cam:
                keys.append((max(t - 0.001, keys[-1][0] + 0.001), cam))
                keys.append((t, new))
                cam = new
            busy_until = t
        elif t >= busy_until:
            center = cam + crop_w / 2
            if abs(c - center) > dead * crop_w:
                new = lim(c - crop_w / 2)
                if abs(new - cam) > 2:
                    keys.append((t, cam))
                    keys.append((t + pan_s, new))
                    cam = new
                    busy_until = t + pan_s
        prev_c = c
    # quita keyframes fuera de orden o duplicados
    clean = []
    for t, x in keys:
        if clean and t <= clean[-1][0]:
            continue
        clean.append((round(t, 3), round(x, 1)))
    return clean


def crop_expr(keys):
    """Expresión de ffmpeg para x(t): lineal entre keyframes (con suavizado ease in-out)."""
    if len(keys) == 1:
        return str(int(keys[0][1]))
    expr = str(int(keys[-1][1]))
    for (t0, x0), (t1, x1) in reversed(list(zip(keys, keys[1:]))):
        if x0 == x1:
            seg = f"{x0:.1f}"
        else:
            p = f"((t-{t0})/{t1 - t0:.3f})"
            seg = f"({x0:.1f}+({x1 - x0:.1f})*(3*{p}*{p}-2*{p}*{p}*{p}))"
        expr = f"if(lt(t,{t1}),{seg},{expr})"
    return f"if(lt(t,{keys[0][0]}),{keys[0][1]:.1f},{expr})"


def subs_ass(wav, lang, accent, out, size=100, margin_v=560):
    """Subtítulos palabra por palabra (grupos de hasta 3, palabra activa en el color de marca)."""
    from faster_whisper import WhisperModel
    wm = WhisperModel("small", device=os.environ.get("CLIPBOT_WHISPER_DEVICE", "cpu"), compute_type="int8")
    sg, _ = wm.transcribe(wav, language=lang, word_timestamps=True, vad_filter=True)
    words = [w for s in sg for w in (s.words or []) if w.word.strip()]

    def at(t):
        t = max(0, t)
        return "%d:%02d:%02d.%02d" % (t // 3600, (t % 3600) // 60, int(t % 60), int((t * 100) % 100))
    hx = "&H00%02X%02X%02X" % (accent[2], accent[1], accent[0])
    clean = lambda s: re.sub(r"[{}\\]", "", s.strip().upper())
    ev, i = [], 0
    while i < len(words):
        g = words[i:i + 3]
        # no juntar palabras separadas por una pausa
        for k in range(1, len(g)):
            if g[k].start - g[k - 1].end > 0.6:
                g = g[:k]
                break
        for k, w in enumerate(g):
            st = w.start
            en = g[k + 1].start if k + 1 < len(g) else w.end + 0.15
            txt = " ".join(("{\\c%s}%s{\\c&H00FFFFFF}" % (hx, clean(x.word))) if j == k else clean(x.word)
                           for j, x in enumerate(g))
            ev.append("Dialogue: 0,%s,%s,S,,0,0,0,,%s" % (at(st), at(en), txt))
        i += len(g)
    ass = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\n\n[V4+ Styles]\n"
           "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
           "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
           "MarginR, MarginV, Encoding\n"
           f"Style: S,Montserrat ExtraBold,{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,7,3,2,70,70,{margin_v},1\n\n"
           "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n" + "\n".join(ev) + "\n")
    with open(out, "w", encoding="utf-8") as f:
        f.write(ass)
    return out, " ".join(w.word.strip() for w in words)


def overlay_png(cfg, out, W=W, H=H):
    """Marca discreta arriba a la derecha (logo redondo opcional + @ de la cuenta)."""
    from PIL import Image, ImageDraw, ImageFont, ImageChops
    b = cfg.get("brand") or {}
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    text = b.get("handle") or ""
    f = ImageFont.truetype(os.path.join(ASSETS, "fonts", "Montserrat-ExtraBold.ttf"), 30)
    d = ImageDraw.Draw(ov)
    tw = d.textlength(text, font=f) if text else 0
    x_right, y = W - 48, (300 if H > W * 1.3 else 36)
    logo = b.get("logo")
    if logo and not os.path.isabs(logo):
        logo = os.path.join(os.path.dirname(ASSETS), logo)
    lay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ld = ImageDraw.Draw(lay)
    if logo and os.path.exists(logo):
        lg = Image.open(logo).convert("RGBA").resize((56, 56), Image.LANCZOS)
        mk = Image.new("L", lg.size, 0)
        ImageDraw.Draw(mk).ellipse([0, 0, 55, 55], fill=255)
        lg.putalpha(ImageChops.multiply(lg.getchannel("A"), mk))
        lay.alpha_composite(lg, (int(x_right - 56), y))
        x_right -= 56 + 12
    if text:
        ld.text((x_right - tw, y + 28), text, font=f, fill=(255, 255, 255, 255), anchor="lm",
                stroke_width=3, stroke_fill=(0, 0, 0, 255))
    a = lay.getchannel("A").point(lambda v: int(v * b.get("opacity", 0.75)))
    lay.putalpha(a)
    ov.alpha_composite(lay)
    ov.save(out)
    return out


BAD_WORDS = ("fuck", "shit", "bitch", "nigga", "nigger", "cunt", "dick", "pussy", "fag", "retard", "whore", "slut")


def censor(word):
    """F*** / SH*T: primera letra visible y el resto con asteriscos (se conserva la puntuación)."""
    low = word.lower()
    for b in BAD_WORDS:
        i = low.find(b)
        if i >= 0:
            return word[:i + 1] + "*" * (len(b) - 1) + word[i + len(b):]
    return word


def _grad_text(text, W, size=86, top=(47, 123, 255), bottom=(255, 255, 255), stroke=7):
    """Imagen RGBA del texto en negrita con relleno degradado vertical (azul arriba, blanco abajo) y borde negro."""
    from PIL import Image, ImageDraw, ImageFont
    f = ImageFont.truetype(os.path.join(ASSETS, "fonts", "Montserrat-ExtraBold.ttf"), size)
    while f.getlength(text) > W - 120 and size > 40:
        size -= 4
        f = ImageFont.truetype(os.path.join(ASSETS, "fonts", "Montserrat-ExtraBold.ttf"), size)
    tw, th = int(f.getlength(text)) + 4 * stroke, int(size * 1.4) + 2 * stroke
    mask = Image.new("L", (tw, th), 0)
    ImageDraw.Draw(mask).text((2 * stroke, stroke), text, font=f, fill=255)
    outline = Image.new("L", (tw, th), 0)
    ImageDraw.Draw(outline).text((2 * stroke, stroke), text, font=f, fill=255, stroke_width=stroke, stroke_fill=255)
    bbox = mask.getbbox() or (0, 0, tw, th)
    grad = Image.new("RGBA", (tw, th))
    y0, y1 = bbox[1], max(bbox[1] + 1, bbox[3])
    px = []
    for y in range(th):
        k = min(1.0, max(0.0, (y - y0) / (y1 - y0)))
        px.append(tuple(int(top[i] + (bottom[i] - top[i]) * k) for i in range(3)) + (255,))
    for y, col in enumerate(px):
        grad.paste(col, (0, y, tw, y + 1))
    out = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    out.paste((0, 0, 0, 255), (0, 0, tw, th), outline)
    out.paste(grad, (0, 0), mask)
    return out


SERIF = next((p for p in (os.path.join(ASSETS, "fonts", "PlayfairDisplay-Variable.ttf"),
                           os.path.join(ASSETS, "fonts", "PlayfairDisplay-Black.woff")) if os.path.exists(p)), None)


def _serif_blue(text, W, H, scale=1.0, seed=0):
    """Estilo @clipsoftogurt: serif Didone (Playfair Display Black), relleno azul con degradado #2B6CB0 -> #8FE0FF
    y textura suave tipo agua, glow claro fino, sombra oscura leve, sin borde duro. Letras de ~5 % del alto."""
    from PIL import Image, ImageDraw, ImageFont, ImageFilter
    size = int(H * 0.05 / 0.72 * scale)  # altura de mayúscula ~72 % del tamaño de fuente
    if SERIF:
        f = ImageFont.truetype(SERIF, size)
        try:
            f.set_variation_by_name("Black")
        except Exception:
            pass
    else:
        f = ImageFont.truetype(os.path.join(ASSETS, "fonts", "Montserrat-ExtraBold.ttf"), int(size * 0.9))
    pad = 16
    tw, th = int(f.getlength(text)) + 2 * pad, int(size * 1.5) + 2 * pad
    mask = Image.new("L", (tw, th), 0)
    ImageDraw.Draw(mask).text((pad, pad), text, font=f, fill=255)
    bb = mask.getbbox() or (0, 0, tw, th)
    rng = np.random.default_rng(seed)
    # degradado vertical + textura de baja frecuencia (manchas claras/oscuras)
    yy = np.clip((np.arange(th)[:, None] - bb[1]) / max(1, bb[3] - bb[1]), 0, 1)
    top, bot = np.array([0x2B, 0x6C, 0xB0], float), np.array([0x8F, 0xE0, 0xFF], float)
    col = top + (bot - top) * yy[..., None]
    noise = Image.fromarray((rng.random((max(2, th // 12), max(2, tw // 12))) * 255).astype(np.uint8))
    noise = np.asarray(noise.resize((tw, th), Image.BICUBIC), float) / 255 - 0.5
    col = np.clip(col * (1 + 0.35 * noise[..., None]) + 40 * noise[..., None], 0, 255)
    fill = Image.fromarray(np.dstack([col.astype(np.uint8), np.asarray(mask)]), "RGBA")
    glow = mask.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(3))
    shadow = mask.filter(ImageFilter.GaussianBlur(6))
    out = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    out.paste((0, 0, 0, 255), (3, 4, tw, th), shadow.point(lambda v: int(v * 0.35)).crop((0, 0, tw - 3, th - 4)))
    out.alpha_composite(Image.merge("RGBA", (*[Image.new("L", (tw, th), 245)] * 3, glow.point(lambda v: int(v * 0.6)))))
    out.alpha_composite(fill)
    return out


def _capcut_mask(text, W, H, scale=1.0):
    """Máscara (blanco sobre transparente) de UNA palabra grande en sans muy gruesa. El render la rellena con el
    mismo video en negativo, desaturado y aclarado hacia azul claro (estilo CapCut que mandó Sebastian)."""
    from PIL import Image, ImageDraw, ImageFont
    fp = os.path.join(ASSETS, "fonts", "Montserrat-ExtraBold.ttf")
    size = int(W * 0.30 * scale)               # 3 letras ~ 65 % del ancho
    f = ImageFont.truetype(fp, size)
    while f.getlength(text) > W * 0.88 * scale and size > 40:
        size -= 6
        f = ImageFont.truetype(fp, size)
    tw, th = int(f.getlength(text)) + 20, int(size * 1.25) + 20
    im = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    ImageDraw.Draw(im).text((10, 10), text, font=f, fill=(255, 255, 255, 255))
    bb = im.getbbox()
    return im.crop(bb) if bb else im


def subs_gradient(wav, lang, out_mov, W, H, fps, dur, center_y=0.55, max_words=2, style="gradient"):
    """Subtítulos palabra por palabra estilo edits de TOGI: centro, MAYÚSCULAS, degradado azul->blanco, sin caja,
    groserías censuradas. Se arma un video con transparencia (una imagen por grupo de palabras)."""
    from PIL import Image
    from faster_whisper import WhisperModel
    wm = WhisperModel("small", device=os.environ.get("CLIPBOT_WHISPER_DEVICE", "cpu"), compute_type="int8")
    sg, _ = wm.transcribe(wav, language=lang, word_timestamps=True, vad_filter=True)
    words = [w for s in sg for w in (s.words or []) if w.word.strip()]
    d = os.path.dirname(out_mov)
    sd = os.path.join(d, "subs_png")
    os.makedirs(sd, exist_ok=True)
    blank = os.path.join(sd, "blank.png")
    Image.new("RGBA", (W, H), (0, 0, 0, 0)).save(blank)
    ref = style in ("serif_blue", "capcut_negative")
    if ref:
        # medido cuadro por cuadro en @clipsoftogurt (ver ejemplos/subs_animacion_ref.md): 1 palabra, centrada,
        # centro vertical ~50 % del alto, aparece ~2 cuadros (60 fps) después del inicio de la palabra
        max_words, center_y = 1, 0.50
    lag, hold, gap_max = (2 / 60, 0.30, 0.5) if ref else (0.0, 0.2, 0.6)
    snapf = (lambda x: round(x * fps) / fps) if ref else (lambda x: x)
    # grupos de 1-2 palabras; una pausa corta el grupo
    groups, i = [], 0
    while i < len(words):
        g = words[i:i + max_words]
        for k in range(1, len(g)):
            if g[k].start - g[k - 1].end > 0.35:
                g = g[:k]
                break
        groups.append(g)
        i += len(g)
    lines, t = [], 0.0
    for n, g in enumerate(groups):
        # la palabra se queda hasta que entra la siguiente (corte seco, sin hueco); solo en una pausa
        # de más de gap_max s se quita `hold` s después de terminar
        st = max(t, snapf(g[0].start + lag))
        en = snapf(groups[n + 1][0].start + lag) if n + 1 < len(groups) and \
            groups[n + 1][0].start - g[-1].end < gap_max else snapf(g[-1].end + hold)
        en = min(en, dur)
        if en - st < 0.04:
            continue
        if st > t:
            lines += [f"file '{blank}'", f"duration {st - t:.3f}"]
        txt = " ".join(censor(re.sub(r"[^\w'*!?.,$%-]", "", w.word.strip())).upper() for w in g).strip()
        if style in ("serif_blue", "capcut_negative"):
            txt = txt.strip(".,!?")
        # sin animación de entrada ni de salida: la palabra aparece entera en su primer cuadro y se cambia
        # en seco por la siguiente (así lo hace la referencia, medido cuadro por cuadro)
        steps = [1.0]
        for j, sc in enumerate(steps):
            im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            if txt:
                ti = _serif_blue(txt, W, H, sc, seed=n) if style == "serif_blue" else \
                    _capcut_mask(txt, W, H, sc) if style == "capcut_negative" else _grad_text(txt, W)
                im.alpha_composite(ti, ((W - ti.width) // 2, int(H * center_y - ti.height / 2)))
            p = os.path.join(sd, f"s{n:03d}_{j}.png")
            im.save(p)
            d_ = 1 / fps if j < len(steps) - 1 else (en - st) - (len(steps) - 1) / fps
            lines += [f"file '{p}'", f"duration {d_:.4f}"]
        t = en
    if t < dur:
        lines += [f"file '{blank}'", f"duration {dur - t:.3f}"]
    lines.append(f"file '{blank}'")
    lst = os.path.join(d, "subs.ffconcat")
    with open(lst, "w") as f:
        f.write("ffconcat version 1.0\n" + "\n".join(lines) + "\n")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-r", str(fps),
                    "-t", f"{dur:.3f}", "-c:v", "png", "-pix_fmt", "rgba", out_mov], check=True, timeout=3600)
    return out_mov


def render(c):
    W, H = c.get("size") or (1080, 1920)
    o, src, ss = c["dir"], c["src"], float(c["ss"])
    dur = round(float(c["to"]) - ss, 3)
    info = media.probe(src)
    sw, sh = info["w"], info["h"]
    # franja 9:16 de la altura completa (si la fuente ya es vertical, se usa tal cual)
    crop_w = min(sw, int(sh * W / H)) // 2 * 2
    crop_h = sh // 2 * 2
    if crop_w < sw:
        tr = track_face(src, info, ss, ss + dur)
        keys = camera_path(tr, sw, crop_w)
        xexpr = crop_expr(keys)
    else:
        keys, xexpr = [(0, 0)], "0"
    with open(os.path.join(o, "camera.json"), "w") as f:
        json.dump(keys, f)
    # siempre 60 fps: si la fuente es de menos de 50 fps se interpola (movimiento compensado), como SIX STAR/SV1ONE
    fps = BASE_FPS
    interp = interp_filter(info["fps"])
    accent = tuple(c.get("accent", [255, 200, 0]))
    ovp = overlay_png(c, os.path.join(o, "ov_togi.png"), W, H)
    subf, extra_in, subov = "", [], ""
    if c.get("subs", True) and c.get("subs_style") == "gradient":
        wav = os.path.join(o, "sub.wav")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(ss), "-t", str(dur), "-i", src, "-ac", "1",
                        "-ar", "16000", wav], check=True)
        st_ = c.get("subs_font_style", "capcut_negative")
        mov = subs_gradient(wav, c.get("lang", "en"), os.path.join(o, "subs.mov"), W, H, fps, dur, style=st_)
        extra_in = ["-i", mov]
        if st_ == "capcut_negative":
            # letras = el mismo cuadro en negativo, sin color, aclarado y con tinte azul claro (sin borde ni sombra)
            subov = ("[vs];[vs]split[vx][vy];[vy]negate,hue=s=0,colorchannelmixer=rr=0.80:gg=0.91:bb=1.0,"
                     "eq=brightness=0.05:contrast=0.92[neg];[2:v]format=rgba,alphaextract[mk];"
                     "[neg][mk]alphamerge[txt];[vx][txt]overlay=0:0:eof_action=pass")
        else:
            subov = "[vs];[vs][2:v]overlay=0:0:eof_action=pass"
    elif c.get("subs", True):
        wav = os.path.join(o, "sub.wav")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(ss), "-t", str(dur), "-i", src, "-ac", "1",
                        "-ar", "16000", wav], check=True)
        ass, _ = subs_ass(wav, c.get("lang", "en"), accent, os.path.join(o, "subs.ass"))
        esc = lambda q: q.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        subf = f",ass='{esc(ass)}':fontsdir='{esc(os.path.join(ASSETS, 'fonts'))}'"
    # volumen: -14 LUFS en dos pasadas
    r = subprocess.run(["ffmpeg", "-hide_banner", "-ss", str(ss), "-t", str(dur), "-i", src, "-af",
                        "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"],
                       capture_output=True, text=True).stderr
    m = json.loads(r[r.rfind("{"):r.rfind("}") + 1])
    ln = "anull" if "inf" in str(m.get("input_i")) else (f"loudnorm=I=-14:TP=-1.5:LRA=11:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
          f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true")
    fc = (f"[0:v]setpts=PTS-STARTPTS,crop={crop_w}:{crop_h}:'{xexpr}':{(sh - crop_h) // 2},"
          f"scale={W}:{H}:flags=lanczos,{interp}unsharp=5:5:0.4:5:5:0.0,setsar=1[v0];"
          f"[v0][1:v]overlay=0:0{subf}{subov},format=yuv420p[vout];"
          f"[0:a]asetpts=PTS-STARTPTS,{ln},aresample=48000,aformat=channel_layouts=stereo[aout]")
    out = os.path.join(o, c.get("out", "clip_togi.mp4"))
    cmd = ["ffmpeg", "-v", "error", "-y", "-ss", str(ss), "-t", str(dur), "-i", src, "-loop", "1", "-i", ovp,
           *extra_in, "-filter_complex", fc, "-map", "[vout]", "-map", "[aout]", "-t", str(dur), "-r", str(fps),
           *venc(final=c.get("final", True) and not GPU), "-color_primaries", "bt709", "-color_trc", "bt709",
           "-colorspace", "bt709", "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-ac", "2",
           "-movflags", "+faststart", out]
    subprocess.run(cmd, check=True, timeout=3600)
    if GPU and c.get("final", True):
        rife60(out)
    return out


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as f:
        print("done", render(json.load(f)))
