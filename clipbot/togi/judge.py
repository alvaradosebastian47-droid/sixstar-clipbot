"""Juez de TOGI (Claude): ¿el momento se entiende solo, engancha al inicio y no promociona casinos?"""
import base64
import json
import re

import anthropic

CATEGORIES = ("mindset", "money_story", "funny", "human", "transformation", "debate", "casino", "other")
TAGS = ("money", "cars", "gym", "travel", "family", "work")


class BrainDown(RuntimeError):
    """El cerebro (API de Claude) no responde: sin saldo, clave mala, límite o caída. El bot no debe gastar
    candidatos ni seguir en silencio: se avisa por Telegram y se reintenta en la próxima vuelta."""


def _create(client, **kw):
    try:
        return client.messages.create(**kw)
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError, anthropic.RateLimitError,
            anthropic.APIConnectionError, anthropic.InternalServerError) as e:
        raise BrainDown(f"{type(e).__name__}: {str(e)[:200]}") from e
    except anthropic.BadRequestError as e:
        if "credit" in str(e).lower() or "billing" in str(e).lower():
            raise BrainDown(f"sin saldo: {str(e)[:200]}") from e
        raise

PROMPT = """You are the editor of a TOGI (Shane Stoffer) edit page on YouTube Shorts, TikTok and Instagram Reels.
TOGI is a bodybuilder/vlogger: big money, Vegas, his $5M house, fishing, cars, gym, his best friend Leii.
I give you 4 frames around the moment viewers replay most, and the timestamped transcript of ~70 s around it.
Source: {context}
Transcript (seconds within this file):
{transcript}

Pick ONE clip of TOGI talking, {lo}-{hi} seconds long, that will be followed by a 5 s lifestyle montage.
What goes viral on TOGI edit pages (24 videos over 500K views analyzed):
- ONE idea that fits a 2-6 word title ("This is the right mentality", "Don't try to impress others", "Be grateful",
  "24 hours > Billion dollars").
- Categories, by views: mindset (a universal lesson about money, focus, gratitude, not impressing anyone),
  money_story (an anecdote with a crazy number), funny (reaction / joke, also on a podcast), human (TOGI being a real
  friend, kind, Leii, gifts), transformation (gym / body), debate (with another creator).
- START on the thesis or the number: the first words already are the idea ("The reason you're broke...",
  "I spent $243K on..."). END right on the punchline / final line of the lesson / the number.
- High energy (louder/faster voice, laughs, reactions) scores higher.

Score 0 if any of these: starts mid-sentence or with a connector (and, so, because, like I said, anyway); depends
on something earlier ("this guy", "that thing") without explaining it; sponsor read, greetings, intro/outro,
subscribe/links; filler with no punchline, logistics ("let's go to the car"), long silences; cuts before the
punchline; someone else talks more than 40% (unless TOGI's reaction is the punchline); nudity or slurs; any
casino promotion (brands, codes, links, sign up, bonuses).
Gambling (slots, cards, chips, roulette, betting screens, casino floor) on screen or as the topic is allowed ONLY
on YouTube: then category="casino" and casino_visible=true.

Write (US English, natural):
- start, end: seconds, exactly the start of a transcript sentence and the end of a transcript sentence.
- title: the 2-6 word idea (e.g. "Be grateful", "Togi's $243K tuna").
- yt_title: YouTube title, WHO + WHAT, max 90 chars, lowercase except names, 0-1 emoji, no spoiler.
- tags: exactly 3 of {tags} for choosing montage shots that PROVE what he says.
- question: short first-comment question.

Reply ONLY with JSON:
{{"score": 0-10, "reason": "max 25 words", "category": one of {cats}, "casino_visible": true|false,
 "start": 0.0, "end": 0.0, "title": "...", "yt_title": "...", "tags": ["..","..",".."], "question": "..."}}"""


def judge(cfg, frames, transcript, context, lo=15, hi=28):
    client = anthropic.Anthropic(api_key=cfg["keys"]["anthropic_api_key"])
    content = []
    for p in frames:
        with open(p, "rb") as f:
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                         "data": base64.b64encode(f.read()).decode()}})
    content.append({"type": "text", "text": PROMPT.format(context=context, transcript=transcript[:6000],
                                                          cats=list(CATEGORIES), tags=list(TAGS), lo=lo, hi=hi)})
    msg = _create(client, model=cfg["judge"]["model"], max_tokens=1200,
                                 messages=[{"role": "user", "content": content}])
    txt = "".join(b.text for b in msg.content if b.type == "text")
    m = re.search(r"\{.*\}", txt, re.S)
    try:
        out = json.loads(m.group(0)) if m else None
    except json.JSONDecodeError:
        out = None
    if out is None:
        return {"score": 0, "reason": f"sin JSON ({msg.stop_reason}): {txt[:200]}"}
    out["category"] = out.get("category") if out.get("category") in CATEGORIES else "other"
    try:
        out["start"], out["end"] = float(out.get("start")), float(out.get("end"))
    except (TypeError, ValueError):
        return {"score": 0, "reason": "el juez no dio inicio/fin"}
    out["tags"] = [t for t in (out.get("tags") or []) if t in TAGS][:3]
    out["yt_title"] = out.get("yt_title") or out.get("title") or ""
    return out


def is_casino(cand, verdict):
    """Casino = solo YouTube. Ante la duda (Kick, o el juez lo vio), es casino."""
    return bool(cand.get("casino") or verdict.get("casino_visible") or verdict.get("category") == "casino")


CUTS_PROMPT = """These are {n} frames, one per 1-second shot candidate for a fast lifestyle montage of TOGI.
For each frame give the tags it shows (from {tags}; empty if none) and whether it must be REMOVED: gambling of any
kind visible (slots, cards, chips, roulette, betting screens, casino floor){casino_rule}, black/loading screen,
ad/sponsor/logo card, unreadable blur, nothing lifestyle/success-related (random filler).
Reply ONLY with JSON: {{"shots": [{{"i": 0, "remove": true|false, "tags": ["..."]}}, ...]}}"""


def check_cuts(cfg, frames, allow_casino=False):
    """{índice: [tags]} de los cortes aptos para el montaje (casino solo se permite si el clip va solo a YouTube)."""
    client = anthropic.Anthropic(api_key=cfg["keys"]["anthropic_api_key"])
    content = []
    for i, p in enumerate(frames):
        with open(p, "rb") as f:
            content.append({"type": "text", "text": f"Frame {i}:"})
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                         "data": base64.b64encode(f.read()).decode()}})
    rule = " (ALLOWED here: do not remove for gambling)" if allow_casino else ""
    content.append({"type": "text", "text": CUTS_PROMPT.format(n=len(frames), tags=list(TAGS), casino_rule=rule)})
    msg = _create(client, model=cfg["judge"]["model"], max_tokens=800,
                                 messages=[{"role": "user", "content": content}])
    txt = "".join(b.text for b in msg.content if b.type == "text")
    m = re.search(r"\{.*\}", txt, re.S)
    try:
        shots = json.loads(m.group(0)).get("shots", []) if m else []
        return {int(x["i"]): [t for t in x.get("tags") or [] if t in TAGS] for x in shots if not x.get("remove")}
    except (json.JSONDecodeError, ValueError, TypeError, KeyError):
        return {}
