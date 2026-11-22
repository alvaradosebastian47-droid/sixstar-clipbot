"""Tema + investigación con búsqueda web + guion estructurado para un Short de tips de GTA 6."""
import json
import os

import anthropic

from .library import TAGS, KIT

FALLBACK_BETA = "server-side-fallback-2026-07-01"


def emojis():
    return sorted(f for f in os.listdir(os.path.join(KIT, "emo")) if f.endswith(".png"))


def _client(cfg):
    return anthropic.Anthropic(api_key=cfg["keys"]["anthropic_api_key"], timeout=600)


def _model(cfg):
    return cfg.get("shorts", {}).get("model", "claude-opus-5-5")


def research(cfg, lang, today, avoid):
    """Elige un tema nuevo y junta datos verificados con fuente. Devuelve notas en texto."""
    idioma = "español latino" if lang == "es" else "English (US)"
    prompt = f"""Eres el investigador de SIX STAR, canal de Shorts de GTA 6 ({idioma}). Hoy es {today}.
GTA 6 salió a la venta el 19 de noviembre de 2026, así que ya hay guías y datos reales del juego.

Elige UN tema para un Short tipo "N cosas" (3 a 5 puntos) que la gente de verdad busca, por ejemplo:
cómo ganar dinero rápido, trucos/secretos poco conocidos, datos curiosos, easter eggs, mejores autos o armas
y dónde conseguirlos, errores que todos cometen, cosas que no sabías que podías hacer, comparaciones con GTA 5.
Prefiere temas de búsqueda alta y práctica ("cómo ganar dinero", "secretos del mapa").

NO repitas estos temas ya publicados: {json.dumps(avoid, ensure_ascii=False)}

Usa la búsqueda web: guías (IGN, GameSpot, Polygon, Eurogamer, PC Gamer, GameRant, wikis de fans) y,
para trucos, varias fuentes que coincidan. NO inventes nada: cada punto debe tener un dato concreto
(lugar, precio, número, nombre, pasos) confirmado por al menos una fuente fiable. Si algo solo aparece en
foros o rumores, márcalo "SIN CONFIRMAR" o descártalo.

Entrega notas claras: TEMA, por qué la gente lo busca, y de 3 a 5 PUNTOS, cada uno con el dato,
1-2 detalles útiles y la(s) URL de fuente."""
    resp = _client(cfg).beta.messages.create(
        model=_model(cfg), max_tokens=16000, betas=[FALLBACK_BETA], fallbacks="default",
        output_config={"effort": "high"},
        tools=[{"type": "web_search_20260209", "name": "web_search", "max_uses": 10}],
        messages=[{"role": "user", "content": prompt}])
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude rechazó la investigación")
    return "".join(b.text for b in resp.content if b.type == "text").strip()


def _schema():
    s = lambda **k: dict(type="string", **k)
    point = {"type": "object", "additionalProperties": False,
             "required": ["heading", "say_heading", "emoji", "narration", "footage", "graphic", "unconfirmed",
                          "source"],
             "properties": {
                 "heading": s(description="Título en pantalla, MAYÚSCULAS, máximo 16 caracteres"),
                 "say_heading": s(description="Cómo se dice el título en la voz, 1-4 palabras"),
                 "emoji": {"type": "string", "enum": emojis()},
                 "narration": s(description="1 a 3 frases cortas con el dato concreto"),
                 "footage": {"type": "array", "items": {"type": "string", "enum": TAGS}},
                 "graphic": {"type": "object", "additionalProperties": False,
                             "required": ["kind", "number", "prefix", "label", "items"],
                             "properties": {
                                 "kind": {"type": "string", "enum": ["none", "counter", "stars", "buttons", "logo_gta5",
                                                                     "logo_gta6", "pills", "map"]},
                                 "number": {"type": "integer"},
                                 "prefix": s(),
                                 "label": s(),
                                 "items": {"type": "array", "items": {"type": "string"}}}},
                 "unconfirmed": {"type": "boolean"},
                 "source": s(description="Fuente corta, ej. 'IGN' o 'GameSpot'")}}
    return {"type": "object", "additionalProperties": False,
            "required": ["topic", "yt_title", "hook_line1", "hook_line2", "intro", "points", "cta", "green_words",
                         "red_words", "description", "first_comment"],
            "properties": {
                "topic": s(), "yt_title": s(), "hook_line1": s(), "hook_line2": s(), "intro": s(),
                "points": {"type": "array", "items": point}, "cta": s(),
                "green_words": {"type": "array", "items": {"type": "string"}},
                "red_words": {"type": "array", "items": {"type": "string"}},
                "description": s(), "first_comment": s()}}


