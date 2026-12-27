"""Rise & Remember: one new AI picture per narration line, camera moves, captions, voice, music.
Reuses voice and audio helpers from pipeline3d.py (keep that file in the repo).
  python make_video.py        reads SERIES (JSON) and writes out/
"""
import base64, hashlib, io, json, math, os, re, subprocess, sys, time
from datetime import datetime, timezone
from multiprocessing import get_context
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFont

import numpy as np

import motion
import music
import pipeline3d as base

FPS = 30
OUT, WORK, CACHE = Path("out"), Path("work"), Path("img_cache")
CHANNEL = os.getenv("CHANNEL_NAME", "Rise & Remember")
KLEIN = "@cf/black-forest-labs/flux-2-klein-4b"
SCHNELL = "@cf/black-forest-labs/flux-1-schnell"
STYLES = {
    "cinematic3d": "high-end cinematic 3D animated film still, realistic proportions, expressive faces, detailed skin, cloth and stone, "
                   "volumetric light, depth of field, rich period-accurate architecture",
    "realistic": "photorealistic historical epic film still, natural skin texture, period-accurate costumes and architecture, "
                 "35mm lens, dramatic natural light",
    "illustrated": "hand painted graphic-novel illustration, bold confident linework, expressive characters, detailed painted backgrounds",
}
STYLE = STYLES.get(os.getenv("STYLE", "cinematic3d"), STYLES["cinematic3d"])
MOVES = ["in", "out", "left", "right", "up", "in", "down", "out"]


# ------------------------------------------------------------------ narrator: deep voice, suspenseful delivery
base.VOICE = os.getenv("NARRATOR_VOICE", "en-US-ChristopherNeural")
DELIVERY = {"rate": "-7%", "pitch": "-6Hz"}
TURN = r"^(but|then|until|suddenly|yet|and then|what|no one|nobody)\b"
DARK = r"\b(secret|died|dead|death|never|vanished|betray\w*|alone|silence|too late|no one|nobody|last)\b"
ACTION = r"\b(battle|charge[ds]?|attack\w*|stormed|clash\w*|fled|raced|rushed)\b"


async def _tts(text, voice, mp3_path):
    import edge_tts
    try:
        comm = edge_tts.Communicate(text, voice, boundary="WordBoundary", **DELIVERY)
    except TypeError:
        comm = edge_tts.Communicate(text, voice, **DELIVERY)
    words = []
    with open(mp3_path, "wb") as fh:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                fh.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start = chunk["offset"] / 1e7
                words.append((start, start + chunk["duration"] / 1e7, chunk["text"]))
    return words


base._tts = _tts


def delivery(line, first):
    """Speed, pitch and the dramatic silence before and after a line."""
    t = line.lower().strip()
    rate, pitch, before, after = -7, -6, 0.0, 0.0
    if re.search(ACTION, t):
        rate, pitch = 3, -3
    if first:
        rate, pitch, after = -10, -9, .45
    if re.search(DARK, t):
        rate, pitch, after = -15, -11, .4
    if re.search(TURN, t):
        before = .5
    if t.endswith("?") or t.endswith("..."):
        after = .6
    return {"rate": f"{rate:+d}%", "pitch": f"{pitch:+d}Hz"}, before, after


# ------------------------------------------------------------------ lines
def lines_of(text, lo, hi):
    parts = []
    for s in base.split_sentences(text):
        if len(s.split()) <= hi:
            parts.append(s); continue
        buf = ""
        for c in re.split(r"(?<=[,;:])\s+", s):
            if buf and len((buf + " " + c).split()) > hi:
                parts.append(buf); buf = c
            else:
                buf = (buf + " " + c).strip()
        parts.append(buf)
    out = []
    for p in parts:
        if out and (len(out[-1].split()) < lo) and len((out[-1] + " " + p).split()) <= hi:
            out[-1] += " " + p
        else:
            out.append(p)
    return out


