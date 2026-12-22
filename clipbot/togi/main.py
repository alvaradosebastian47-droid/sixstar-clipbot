"""TOGI ClipBot: clips reales de TOGI (YouTube + Kick) -> Shorts / TikTok / Reels, solo y 24/7.

Segunda instancia del bot de SIX STAR en el mismo servidor, con su propia config, base de datos y carpeta:
  CLIPBOT_CONFIG=/opt/clipbot/config.togi.yaml CLIPBOT_DB=/opt/clipbot/togi.db \
      python -m clipbot.togi.main --once --dry-run      # una corrida de prueba, no publica
  ...  python -m clipbot.togi.main --loop               # servicio (clipbot-togi.service)

Ciclo (cada interval_minutes, fuera del horario de silencio):
1. Publica lo que esté en la cola si a esa plataforma ya le toca (tope diario y horas entre posts).
2. Si la cola está corta, busca momentos: picos del heatmap de YouTube (TOGI y TOGIEXTRAS) y Kick (clips y chat).
3. Corta en pausas reales del habla, el juez (Claude) decide, y se renderiza 9:16 con seguimiento de cara.
4. Casino -> solo YouTube. Lo demás -> YouTube + TikTok + Instagram (según categorías permitidas).
"""
import argparse
import json
import os
import shutil
import sys
import time
import traceback

from .. import config as C, db, media, notify
from ..db import open_db
from ..publish import youtube, uploadpost
from . import sources, judge as J, render, edit, transcribe as TR

LANG = "togi"  # clave de "idioma" en las tablas compartidas de db.py
PLATFORMS = ("youtube", "tiktok", "instagram")


def log(*a):
    print(time.strftime("%H:%M:%S"), "[togi]", *a, flush=True)


# ---------------------------------------------------------------- cola de publicación
def qconn():
    return open_db("""create table if not exists togi_queue(
        id integer primary key, key text, video text, thumb text, title text, question text,
        yt_desc text, caption text, pending text, creator text, created real)""")


def queue_add(item):
    with qconn() as c:
        c.execute("insert into togi_queue(key,video,thumb,title,question,yt_desc,caption,pending,creator,created) "
                  "values(?,?,?,?,?,?,?,?,?,?)",
                  (item["key"], item["video"], item["thumb"], item["title"], item["question"], item["yt_desc"],
                   item["caption"], json.dumps(item["pending"]), "togi", time.time()))


def queue_items():
    with qconn() as c:
        rows = c.execute("select id,key,video,thumb,title,question,yt_desc,caption,pending,created "
                         "from togi_queue order by created").fetchall()
    keys = ("id", "key", "video", "thumb", "title", "question", "yt_desc", "caption", "pending", "created")
    return [dict(zip(keys, r), pending=json.loads(r[8])) for r in rows]


def queue_update(qid, pending):
    with qconn() as c:
        if pending:
            c.execute("update togi_queue set pending=? where id=?", (json.dumps(pending), qid))
        else:
            c.execute("delete from togi_queue where id=?", (qid,))


def can_post(cfg, plat, day):
    L = cfg["limits"][plat]
    return (cfg["platforms"].get(plat) and db.posts_today(LANG, plat, day) < L["per_day"]
            and time.time() - db.last_post_ts(LANG, plat) > L["min_minutes_between"] * 60)


def post(cfg, plat, it, day, dry):
    keys = cfg["keys"]
    if dry:
        return f"{plat}(dry)"
    if plat == "youtube":
        url = youtube.upload(keys["youtube"]["togi"], it["video"], it["title"], it["yt_desc"],
                             cfg["brand"].get("tags", ["TOGI"]), it["thumb"], it["question"], "en")
    else:
        url = uploadpost.upload(keys["uploadpost_api_key"], cfg["brand"]["uploadpost_user"], it["video"],
                                it["caption"], [plat], it["question"])[plat]
    db.add_post(LANG, plat, "togi", it["title"], url, it["key"], day)
    db.event(day, LANG, "publicado_" + plat)
    return url


