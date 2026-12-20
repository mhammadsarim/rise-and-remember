#!/usr/bin/env python3
"""Rise & Remember renderer (Shorts and long videos).

Reads a series (JSON in the SERIES env var) and writes ./out:
  * short: part1.mp4, part2.mp4 ...  (1080x1920, 60 fps, word-by-word captions)
  * long : video.mp4                 (1920x1080, 30 fps, chapter title cards)
  * thumbnail.jpg and result.json (used by the n8n callback)

Visuals, in order: public-domain archival images (Wikimedia Commons) -> free AI images
(Pollinations) -> Pixabay stock footage -> plain background. Voice: free Edge TTS.
"""
import asyncio
import html
import io
import json
import os
import random
import re
import subprocess
import tempfile
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import requests
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

from style import accent_for, ass_color
from thumbnail import make_thumbnail

CHANNEL = os.getenv("CHANNEL_NAME", "Rise & Remember")
VOICE = os.getenv("TTS_VOICE", "en-GB-RyanNeural")
PIXABAY_KEY = os.getenv("PIXABAY_API_KEY", "")
VISUALS = os.getenv("VISUALS", "archive")  # archive = archival + AI + stock | ai = AI + stock
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
OUT = Path("out").resolve()
UA = {"User-Agent": "RiseAndRemember/2.0 (automated history channel; contact via GitHub)"}
MAX_SHORT_SECONDS = 58.0
FORMATS = {
    "short": {"w": 1080, "h": 1920, "fps": 60, "scene": 5.0},
    "long": {"w": 1920, "h": 1080, "fps": 30, "scene": 8.0},
}
F = dict(FORMATS["short"])
SCENE_STYLE = (", cinematic photo, dramatic moody lighting, deep shadows with warm highlights, "
               "film grain, historical documentary look, no text, no watermark, no face visible")
ANGLES = ["wide establishing shot", "close-up of hands and objects", "low angle silhouette",
          "view from behind", "dramatic landscape", "macro detail shot", "aerial view"]
FALLBACK_QUERIES = ["history painting", "old map", "historic battle painting", "ancient ruins"]


def run(cmd, cwd=None):
    result = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, cwd=cwd)
    if result.returncode != 0:
        raise RuntimeError("Command failed: " + " ".join(str(c) for c in cmd[:4]) + "\n" + result.stderr[-2000:])
    return result.stdout


def duration(path):
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "default=nw=1:nk=1", path])
    return float(out.strip())


def clean_text(t):
    t = re.sub(r"[*_#`>]+", "", str(t))
    return re.sub(r"\s+", " ", t).strip()


# ----------------------------------------------------------------------------- voice

async def _tts(text, rate, mp3_path):
    import edge_tts

    try:
        comm = edge_tts.Communicate(text, VOICE, rate=rate, boundary="WordBoundary")
    except TypeError:  # older edge-tts emits word boundaries by default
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


def synth(text, wav_path, max_seconds=None):
    """Voiceover -> 24 kHz mono wav. For Shorts, speed up slightly if it would run too long."""
    mp3 = Path(wav_path).with_suffix(".mp3")
    words, dur = [], 0.0
    for rate in (("+0%", "+6%", "+12%", "+18%") if max_seconds else ("+0%",)):
        for attempt in range(3):
            try:
                words = asyncio.run(_tts(text, rate, mp3))
                break
            except Exception as exc:  # noqa: BLE001
                print("tts attempt failed:", exc)
                time.sleep(5 * (attempt + 1))
        else:
            raise RuntimeError("Edge TTS failed 3 times")
        dur = duration(mp3)
        if not max_seconds or dur <= max_seconds:
            break
    run(["ffmpeg", "-y", "-i", mp3, "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", wav_path])
    if not words:  # no timings: spread words evenly
        toks = text.split()
        step = dur / max(len(toks), 1)
        words = [(i * step, (i + 1) * step, t) for i, t in enumerate(toks)]
    return words, duration(wav_path)


