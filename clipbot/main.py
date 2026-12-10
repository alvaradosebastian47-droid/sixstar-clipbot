"""SIX STAR ClipBot — ciclo principal.

python -m clipbot.main --once [--dry-run]   # una corrida
python -m clipbot.main --loop               # cada interval_minutes (servicio)
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from datetime import datetime

from . import config as C, db, twitch, kick, live, media, judge as J, notify, report
from .publish import youtube, uploadpost

LANGS = ("es", "en")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ---------------------------------------------------------------- radar
PLAT = {"twitch": ("Twitch", "TWITCH", "twitch.tv/"), "kick": ("Kick", "KICK", "kick.com/")}


def roster(cfg, platform="twitch"):
    """{login: idioma} de la lista de config.yaml (`creators` = Twitch, `creators_kick` = Kick)."""
    key = "creators_kick" if platform == "kick" else "creators"
    return {c.lower(): l for l, cs in (cfg.get(key) or {}).items() for c in (cs or [])}


def lang_of(cfg, login, twitch_lang, platform="twitch"):
    """Idioma del canal donde va este creador: el de la lista si hay lista (si no está, None = se ignora)."""
    r = roster(cfg, platform)
    if r or platform == "kick":
        return r.get(login.lower())
    return twitch_lang.lower()


def rec_key(s):
    """Nombre de la grabación en vivo (el mismo streamer puede estar en Twitch y en Kick)."""
    return ("kick-" if s.get("platform") == "kick" else "") + s["broadcaster"]["login"].lower()


def candidates(cfg, streams, clips, lang):
    R = cfg["radar"]
    block = {b.lower() for b in cfg.get("blocklist_creators", [])}
    last = db.last_creator(lang)
    out = []
    # A) clips en tendencia (ya probados por la audiencia)
    for c in clips:
        plat = c.get("platform", "twitch")
        if lang_of(cfg, c["broadcaster"]["login"], c["language"], plat) != lang or c["age_h"] > R["hard_max_age_hours"]:
            continue
        who = c["broadcaster"]["login"].lower()
        key = "clip:" + c["slug"]
        mv = R["min_velocity"][lang] if isinstance(R["min_velocity"], dict) else R["min_velocity"]
        if who in block or who == last or c["velocity"] < mv or db.is_used(key, lang):
            continue
        mts = _iso_ts(c.get("createdAt"))
        if db.moment_near(who, mts):
            continue
        boost = 1.0 if c["age_h"] <= R["max_clip_age_hours"] else 0.4
        out.append({"kind": "clip", "key": key, "creator": who, "name": c["broadcaster"]["displayName"],
                    "platform": plat, "score": c["velocity"] * boost, "clip": c, "moment_ts": mts,
                    "context": f"Clip de {PLAT[plat][0]} '{c['title']}' "
                    f"con {c['viewCount']} vistas en {c['age_h']} h"})
    # B) picos de chat en los streams más grandes de ese idioma
    top = [s for s in streams if lang_of(cfg, s["broadcaster"]["login"], s["language"],
                                         s.get("platform", "twitch")) == lang][:R["live_streams_per_lang"]]
    for s in top:
        who = s["broadcaster"]["login"].lower()
        plat = s.get("platform", "twitch")
        if who in block or who == last:
            continue
        try:
            src = kick if plat == "kick" else twitch
            vod, peaks = src.chat_peaks(who, R["chat_window_min"], 15, R["chat_peak_min_x"])
        except Exception as e:
            log("chat_peaks", who, e)
            continue
        for p in peaks:
            key = f"vod:{p['vod']}:{p['t'] // 45}"
            mts = (_iso_ts(p.get("vod_created")) or 0) + p["t"] if p.get("vod_created") else None
            if db.is_used(key, lang) or db.moment_near(who, mts):
                continue
            out.append({"kind": "peak", "key": key, "creator": who, "name": s["broadcaster"]["displayName"],
                        "platform": plat, "rec": rec_key(s), "score": p["x"] * 800, "peak": p, "moment_ts": mts,
                        "stream_title": s["title"],
                        "context": f"Pico de chat x{p['x']} hace {p['min_ago']} min en el stream "
                        f"'{s['title']}'. Chat: {' | '.join(p['msgs'][:6])}"})
    out.sort(key=lambda x: -x["score"])
    return out


def _iso_ts(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00").replace(" ", "T")).timestamp()
    except Exception:
        return None


STOP = set("en de la el y a que se un una con gta the in and to of his her he lo los las le por su al del".split())


def _words(t):
    import re
    return {w for w in re.findall(r"[a-záéíóúñü0-9]+", (t or "").lower()) if w not in STOP and len(w) > 2}


def looks_repeated(creator, lang, title):
    """¿Este título se parece mucho a algo que ya publicamos de este streamer en las últimas 48 h?"""
    me = creator.lower()
    drop = lambda ws: {w for w in ws if not (w in me or me in w)}  # "auron" / "auronplay" no cuentan
    a = drop(_words(title))
    for t in db.recent_titles(creator, lang):
        b = drop(_words(t))
        if a and b and len(a & b) / min(len(a), len(b)) >= 0.5:
            return t
    return None


def narrate(cfg, text, lang, wd):
    """Frase gancho de David al inicio del clip (contenido propio del canal). Si falla, el clip sale sin ella."""
    N = cfg.get("narration") or {}
    key = cfg["keys"].get("elevenlabs_api_key")
    vid = (cfg.get("shorts") or {}).get("voice_id")
    if not N.get("enabled") or not text or not key or not vid:
        return {}
    try:
        from .shorts import voice
        out = os.path.join(wd, "intro.mp3")
        voice.tts(key, vid, text.strip(), out, lang, N.get("speed", 1.08))
        dur = media.probe_audio_dur(out)
        if not 0.8 < dur < float(N.get("max_seconds", 5.5)):
            log("narración descartada: dura", round(dur, 1), "s")
            return {}
        return {"narration": out, "narration_dur": dur}
    except Exception as e:
        log("narración falló, el clip sale sin ella:", str(e)[:150])
        return {}


# ---------------------------------------------------------------- producción
def fetch_source(cfg, cand, wd):
    src = os.path.join(wd, "src.mp4")
    if cand["kind"] == "clip":
        if cand["platform"] == "kick":
            kick.download_clip(cand["clip"]["clip_url"], src)
        else:
            twitch.download_clip(cand["clip"]["slug"], src)
        return src, media.loudest_moment(src)
    p = cand["peak"]
    a, b = max(0, p["t"] - 28), p["t"] + 10
    if cfg["live_capture"]["enabled"] and p["live"]:
        t0 = datetime.fromisoformat(p["vod_created"].replace("Z", "+00:00")).timestamp()
        if live.cut(cfg["workdir"], cand.get("rec", cand["creator"]), t0 + a, t0 + b, src):
            return src, p["t"] - a
    if cand["platform"] == "kick":
        kick.vodcut(p["source"], a, b, src)
    else:
        twitch.vodcut(p["vod"], a, b, src)
    return src, p["t"] - a


def produce(cfg, cand, lang, wd, translated=False, dry=False):
    os.makedirs(wd, exist_ok=True)
    src, peak_t = fetch_source(cfg, cand, wd)
    info = media.probe(src)
    src_lang = "en" if (translated or lang == "en") else "es"
    ss, to, transcript = media.speech_bounds(src, peak_t, lang=src_lang)
    cam = media.find_facecam(src, info, ss, to)
    if not cam:
        return None, {"score": 0, "reason": "no se detectó la cámara del streamer (o el diseño cambia en el clip)"}
    if media.game_is_dark(src, info, cam, ss, to):
        return None, {"score": 0, "reason": "el juego está en negro (carga o pausa)"}
    shots = media.frames(src, [ss + 0.5, max(ss, peak_t - 2), peak_t, max(ss, to - 1)], os.path.join(wd, "fr"))
    if dry and not cfg["keys"].get("anthropic_api_key"):
        # prueba local sin clave: no se llama a la API, se usa un veredicto fijo para probar el render
        log("dry-run sin anthropic_api_key: veredicto de prueba")
        v = {"score": 10, "reason": "prueba sin juez", "spoiler": False,
             "title_es": f"prueba de {cand['name']} en gta 6 🔥", "title_en": f"{cand['name']} gta 6 test clip 🔥",
             "question_es": "¿qué opinas?", "question_en": "thoughts?"}
    else:
        v = J.judge(cfg, shots, transcript, cand["name"], PLAT[cand["platform"]][0], cand["context"])
    if v.get("score", 0) < cfg["judge"]["min_score"]:
        return None, v
    acc = cfg["accounts"][lang]
    game, shift = media.game_box(info, cam)
    rc = {"dir": wd, "src": src, "ss": ss, "to": to, "fps": info["fps"], "cam": cam, "game": game,
          "game_shift": shift, "name": cand["name"], "platform": PLAT[cand["platform"]][1], "user": cand["creator"],
          "accent": acc["accent"], "title": v["title_" + lang]}
    if acc["subs"]:  # solo si la cuenta los pide en config.yaml
        rc.update(subs=True, lang=src_lang)
    rc.update(narrate(cfg, v.get("intro_" + lang), lang, wd))
    with open(os.path.join(wd, "cfg.json"), "w", encoding="utf-8") as f:
        json.dump(rc, f, ensure_ascii=False)
    subprocess.run([sys.executable, os.path.join(C.ROOT, "clipbot", "rendk5.py"), os.path.join(wd, "cfg.json")],
                   check=True, timeout=1800)
    out = os.path.join(wd, "clip_v5.mp4")
    thumb = media.frames(out, [min(peak_t - ss, to - ss - 0.5)], os.path.join(wd, "th"), width=1080)[0]
    return {"video": out, "thumb": thumb, "verdict": v}, v


# ---------------------------------------------------------------- publicación
def publish(cfg, lang, cand, res, dry):
    acc, keys = cfg["accounts"][lang], cfg["keys"]
    v = res["verdict"]
    title = v["title_" + lang]
    day = C.now(cfg).strftime("%Y-%m-%d")
    spoiler = "⚠️ Spoilers\n" if v.get("spoiler") else ""
    url = PLAT[cand["platform"]][2] + cand["creator"]
    credit = f"Clip: {cand['name']} en {url}" if lang == "es" else f"Clip: {cand['name']} on {url}"
    desc = f"{title}\n\n{spoiler}{credit}\n{acc['disclaimer']}\n\n#{cand['creator']} {acc['hashtags']}"
    caption = f"{title}\n{spoiler}Clip: {url}\n#{cand['creator']} {acc['hashtags']}"
    links = []
    L = cfg["limits"]
    if acc["youtube"] and db.posts_today(lang, "youtube", day) < L["youtube_per_day"] \
            and time.time() - db.last_post_ts(lang, "youtube") > L["min_minutes_between_posts"] * 60:
        if dry:
            links.append("youtube(dry)")
        else:
            try:
                url = youtube.upload(keys["youtube"][lang], res["video"], title, desc,
                                     ["GTA 6", "GTA VI", cand["name"], "GTA 6 clips"], res["thumb"],
                                     v.get("question_" + lang), lang)
                db.add_post(lang, "youtube", cand["creator"], title, url, cand["key"], day)
                db.event(day, lang, "publicado")
                links.append(url)
            except Exception as e:
                db.event(day, lang, "fallo_publicacion")
                links.append(f"YouTube falló: {e}")
    # TikTok permite 15 publicaciones al día por cuenta; se respeta un tope propio por debajo de eso
    # TikTok/IG castigan a las cuentas que suben mucho y seguido: tope diario, horas mínimas entre posts
    # y nunca clips "traducidos" (streamer en inglés en la cuenta en español)
    plats = [p for p in ("tiktok", "instagram") if acc.get(p) and not cand.get("translated")
             and db.posts_today(lang, p, day) < L.get(p + "_per_day", 2)
             and time.time() - db.last_post_ts(lang, p) > L.get(p + "_min_minutes_between", 180) * 60]
    res["manual"] = not plats  # si no sale automático, el video llega por Telegram para subirlo a mano
    if plats and dry:
        links.append("+".join(plats) + "(dry)")
    elif plats:
        try:
            urls = uploadpost.upload(keys["uploadpost_api_key"], acc["uploadpost_user"], res["video"], caption,
                                     plats, v.get("question_" + lang))
            for p, u in urls.items():
                db.add_post(lang, p, cand["creator"], title, u, cand["key"], day)
                db.event(day, lang, "publicado_" + p)
                links.append(f"{p}: {u}" if u.startswith("http") else f"{p} ✓")
        except Exception as e:
            db.event(day, lang, "fallo_publicacion")
            links.append(f"Upload-Post falló: {e}")
            res["manual"] = True
    return links, caption


# ---------------------------------------------------------------- ciclo
def run_once(cfg, dry=False):
    t = C.now(cfg)
    if C.is_quiet(cfg, t):
        log("horario de silencio")
        return
    streams, clips = twitch.category(cfg["game"])
    for s in streams + clips:
        s.setdefault("platform", "twitch")
    log(f"Twitch: {len(streams)} streams · {len(clips)} clips en la categoría")
    ks = list(roster(cfg, "kick"))
    if ks:
        try:
            kstreams, kclips = kick.live_gta(ks), kick.clips(ks)
            log(f"Kick: {len(kstreams)} de la lista en vivo en GTA 6 · {len(kclips)} clips")
            streams = sorted(streams + kstreams, key=lambda s: -s["viewersCount"])
            clips += kclips
        except Exception as e:
            log("Kick falló:", e)
    if cfg["live_capture"]["enabled"]:
        # reparte la grabación entre idiomas (p. ej. 4 → 2 ES + 2 EN); si un idioma no tiene, el otro usa el cupo
        n = cfg["live_capture"]["streams"]
        by = {l: [rec_key(s) for s in streams
                  if lang_of(cfg, s["broadcaster"]["login"], s["language"], s.get("platform", "twitch")) == l]
              for l in LANGS}
        top = [x for l in LANGS for x in by[l][:n // len(LANGS)]]
        rest = [x for l in LANGS for x in by[l] if x not in top]
        top += rest[:n - len(top)]
        live.sync(cfg["workdir"], top, cfg["live_capture"]["buffer_minutes"])
        if (cfg.get("shorts") or {}).get("enabled"):
            try:  # tomas de gameplay real para los Shorts de tips
                from .shorts import library
                library.capture_gameplay(cfg, cfg["workdir"], max_new=1)
                if (cfg.get("long") or {}).get("capture"):
                    library.capture_gameplay_h(cfg, cfg["workdir"], max_new=1)  # para los videos largos
            except Exception as e:
                log("biblioteca:", e)
    for lang in LANGS:
        cands = candidates(cfg, streams, clips, lang)
        translated = False
        if not cands and lang == "es" and cfg.get("translate_fallback", False):
            cands = candidates(cfg, streams, clips, "en")[:2]
            translated = True
        made = 0
        for cand in cands[:4]:
            if made >= cfg["limits"]["per_run_per_lang"]:
                break
            if db.moment_near(cand["creator"], cand.get("moment_ts")):
                continue  # otro clip/pico del mismo momento ya se procesó en esta corrida
            wd = os.path.join(cfg["workdir"], f"{t:%Y%m%d-%H%M}-{lang}-{cand['creator']}")
            log(lang, "probando", cand["kind"], cand["creator"], round(cand["score"]))
            day = t.strftime("%Y-%m-%d")
            if not dry:
                db.event(day, lang, "probado")
            try:
                cand["translated"] = translated
                res, v = produce(cfg, cand, lang, wd, translated, dry)
            except Exception:
                log(traceback.format_exc()[-800:])
                if not dry:
                    db.mark_used(cand["key"], lang, cand["creator"])
                    db.add_moment(cand["creator"], cand.get("moment_ts"))
                    db.event(day, lang, "error")
                continue
            if not dry:  # una prueba no debe "gastar" momentos que luego se publicarían
                db.mark_used(cand["key"], lang, cand["creator"])
                db.add_moment(cand["creator"], cand.get("moment_ts"))
            if not res:
                log("descartado:", v.get("reason"))
                if not dry:
                    db.event(day, lang, "descartado")
                continue
            rep = looks_repeated(cand["creator"], lang, res["verdict"].get("title_" + lang))
            if rep:
                log("repetido, no se publica. Ya estaba:", rep[:80])
                if not dry:
                    db.event(day, lang, "descartado")
                continue
            links, caption = publish(cfg, lang, cand, res, dry)
            tag = "ES traducido" if translated else lang.upper()
            msg = (f"🎬 {tag} · {cand['name']}\n{res['verdict']['title_' + lang]}\n"
                   f"Fuente: {cand['context'][:160]}\n" + "\n".join(links) +
                   ("\n\n📲 Para TikTok: el caption llega en el siguiente mensaje" if res.get("manual") else ""))
            notify.send(cfg, msg, res["video"] if res.get("manual") else None)
            if res.get("manual"):
                notify.send(cfg, caption)  # solo el caption, para copiarlo entero con un toque
            made += 1
    # limpia carpetas de trabajo de más de 1 día
    for d in os.listdir(cfg["workdir"]):
        p = os.path.join(cfg["workdir"], d)
        if d != "live" and os.path.isdir(p) and time.time() - os.path.getmtime(p) > 86400:
            shutil.rmtree(p, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    # los logs y avisos llevan emojis: que nunca tumben la corrida por el encoding de la consola
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    cfg = C.load()
    if a.loop:
        while True:
            try:
                report.maybe_send(cfg)  # reporte diario por Telegram (corre también en horario de silencio)
            except Exception:
                log("reporte:", traceback.format_exc()[-600:])
            try:
                from .shorts import make as shorts_make
                shorts_make.maybe_run(cfg)  # Short de tips del día (ES y EN), en segundo plano
                from .shorts import make_long
                make_long.maybe_run(cfg)  # video largo (días y hora de config), en segundo plano
            except Exception:
                log("shorts:", traceback.format_exc()[-600:])
            try:
                run_once(cfg, a.dry_run)
            except Exception:
                log(traceback.format_exc()[-1500:])
                notify.send(cfg, "⚠️ ClipBot error:\n" + traceback.format_exc()[-800:])
            time.sleep(cfg["interval_minutes"] * 60)
    else:
        run_once(cfg, a.dry_run)


if __name__ == "__main__":
    main()