def flush_queue(cfg, dry):
    """Publica de la cola lo que ya puede salir. Como máximo 1 publicación por plataforma por corrida."""
    day = C.now(cfg).strftime("%Y-%m-%d")
    done = set()
    max_age = cfg.get("queue_max_hours", 48) * 3600
    for it in queue_items():
        pend = list(it["pending"])
        if time.time() - it["created"] > max_age or not os.path.exists(it["video"]):
            log("cola: se descarta (viejo o sin archivo):", it["title"][:60])
            queue_update(it["id"], [])
            _drop_files(it)
            continue
        links = []
        for plat in list(pend):
            if plat in done or not can_post(cfg, plat, day):
                continue
            try:
                links.append(f"{plat}: {post(cfg, plat, it, day, dry)}")
                pend.remove(plat)
            except Exception as e:
                db.event(day, LANG, "fallo_publicacion")
                links.append(f"⚠️ {plat} falló: {str(e)[:200]}")
                if "quota" in str(e).lower() or "uploadLimitExceeded" in str(e):
                    pend.remove(plat)
            done.add(plat)
        if links:
            notify.send(cfg, f"🟡 TOGI · {it['title']}\n" + "\n".join(links)
                        + (f"\nPendiente: {', '.join(pend)}" if pend else ""))
        if dry:
            continue  # en prueba no se toca la cola
        queue_update(it["id"], pend)
        if not pend:
            _drop_files(it)


def _drop_files(it):
    d = os.path.dirname(it["video"])
    if os.path.basename(os.path.dirname(d)) == "queue":
        shutil.rmtree(d, ignore_errors=True)


def pending_count(plat):
    return sum(1 for it in queue_items() if plat in it["pending"])


# ---------------------------------------------------------------- producción
def produce(cfg, cand, wd, dry):
    src, peak_t = sources.fetch(cfg, cand, wd)
    k = cfg["clip"]
    e = cfg.get("edit") or {}
    use_edit = bool(e.get("enabled") and cand["kind"] == "heatmap" and cand.get("heatmap"))
    lo, hi = (e.get("min_talk_seconds", 15), e.get("max_talk_seconds", 28)) if use_edit \
        else (k["min_seconds"], k["max_seconds"])
    # transcripción por oraciones: el juez elige inicio (la tesis o la cifra) y fin (el remate)
    sents = TR.sentences(src)
    dur = media.probe(src)["dur"]
    shots = media.frames(src, [max(0, min(dur - 0.5, peak_t + d)) for d in (-12, -4, 0, 6)], os.path.join(wd, "fr"))
    if dry and not cfg["keys"].get("anthropic_api_key"):
        s0 = sents[0][0] if sents else 0.0
        v = {"score": 10, "reason": "prueba sin juez", "category": "mindset", "casino_visible": False,
             "start": s0, "end": min(dur, s0 + lo), "title": "Be grateful", "yt_title": "togi test clip 🔥",
             "tags": ["money", "cars", "work"], "question": "thoughts?"}
    else:
        v = J.judge(cfg, shots, TR.as_text(sents), cand["context"], lo, hi)
    if v.get("score", 0) < cfg["judge"]["min_score"]:
        return None, v
    ss, to = TR.snap(sents, v["start"], v["end"])
    to = min(dur, to + 0.25)  # aire tras la última palabra
    if not (lo - 3 <= to - ss <= hi + 3):
        return None, {"score": 0, "reason": f"duración {to - ss:.1f} s fuera de {lo}-{hi} s"}
    v["start"], v["end"] = ss, to
    plats = ["youtube", "tiktok", "instagram"] if delivery_mode(cfg) else targets(cfg, cand, v)
    rc = {"dir": wd, "src": src, "ss": ss, "to": to, "accent": cfg["brand"]["accent"], "brand": cfg["brand"],
          "subs": (e.get("subs", False) if use_edit else cfg["clip"].get("subs", True)), "lang": "en",
          "subs_style": "gradient" if use_edit and e.get("subs_style", "capcut_negative") != "ass" else "ass",
          "subs_font_style": e.get("subs_style", "capcut_negative"),
          "size": edit.size_of(cfg) if use_edit else (1080, 1920),
          "out": "talk.mp4" if use_edit else "clip_togi.mp4", "final": not use_edit}
    out = render.render(rc)
    if use_edit:
        try:
            out = make_edit(cfg, cand, wd, out, ss, to, v, plats, dry)
        except J.BrainDown:
            raise
        except Exception:
            log("edit falló, se publica el clip simple:", traceback.format_exc()[-500:])
            out = shutil.copy(out, os.path.join(wd, "clip_togi.mp4"))
    thumb = media.frames(out, [min(max(0.5, peak_t - ss), max(0.5, to - ss - 0.5))], os.path.join(wd, "th"),
                         width=1080)[0]
    return {"video": out, "thumb": thumb, "verdict": v, "plats": plats}, v