def pad_wav(src, dst, pad_seconds):
    run(["ffmpeg", "-y", "-i", src, "-af", f"apad=pad_dur={pad_seconds}", dst])
    return duration(dst)


def concat_wavs(paths, dst, workdir):
    lst = Path(workdir) / "wavs.txt"
    lst.write_text("\n".join(f"file '{Path(p).name}'" for p in paths))
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst.name, "-c", "copy", dst], cwd=workdir)


def mix_music(voice, workdir):
    folder = Path("assets/music")
    tracks = list(folder.glob("*.mp3")) if folder.exists() else []
    if not tracks:
        return voice
    mixed = Path(workdir) / "mixed.wav"
    run(["ffmpeg", "-y", "-i", voice, "-stream_loop", "-1", "-i", random.choice(tracks),
         "-filter_complex", "[1:a]volume=0.09[m];[0:a][m]amix=inputs=2:duration=first:dropout_transition=0[a]",
         "-map", "[a]", mixed])
    return mixed


# ----------------------------------------------------------------------------- captions (Shorts)

def _ts(t):
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def _esc(word):
    return word.replace("{", "(").replace("}", ")").replace("\\", "").replace("\n", " ")


def build_ass(words, path, accent):
    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: %d\nPlayResY: %d\nWrapStyle: 0\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Cap,DejaVu Sans,66,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,2,80,190,600,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    ) % (F["w"], F["h"])
    hi, white = "{\\c" + ass_color(accent) + "}", "{\\c&H00FFFFFF&}"
    chunks, cur = [], []
    for w in words:  # short chunks (max 3 words / 16 chars) so captions never run off screen
        text = " ".join(x[2] for x in cur + [w])
        if cur and (len(text) > 16 or len(cur) >= 3):
            chunks.append(cur)
            cur = [w]
        else:
            cur.append(w)
    if cur:
        chunks.append(cur)
    events = []
    for chunk in chunks:
        for j, (start, end, _) in enumerate(chunk):
            stop = chunk[j + 1][0] if j + 1 < len(chunk) else end
            if stop <= start:
                stop = start + 0.2
            shown = []
            for k, (_, _, word) in enumerate(chunk):
                token = _esc(word.upper())
                shown.append(hi + token + white if k == j else token)
            events.append("Dialogue: 0,%s,%s,Cap,,0,0,0,,%s" % (_ts(start), _ts(stop), " ".join(shown)))
    Path(path).write_text(header + "\n".join(events) + "\n", encoding="utf-8")


# ----------------------------------------------------------------------------- archival images

COMMONS = "https://commons.wikimedia.org/w/api.php"


def _free_license(meta):
    lic = (meta.get("LicenseShortName", {}).get("value") or "").lower()
    nonfree = str(meta.get("NonFree", {}).get("value") or "").lower() in ("true", "1", "yes")
    return (not nonfree) and (lic.startswith("public domain") or lic.startswith("pd") or lic.startswith("cc0")
                              or lic == "no restrictions")


