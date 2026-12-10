"""Tema + investigación + guion para VIDEOS LARGOS (guías horizontales de 8-10 min) de GTA 6."""
import json

from .library import TAGS
from .writer import FALLBACK_BETA, _client, _model, emojis


def research(cfg, lang, today, avoid):
    idioma = "español latino" if lang == "es" else "English (US)"
    prompt = f"""Eres el investigador de SIX STAR, canal de YouTube de GTA 6 ({idioma}). Hoy es {today}.
GTA 6 salió el 19 de noviembre de 2026: ya hay guías y datos reales del juego.

Elige UN tema para un VIDEO LARGO de YouTube (guía de 8 a 10 minutos) que la gente busca en YouTube y Google
y que siga siendo útil por meses. Ejemplos del tipo: "Guía COMPLETA para ganar dinero en GTA 6",
"Todos los secretos y easter eggs del mapa", "Los mejores autos y dónde conseguirlos", "Todo lo que el juego
no te explica", "Cómo sacar el 100 %", "Mejores armas y mejoras", "Errores que te arruinan la partida".

NO repitas estos temas recientes del canal: {json.dumps(avoid, ensure_ascii=False)}

Usa la búsqueda web (IGN, GameSpot, Polygon, Eurogamer, PC Gamer, GameRant, PowerPyx, wikis de fans; para
trucos, varias fuentes que coincidan). NO inventes nada: cada punto con datos concretos (lugar, precio, pasos,
nombres, números) confirmados por al menos una fuente fiable; lo que solo esté en foros, márcalo SIN CONFIRMAR o descártalo.

Entrega notas: TEMA, por qué se busca, y de 8 a 12 PUNTOS, cada uno con el dato, 2-4 detalles útiles
(cómo, dónde, cuánto, errores a evitar) y la(s) URL de fuente."""
    resp = _client(cfg).beta.messages.create(
        model=_model(cfg), max_tokens=32000, betas=[FALLBACK_BETA], fallbacks="default",
        output_config={"effort": "high"},
        tools=[{"type": "web_search_20260209", "name": "web_search", "max_uses": 16}],
        messages=[{"role": "user", "content": prompt}])
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude rechazó la investigación")
    return "".join(b.text for b in resp.content if b.type == "text").strip()


def _schema():
    s = lambda **k: dict(type="string", **k)
    graphic = {"type": "object", "additionalProperties": False,
               "required": ["kind", "number", "prefix", "label", "items"],
               "properties": {"kind": {"type": "string", "enum": ["none", "counter", "stars", "buttons", "logo_gta5",
                                                                  "logo_gta6", "pills", "map"]},
                              "number": {"type": "integer"}, "prefix": s(), "label": s(),
                              "items": {"type": "array", "items": {"type": "string"}}}}
    chapter = {"type": "object", "additionalProperties": False,
               "required": ["heading", "say_heading", "emoji", "narration", "footage", "graphic", "unconfirmed", "source"],
               "properties": {"heading": s(description="Título del capítulo en pantalla, MAYÚSCULAS, máx. 22 caracteres"),
                              "say_heading": s(description="Cómo lo dice la voz al empezar el capítulo, 2-6 palabras"),
                              "emoji": {"type": "string", "enum": emojis()},
                              "narration": s(description="80-120 palabras, datos concretos"),
                              "footage": {"type": "array", "items": {"type": "string", "enum": TAGS}},
                              "graphic": graphic, "unconfirmed": {"type": "boolean"}, "source": s()}}
    return {"type": "object", "additionalProperties": False,
            "required": ["topic", "yt_title", "thumb_line1", "thumb_line2", "thumb_emoji", "intro", "chapters", "outro",
                         "green_words", "red_words", "description", "first_comment", "tags"],
            "properties": {"topic": s(), "yt_title": s(), "thumb_line1": s(), "thumb_line2": s(),
                           "thumb_emoji": {"type": "string", "enum": emojis()}, "intro": s(),
                           "chapters": {"type": "array", "items": chapter}, "outro": s(),
                           "green_words": {"type": "array", "items": {"type": "string"}},
                           "red_words": {"type": "array", "items": {"type": "string"}},
                           "description": s(), "first_comment": s(),
                           "tags": {"type": "array", "items": {"type": "string"}}}}


def script(cfg, lang, notes):
    es = lang == "es"
    prompt = f"""Con estas notas investigadas, escribe el guion de un VIDEO LARGO de YouTube de SIX STAR
en {'español latino natural' if es else 'natural US English'}, estilo guía rápida y entretenida (voz de narrador, sin relleno):

NOTAS:
{notes}

REGLAS:
- 8 a 12 capítulos (los bien confirmados). Total hablado: {'1250-1550' if es else '1300-1600'} palabras (8-10 min).
- intro: 40-60 palabras. Gancho fuerte en la primera frase (qué va a ganar quien mire), luego qué se viene,
  y un "quédate hasta el final" honesto. Sin "hola", sin "en este video".
- Cada capítulo: say_heading (lo dice la voz al empezar, 2-6 palabras, ej. "{'Primero: los autos para Moses' if es else 'First: cars for Moses'}")
  y narration de 80-120 palabras con el dato útil (cómo, dónde, cuánto, qué evitar). Frases cortas, ritmo alto.
  No repitas say_heading dentro de narration.
- Lo no confirmado: unconfirmed=true y dilo en la voz ("{'según jugadores' if es else 'according to players'}").
- heading: MAYÚSCULAS, máx. 22 caracteres. emoji: el que mejor ilustre (de la lista). footage: 2-4 etiquetas de lo
  que debe VERSE de fondo. graphic: counter (number+prefix+label) / stars (1-6) / buttons (1-3 pasos) /
  logo_gta5 / logo_gta6 / pills (1-3 datos) / map (label=lugar) / none. Textos de gráficos en MAYÚSCULAS, cortos,
  SIN flechas ni símbolos especiales. En la voz, números grandes con letras si suenan mejor.
- outro: 30-45 palabras: resumen en una frase, pide suscribirse de forma natural y cierra con una pregunta para comentar.
- yt_title: máx. 90 caracteres, con "GTA 6", gancho claro (beneficio o curiosidad), 0-1 emoji. Sin clickbait falso.
- thumb_line1 / thumb_line2: texto de la MINIATURA, 1-3 palabras cada uno, MAYÚSCULAS, enorme y legible
  (ej. "{'DINERO' if es else 'MONEY'}" / "{'INFINITO' if es else 'GUIDE'}"). thumb_emoji: el que más llame la atención.
- description: 3-4 líneas que resuman el video con palabras clave + "{'Fuentes' if es else 'Sources'}: ..." (nombres).
  NO pongas capítulos ni marcas de tiempo (los agrega el bot).
- tags: 8-15 etiquetas de búsqueda. first_comment: pregunta para fijar.
- green_words / red_words: 8-16 palabras clave de la narración (positivas/negativas), tal cual se escriben.
- No copies frases de las fuentes palabra por palabra."""
    resp = _client(cfg).beta.messages.create(
        model=_model(cfg), max_tokens=32000, betas=[FALLBACK_BETA], fallbacks="default",
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": _schema()}},
        messages=[{"role": "user", "content": prompt}])
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude rechazó el guion")
    spec = json.loads("".join(b.text for b in resp.content if b.type == "text"))
    spec["chapters"] = spec["chapters"][:12]
    if len(spec["chapters"]) < 6:
        raise RuntimeError("guion largo con menos de 6 capítulos")
    return spec