def make_edit(cfg, cand, wd, talk, ss, to, v, plats, dry):
    """TOGI hablando + música + caption, y en el drop montaje rápido de otros momentos del mismo video."""
    e = cfg["edit"]
    T = media.probe(talk)["dur"]
    track = edit.pick_track(cfg, T)
    if not track:
        raise RuntimeError(f"no hay canciones en {e.get('music_dir')}")
    # sin montaje si el clip no es de mentalidad o dinero: los chistes/remates cortan ahí (4 de 7 virales)
    if v.get("category") not in e.get("montage_categories", ["mindset", "money_story"]):
        out = edit.build(cfg, wd, talk, [], track, v.get("title") or "", render.BASE_FPS)
        if not dry:
            edit.mark_used(track["file"])
        return out
    # 1) biblioteca de b-roll etiquetada (tomas icónicas de su estilo de vida que prueban lo que dice)
    lib = broll_for(cfg, v.get("tags") or [], wd)
    if len(lib) >= 3:
        fps = render.BASE_FPS
        out = edit.build(cfg, wd, talk, lib[:e.get("montage_shots", 5)], track, v.get("title") or "", fps)
        if not dry:
            edit.mark_used(track["file"])
        return out
    # 2) si no hay biblioteca: otros picos del heatmap del mismo video (en tiempo del video original)
    a0 = cand["peak"] - cfg["clip"].get("fetch_before", 45)
    times = edit.pick_cut_times(cand["heatmap"], (a0 + ss, a0 + to), e.get("cuts", 10),
                                duration=cand.get("duration"))
    cuts = []
    for i, t in enumerate(times):
        p = os.path.join(wd, f"m{i:02d}.mkv")
        try:
            sources.download_section(cfg, cand["video_id"], max(0, t - 1.5), t + 3.0, p)
            cuts.append((p, 1.0))
        except Exception as ex:
            log("corte", i, ex)
    if len(cuts) < 3:
        raise RuntimeError("muy pocos cortes para el montaje")
    # el juez revisa cada corte: fuera casino (si va a TikTok/IG), negro, anuncios y relleno; y lo etiqueta
    if not (dry and not cfg["keys"].get("anthropic_api_key")):
        fr = [media.frames(p, [s + 0.6], os.path.join(wd, f"mf{i}"))[0] for i, (p, s) in enumerate(cuts)]
        ok = J.check_cuts(cfg, fr, allow_casino=not (set(plats) - {"youtube"}))
        want = set(v.get("tags") or [])
        # primero las tomas que prueban lo que dice (mismos tags), luego otras de estilo de vida
        order = sorted(ok, key=lambda i: (-len(want & set(ok[i])), i))
        log(f"montaje: {len(cuts) - len(ok)} cortes quitados, {sum(1 for i in ok if want & set(ok[i]))} con tags {sorted(want)}")
        cuts = [cuts[i] for i in order[:e.get("montage_shots", 5)]]
        if len(cuts) < 3:
            raise RuntimeError("muy pocas tomas aptas para el montaje")
    fps = render.BASE_FPS
    out = edit.build(cfg, wd, talk, cuts, track, v.get("title") or "", fps)
    if not dry:
        edit.mark_used(track["file"])
    return out