def script(cfg, lang, notes):
    es = lang == "es"
    numero = "Número uno: ... Número dos: ..." if es else "Number one: ... Number two: ..."
    prompt = f"""Con estas notas investigadas, escribe el guion de un YouTube Short de SIX STAR en
{'español latino natural' if es else 'natural US English'}, estilo "N cosas" (formato COLETHEMAN):

NOTAS:
{notes}

REGLAS:
- 3 a 5 puntos (los que estén bien confirmados). Duración total hablada 35-50 s (~{'95-125' if es else '100-130'} palabras en total).
- intro = gancho de UNA frase fuerte que prometa el beneficio (sin decir "hola" ni "en este video").
- hook_line1 = 1-3 palabras grandes en blanco (ej. "{'5 TRUCOS' if es else '5 TRICKS'}"), hook_line2 = 1-2 palabras en verde
  (ej. "{'DE DINERO' if es else 'FOR MONEY'}"). Todo en MAYÚSCULAS.
- La voz dice cada punto como "{numero}" seguido de say_heading y luego narration. NO escribas "Número"
  dentro de narration ni de say_heading.
- narration: concreta, con el dato útil (lugar, precio, pasos). Frases cortas. Sin relleno.
- Si un dato no está confirmado, unconfirmed=true y dilo en la voz ("según jugadores"...).
- heading: MAYÚSCULAS, máx. 16 caracteres. emoji: el que mejor ilustre el punto (de la lista permitida).
- footage: 2-4 etiquetas de lo que debe VERSE en las tomas de fondo mientras se habla de ese punto.
- graphic (elige el que sume, o "none"):
  counter = número animado grande (number, prefix como "$", label arriba como "PAGO" o "VELOCIDAD");
  stars = nivel de búsqueda policial (number 1-6); buttons = pasos/botones (items: 1-3 textos cortos);
  logo_gta5 / logo_gta6 = comparación con GTA 5 / GTA 6; pills = 1-3 datos cortos en tarjetas (items);
  map = ubicación en mapa ilustrativo (label = nombre del lugar). Textos de gráficos en MAYÚSCULAS, cortos.
  En los textos de pantalla NO uses flechas ni símbolos especiales (↑ → ★ etc.): escribe con letras
  ("ARRIBA, DERECHA, ABAJO"). En la voz, escribe los números grandes con letras si suenan mejor.
- cta = pregunta final corta que invite a comentar y conecte con el inicio (loop).
- green_words / red_words: 4-10 palabras clave de la narración (positivas en verde, negativas en rojo), tal cual se escriben.
- yt_title: máx. 90 caracteres, gancho claro + 1-2 emojis, incluye "GTA 6". description: 2-3 líneas + fuentes (nombres).
- first_comment: pregunta para fijar como primer comentario.
- No copies frases de las fuentes palabra por palabra."""
    resp = _client(cfg).beta.messages.create(
        model=_model(cfg), max_tokens=16000, betas=[FALLBACK_BETA], fallbacks="default",
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": _schema()}},
        messages=[{"role": "user", "content": prompt}])
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude rechazó el guion")
    txt = "".join(b.text for b in resp.content if b.type == "text")
    spec = json.loads(txt)
    spec["points"] = spec["points"][:5]
    if len(spec["points"]) < 3:
        raise RuntimeError("guion con menos de 3 puntos")
    return spec
