"""Voz de los Shorts con la API de ElevenLabs (voz "David – Deep, Attractive, Mysterious").

Devuelve el mp3 y el tiempo de CADA carácter del texto, para sincronizar subtítulos y gráficos.
"""
import base64

import requests

API = "https://api.elevenlabs.io/v1"


def _h(key):
    return {"xi-api-key": key, "Content-Type": "application/json"}


def find_voice(key, name="David"):
    """voice_id de la voz `name`: primero en las voces de la cuenta, si no, la agrega desde la biblioteca."""
    r = requests.get(f"{API}/voices", headers=_h(key), timeout=30)
    r.raise_for_status()
    mine = [v for v in r.json().get("voices", []) if v.get("name", "").lower().startswith(name.lower())]
    if mine:
        return mine[0]["voice_id"]
    r = requests.get(f"{API}/shared-voices", headers=_h(key), params={"search": name, "page_size": 30}, timeout=30)
    r.raise_for_status()
    lib = r.json().get("voices", [])
    best = [v for v in lib if v.get("name", "").lower().startswith(name.lower()) and "deep" in
            (v.get("name", "") + " " + v.get("description", "") + " " + str(v.get("descriptive", ""))).lower()]
    v = (best or [x for x in lib if x.get("name", "").lower().startswith(name.lower())] or [None])[0]
    if not v:
        raise RuntimeError(f"No encontré la voz '{name}' en ElevenLabs")
    r = requests.post(f"{API}/voices/add/{v['public_owner_id']}/{v['voice_id']}", headers=_h(key),
                      json={"new_name": v.get("name", name)}, timeout=30)
    r.raise_for_status()
    return r.json().get("voice_id", v["voice_id"])


def tts(key, voice_id, text, out_mp3, lang="es", speed=1.07):
    """Genera la voz. Devuelve (chars, starts, ends) alineados con `text` carácter por carácter."""
    r = requests.post(f"{API}/text-to-speech/{voice_id}/with-timestamps", headers=_h(key),
                      params={"output_format": "mp3_44100_128"}, timeout=180,
                      json={"text": text, "model_id": "eleven_multilingual_v2", "language_code": lang,
                            "voice_settings": {"stability": 0.42, "similarity_boost": 0.8, "style": 0.18,
                                               "use_speaker_boost": True, "speed": speed}})
    if r.status_code >= 400:
        raise RuntimeError(f"ElevenLabs {r.status_code}: {r.text[:300]}")
    j = r.json()
    with open(out_mp3, "wb") as f:
        f.write(base64.b64decode(j["audio_base64"]))
    al = j.get("alignment") or j.get("normalized_alignment")
    return al["characters"], al["character_start_times_seconds"], al["character_end_times_seconds"]


def words(chars, starts, ends):
    """[(inicio, fin, palabra, índice del primer carácter)] a partir de la alineación por carácter."""
    out, cur, s0, i0 = [], "", None, 0
    for i, (ch, s, e) in enumerate(zip(chars, starts, ends)):
        if ch.isspace():
            if cur:
                out.append((s0, last_e, cur, i0))
                cur = ""
            continue
        if not cur:
            s0, i0 = s, i
        cur += ch
        last_e = e
    if cur:
        out.append((s0, last_e, cur, i0))
    return out