def broll_for(cfg, tags, wd):
    """Tomas de la biblioteca (`broll:` en config) que comparten tags con lo que dice TOGI, menos usadas primero.
    Cada entrada: {video: ID de YouTube, start: s, tags: [...]} (1-1,5 s desde `start`)."""
    lib = cfg.get("broll") or []
    if (cfg.get("dropbox_source") or {}).get("enabled"):  # YouTube bloquea al VPS: solo tomas del Dropbox
        lib = [b for b in lib if str(b.get("video", "")).startswith(("http", "/scl/"))]
    if not lib:
        return []
    want = set(tags)
    with qconn() as c:
        c.execute("create table if not exists togi_broll(k text primary key, used integer)")
        used = dict(c.execute("select k, used from togi_broll").fetchall())
    key = lambda b: f"{b['video']}:{b['start']}"
    pool = sorted(lib, key=lambda b: (-len(want & set(b.get("tags") or [])), used.get(key(b), 0)))
    pool = [b for b in pool if want & set(b.get("tags") or [])] or pool
    out = []
    for i, b in enumerate(pool[:cfg["edit"].get("montage_shots", 5)]):
        p = os.path.join(wd, f"b{i:02d}.mkv")
        try:
            sources.download_section(cfg, b["video"], max(0, b["start"] - 1.0), b["start"] + 3.0, p)
            out.append((p, 1.0))
            with qconn() as c:
                c.execute("insert into togi_broll values(?,1) on conflict(k) do update set used=used+1", (key(b),))
        except Exception as ex:
            log("b-roll", b, ex)
    return out


def targets(cfg, cand, v):
    """Plataformas a las que va este clip."""
    if J.is_casino(cand, v):
        return ["youtube"] if cfg["platforms"].get("youtube") else []
    ok = set(cfg.get("social_categories") or [])
    return [p for p in PLATFORMS if cfg["platforms"].get(p) and (p == "youtube" or v.get("category") in ok)]


CAT_TAGS = {"mindset": "#mindset #mentality", "money_story": "#money #mindset", "funny": "#funny #podcast",
            "human": "#wholesome #friendship", "transformation": "#gym #transformation", "debate": "#debate #podcast"}


def texts(cfg, cand, v):
    b = cfg["brand"]
    title = v.get("yt_title") or v["title"]
    if cand.get("platform") == "dropbox":
        src = f"Full videos: {cand['credit']}"
    elif cand["kind"] == "heatmap":
        src = f"Full video: https://youtu.be/{cand['video_id']} ({cand['channel']})"
    else:
        src = "From TOGI's live stream."
    desc = f"{title}\n\n{src}\n{b.get('disclaimer', '')}\n\n{b.get('hashtags', '')}".strip()
    # TikTok/IG: título de 2-6 palabras + emojis + @TOGI #togi #edit + 2 hashtags de la categoría
    caption = f"{v['title']} {b.get('post_emojis', '')}\n{b.get('social_tag', '@TOGI')} #togi #edit " \
              f"{CAT_TAGS.get(v.get('category'), '#mindset #mentality')}"
    return title, desc, "\n".join(" ".join(ln.split()) for ln in caption.splitlines()).strip()


def src_candidates(cfg, used):
    """Dropbox de TOGI si está prendido (YouTube bloquea al VPS); si no, YouTube."""
    if (cfg.get("dropbox_source") or {}).get("enabled"):
        return sources.dropbox_candidates(cfg, used)
    return sources.youtube_candidates(cfg, used)


def delivery_mode(cfg):
    return (cfg.get("delivery") or {}).get("mode") == "telegram"