# ------------------------------------------------------------------ art director (Gemini)
def gemini(prompt):
    keys = [k.strip() for k in os.environ["GEMINI_API_KEYS"].split(",") if k.strip()]
    main_model = os.getenv("GEMINI_MODEL", "gemini-flash-latest")
    models = [main_model, main_model, "gemini-flash-lite-latest"]   # the lite model is the faster backup
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.9, "responseMimeType": "application/json", "maxOutputTokens": 16000}}
    last = ""
    for attempt in range(9):
        model = models[attempt % len(models)]
        print(f"art director: try {attempt + 1} with {model}", flush=True)
        try:
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                              headers={"x-goog-api-key": keys[attempt % len(keys)]}, json=body, timeout=150)
            if r.ok:
                txt = "".join(p.get("text", "") for p in r.json()["candidates"][0]["content"]["parts"])
                return json.loads(txt)
            last = f"{r.status_code}: {r.text[:400]}"
            if r.status_code in (400, 403):
                raise RuntimeError("Gemini refused the request. " + last)
        except (requests.RequestException, KeyError, IndexError, ValueError) as e:
            last = str(e)[:400]
        print("art director failed: " + last, flush=True)
        time.sleep(min(10 + 5 * attempt, 40))
    raise RuntimeError("Gemini art direction failed: " + last)


def direct(title, lines, known):
    chars, shots, worn = dict(known), [], {}
    for start in range(0, len(lines), 12):
        batch = lines[start:start + 12]
        ask = f"""You are the art director and cinematographer of a history channel. Story: "{title}".
For EVERY numbered narration line below, invent one NEW picture that shows exactly what that line says.
Rules:
- Never repeat a composition. Alternate wide establishing shots with big crowds, close-ups of faces or hands, low hero angles,
  aerial views, over-the-shoulder shots, interiors, streets, ships, camps, maps seen on a table.
- Name the concrete place, buildings, background, weather, light, clothing, objects, what each person is doing and feeling.
- Historically accurate for the period and region. No invented events. No gore, nudity, modern objects or any written text.
- Each prompt 40 to 70 words, self-contained (the image model sees nothing else).
- "characters": recurring people, at most 4. "look" is a fixed physical description (age, face, hair, clothing). Keep ids already defined.
- "chars": ids visible in that shot (0 to 2). Whenever a line is about one of these people (by name, title, "he" or "she"),
  show that person and list the id. Never draw a main character without listing the id.
- Each "look" describes ONLY the permanent face: age, face shape, skin, eyes, nose, hair colour, beard. No clothing, crown or hat. It never changes.
- "outfits": for every id in "chars", what that person wears in THIS shot, matching their status and situation at this point of the story
  (a poor man in rags; the same man, once crowned, in royal robes and a crown). Keep the same outfit until the story gives a reason to change.
Already defined characters: {json.dumps(chars)}
Latest outfits so far: {json.dumps(worn)}
Previous shots (do something different): {json.dumps([s['prompt'][:120] for s in shots[-3:]])}
Lines:
""" + "\n".join(f"{i + 1}. {l}" for i, l in enumerate(batch)) + """
Return JSON: {"characters":[{"id":"","look":""}],"shots":[{"n":1,"prompt":"","chars":[],"outfits":{"id":"clothing"}}]}"""
        data = gemini(ask)
        for c in data.get("characters", []):
            if c.get("id") and len(chars) < 4:
                chars.setdefault(c["id"], c.get("look", ""))
        got = {int(s.get("n", 0)): s for s in data.get("shots", [])}
        for i, line in enumerate(batch):
            s = got.get(i + 1) or {"prompt": f"Historical scene from {title}: {line}", "chars": []}
            ids = [c for c in s.get("chars", []) if c in chars][:2]
            outfits = s.get("outfits") if isinstance(s.get("outfits"), dict) else {}
            for c in ids:
                if outfits.get(c):
                    worn[c] = str(outfits[c])
            shots.append({"prompt": s["prompt"], "chars": ids, "outfits": {c: worn[c] for c in ids if c in worn}})
    return chars, shots


# ------------------------------------------------------------------ images (Cloudflare Workers AI)
class QuotaError(RuntimeError):
    pass


