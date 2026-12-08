"""Juez de TOGI (Claude): ¿el momento se entiende solo, engancha al inicio y no promociona casinos?"""
import base64
import json
import re

import anthropic

CATEGORIES = ("casino", "lifestyle", "gym", "humor", "travel", "family", "cars", "money", "other")

PROMPT = """You are the editor of a TOGI (Shane Stoffer) clip page on YouTube Shorts, TikTok and Instagram Reels.
TOGI is a bodybuilder/vlogger: huge-stakes gambling, Vegas, his $5M house, fishing, cars, gym, his friends (Leii, etc.).
I give you 4 frames of a candidate clip, its transcript and where it comes from.
Source: {context}
Transcript: "{transcript}"

Judge it with these rules:
1. SELF-CONTAINED: a stranger who never saw the full video must understand what happens (setup + payoff/reaction).
   If it starts mid-sentence about something we never see, or the payoff is missing: low score.
2. HOOK: the first 2 seconds must grab attention (a strong line, a reaction, something visually crazy).
   If the first seconds are filler, give hook_start = seconds to skip (0-6) so the clip starts on the hook.
3. ZERO casino promotion: never mention casino brands, codes, links, "sign up", deposit bonuses, sponsors.
   Showing a casino/slots/blackjack/roulette moment is allowed ONLY on YouTube: set category="casino"
   and casino_visible=true whenever gambling (online or physical, slots, cards, chips, betting screens) is on screen
   or is the topic.
4. Score 0 if: nudity, slurs, minors in risky situations, another creator's podcast/show (Caleb Hammer, Iced Coffee Hour,
   Bradley Martyn, etc.), an ad read/sponsor segment, or a black/loading screen.
5. What explodes on TOGI edit pages (score these higher): Leii (his best friend), wholesome moments and gifts,
   and strong one-liners about mindset, discipline, money or success that work as a quote. TOGI talking to camera
   or to someone, in one continuous take, is the ideal shape (the clip is 10-17 s of him talking).
6. Must actually be TOGI's content (his vlog/stream), with TOGI or his crew on camera for most of it.

Write (US English, natural, lowercase except names, no clickbait lies, 0-2 emojis):
- title: WHO + WHAT HAPPENED, max 90 chars (e.g. "togi bets his car on one spin of roulette 😳"). Never reveal the
  ending in the title.
- question: short first-comment question that invites replies.
- post_text: the TikTok/IG caption, a short punchy phrase (3-8 words, lowercase, may quote his line), no hashtags.
- caption: on-screen hook text shown on top of the video, 3-10 words, lowercase, TikTok-edit style, sets up the
  moment without spoiling it (e.g. "togi when the car dealer laughed at him", "pov: you bet your car on black").

Reply ONLY with JSON:
{{"score": 0-10, "reason": "max 25 words", "category": one of {cats}, "casino_visible": true|false,
 "hook_start": 0-6, "title": "...", "question": "...", "post_text": "...", "caption": "..."}}"""


def judge(cfg, frames, transcript, context):
    client = anthropic.Anthropic(api_key=cfg["keys"]["anthropic_api_key"])
    content = []
    for p in frames:
        with open(p, "rb") as f:
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                         "data": base64.b64encode(f.read()).decode()}})
    content.append({"type": "text", "text": PROMPT.format(context=context, transcript=transcript[:2500],
                                                          cats=list(CATEGORIES))})
    msg = client.messages.create(model=cfg["judge"]["model"], max_tokens=1200,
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
        out["hook_start"] = max(0.0, min(6.0, float(out.get("hook_start") or 0)))
    except (TypeError, ValueError):
        out["hook_start"] = 0.0
    return out


def is_casino(cand, verdict):
    """Casino = solo YouTube. Ante la duda (Kick, o el juez lo vio), es casino."""
    return bool(cand.get("casino") or verdict.get("casino_visible") or verdict.get("category") == "casino")


CUTS_PROMPT = """These are {n} frames, one per short shot that will be used in a fast montage on TikTok/Instagram.
For each frame, say if it must be REMOVED: gambling of any kind visible (slots, cards, chips, roulette, betting
screens, casino floor), black/loading screen, ad/sponsor/logo card, unreadable blur, or someone other than TOGI's
world (another creator's podcast set). Reply ONLY with JSON: {{"remove": [indexes starting at 0]}}"""


def check_cuts(cfg, frames):
    """Índices de cortes del montaje que no pueden ir a TikTok/IG (casino, negro, anuncios)."""
    client = anthropic.Anthropic(api_key=cfg["keys"]["anthropic_api_key"])
    content = []
    for i, p in enumerate(frames):
        with open(p, "rb") as f:
            content.append({"type": "text", "text": f"Frame {i}:"})
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                         "data": base64.b64encode(f.read()).decode()}})
    content.append({"type": "text", "text": CUTS_PROMPT.format(n=len(frames))})
    msg = client.messages.create(model=cfg["judge"]["model"], max_tokens=300,
                                 messages=[{"role": "user", "content": content}])
    txt = "".join(b.text for b in msg.content if b.type == "text")
    m = re.search(r"\{.*\}", txt, re.S)
    try:
        return {int(i) for i in json.loads(m.group(0)).get("remove", [])} if m else set(range(len(frames)))
    except (json.JSONDecodeError, ValueError, TypeError):
        return set(range(len(frames)))