def tg_send_clip(cfg, path, caption, name):
    """Manda el mp4 como DOCUMENTO (Telegram no lo recomprime). Bot API estándar: máx. 50 MB por archivo,
    por eso el encode final se ajusta a `edit.max_mb`. Devuelve True si Telegram confirmó."""
    import requests
    tok, chat = cfg["keys"].get("telegram_bot_token"), cfg["keys"].get("telegram_chat_id")
    if not tok or not chat:
        log("sin token/chat de Telegram; el clip queda en", path)
        return False
    for intento in range(3):
        try:
            with open(path, "rb") as f:
                r = requests.post(f"https://api.telegram.org/bot{tok}/sendDocument",
                                  data={"chat_id": chat, "caption": caption[:1000]},
                                  files={"document": (name, f, "video/mp4")}, timeout=900)
            if r.ok and r.json().get("ok"):
                return True
            log("telegram rechazó el clip:", r.status_code, r.text[:300])
            if r.status_code == 413:
                return False
        except Exception as e:
            log("telegram error:", e)
        time.sleep(30 * (intento + 1))
    return False


def run_deliver(cfg, dry=False):
    """Modo Telegram: no publica en ninguna red. Hace `per_day` clips al día, separados `min_minutes_between`,
    y manda cada mp4 (1:1, 60 fps, sin subtítulos) por Telegram para que Sebastian le ponga subtítulos en CapCut
    y lo suba a mano. Material: solo YouTube (Kick = casino) y nada de casino."""
    d = cfg["delivery"]
    t = C.now(cfg)
    day = t.strftime("%Y-%m-%d")
    hechos = db.posts_today(LANG, "telegram", day)
    falta_min = d.get("min_minutes_between", 180) - (time.time() - db.last_post_ts(LANG, "telegram")) / 60
    if hechos >= d.get("per_day", 3) or (falta_min > 0 and not dry):
        log(f"telegram: {hechos}/{d.get('per_day', 3)} hoy; próximo en {max(0, falta_min):.0f} min")
        return
    used = lambda key: db.is_used(key, LANG)
    cands = src_candidates(cfg, used)
    for c in [c for c in cands if c["kind"] == "ytdone"]:
        if not dry:
            db.mark_used(c["key"], LANG, "togi")
    cands = sorted([c for c in cands if c["kind"] != "ytdone" and not c.get("casino")], key=lambda c: -c["score"])
    log(f"{len(cands)} candidatos · entregados hoy {hechos}")
    for cand in cands[:cfg.get("tries_per_run", 3)]:
        if db.moment_near("togi", cand.get("moment_ts"), window=240):
            continue
        wd = os.path.join(cfg["workdir"], f"{t:%Y%m%d-%H%M}-{cand['key'].replace(':', '_')}")
        log("probando", cand["key"], round(cand["score"], 2))
        if not dry:
            db.event(day, LANG, "probado")
        t0 = time.time()
        try:
            res, v = produce(cfg, cand, wd, dry)
        except J.BrainDown:
            raise  # no quemar candidatos: se reintenta en la próxima vuelta
        except Exception:
            log(traceback.format_exc()[-900:])
            if not dry:
                db.mark_used(cand["key"], LANG, "togi")
                db.event(day, LANG, "error")
            continue
        if not dry:
            db.mark_used(cand["key"], LANG, "togi")
            db.add_moment("togi", cand.get("moment_ts"))
        if not res or J.is_casino(cand, v):
            log("descartado:", v.get("reason") or "casino")
            if not dry:
                db.event(day, LANG, "descartado")
            continue
        title, desc, caption = texts(cfg, cand, v)
        mb = os.path.getsize(res["video"]) / 1e6
        dur = media.probe(res["video"])["dur"]
        n = hechos + 1
        msg = (f"🎬 TOGI clip {n}/{d.get('per_day', 3)} · {t:%d %b}\n"
               f"{v.get('category')} · score {v.get('score')} · {dur:.0f} s · {mb:.0f} MB · render {(time.time() - t0) / 60:.0f} min\n\n"
               f"TikTok/IG:\n{caption}\n\nYouTube: {title}\n{desc.splitlines()[2] if len(desc.splitlines()) > 2 else ''}")
        slug = "".join(ch for ch in (v.get("title") or "clip").lower().replace(" ", "_") if ch.isalnum() or ch == "_")[:40]
        name = f"togi_{t:%Y%m%d}_{n}_{slug}.mp4"
        if dry and not cfg["keys"].get("telegram_bot_token"):
            log("dry-run: clip listo en", res["video"])
            return
        if tg_send_clip(cfg, res["video"], msg, name):
            if not dry:
                db.add_post(LANG, "telegram", "togi", title, name, cand["key"], day)
                db.event(day, LANG, "entregado")
            shutil.rmtree(wd, ignore_errors=True)
        else:
            notify.send(cfg, f"⚠️ TOGI: el clip {name} ({mb:.0f} MB) no se pudo mandar por Telegram. "
                             f"Quedó en el servidor: {res['video']}")
            if not dry:
                db.event(day, LANG, "error")
        return  # un clip por corrida
    _cleanup(cfg)