def cf_image(model, prompt, w, h, refs=()):
    url = f"https://api.cloudflare.com/client/v4/accounts/{os.environ['CF_ACCOUNT_ID']}/ai/run/{model}"
    head = {"Authorization": f"Bearer {os.environ['CF_API_TOKEN']}"}
    if model == SCHNELL:
        r = requests.post(url, headers=head, json={"prompt": prompt[:2000], "steps": 4}, timeout=180)
    else:
        files = [("prompt", (None, prompt)), ("width", (None, str(w))), ("height", (None, str(h)))]
        files += [(f"input_image_{i}", (f"r{i}.jpg", b, "image/jpeg")) for i, b in enumerate(refs)]
        r = requests.post(url, headers=head, files=files, timeout=180)
    if r.ok:
        return Image.open(io.BytesIO(base64.b64decode(r.json()["result"]["image"]))).convert("RGB")
    if "3036" in r.text or "4006" in r.text or "daily free allocation" in r.text:
        raise QuotaError("Cloudflare free daily limit is used up. It resets at 00:00 UTC (5:00 AM Pakistan). "
                         "Then open this run and press 'Re-run failed jobs'; finished pictures are kept.")
    raise RuntimeError(f"Cloudflare {r.status_code}: {r.text[:300]}")


def picture(model, prompt, w, h, refs=()):
    name = hashlib.sha1(f"{model}{w}{h}{prompt}".encode() + b"".join(refs)).hexdigest()[:20]
    path = CACHE / f"{name}.jpg"
    if path.exists():
        return path
    full = f"{prompt}. {STYLE}. No text, no captions, no watermark."
    for attempt in range(4):
        try:
            cf_image(model, full, w, h, refs).save(path, quality=94)
            return path
        except QuotaError:
            raise
        except Exception as e:  # noqa: BLE001
            print(f"image attempt {attempt + 1} failed: {e}")
            if attempt >= 1:   # a safety filter or a bad reference: simplify
                refs = ()
                full = f"Calm, non-violent historical scene: {prompt[:220]}. {STYLE}. No text."
            time.sleep(4 * (attempt + 1))
    raise RuntimeError("Could not create an image for: " + prompt[:120])


def small_ref(path):
    im = Image.open(path); im.thumbnail((500, 500)); b = io.BytesIO(); im.save(b, "JPEG", quality=90)
    return b.getvalue()


# ------------------------------------------------------------------ frames
def font(size):
    for f in ("Montserrat:weight=205", "DejaVu Sans:style=Bold"):
        p = subprocess.run(["fc-match", "-f", "%{file}", f], capture_output=True, text=True).stdout
        if p:
            ft = ImageFont.truetype(p, size)
            try:
                ft.set_variation_by_name("ExtraBold")   # variable font files open as Thin
            except Exception:  # noqa: BLE001
                pass
            return ft
    return ImageFont.load_default(size)


def cover(path, w, h):
    im = Image.open(path).convert("RGB")
    s = max(w / im.width, h / im.height) * 1.0
    im = im.resize((math.ceil(im.width * s), math.ceil(im.height * s)), Image.LANCZOS)
    x, y = (im.width - w) // 2, (im.height - h) // 2
    return im.crop((x, y, x + w, y + h))


def scene_of(job, image, move, frames, fx):
    rgb = np.array(cover(image, job["w"], job["h"]))
    return motion.Scene(rgb, np.load(image + f".{job['w']}.npy"), move, fx, frames, FPS)


def prepare_depth(path, w, h):
    target = f"{path}.{w}.npy"
    if not Path(target).exists():
        np.save(target, motion.depth_map(np.array(cover(path, w, h))))


