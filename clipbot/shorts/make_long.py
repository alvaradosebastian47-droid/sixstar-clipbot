"""Hace y publica (programado) un VIDEO LARGO de SIX STAR: guía horizontal de 8-10 min de GTA 6.

python -m clipbot.shorts.make_long es [--dry-run]
"""
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .. import config as C, db, notify
from ..db import open_db
from ..publish import youtube
from . import library, voice, writer_long
from .make import trim_pauses, recent_topics

HOOK_TAGS = ["action", "chase", "supercar", "explosion", "shooting", "police", "cars", "driving", "scenic"]


def log(*a):
    print(time.strftime("%H:%M:%S"), "[largo]", *a, flush=True)


def conn():
    return open_db("create table if not exists longs(lang text, topic text, title text, url text, ts real, day text)")


def recent_long_topics(days=120):
    with conn() as c:
        return [r[0] for r in c.execute("select topic from longs where ts>?", (time.time() - days * 86400,))]


def concat_audio(paths, out, gap=0.45):
    """Une los mp3 de cada parte con un silencio corto entre medio. Devuelve los inicios de cada parte."""
    lst, starts, t = [], [], 0.0
    sil = os.path.join(os.path.dirname(out), "sil.wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=mono", "-t", str(gap),
                    sil], check=True)
    for i, p in enumerate(paths):
        starts.append(t)
        lst.append(p)
        t += float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p],
                                  capture_output=True, text=True).stdout)
        if i < len(paths) - 1:
            lst.append(sil); t += gap
    listf = out + ".txt"
    with open(listf, "w") as f:
        f.write("".join(f"file '{os.path.abspath(p)}'\n" for p in lst))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", listf, "-ac", "1", "-ar", "44100",
                    "-b:a", "192k", out], check=True)
    return starts, t


def fmt(t):
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


def render(job_path, procs):
    py = [sys.executable, "-m", "clipbot.shorts.render_long", job_path]
    subprocess.run(py + ["--bg"], check=True, cwd=C.ROOT, timeout=3600)
    subprocess.run(py + ["--thumb"], check=True, cwd=C.ROOT, timeout=600)
    ps = [subprocess.Popen(py + ["--part", str(i), str(procs)], cwd=C.ROOT) for i in range(procs)]
    for p in ps:
        if p.wait(timeout=4 * 3600) != 0:
            raise RuntimeError("falló una parte del render")
    subprocess.run(py + ["--mux", str(procs)], check=True, cwd=C.ROOT, timeout=1800)


