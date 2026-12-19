#!/usr/bin/env python3
"""Rise & Remember renderer.

Reads a story series (JSON in the SERIES env var) and makes:
  * one vertical 1080x1920 Short per part (free Edge TTS voice, Pixabay stock footage,
    burned-in word-by-word captions)
  * one thumbnail for the whole series
Everything is written to ./out, plus out/result.json for the n8n callback.
"""
import asyncio
import json
import os
import random
import re
import subprocess
import tempfile
from pathlib import Path

import requests

from thumbnail import make_thumbnail

W, H, FPS = 1080, 1920, 30
MAX_SECONDS = 58.0
VOICE = os.getenv("TTS_VOICE", "en-US-AndrewNeural")
CHANNEL = os.getenv("CHANNEL_NAME", "Rise & Remember")
PIXABAY_KEY = os.getenv("PIXABAY_API_KEY", "")
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
OUT = Path("out").resolve()
FALLBACK_KEYWORDS = [
    "sunrise mountains", "city night rain", "person walking alone road",
    "ocean waves slow motion", "forest light rays", "runner silhouette sunrise",
]


def run(cmd, cwd=None):
    result = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, cwd=cwd)
    if result.returncode != 0:
        raise RuntimeError("Command failed: " + " ".join(str(c) for c in cmd[:4]) + "\n" + result.stderr[-2000:])
    return result.stdout


def duration(path):
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "default=nw=1:nk=1", path])
    return float(out.strip())


# ---------- voice ----------

async def _tts(text, rate, mp3_path):
    import edge_tts

    try:
        comm = edge_tts.Communicate(text, VOICE, rate=rate, boundary="WordBoundary")
    except TypeError:  # older edge-tts versions emit word boundaries by default
        comm = edge_tts.Communicate(text, VOICE, rate=rate)
    words = []
    with open(mp3_path, "wb") as fh:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                fh.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start = chunk["offset"] / 1e7
                words.append((start, start + chunk["duration"] / 1e7, chunk["text"]))
    return words


def synth(text, mp3_path):
    """Make the voiceover; speed up slightly if it would run past ~58s."""
    words, dur = [], 0.0
    for rate in ("+0%", "+8%", "+16%", "+24%"):
        words = asyncio.run(_tts(text, rate, mp3_path))
        dur = duration(mp3_path)
        if dur <= MAX_SECONDS:
            break
    if not words:  # no word timings: spread words evenly
        toks = text.split()
        step = dur / max(len(toks), 1)
        words = [(i * step, (i + 1) * step, t) for i, t in enumerate(toks)]
    return words, dur


# ---------- captions ----------

def _ts(t):
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def _esc(word):
    return word.replace("{", "(").replace("}", ")").replace("\\", "").replace("\n", " ")


def build_ass(words, path):
    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: %d\nPlayResY: %d\nWrapStyle: 2\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Cap,DejaVu Sans,80,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,7,2,2,70,70,560,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    ) % (W, H)
    ember, white = "{\\c&H001F5AFF&}", "{\\c&H00FFFFFF&}"
    events = []
    for i in range(0, len(words), 3):
        chunk = words[i:i + 3]
        for j, (start, end, _) in enumerate(chunk):
            stop = chunk[j + 1][0] if j + 1 < len(chunk) else end
            if stop <= start:
                stop = start + 0.2
            shown = []
            for k, (_, _, w) in enumerate(chunk):
                token = _esc(w.upper())
                shown.append(ember + token + white if k == j else token)
            events.append("Dialogue: 0,%s,%s,Cap,,0,0,0,,%s" % (_ts(start), _ts(stop), " ".join(shown)))
    Path(path).write_text(header + "\n".join(events) + "\n", encoding="utf-8")


# ---------- footage ----------

def _pick_file(hit):
    """Pick the best mp4 size for a Pixabay video hit (prefer portrait, else ~1080p)."""
    files = [f for f in (hit.get("videos") or {}).values()
             if f.get("url") and f.get("width") and f.get("height")]
    if not files:
        return None
    portrait = [f for f in files if f["height"] > f["width"]]
    if portrait:
        return min(portrait, key=lambda f: abs(f["height"] - 1920))
    ok = [f for f in files if 720 <= f["height"] <= 1440] or files
    return min(ok, key=lambda f: abs(f["height"] - 1080))


