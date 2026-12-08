"""Transcripción por oraciones (faster-whisper con tiempos por palabra) para que el juez elija inicio y fin."""
import os
import subprocess


def sentences(src, lang="en"):
    """[(inicio, fin, texto)] por oración, en segundos dentro del archivo."""
    from faster_whisper import WhisperModel
    wav = src + ".16k.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-ac", "1", "-ar", "16000", wav], check=True)
    model = WhisperModel("small", device=os.environ.get("CLIPBOT_WHISPER_DEVICE", "cpu"), compute_type="int8")
    segs, _ = model.transcribe(wav, language=lang, word_timestamps=True, vad_filter=True)
    words = [w for s in segs for w in (s.words or []) if w.word.strip()]
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        gap = words[i + 1].start - w.end if i + 1 < len(words) else 9
        if w.word.strip()[-1:] in ".?!" or gap > 0.9:
            out.append((round(cur[0].start, 2), round(cur[-1].end, 2), " ".join(x.word.strip() for x in cur)))
            cur = []
    return out


def as_text(sents):
    return "\n".join(f"[{a:.1f}-{b:.1f}] {t}" for a, b, t in sents)


def snap(sents, start, end):
    """Ajusta inicio y fin al comienzo y final de oraciones reales."""
    if not sents:
        return start, end
    s0 = min(sents, key=lambda s: abs(s[0] - start))[0]
    e0 = min((s for s in sents if s[1] > s0), key=lambda s: abs(s[1] - end), default=sents[-1])[1]
    return s0, e0
