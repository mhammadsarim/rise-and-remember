"""Original background score generated per video to fit the story's mood, plus the final audio mix."""
import re, zlib
from pathlib import Path
import numpy as np
import pipeline3d as base

SR = base.SR
# root Hz, chord roots (semitones), chord type, bpm, drums, lead
MOODS = {
    "war":     (73.42, [0, 0, -4, -2], "min", 92, 1.0, "ostinato"),
    "tragedy": (110.0, [0, -4, -7, -5], "min", 56, 0.0, "piano"),
    "mystery": (82.41, [0, 1, 0, -2], "min", 66, 0.15, "bell"),
    "triumph": (98.0, [0, 5, 7, 5], "maj", 88, 0.6, "ostinato"),
    "love":    (130.81, [0, -3, 5, 7], "maj", 68, 0.0, "piano"),
    "wisdom":  (110.0, [0, 5, -3, 7], "maj", 64, 0.0, "piano"),
}


def mood_for(mood, text):
    if mood in MOODS and mood != "wisdom":
        return mood
    t = text.lower()
    for name, rx in (("war", r"\b(war|battle|army|armies|invad\w+|siege|sword|conquer\w*)\b"),
                     ("tragedy", r"\b(died|death|fell|lost|mourn\w*|plague|famine)\b"),
                     ("mystery", r"\b(mystery|secret|vanished|unknown|hidden)\b"),
                     ("triumph", r"\b(victory|won|crowned|triumph|freedom)\b")):
        if len(re.findall(rx, t)) >= 2:
            return name
    return "wisdom"


def tone(freq, dur, harmonics, attack, decay=0.0):
    t = np.arange(int(dur * SR)) / SR
    a = sum(g * np.sin(2 * np.pi * freq * h * t) for h, g in harmonics)
    env = np.minimum(t / attack, 1) * np.minimum((dur - t) / min(attack, dur / 3), 1).clip(0)
    if decay:
        env *= np.exp(-t / decay)
    return (a * env).astype(np.float32)


def drum(rng, low, dur=0.6):
    t = np.arange(int(dur * SR)) / SR
    body = np.sin(2 * np.pi * (low * t + 25 * (1 - np.exp(-t * 18)) / 18 * 3)) * np.exp(-t / .16)
    noise = rng.standard_normal(len(t)) * np.exp(-t / .03) * .25
    return (body + noise).astype(np.float32)


def section(rng, mood, intensity):
    root, chords, kind, bpm, drums, lead = MOODS[mood]
    beat = 60 / bpm; bar = beat * 4
    out = np.zeros(int(SR * (bar * len(chords) + 2)), dtype=np.float32)
    third = 3 if kind == "min" else 4

    def put(sound, at, gain):
        s = int(at * SR); out[s:s + len(sound)] += sound[:len(out) - s] * gain

    for i, c in enumerate(chords):
        at, f = i * bar, root * 2 ** (c / 12)
        notes = [f * 2 ** (n / 12) for n in (0, third, 7, 12)]
        for note in notes[:3]:                       # warm strings
            for detune in (.997, 1.003):
                put(tone(note * detune, bar + 1.2, [(1, 1), (2, .4), (3, .2), (4, .1)], 1.0), at, .09)
        put(tone(f / 2, bar + .3, [(1, 1), (2, .3)], .15), at, .30)
        if lead == "ostinato":
            for k in range(8):
                put(tone(notes[[0, 0, 2, 0, 1, 0, 2, 3][k]], beat * .42, [(1, 1), (2, .6), (3, .35), (5, .15)], .012), at + k * beat / 2, .11 * intensity)
        else:
            for k in rng.permutation(4)[:3]:
                put(tone(notes[int(rng.integers(0, 4))] * 2, 2.4, [(1, 1), (2, .35 if lead == "piano" else .1), (3 if lead == "piano" else 2.76, .15)], .006, .7),
                    at + k * beat, .14 * intensity)
        if drums:
            for k, g in ((0, 1.0), (1.5, .45), (2, .7), (3, .5), (3.5, .6)):
                put(drum(rng, 58), at + k * beat, .5 * g * drums * intensity)
    return out[:int(SR * bar * len(chords))], out[int(SR * bar * len(chords)):]


def score(seconds, mood, seed):
    rng = np.random.default_rng(seed)
    made = [section(rng, mood, v) for v in (.55, .85, 1.0, .75)]
    n = int(SR * seconds)
    out = np.zeros(n + SR * 60, dtype=np.float32)
    pos = i = 0
    while pos < n:
        body, tail = made[i % len(made)]
        out[pos:pos + len(body)] += body
        out[pos + len(body):pos + len(body) + len(tail)] += tail
        pos += len(body); i += 1
    out = out[:n]
    return out / (np.max(np.abs(out)) + 1e-6) * .9


def build_audio(vid, voices, total, sfx_events, mood, text, out_path, workdir):
    rng = np.random.default_rng(7)
    n = int(SR * total) + SR
    track = np.zeros(n, dtype=np.float32)
    for start, wav in voices:
        a = base.read_wav(wav); s = int(start * SR); track[s:s + len(a)] += a[:max(0, n - s)]
    lib = {"whoosh": base.sfx_whoosh(rng) * .05, "riser": base.sfx_riser(rng) * .06}
    for t, kind in sfx_events:
        s = int(max(0, t) * SR); a = lib[kind]; track[s:s + len(a)] += a[:max(0, n - s)]
    voice, bed = Path(workdir) / f"{vid}_voice.wav", Path(workdir) / f"{vid}_bed.wav"
    base.write_wav(voice, track)
    chosen = mood_for(mood, text)
    print(f"{vid}: composing '{chosen}' music", flush=True)
    base.write_wav(bed, score(total + 1, chosen, zlib.crc32(text.encode())))
    fc = (f"[1:a]volume=0.17,afade=t=in:d=1.5,afade=t=out:st={max(0, total - 2.5):.2f}:d=2.5[m];"
          "[m][0:a]sidechaincompress=threshold=0.03:ratio=6:attack=15:release=450[duck];"
          "[0:a][duck]amix=inputs=2:duration=first:normalize=0,volume=1.6,alimiter=limit=0.92[a]")
    base.run(["ffmpeg", "-y", "-i", voice, "-i", bed, "-filter_complex", fc, "-map", "[a]", "-t", f"{total:.2f}",
              "-c:a", "aac", "-b:a", "192k", "-ar", "44100", str(out_path)])