def _cleanup(cfg):
    for d in os.listdir(cfg["workdir"]):
        p = os.path.join(cfg["workdir"], d)
        if d not in ("queue", "dropbox") and os.path.isdir(p) and time.time() - os.path.getmtime(p) > 86400:
            shutil.rmtree(p, ignore_errors=True)


def run_once(cfg, dry=False):
    t = C.now(cfg)
    if C.is_quiet(cfg, t):
        log("horario de silencio")
        return
    if delivery_mode(cfg):
        run_deliver(cfg, dry)
        _cleanup(cfg)
        return
    flush_queue(cfg, dry)
    day = t.strftime("%Y-%m-%d")
    # ¿hace falta material nuevo? (cupo del día que la cola no cubre)
    need = {p: cfg["limits"][p]["per_day"] - db.posts_today(LANG, p, day) - pending_count(p)
            for p in PLATFORMS if cfg["platforms"].get(p)}
    if all(n <= 0 for n in need.values()):
        log("cupo del día cubierto:", need)
        return
    used = lambda key: db.is_used(key, LANG)
    cands = src_candidates(cfg, used) + sources.kick_candidates(cfg, used)
    for c in [c for c in cands if c["kind"] == "ytdone"]:
        if not dry:
            db.mark_used(c["key"], LANG, "togi")
    cands = [c for c in cands if c["kind"] != "ytdone"]
    if need.get("youtube", 0) <= 0:  # Kick es casino = solo YouTube; si YouTube está lleno no sirve
        cands = [c for c in cands if not c.get("casino")]
    cands.sort(key=lambda c: -c["score"])
    log(f"{len(cands)} candidatos · falta hoy: {need}")
    made = 0
    for cand in cands[:cfg.get("tries_per_run", 3)]:
        if made >= cfg.get("clips_per_run", 1):
            break
        if db.moment_near("togi", cand.get("moment_ts"), window=240):
            continue
        wd = os.path.join(cfg["workdir"], f"{t:%Y%m%d-%H%M}-{cand['key'].replace(':', '_')}")
        log("probando", cand["kind"], cand["key"], round(cand["score"], 2))
        if not dry:
            db.event(day, LANG, "probado")
        try:
            res, v = produce(cfg, cand, wd, dry)
        except J.BrainDown:
            raise  # no quemar candidatos: se reintenta en la próxima vuelta
        except Exception:
            log(traceback.format_exc()[-900:])
            if not dry:
                db.mark_used(cand["key"], LANG, "togi")
                db.event(day, LANG, "error")
            continue
        if not dry:
            db.mark_used(cand["key"], LANG, "togi")
            db.add_moment("togi", cand.get("moment_ts"))
        if not res:
            log("descartado:", v.get("reason"))
            if not dry:
                db.event(day, LANG, "descartado")
            continue
        plats = res["plats"]
        if not plats:
            log("sin plataforma para esta categoría:", v.get("category"))
            continue
        title, desc, caption = texts(cfg, cand, v)
        qdir = os.path.join(cfg["workdir"], "queue", os.path.basename(wd))
        os.makedirs(os.path.dirname(qdir), exist_ok=True)
        if not dry:
            shutil.copytree(wd, qdir, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("src.*", "m??.mkv", "cut*.mp4", "fr", "*.wav"))
        base = qdir if not dry else wd
        item = {"key": cand["key"], "video": os.path.join(base, "clip_togi.mp4"),
                "thumb": os.path.join(base, "th", os.path.basename(res["thumb"])), "title": title,
                "question": v.get("question"), "yt_desc": desc, "caption": caption, "pending": plats}
        notify.send(cfg, f"🎬 TOGI nuevo clip ({v.get('category')}, score {v.get('score')})\n{title}\n"
                         f"Va a: {', '.join(plats)}\nFuente: {cand['context'][:200]}",
                    item["video"] if cfg.get("telegram_send_video") else None)
        if dry:
            log("dry-run: clip listo en", item["video"], "->", plats)
        else:
            queue_add(item)
        made += 1
    if made and not dry:
        flush_queue(cfg, dry)
    # limpia carpetas de trabajo de más de 1 día (la cola tiene su propia limpieza)
    for d in os.listdir(cfg["workdir"]):
        p = os.path.join(cfg["workdir"], d)
        if d not in ("queue", "dropbox") and os.path.isdir(p) and time.time() - os.path.getmtime(p) > 86400:
            shutil.rmtree(p, ignore_errors=True)