def caption(words, active, w, h, accent):
    size = int(w * .072) if h > w else int(h * .068)
    f = font(size)
    layer = Image.new("RGBA", (w, h)); d = ImageDraw.Draw(layer)
    space = d.textlength(" ", font=f)
    rows, row, used = [], [], 0
    for i, t in enumerate(words):
        tw = d.textlength(t.upper(), font=f)
        if row and used + space + tw > w * .86:
            rows.append((row, used)); row, used = [], 0
        used += (space if row else 0) + tw; row.append((i, t.upper(), tw))
    rows.append((row, used))
    y = int(h * (.70 if h > w else .82))
    for row, used in rows:
        x = (w - used) / 2
        for i, t, tw in row:
            d.text((x, y), t, font=f, fill=accent if i == active else "white", stroke_width=max(3, size // 13), stroke_fill="black")
            x += tw + space
        y += int(size * 1.25)
    return layer


def scene_clip(job):
    w, h, n = job["w"], job["h"], job["frames"]
    motion.cv2.setNumThreads(1)
    scene = scene_of(job, job["image"], job["move"], n, job["fx"])
    prev = None
    if job["prev"]:
        image, move, frames, fx = job["prev"]
        prev = Image.fromarray(scene_of(job, image, move, frames, fx).frame(frames - 1))
    top = Image.new("RGBA", (w, h)); d = ImageDraw.Draw(top)
    d.text((w / 2, h * .035), CHANNEL.upper(), font=font(int(min(w, h) * .026)), fill=job["accent"], anchor="mm",
           stroke_width=2, stroke_fill="black")
    if job["label"]:
        f = font(int(min(w, h) * .036)); box = d.textbbox((w * .05, h * .075), job["label"].upper(), font=f)
        d.rounded_rectangle((box[0] - 16, box[1] - 12, box[2] + 16, box[3] + 12), 10, fill=job["accent"])
        d.text((w * .05, h * .075), job["label"].upper(), font=f, fill="black")
    per = 3 if h > w else 6
    groups = [job["words"][i:i + per] for i in range(0, len(job["words"]), per)]
    enc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
                            "-r", str(FPS), "-i", "-", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                            "-pix_fmt", "yuv420p", job["out"]], stdin=subprocess.PIPE)
    cache = {}
    for k in range(n):
        t = k / FPS
        frame = Image.fromarray(scene.frame(k))
        if prev is not None and k < 8:
            frame = Image.blend(prev, frame, (k + 1) / 9)
            if "shake" in job["fx"]:   # white flash on a dramatic cut
                frame = Image.blend(frame, Image.new("RGB", (w, h), "white"), max(0, .45 - k * .09))
        frame.paste(top, (0, 0), top)
        for gi, g in enumerate(groups):
            end = groups[gi + 1][0][0] if gi + 1 < len(groups) else g[-1][1] + .4
            if g[0][0] <= t < end:
                active = max([i for i, x in enumerate(g) if x[0] <= t] or [0])
                if (gi, active) not in cache:
                    cache[(gi, active)] = caption([x[2] for x in g], active, w, h, job["accent"])
                frame.paste(cache[(gi, active)], (0, 0), cache[(gi, active)])
                break
        enc.stdin.write(frame.tobytes())
    enc.stdin.close()
    if enc.wait():
        raise RuntimeError("ffmpeg failed on " + job["out"])
    return job["out"]


def thumbnail(path, text, accent):
    im = cover(path, 1280, 720)
    shade = Image.new("RGBA", im.size); d = ImageDraw.Draw(shade)
    for y in range(330, 720):
        d.line([(0, y), (1280, y)], fill=(0, 0, 0, int(225 * (y - 330) / 390)))
    im.paste(shade, (0, 0), shade)
    d = ImageDraw.Draw(im); size = 130
    while size > 50 and d.textlength(text.upper(), font=font(size)) > 1180:
        size -= 6
    d.text((640, 620), text.upper(), font=font(size), fill=accent, anchor="mm", stroke_width=10, stroke_fill="black")
    im.save(OUT / "thumbnail.jpg", quality=90, optimize=True)