def _plain(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def search_archival(query, limit=30):
    params = {
        "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
        "gsrsearch": f"{query} filetype:bitmap", "gsrlimit": limit, "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1800,
        "iiextmetadatafilter": "LicenseShortName|Artist|NonFree",
    }
    r = requests.get(COMMONS, params=params, headers=UA, timeout=30)
    r.raise_for_status()
    pages = (r.json().get("query") or {}).get("pages") or {}
    out = []
    for p in pages.values():
        info = (p.get("imageinfo") or [None])[0]
        if not info or info.get("mime") not in ("image/jpeg", "image/png"):
            continue
        if info.get("width", 0) < 900 or info.get("height", 0) < 600:
            continue
        meta = info.get("extmetadata") or {}
        if not _free_license(meta):
            continue
        title = re.sub(r"\.[A-Za-z]{3,4}$", "", re.sub(r"^File:", "", p.get("title", "")))
        out.append({
            "url": info.get("thumburl") or info.get("url"),
            "page": info.get("descriptionurl", ""),
            "title": title[:90],
            "author": (_plain((meta.get("Artist") or {}).get("value")) or "Unknown")[:60],
            "license": (meta.get("LicenseShortName") or {}).get("value", "Public domain"),
            "rank": p.get("index", 999),
        })
    out.sort(key=lambda x: x["rank"])
    return out


def get_archival(queries, need, ctx):
    found = []
    if VISUALS != "archive" or need <= 0:
        return found
    for q in queries:
        if len(found) >= need:
            break
        try:
            results = search_archival(q)
        except Exception as exc:  # noqa: BLE001
            print("archival search failed:", q, exc)
            continue
        taken = 0
        for res in results:
            if res["url"] in ctx["used"] or taken >= 3 or len(found) >= need:
                continue
            try:
                resp = requests.get(res["url"], headers=UA, timeout=60)
                resp.raise_for_status()
                img = Image.open(io.BytesIO(resp.content)).convert("RGB")
            except Exception as exc:  # noqa: BLE001
                print("archival download failed:", exc)
                continue
            ctx["used"].add(res["url"])
            taken += 1
            found.append({"img": img, "meta": res})
        time.sleep(0.4)
    return found


def compose(img, w, h):
    """Fill the frame; if the picture's shape is far from the frame, show it whole over a blurred copy."""
    img = img.convert("RGB")
    ratio, target = img.width / img.height, w / h
    if abs(ratio / target - 1) <= 0.18:
        return ImageOps.fit(img, (w, h), Image.LANCZOS)
    bg = ImageOps.fit(img, (w, h), Image.LANCZOS).filter(ImageFilter.GaussianBlur(26))
    bg = ImageEnhance.Brightness(bg).enhance(0.45)
    fg = img.copy()
    fg.thumbnail((w, h), Image.LANCZOS)
    bg.paste(fg, ((w - fg.width) // 2, (h - fg.height) // 2))
    return bg


# ----------------------------------------------------------------------------- AI images and stock

def scene_prompts_for(item, count):
    base = [str(p).strip() for p in (item.get("scene_prompts") or []) if str(p).strip()]
    if not base:
        sentences = [x.strip() for x in re.split(r"(?<=[.!?])\s+", item.get("narration", "")) if len(x.strip()) > 20]
        base = [f"{x[:150]} (symbolic scene)" for x in sentences] or list(FALLBACK_QUERIES)
    out = []
    for i in range(max(count, 1)):
        p = base[i % len(base)]
        if i >= len(base):
            p += ", " + ANGLES[i % len(ANGLES)]
        out.append(p + SCENE_STYLE)
    return out


def fetch_ai_image(prompt):
    for attempt in range(3):
        try:
            url = ("https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt)
                   + f"?width={F['w']}&height={F['h']}&seed={random.randint(1, 10 ** 6)}&nologo=true&model=flux")
            r = requests.get(url, timeout=180, headers=UA)
            r.raise_for_status()
            if len(r.content) < 10_000:
                raise RuntimeError("image too small")
            return Image.open(io.BytesIO(r.content)).convert("RGB")
        except Exception as exc:  # noqa: BLE001
            print(f"AI image attempt {attempt + 1} failed: {exc}")
            time.sleep(4 * (attempt + 1))
    return None


def pixabay_clip(keyword, seg, workdir, idx):
    if not PIXABAY_KEY:
        return None
    try:
        r = requests.get("https://pixabay.com/api/videos/",
                         params={"key": PIXABAY_KEY, "q": keyword[:100], "video_type": "film",
                                 "safesearch": "true", "per_page": 20, "lang": "en"}, timeout=30)
        r.raise_for_status()
        hits = r.json().get("hits", [])
        random.shuffle(hits)
        for v in hits[:3]:
            files = [f for f in (v.get("videos") or {}).values() if f.get("url") and f.get("height")]
            if not files:
                continue
            f = min(files, key=lambda f: abs(f["height"] - F["h"]))
            raw, norm = Path(workdir) / f"stock{idx}.mp4", Path(workdir) / f"stockclip{idx}.mp4"
            with requests.get(f["url"], stream=True, timeout=120, headers=UA) as dl:
                dl.raise_for_status()
                with open(raw, "wb") as fh:
                    for block in dl.iter_content(1 << 20):
                        fh.write(block)
            run(["ffmpeg", "-y", "-stream_loop", "-1", "-i", raw, "-t", f"{seg:.2f}", "-vf",
                 f"scale={F['w']}:{F['h']}:force_original_aspect_ratio=increase,crop={F['w']}:{F['h']},"
                 f"fps={F['fps']},format=yuv420p", "-an", "-c:v", "libx264", "-preset", "veryfast",
                 "-crf", "22", norm])
            return norm
    except Exception as exc:  # noqa: BLE001
        print("pixabay failed:", exc)
    return None


def motion_filter(i, seg):
    w, h, fps = F["w"], F["h"], F["fps"]
    frames = max(2, int(round(seg * fps)))
    inc = 0.14 / frames
    kind = i % 4
    x, y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    if kind == 0:
        z = f"min(zoom+{inc:.7f},1.14)"
    elif kind == 1:
        z = f"if(lte(zoom,1.0),1.14,max(1.0,zoom-{inc:.7f}))"
    elif kind == 2:
        z, x = "1.12", f"(iw-iw/zoom)*on/{frames}"
    else:
        z, x = "1.12", f"(iw-iw/zoom)*(1-on/{frames})"
    fade = min(0.25, seg / 4)
    return (f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={w}x{h}:fps={fps},"
            f"fade=t=in:st=0:d={fade:.2f},fade=t=out:st={max(seg - fade, 0):.2f}:d={fade:.2f},format=yuv420p")


def image_clip(img, seg, idx, workdir, motion_index):
    w, h = F["w"], F["h"]
    base = Path(workdir) / f"frame{idx}.jpg"
    compose(img, int(w * 1.5), int(h * 1.5)).save(base, quality=92)
    clip = Path(workdir) / f"scene{idx}.mp4"
    run(["ffmpeg", "-y", "-i", base, "-vf", motion_filter(motion_index, seg), "-t", f"{seg:.2f}", "-an",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-r", F["fps"], clip])
    return clip


def plain_clip(seg, idx, workdir):
    clip = Path(workdir) / f"plain{idx}.mp4"
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c=0x18181b:s={F['w']}x{F['h']}:r={F['fps']}",
         "-t", f"{seg:.2f}", "-c:v", "libx264", "-pix_fmt", "yuv420p", clip])
    return clip


def build_scenes(item, seg_len, workdir, tag, ctx):
    """Return a list of equal-length clips covering seg_len seconds for one part/chapter."""
    n = max(3, round(seg_len / F["scene"]))
    per = seg_len / n
    queries = [q for q in (item.get("archival_queries") or []) if str(q).strip()]
    arch = get_archival(queries, n, ctx)
    positions = []
    if arch:
        k = min(len(arch), n)
        positions = sorted({round(i * (n - 1) / max(k - 1, 1)) for i in range(k)})
    prompts = scene_prompts_for(item, n - len(positions))
    keywords = item.get("visual_keywords") or queries or FALLBACK_QUERIES
    clips, ai_i, arch_i = [], 0, 0
    for i in range(n):
        idx = f"{tag}_{i}"
        clip = None
        if i in positions and arch_i < len(arch):
            a = arch[arch_i]
            arch_i += 1
            try:
                clip = image_clip(a["img"], per, idx, workdir, i)
                ctx["credits"].append(a["meta"])
                ctx.setdefault("first_image", a["img"])
            except Exception as exc:  # noqa: BLE001
                print("archival clip failed:", exc)
        if clip is None:
            prompt = prompts[ai_i % len(prompts)]
            ai_i += 1
            img = fetch_ai_image(prompt) if ctx["ai_ok"] else None
            if img is None:
                ctx["ai_misses"] += 1
                if ctx["ai_misses"] >= 4:
                    ctx["ai_ok"] = False
            else:
                ctx["ai_misses"] = 0
                try:
                    clip = image_clip(img, per, idx, workdir, i)
                    ctx["synthetic"] = True
                    ctx.setdefault("first_image", img)
                except Exception as exc:  # noqa: BLE001
                    print("AI clip failed:", exc)
        if clip is None and arch:  # reuse an archival picture with a different motion
            try:
                clip = image_clip(arch[(i + 1) % len(arch)]["img"], per, idx + "r", workdir, i + 2)
            except Exception:  # noqa: BLE001
                clip = None
        if clip is None:
            clip = pixabay_clip(keywords[i % len(keywords)], per, workdir, idx)
            if clip is not None:
                ctx["stock"] = True
        if clip is None:
            clip = plain_clip(per, idx, workdir)
        clips.append(clip)
        time.sleep(0.3)
    return clips


def write_concat_list(clips, workdir, name):
    lst = Path(workdir) / name
    lst.write_text("\n".join(f"file '{Path(c).name}'" for c in clips))
    return lst.name


def credits_text(ctx, limit=25):
    seen, lines = set(), []
    for m in ctx["credits"]:
        if m["title"] in seen:
            continue
        seen.add(m["title"])
        lines.append(f"- {m['title']} - {m['author']} ({m['license']}) {m['page']}")
        if len(lines) >= limit:
            break
    if ctx.get("stock"):
        lines.append("- Some stock footage: Pixabay")
    return "\n".join(lines)


# ----------------------------------------------------------------------------- Shorts

def render_short_part(number, part, workdir, ctx, accent):
    wav = Path(workdir) / f"voice{number}.wav"
    words, vlen = synth(clean_text(part["narration"]), wav, max_seconds=MAX_SHORT_SECONDS)
    padded = Path(workdir) / f"voice{number}_pad.wav"
    total = pad_wav(wav, padded, 0.7)
    build_ass(words, Path(workdir) / "cap.ass", accent)
    clips = build_scenes(part, total, workdir, f"p{number}", ctx)
    lst = write_concat_list(clips, workdir, "list.txt")
    audio = mix_music(padded, workdir)
    brand = CHANNEL.upper().replace("'", "").replace(":", "")
    hexcol = "0x%02X%02X%02X" % tuple(accent)
    vf = ("drawbox=x=0:y=0:w=iw:h=ih:color=black@0.15:t=fill,ass=cap.ass,"
          f"drawtext=fontfile={FONT_BOLD}:text='{brand}':fontcolor={hexcol}:fontsize=40:"
          "x=(w-text_w)/2:y=230:borderw=3:bordercolor=black")
    out_file = OUT / f"part{number}.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-i", audio, "-vf", vf,
         "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset", "medium", "-crf", "21",
         "-pix_fmt", "yuv420p", "-r", F["fps"], "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.2f}",
         "-movflags", "+faststart", out_file], cwd=workdir)
    print(f"part {number}: {total:.1f}s, {len(clips)} scenes")
    return {"part": number, "file": out_file.name, "seconds": round(total, 1)}


# ----------------------------------------------------------------------------- long video

def _drawtext_safe(t):
    return re.sub(r"[':\\%\"]", "", t).upper()[:70]


def render_long(series, workdir, ctx, accent):
    chapters = series["chapters"]
    padded_wavs, chapter_videos, info = [], [], []
    start = 0.0
    hexcol = "0x%02X%02X%02X" % tuple(accent)
    fade_alpha = "alpha='if(lt(t,0.6),t/0.6,if(lt(t,4.2),1,max(0,(4.8-t)/0.6)))'"
    for ci, ch in enumerate(chapters):
        wav = Path(workdir) / f"ch{ci}.wav"
        synth(clean_text(ch["narration"]), wav)
        padded = Path(workdir) / f"ch{ci}_pad.wav"
        total = pad_wav(wav, padded, 0.9)
        padded_wavs.append(padded)
        clips = build_scenes(ch, total, workdir, f"c{ci}", ctx)
        lst = write_concat_list(clips, workdir, f"list{ci}.txt")
        title = _drawtext_safe(ch.get("title") or f"Chapter {ci + 1}")
        card = (f"drawtext=fontfile={FONT_BOLD}:text='{title}':fontcolor=white:fontsize=58:borderw=4:"
                f"bordercolor=black@0.8:x=(w-text_w)/2:y=h*0.80:{fade_alpha},"
                f"drawtext=fontfile={FONT_BOLD}:text='CHAPTER {ci + 1}':fontcolor={hexcol}:fontsize=34:borderw=3:"
                f"bordercolor=black@0.8:x=(w-text_w)/2:y=h*0.80-60:{fade_alpha}")
        cvid = Path(workdir) / f"chapter{ci}.mp4"
        run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-vf", card,
             "-c:v", "libx264", "-preset", "medium", "-crf", "24", "-maxrate", "5M", "-bufsize", "10M",
             "-pix_fmt", "yuv420p", "-r", F["fps"], "-t", f"{total:.2f}", "-an", cvid], cwd=workdir)
        chapter_videos.append(cvid)
        info.append({"title": ch.get("title") or f"Chapter {ci + 1}", "start": round(start)})
        start += total
        print(f"chapter {ci + 1}/{len(chapters)}: {total:.0f}s ({len(clips)} scenes)")
    voice = Path(workdir) / "voice_all.wav"
    concat_wavs(padded_wavs, voice, workdir)
    audio = mix_music(voice, workdir)
    vlist = write_concat_list(chapter_videos, workdir, "chapters.txt")
    out_file = OUT / "video.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", vlist, "-i", audio, "-map", "0:v", "-map", "1:a",
         "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", out_file],
        cwd=workdir)
    return {"file": out_file.name, "seconds": round(start)}, info