def make(cfg, lang, dry=False):
    L, S, keys = cfg.get("long", {}), cfg.get("shorts", {}), cfg["keys"]
    tz = ZoneInfo(cfg["timezone"])
    now = datetime.now(tz)
    day = now.strftime("%Y-%m-%d")
    if library.stats().get("gameplay_h", 0) < int(L.get("min_shots", 40)):
        raise RuntimeError(f"todavía hay pocas tomas horizontales ({library.stats().get('gameplay_h', 0)})")
    wd = os.path.join(cfg["workdir"], f"long-{day}-{lang}-{int(time.time())}")
    os.makedirs(wd, exist_ok=True)
    t0 = time.time()
    # 1) investigación + guion
    notes = writer_long.research(cfg, lang, day, recent_long_topics() + recent_topics(20)[:15])
    open(os.path.join(wd, "notes.md"), "w", encoding="utf-8").write(notes)
    spec = writer_long.script(cfg, lang, notes)
    json.dump(spec, open(os.path.join(wd, "spec.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    log(lang, "guion:", spec["topic"], "|", len(spec["chapters"]), "capítulos")
    # 2) voz por partes (intro, capítulos, cierre)
    key, vid = keys["elevenlabs_api_key"], S.get("voice_id")
    texts = [spec["intro"]] + [f"{c['say_heading'].strip().rstrip('.!?')}. {c['narration'].strip()}"
                               for c in spec["chapters"]] + [spec["outro"]]
    heads = [0] + [len(c["say_heading"].strip().rstrip(".!?")) + 1 for c in spec["chapters"]] + [0]
    mp3s, wparts = [], []
    for i, txt in enumerate(texts):
        raw = os.path.join(wd, f"v{i:02d}.mp3")
        ch, st, en = voice.tts(key, vid, txt, raw, lang, S.get("voice_speed", 1.07))
        ws = voice.words(ch, st, en)
        cut, ws = trim_pauses(raw, ws, os.path.join(wd, f"v{i:02d}c.mp3"))
        mp3s.append(cut); wparts.append((ws, heads[i]))
    vpath = os.path.join(wd, "voz.mp3")
    starts, vdur = concat_audio(mp3s, vpath)
    words, parts = [], []
    for i, ((ws, head_len), st0) in enumerate(zip(wparts, starts)):
        for s_, e_, w, i0 in ws:
            words.append([s_ + st0, e_ + st0, w])
        end = (starts[i + 1] if i + 1 < len(starts) else vdur)
        part = {"start": st0, "end": end}
        if i == 0:
            part.update(kind="intro")
        elif i == len(texts) - 1:
            part.update(kind="outro")
        else:
            c = spec["chapters"][i - 1]
            he = max([e_ for s_, e_, w, i0 in ws if i0 < head_len] or [ws[0][1]]) + st0
            part.update(kind="chapter", n=i, heading=c["heading"], emoji=c["emoji"], graphic=c["graphic"],
                        unconfirmed=c["unconfirmed"], source=c["source"], header_end=he, footage=c["footage"])
        parts.append(part)
    total = vdur + 1.5
    parts[-1]["end"] = total
    # 3) tomas horizontales
    used = []
    allt = [t for c in spec["chapters"] for t in c["footage"]]
    for p in parts:
        tags = p.get("footage") or (HOOK_TAGS + allt[:6])
        n = max(4, int((p["end"] - p["start"]) / 3.1) // 2 + 2)
        pool = library.pick(tags, n, exclude=used, horizontal=True) or library.pick(tags, n, horizontal=True)
        if len(pool) < 2:
            raise RuntimeError("no hay suficientes tomas horizontales")
        used += [x[0] for x in pool]
        p["shots"] = [[x[1], x[2]] for x in pool]
    job = {"kit": library.KIT, "dir": wd, "lang": lang, "voice": vpath, "words": words, "total": total, "parts": parts,
           "title_lines": [spec["thumb_line1"].upper(), spec["thumb_line2"].upper()],
           "thumb_lines": [spec["thumb_line1"].upper(), spec["thumb_line2"].upper()], "thumb_emoji": spec["thumb_emoji"],
           "green": spec["green_words"], "red": spec["red_words"]}
    jp = os.path.join(wd, "job.json")
    json.dump(job, open(jp, "w", encoding="utf-8"), ensure_ascii=False)
    # 4) render + control
    render(jp, int(S.get("render_procs", 2)))
    video = os.path.join(wd, "long.mp4")
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video],
                       capture_output=True, text=True)
    dur = float(r.stdout or 0)
    if abs(dur - total) > 3 or dur < 240:
        raise RuntimeError(f"duración rara: {dur:.0f}s")
    library.mark_used(used)
    log(lang, f"render listo {dur / 60:.1f} min en {(time.time() - t0) / 60:.0f} min")
    # 5) publicar programado
    acc = cfg["accounts"][lang]
    chapters = "\n".join([f"0:00 {'Intro' if lang == 'es' else 'Intro'}"] +
                         [f"{fmt(p['start'])} {p['n']}. {p['heading'].title()}" for p in parts if p["kind"] == "chapter"])
    desc = (f"{spec['description']}\n\n{'Capítulos' if lang == 'es' else 'Chapters'}:\n{chapters}\n\n"
            f"{acc['disclaimer']}\n\n#gta6 #gta6{'español' if lang == 'es' else ''} #gtavi")
    pub = now.replace(hour=int(L.get("publish_hour", 15)), minute=0, second=0, microsecond=0)
    if pub < now + timedelta(minutes=30):
        pub += timedelta(days=1)
    publish_at = pub.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    notes_list, links = [], []
    if dry:
        links.append("youtube(dry)")
    else:
        url = youtube.upload(keys["youtube"][lang], video, spec["yt_title"], desc, spec["tags"][:15],
                             os.path.join(wd, "thumb.jpg"), spec["first_comment"], lang, publish_at=publish_at,
                             long_form=True, notes=notes_list)
        links.append(url)
        db.add_post(lang, "youtube", "largo", spec["yt_title"], url, "long:" + spec["topic"][:60], day)
    with conn() as c:
        c.execute("insert into longs values(?,?,?,?,?,?)", (lang, spec["topic"], spec["yt_title"],
                                                            links[0], time.time(), day))
    notify.send(cfg, f"🎬 Video LARGO {lang.upper()}{' (prueba)' if dry else ''} · {dur / 60:.1f} min\n{spec['yt_title']}\n"
                     f"{links[0]}\n🕒 Se publica: {pub.strftime('%d/%m %H:%M')}" + ("\n⚠️ " + "; ".join(notes_list) if notes_list else ""))
    if dry:
        shutil.copy(os.path.join(wd, "thumb.jpg"), os.path.join(wd, "thumb_prueba.jpg"))
    return video, links


def maybe_run(cfg):
    """Lanza el video largo del día (en días y hora configurados) como unidad aparte. Lo llama el ciclo del bot."""
    L = cfg.get("long") or {}
    if not L.get("enabled"):
        return
    t = C.now(cfg)
    if t.weekday() not in L.get("days", [0, 2, 4]) or t.hour < int(L.get("hour", 1)):
        return
    day = t.strftime("%Y-%m-%d")
    lock = os.path.join(cfg["workdir"], "long.lock")
    if os.path.exists(lock) and time.time() - os.path.getmtime(lock) < 6 * 3600:
        return
    for lang in L.get("langs", ["es"]):
        st = db.meta_get(f"long_{lang}_{day}") or ""
        if st.startswith("ok") or st.count("fail") >= 2:
            continue
        with open(lock, "w") as f:
            f.write(lang)
        logf = os.path.join(os.path.abspath(cfg["workdir"]), f"long-{lang}.log")
        cmd = [sys.executable, "-m", "clipbot.shorts.make_long", lang, "--bg"]
        if shutil.which("systemd-run"):
            subprocess.run(["systemd-run", "--quiet", "--collect", f"--unit=clipbot-long-{lang}-{day}",
                            f"--working-directory={C.ROOT}", f"--property=StandardOutput=append:{logf}",
                            f"--property=StandardError=append:{logf}", "--property=LimitNOFILE=65536",
                            "--property=Nice=5"] + cmd, check=True, timeout=60)
        log("lanzado", lang)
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
    lock = os.path.join(cfg["workdir"], "long.lock")
    try:
        make(cfg, lang, dry)
        if not dry:
            db.meta_set(f"long_{lang}_{day}", "ok")
    except Exception:
        err = traceback.format_exc()
        log(err[-1500:])
        if not dry:
            db.meta_set(f"long_{lang}_{day}", (db.meta_get(f"long_{lang}_{day}") or "") + "fail")
        notify.send(cfg, f"⚠️ Video largo {lang.upper()} falló:\n{err[-700:]}")
    finally:
        if "--bg" in sys.argv and os.path.exists(lock):
            os.remove(lock)