# ------------------------------------------------------------------ one video
def make(vid, fmt, title, text_units, mood, accent, chars):
    short = fmt == "short"
    w, h = (1080, 1920) if short else (1920, 1080)
    gw, gh = (720, 1280) if short else (1280, 720)
    model = os.getenv("IMAGE_MODEL_SHORT" if short else "IMAGE_MODEL_LONG", "klein" if short else "schnell")
    hybrid = model == "hybrid"            # reference-capable model only where a main character appears
    model = SCHNELL if model == "schnell" else KLEIN

    items = []   # (line, label, chapter title)
    for u in text_units:
        labels = list(u.get("labels") or [])
        ls = lines_of(u["narration"], *((6, 18) if short else (20, 38)))
        step = max(1, len(ls) // (len(labels) or 1))
        for i, l in enumerate(ls):
            lab = labels[i // step] if labels and i % step == 0 and i // step < len(labels) else ""
            items.append((l, base.clean_text(lab)[:30], u.get("title") if i == 0 else None))

    plan = CACHE / f"art_{vid}_{hashlib.sha1(json.dumps(items).encode()).hexdigest()[:10]}.json"
    if plan.exists():
        art = json.loads(plan.read_text())
    else:
        c, s = direct(title, [i[0] for i in items], chars)
        art = {"chars": c, "shots": s}; plan.write_text(json.dumps(art))
    chars.update(art["chars"])

    refs = {}
    if model == KLEIN:
        for cid, look in art["chars"].items():
            refs[cid] = small_ref(picture(KLEIN, f"Close-up face portrait, head and shoulders, front view, plain grey background, simple dark collar, no hat: {look}", 512, 512))

    pics = []
    for n, shot in enumerate(art["shots"], 1):
        seen = [c for c in shot["chars"] if c in art["chars"]]
        prompt = shot["prompt"]
        wear = shot.get("outfits", {})
        use = SCHNELL if (hybrid and not seen) else model
        if use == KLEIN:
            used = [c for c in seen if c in refs]
            prompt += "".join(f" The {c} has exactly the face of the person in image {i} ({art['chars'][c]}). Use only the face from that image. "
                              f"In this scene the {c} wears {wear.get(c, 'clothing that fits the scene')}."
                              for i, c in enumerate(used))
            pics.append(picture(use, prompt, gw, gh, [refs[c] for c in used]))
        else:
            prompt += "".join(f" {c}: {art['chars'][c]}, wearing {wear.get(c, 'clothing that fits the scene')}." for c in seen)
            pics.append(picture(use, prompt, gw, gh))
        print(f"{vid}: picture {n}/{len(art['shots'])}", flush=True)

    voiced = []
    for i, (line, _, _) in enumerate(items):
        wav = str(WORK / f"{vid}_{i:03d}.wav")
        DELIVERY.update(delivery(line, i == 0)[0])
        words, dur = base.synth(line, wav)
        voiced.append([wav, words, dur])
    if short:
        total = sum(v[2] for v in voiced) + .25 * len(voiced) + sum(sum(delivery(x[0], n == 0)[1:]) for n, x in enumerate(items))
        if total > 58:
            f = min(1.3, total / 58)
            for i, v in enumerate(voiced):
                fast = v[0].replace(".wav", "_f.wav"); base.tempo(v[0], fast, f)
                voiced[i] = [fast, [(a / f, b / f, x) for a, b, x in v[1]], v[2] / f]

    jobs, audio, sfx, chapters, t_frames = [], [], [], [], 0
    for i, ((line, label, chapter), (wav, words, dur)) in enumerate(zip(items, voiced)):
        _, before, after = delivery(line, i == 0)
        lead = (.8 if chapter else .1) + before
        frames = round((lead + dur + .15 + after) * FPS)
        start = t_frames / FPS
        if chapter:
            chapters.append({"start": 0 if not chapters else round(start, 1), "title": base.clean_text(chapter)}); sfx.append((start, "riser"))
        elif i:
            sfx.append((start - .05, "whoosh"))
        audio.append((start + lead, wav))
        jobs.append(dict(w=w, h=h, frames=frames, accent=accent, image=str(pics[i]), move=MOVES[i % len(MOVES)],
                         prev=(str(pics[i - 1]), MOVES[(i - 1) % len(MOVES)]) if i else None,
                         label=label or (base.clean_text(chapter)[:30] if chapter else ""),
                         words=[(lead + a, lead + b, x) for a, b, x in words], out=str(WORK / f"{vid}_{i:03d}.mp4")))
        t_frames += frames

    for n, pic in enumerate(pics, 1):
        prepare_depth(str(pic), w, h)
        print(f"{vid}: depth {n}/{len(pics)}", flush=True)
    for i, job in enumerate(jobs):
        job["fx"] = motion.effects_for(art["shots"][i]["prompt"] + " " + items[i][0])
        if i:
            job["prev"] = (job["prev"][0], job["prev"][1], jobs[i - 1]["frames"], jobs[i - 1]["fx"])
    motion._session = None
    clips = []
    # "spawn" starts clean workers; forking after the depth model has run can freeze them.
    with get_context("spawn").Pool(os.cpu_count() or 2) as pool:
        for clip in pool.imap(scene_clip, jobs):
            clips.append(clip)
            print(f"{vid}: rendered scene {len(clips)}/{len(jobs)}", flush=True)
    lst = WORK / f"{vid}.txt"; lst.write_text("".join(f"file '{Path(c).resolve()}'\n" for c in clips))
    total = t_frames / FPS
    aac = WORK / f"{vid}.m4a"
    music.build_audio(vid, audio, total, sfx, mood, title + " " + " ".join(i[0] for i in items), aac.resolve(), WORK.resolve())
    final = OUT / ("long.mp4" if not short else f"{vid}.mp4")
    base.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-i", aac, "-map", "0:v", "-map", "1:a", "-c", "copy",
              "-shortest", "-movflags", "+faststart", final])
    return final, round(total, 1), chapters, pics