# ----------------------------------------------------------------------------- bookkeeping

def log_topic(series):
    key = series.get("wiki_title") or series.get("topic")
    if not key:
        return
    path = Path("data/used_topics.json")
    path.parent.mkdir(exist_ok=True)
    try:
        used = json.loads(path.read_text())
    except Exception:  # noqa: BLE001
        used = []
    used.append({"key": str(key).lower(), "title": series.get("title"), "format": series.get("format", "short"),
                 "date": datetime.now(timezone.utc).strftime("%Y-%m-%d")})
    path.write_text(json.dumps(used, indent=1))


def main():
    series = json.loads(os.environ["SERIES"])
    fmt = series.get("format", "short")
    F.update(FORMATS[fmt])
    OUT.mkdir(exist_ok=True)
    workdir = Path(tempfile.mkdtemp())
    accent = accent_for(series.get("mood"))
    ctx = {"used": set(), "credits": [], "synthetic": False, "stock": False, "ai_ok": True, "ai_misses": 0}
    result = {"format": fmt, "title": series.get("title")}
    if fmt == "long":
        video, chapters = render_long(series, workdir, ctx, accent)
        result.update({"video": video, "chapters": chapters})
    else:
        result["parts"] = [render_short_part(n, p, workdir, ctx, accent)
                           for n, p in enumerate(series["parts"], start=1)]

    thumb_prompt = (series.get("thumbnail_prompt")
                    or "cinematic dramatic historical scene, deep shadows, warm highlights, no text, no face")
    thumb_text = series.get("thumbnail_text") or " ".join(str(series.get("title", "HISTORY")).split()[:3])
    make_thumbnail(thumb_prompt, thumb_text, series.get("thumbnail_style"), str(OUT / "thumbnail.jpg"),
                   channel=CHANNEL, fallback_query=(series.get("topic") or "history"), accent=accent,
                   bg_image=ctx.get("first_image"))
    tag = re.sub(r"[^A-Za-z0-9._-]+", "-", series.get("series_id", "series"))[:60].strip("-")
    result.update({"tag": tag, "thumbnail_file": "thumbnail.jpg", "credits": credits_text(ctx),
                   "synthetic": bool(ctx["synthetic"])})
    (OUT / "result.json").write_text(json.dumps(result))
    log_topic(series)
    print("done:", tag)


if __name__ == "__main__":
    main()
