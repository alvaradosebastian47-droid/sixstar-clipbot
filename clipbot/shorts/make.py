"""Hace y publica un Short de tips de GTA 6 de principio a fin.

python -m clipbot.shorts.make es [--dry-run]     # uno en español (dry-run: no publica)
python -m clipbot.shorts.make en
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import traceback

from .. import config as C, db, notify
from ..db import DB, open_db
from ..publish import youtube, uploadpost
from . import library, voice, writer

NUM = {"es": ("Número", ["uno", "dos", "tres", "cuatro", "cinco"]),
       "en": ("Number", ["one", "two", "three", "four", "five"])}
HOOK_TAGS = ["action", "chase", "supercar", "explosion", "shooting", "police", "cars", "driving"]


def log(*a):
    print(time.strftime("%H:%M:%S"), "[shorts]", *a, flush=True)


def conn():
    return open_db("create table if not exists shorts(lang text, topic text, title text, url text, ts real, day text)")


def recent_topics(days=45):
    with conn() as c:
        return [r[0] for r in c.execute("select topic from shorts where ts>? order by ts desc",
                                        (time.time() - days * 86400,))]


def narration(spec, lang):
    """Texto completo de la voz y los offsets de carácter de cada parte."""
    word, nums = NUM[lang]
    text = spec["intro"].strip()
    marks = {"hook_end": len(text), "points": []}
    for i, p in enumerate(spec["points"]):
        text += " "
        start = len(text)
        head = f"{word} {nums[i]}: {p['say_heading'].strip().rstrip('.!?')}."
        text += head
        hend = len(text)
        text += " " + p["narration"].strip()
        marks["points"].append((start, hend))
    text += " "
    marks["cta"] = len(text)
    text += spec["cta"].strip()
    return text, marks


def trim_pauses(vpath, words, out):
    """Recorta silencios largos de la voz (0,14 s entre palabras, 0,30 s antes de cada "Número") y
    reajusta los tiempos de las palabras. Deja margen tras cada palabra para no comerse consonantes finales."""
    cuts = []
    for i in range(len(words) - 1):
        a, b = words[i][1] + 0.06, words[i + 1][0] - 0.03
        keep = 0.30 if words[i + 1][2].startswith(("Número", "Number")) else 0.14
        if b - a > keep + 0.04:
            cuts.append((a + keep / 2, b - keep / 2))
    if not cuts:
        return vpath, words

    def mp(t):
        s = 0.0
        for a, b in cuts:
            if t >= b: s += b - a
            elif t > a: s += t - a
        return t - s
    sr = 44100
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", vpath, "-f", "f32le", "-ac", "1", "-ar", str(sr), "-"],
                         capture_output=True, check=True).stdout
    import numpy as np
    import wave
    v = np.frombuffer(raw, np.float32).astype(np.float64)
    keepseg, prev, fade = [], 0.0, int(0.012 * sr)
    for a, b in cuts:
        keepseg.append((prev, a)); prev = b
    keepseg.append((prev, len(v) / sr))
    parts = []
    for a, b in keepseg:
        seg = v[int(a * sr):int(b * sr)].copy()
        if len(seg) > 2 * fade:
            seg[:fade] *= np.linspace(0, 1, fade); seg[-fade:] *= np.linspace(1, 0, fade)
        parts.append(seg)
    pcm = (np.clip(np.concatenate(parts), -1, 1) * 32767).astype(np.int16)
    tmp = out + ".wav"
    with wave.open(tmp, "wb") as w_:
        w_.setnchannels(1); w_.setsampwidth(2); w_.setframerate(sr); w_.writeframes(pcm.tobytes())
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", tmp, "-b:a", "192k", out], check=True)
    os.remove(tmp)
    return out, [(mp(s), mp(e), w, i0) for s, e, w, i0 in words]


def timing(words, marks):
    """Pasa los offsets de carácter a segundos usando las palabras con su índice de carácter."""
    def t_start(off):
        return next((s for s, e, w, i0 in words if i0 + len(w) > off), words[-1][0])

    def t_end(off):
        best = words[0][1]
        for s, e, w, i0 in words:
            if i0 < off:
                best = e
        return best
    return {"hook_end": t_end(marks["hook_end"]),
            "points": [(t_start(a), t_end(b)) for a, b in marks["points"]],
            "cta": t_start(marks["cta"])}


def plan_footage(spec):
    used = []
    allt = [t for p in spec["points"] for t in p["footage"]]
    hook = library.pick(HOOK_TAGS + allt[:4], 5)
    used += [h[0] for h in hook]
    per = []
    for p in spec["points"]:
        pool = []
        if p["graphic"]["kind"] == "logo_gta5":
            pool += library.pick(["character", "city"], 2, exclude=used, gta5=True)
        pool += library.pick(p["footage"], 4, exclude=used + [x[0] for x in pool])
        used += [x[0] for x in pool]
        per.append(pool)
    return hook, per, used


def render(job_path, procs):
    py = [sys.executable, "-m", "clipbot.shorts.render", job_path]
    cwd = C.ROOT
    subprocess.run(py + ["--bg"], check=True, cwd=cwd, timeout=900)
    ps = [subprocess.Popen(py + ["--part", str(i), str(procs)], cwd=cwd) for i in range(procs)]
    for p in ps:
        if p.wait(timeout=3600) != 0:
            raise RuntimeError("falló una parte del render")
    subprocess.run(py + ["--mux", str(procs)], check=True, cwd=cwd, timeout=900)


def qa(video, total):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                        "stream=r_frame_rate,width,height:format=duration", "-of", "json", video],
                       capture_output=True, text=True)
    j = json.loads(r.stdout)
    st, dur = j["streams"][0], float(j["format"]["duration"])
    if st["r_frame_rate"] != "60/1" or (st["width"], st["height"]) != (1080, 1920):
        raise RuntimeError(f"formato raro: {st}")
    if abs(dur - total) > 1.5 or dur < 15:
        raise RuntimeError(f"duración rara: {dur:.1f}s (esperado {total:.1f}s)")
    y = subprocess.run(["ffmpeg", "-v", "error", "-i", video, "-frames:v", "1", "-vf", "scale=64:-2,format=gray",
                        "-f", "rawvideo", "-"], capture_output=True).stdout
    if y and sum(y) / len(y) < 25:
        raise RuntimeError("el primer cuadro está casi negro")
    return dur


def make(cfg, lang, dry=False):
    S = cfg.get("shorts", {})
    keys = cfg["keys"]
    if not keys.get("elevenlabs_api_key"):
        raise RuntimeError("falta elevenlabs_api_key en config.yaml")
    day = C.now(cfg).strftime("%Y-%m-%d")
    wd = os.path.join(cfg["workdir"], f"short-{day}-{lang}-{int(time.time())}")
    os.makedirs(wd, exist_ok=True)
    t0 = time.time()
    # 1) tema + investigación + guion
    notes = writer.research(cfg, lang, day, recent_topics())
    open(os.path.join(wd, "notes.md"), "w", encoding="utf-8").write(notes)
    spec = writer.script(cfg, lang, notes)
    json.dump(spec, open(os.path.join(wd, "spec.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    log(lang, "guion:", spec["topic"])
    # 2) voz con tiempos por carácter
    text, marks = narration(spec, lang)
    vid = S.get("voice_id") or voice.find_voice(keys["elevenlabs_api_key"], S.get("voice_name", "David"))
    vpath = os.path.join(wd, "voz.mp3")
    chars, st, en = voice.tts(keys["elevenlabs_api_key"], vid, text, vpath, lang, S.get("voice_speed", 1.07))
    words = voice.words(chars, st, en)
    vpath, words = trim_pauses(vpath, words, os.path.join(wd, "voz_cortada.mp3"))
    tm = timing(words, marks)
    total = min(words[-1][1] + 0.9, 70.0)
    # 3) tomas
    hook, per, used = plan_footage(spec)
    if len(hook) < 3 or any(len(p) < 2 for p in per):
        raise RuntimeError("no hay suficientes tomas en la biblioteca")
    secs = []
    for i, (p, (s, he), pool) in enumerate(zip(spec["points"], tm["points"], per)):
        secs.append({"start": s, "header_end": he, "heading": p["heading"], "emoji": p["emoji"],
                     "graphic": p["graphic"], "unconfirmed": p["unconfirmed"], "source": p["source"],
                     "shots": [[x[1], x[2]] for x in pool]})
    job = {"kit": library.KIT, "dir": wd, "lang": lang, "voice": vpath, "words": [list(w[:3]) for w in words],
           "total": total, "hook_end": tm["hook_end"], "sections": secs, "cta_start": tm["cta"],
           "hook_lines": [spec["hook_line1"].upper(), spec["hook_line2"].upper()],
           "hook_shots": [[x[1], x[2]] for x in hook], "green": spec["green_words"], "red": spec["red_words"]}
    jp = os.path.join(wd, "job.json")
    json.dump(job, open(jp, "w", encoding="utf-8"), ensure_ascii=False)
    # 4) render + control de calidad
    render(jp, int(S.get("render_procs", 2)))
    video = os.path.join(wd, "short.mp4")
    dur = qa(video, total)
    library.mark_used(used)
    log(lang, f"render listo {dur:.1f}s en {(time.time() - t0) / 60:.1f} min")
    thumb = os.path.join(wd, "thumb.jpg")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "0.4", "-i", video, "-frames:v", "1", "-q:v", "3", thumb],
                   check=True)
    # 5) publicar
    acc = cfg["accounts"][lang]
    title = spec["yt_title"][:100]
    desc = f"{spec['description']}\n\n{acc['disclaimer']}\n\n{acc['hashtags']}"
    caption = f"{title}\n{acc['hashtags']}"
    links = []
    if dry:
        links.append("youtube(dry)")
    elif acc.get("youtube"):
        try:
            url = youtube.upload(keys["youtube"][lang], video, title, desc, ["GTA 6", "GTA VI", "GTA 6 tips"],
                                 thumb, spec["first_comment"], lang)
            links.append(url)
            db.add_post(lang, "youtube", "shorts", title, url, "short:" + spec["topic"][:60], day)
            db.event(day, lang, "publicado")
        except Exception as e:
            links.append(f"YouTube falló: {e}")
            db.event(day, lang, "fallo_publicacion")
    manual = not acc.get("tiktok")
    if acc.get("tiktok") and not dry:
        try:
            uploadpost.upload(keys["uploadpost_api_key"], acc["uploadpost_user"], video, caption, ["tiktok"])
            links.append("tiktok ✓")
        except Exception as e:
            links.append(f"TikTok falló: {e}"); manual = True
    with conn() as c:
        c.execute("insert into shorts values(?,?,?,?,?,?)", (lang, spec["topic"], title,
                                                              links[0] if links else "", time.time(), day))
    send_file = manual and lang in S.get("telegram_video_langs", ["es"])
    notify.send(cfg, f"🧠 Short de tips {lang.upper()}{' (prueba)' if dry else ''}\n{title}\n" + "\n".join(links) +
                ("\n\n📲 Para TikTok: el caption llega en el siguiente mensaje" if send_file else ""),
                video if send_file or dry else None)
    if send_file:
        notify.send(cfg, caption)
    return video, links


_CHILDREN = []


def maybe_run(cfg, quiet=False):
    """Lanza (en segundo plano) el Short del día de cada idioma a su hora. Lo llama el ciclo del bot."""
    S = cfg.get("shorts", {})
    _CHILDREN[:] = [p for p in _CHILDREN if p.poll() is None]  # recoge los que ya terminaron (sin zombies)
    if not S.get("enabled"):
        return
    t = C.now(cfg)
    day = t.strftime("%Y-%m-%d")
    lock = os.path.join(cfg["workdir"], "short.lock")
    if os.path.exists(lock) and time.time() - os.path.getmtime(lock) < 3 * 3600:
        return  # hay uno haciéndose
    # cada idioma puede tener una hora o una lista de horas (varios Shorts al día)
    slots = [(lang, h) for lang, hs in (S.get("hours") or {"es": 12, "en": 18}).items()
             for h in (hs if isinstance(hs, list) else [hs])]
    for lang, hour in slots:
        st = db.meta_get(f"short_{lang}_{day}_{hour}") or ""
        if t.hour < int(hour) or st.startswith("ok") or st.count("fail") >= 2:
            continue
        with open(lock, "w") as f:
            f.write(lang)
        cmd = [sys.executable, "-m", "clipbot.shorts.make", lang, "--bg", "--slot", str(hour)]
        logf = os.path.join(os.path.abspath(cfg["workdir"]), f"short-{lang}.log")
        if shutil.which("systemd-run"):
            # unidad aparte: reiniciar el servicio del bot ya no corta un Short a medio render
            subprocess.run(["systemd-run", "--quiet", "--collect", f"--unit=clipbot-short-{lang}-{day}-{hour}",
                            f"--working-directory={C.ROOT}", f"--property=StandardOutput=append:{logf}",
                            f"--property=StandardError=append:{logf}", "--property=LimitNOFILE=65536"] + cmd,
                           check=True, timeout=60)
        else:
            with open(logf, "a") as out:
                _CHILDREN.append(subprocess.Popen(cmd, cwd=C.ROOT, stdout=out, stderr=subprocess.STDOUT,
                                                  start_new_session=True))
        log("lanzado", lang, hour)
        return


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    lang = sys.argv[1]
    dry = "--dry-run" in sys.argv
    cfg = C.load()
    day = C.now(cfg).strftime("%Y-%m-%d")
    if "--slot" in sys.argv:
        day = day + "_" + sys.argv[sys.argv.index("--slot") + 1]
    lock = os.path.join(cfg["workdir"], "short.lock")
    try:
        make(cfg, lang, dry)
        if not dry:
            db.meta_set(f"short_{lang}_{day}", "ok")
    except Exception:
        err = traceback.format_exc()
        log(err[-1500:])
        if not dry:
            db.meta_set(f"short_{lang}_{day}", (db.meta_get(f"short_{lang}_{day}") or "") + "fail")
        notify.send(cfg, f"⚠️ Short de tips {lang.upper()} falló:\n{err[-700:]}")
    finally:
        if "--bg" in sys.argv and os.path.exists(lock):
            os.remove(lock)