def fetch_clips(keywords, need_seconds, workdir):
    clips, got, seen = [], 0.0, set()
    if not PIXABAY_KEY:
        print("PIXABAY_API_KEY missing - using a plain background")
        return clips
    for kw in keywords:
        if got >= need_seconds:
            break
        try:
            r = requests.get(
                "https://pixabay.com/api/videos/",
                params={"key": PIXABAY_KEY, "q": kw[:100], "video_type": "film",
                        "safesearch": "true", "per_page": 20, "lang": "en"},
                timeout=30,
            )
            r.raise_for_status()
            hits = r.json().get("hits", [])
        except Exception as exc:  # noqa: BLE001
            print("pixabay search failed:", kw, exc)
            continue
        random.shuffle(hits)
        for v in hits[:3]:
            if v["id"] in seen or got >= need_seconds:
                continue
            f = _pick_file(v)
            seg = min(5.5, float(v.get("duration") or 5.5))
            if not f or seg < 2:
                continue
            seen.add(v["id"])
            idx = len(clips)
            raw, norm = workdir / f"raw{idx}.mp4", workdir / f"clip{idx}.mp4"
            try:
                with requests.get(f["url"], stream=True, timeout=120,
                                  headers={"User-Agent": "RiseAndRemember/1.0"}) as dl:
                    dl.raise_for_status()
                    with open(raw, "wb") as fh:
                        for block in dl.iter_content(1 << 20):
                            fh.write(block)
                run(["ffmpeg", "-y", "-i", raw, "-t", f"{seg:.2f}", "-vf",
                     f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},format=yuv420p",
                     "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", norm])
                clips.append((norm, seg))
                got += seg
            except Exception as exc:  # noqa: BLE001
                print("clip failed:", exc)
    return clips


def build_background(clips, total, workdir):
    bg = workdir / "bg.mp4"
    if not clips:
        run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c=0x18181b:s={W}x{H}:r={FPS}",
             "-t", f"{total:.2f}", "-c:v", "libx264", "-pix_fmt", "yuv420p", bg])
        return bg
    lines, acc, i = [], 0.0, 0
    while acc < total + 1:
        path, seg = clips[i % len(clips)]
        lines.append(f"file '{path.name}'")
        acc += seg
        i += 1
    (workdir / "list.txt").write_text("\n".join(lines))
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "list.txt", "-t", f"{total:.2f}",
         "-c", "copy", bg], cwd=workdir)
    return bg


def mix_music(voice, workdir):
    tracks = list(Path("assets/music").glob("*.mp3")) if Path("assets/music").exists() else []
    if not tracks:
        return voice
    mixed = workdir / "mixed.mp3"
    run(["ffmpeg", "-y", "-i", voice, "-stream_loop", "-1", "-i", random.choice(tracks),
         "-filter_complex", "[1:a]volume=0.10[m];[0:a][m]amix=inputs=2:duration=first:dropout_transition=0[a]",
         "-map", "[a]", mixed])
    return mixed


# ---------- one part ----------

def render_part(series, number, part, workdir):
    voice = workdir / f"voice{number}.mp3"
    words, voice_len = synth(part["narration"].strip(), voice)
    total = voice_len + 0.6
    build_ass(words, workdir / "cap.ass")

    keywords = list(part.get("visual_keywords") or []) + FALLBACK_KEYWORDS
    clips = fetch_clips(keywords, total, workdir)
    bg = build_background(clips, total, workdir)
    audio = mix_music(voice, workdir)

    brand = CHANNEL.upper().replace("'", "").replace(":", "")
    vf = ("drawbox=x=0:y=0:w=iw:h=ih:color=black@0.30:t=fill,"
          "ass=cap.ass,"
          f"drawtext=fontfile={FONT_BOLD}:text='{brand}':fontcolor=0xFF5A1F:fontsize=44:"
          "x=(w-text_w)/2:y=150:borderw=3:bordercolor=black")
    out_file = OUT / f"part{number}.mp4"
    run(["ffmpeg", "-y", "-i", bg, "-i", audio, "-vf", vf, "-map", "0:v", "-map", "1:a",
         "-c:v", "libx264", "-preset", "medium", "-crf", "22", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "160k", "-t", f"{total:.2f}", "-movflags", "+faststart", out_file],
        cwd=workdir)
    print(f"part {number}: {total:.1f}s, {len(clips)} clips")
    return {"part": number, "file": out_file.name, "seconds": round(total, 1)}


def main():
    series = json.loads(os.environ["SERIES"])
    OUT.mkdir(exist_ok=True)
    workdir = Path(tempfile.mkdtemp())
    results = []
    for number, part in enumerate(series["parts"], start=1):
        results.append(render_part(series, number, part, workdir))

    thumb_prompt = series.get("thumbnail_prompt") or (
        "cinematic dramatic lighting, lone figure at sunrise, charcoal and ember orange tones, no text")
    thumb_text = series.get("thumbnail_text") or " ".join(series.get("title", "RISE").split()[:3])
    make_thumbnail(thumb_prompt, thumb_text, series.get("thumbnail_style"), str(OUT / "thumbnail.jpg"),
                   channel=CHANNEL, fallback_query=(series.get("topic") or "cinematic sunrise"))

    tag = re.sub(r"[^A-Za-z0-9._-]+", "-", series.get("series_id", "series"))[:60].strip("-")
    (OUT / "result.json").write_text(json.dumps({
        "tag": tag, "title": series.get("title"), "parts": results, "thumbnail_file": "thumbnail.jpg",
    }))
    print("done:", tag)


if __name__ == "__main__":
    main()