def main():
    for d in (OUT, WORK, CACHE):
        d.mkdir(exist_ok=True)
    raw = os.getenv("SERIES") or Path("data/test-series.json").read_text()
    s = json.loads(raw)
    fmt = s.get("format", "short")
    title = s.get("title") or "History"
    mood = str(s.get("mood") or "wisdom").lower()
    accent = base.ACCENTS.get(mood, "#ff5a1f")

    def unit(p, name=None):
        text = " ".join(x.get("text", "") for x in (p.get("scenes") or []))
        labels = p.get("labels") or [x["label"] for x in (p.get("scenes") or []) if x.get("label")]
        return {"narration": text or p.get("narration", ""), "labels": labels, "title": name}

    chars, result, first_pics = {}, {"format": fmt, "title": title}, None
    if fmt == "long":
        units = [unit(c, c.get("title") or f"Part {i}") for i, c in enumerate(s["chapters"], 1)]
        f, secs, chapters, first_pics = make("long", fmt, title, units, mood, accent, chars)
        result.update(video={"file": f.name, "seconds": secs}, chapters=chapters)
    else:
        result["parts"] = []
        for i, p in enumerate(s["parts"], 1):
            no = p.get("part", i)
            f, secs, _, pics = make(f"part{no}", fmt, title, [unit(p)], mood, accent, chars)
            first_pics = first_pics or pics
            result["parts"].append({"part": no, "file": f.name, "seconds": secs})

    model = SCHNELL if os.getenv("IMAGE_MODEL_THUMB") == "schnell" else KLEIN
    hook = " ".join(f"{k}: {v}." for k, v in list(chars.items())[:1])
    try:
        art = picture(model, f"Dramatic YouTube thumbnail image about {title}: huge expressive face in the foreground, epic scene behind. {hook}", 1280, 720)
    except Exception as e:  # noqa: BLE001
        print("thumbnail image failed, using a scene:", e); art = first_pics[0]
    thumbnail(art, base.clean_text(s.get("thumbnail_text") or " ".join(title.split()[:4])), accent)

    tag = re.sub(r"[^A-Za-z0-9._-]+", "-", str(s.get("series_id", "series")))[:60].strip("-") or "series"
    if not os.getenv("SERIES"):
        tag += f"-test-{int(time.time())}"
    result.update(tag=tag, thumbnail_file="thumbnail.jpg", synthetic=True,
                  credits="- Facts adapted from Wikipedia (CC BY-SA 4.0). Pictures and voice are computer-generated.")
    (OUT / "result.json").write_text(json.dumps(result))
    key = s.get("wiki_title") or s.get("topic")
    if key and os.getenv("SERIES"):
        p = Path("data/used_topics.json")
        try:
            data = json.loads(p.read_text())
        except Exception:  # noqa: BLE001
            data = {"used": []}
        used = data if isinstance(data, list) else data.get("used", [])
        used.append({"key": str(key).lower(), "title": title, "format": fmt, "date": datetime.now(timezone.utc).strftime("%Y-%m-%d")})
        p.write_text(json.dumps({"used": used}, indent=1))
    print("done", json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except QuotaError as e:
        print(f"::error::{e}"); sys.exit(1)