def maybe_report(cfg):
    t = C.now(cfg)
    day = t.strftime("%Y-%m-%d")
    if t.hour < cfg.get("report_hour", 22) or db.meta_get("togi_last_report") == day:
        return
    db.meta_set("togi_last_report", day)
    ev = db.events_count(day, LANG)
    lines = [f"📊 TOGI clips · {day}",
             f"Revisados {ev.get('probado', 0)} · descartados {ev.get('descartado', 0)} · errores {ev.get('error', 0)}"]
    if delivery_mode(cfg):
        lines.append(f"Entregados por Telegram: {db.posts_today(LANG, 'telegram', day)}/{cfg['delivery'].get('per_day', 3)}")
    for p in PLATFORMS:
        if cfg["platforms"].get(p):
            lines.append(f"{p}: {db.posts_today(LANG, p, day)} publicados · {pending_count(p)} en cola")
    notify.send(cfg, "\n".join(lines))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if not os.environ.get("CLIPBOT_DB"):
        sys.exit("Falta CLIPBOT_DB (la base de TOGI debe ser distinta a la de SIX STAR)")
    cfg = C.load()
    if a.loop:
        brain_alert = 0.0
        while True:
            try:
                maybe_report(cfg)
            except Exception:
                log("reporte:", traceback.format_exc()[-600:])
            try:
                run_once(cfg, a.dry_run)
            except J.BrainDown as e:
                log("cerebro caído:", e)
                if time.time() - brain_alert > 6 * 3600:  # un aviso cada 6 h, no cada vuelta
                    brain_alert = time.time()
                    notify.send(cfg, "🧠⚠️ TOGI ClipBot: el cerebro (API de Claude) no responde, no se hacen clips.\n"
                                     f"{e}\nSi dice 'sin saldo', recarga en console.anthropic.com. Reintenta solo.")
            except Exception:
                log(traceback.format_exc()[-1500:])
                notify.send(cfg, "⚠️ TOGI ClipBot error:\n" + traceback.format_exc()[-800:])
            time.sleep(cfg["interval_minutes"] * 60)
    else:
        run_once(cfg, a.dry_run)


if __name__ == "__main__":
    main()
