"""Thumbnail maker for Rise & Remember.

Free AI background (Pollinations, no key) -> Pixabay photo fallback -> plain gradient fallback,
then bold text in the brand colors (charcoal + ember orange). Three layouts that vary per series.
"""
import io
import os
import random
import urllib.parse

import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

W, H = 1280, 720
EMBER = (255, 90, 31)
CHARCOAL = (24, 24, 27)
WHITE = (255, 255, 255)
BLACK = (0, 0, 0)
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]


def _font(size):
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


# ---------- backgrounds ----------

def _from_pollinations(prompt, seed):
    url = (
        "https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt)
        + f"?width={W}&height={H}&seed={seed}&nologo=true&model=flux"
    )
    r = requests.get(url, timeout=120)
    r.raise_for_status()
    return Image.open(io.BytesIO(r.content)).convert("RGB")


def _from_pixabay(query):
    key = os.getenv("PIXABAY_API_KEY")
    if not key:
        raise RuntimeError("no PIXABAY_API_KEY")
    r = requests.get(
        "https://pixabay.com/api/",
        params={"key": key, "q": query[:100], "image_type": "photo", "orientation": "horizontal",
                "min_width": 1280, "safesearch": "true", "per_page": 20},
        timeout=30,
    )
    r.raise_for_status()
    hits = r.json().get("hits", [])
    if not hits:
        raise RuntimeError("no photos found")
    img = requests.get(random.choice(hits)["largeImageURL"], timeout=60,
                       headers={"User-Agent": "RiseAndRemember/1.0"})
    img.raise_for_status()
    return Image.open(io.BytesIO(img.content)).convert("RGB")


def _gradient():
    g = Image.linear_gradient("L").resize((W, H))
    return ImageOps.colorize(g, black=(18, 18, 20), white=(120, 45, 16)).convert("RGB")


def get_background(prompt, seed, fallback_query):
    sources = (
        lambda: _from_pollinations(prompt, seed),
        lambda: _from_pixabay(fallback_query),
    )
    for fn in sources:
        try:
            return ImageOps.fit(fn(), (W, H), Image.LANCZOS)
        except Exception as exc:  # noqa: BLE001
            print("background source failed:", exc)
    return _gradient()


# ---------- helpers ----------

def _vgrad(top, bottom):
    g = Image.linear_gradient("L").resize((W, H))
    return g.point(lambda v: int(top + (bottom - top) * v / 255))


def _hgrad(left, right):
    g = Image.linear_gradient("L").rotate(90, expand=True).resize((W, H))  # left=0 -> right=255
    return g.point(lambda v: int(left + (right - left) * v / 255))


def _vignette(strength=190):
    mask = Image.new("L", (W, H), strength)
    ImageDraw.Draw(mask).ellipse((-W * 0.15, -H * 0.2, W * 1.15, H * 1.2), fill=0)
    return mask.filter(ImageFilter.GaussianBlur(130))


def _darken(img, mask, color=BLACK):
    return Image.composite(Image.new("RGB", (W, H), color), img, mask)


def _fit(draw, text, max_w, max_h, start=170, min_size=56, max_lines=3):
    words = text.split()
    lines, size = [], min_size
    for size in range(start, min_size - 1, -6):
        font = _font(size)
        lines, cur = [], ""
        for word in words:
            trial = (cur + " " + word).strip()
            if draw.textlength(trial, font=font) <= max_w:
                cur = trial
            else:
                if cur:
                    lines.append(cur)
                cur = word
        if cur:
            lines.append(cur)
        line_h = size * 1.08
        if (
            len(lines) <= max_lines
            and line_h * len(lines) <= max_h
            and all(draw.textlength(line, font=font) <= max_w for line in lines)
        ):
            return font, lines, line_h
    return _font(min_size), lines, min_size * 1.08


def _draw_lines(draw, lines, font, line_h, x, y, align="left", center_x=None, accent_last=True):
    stroke = max(5, int(font.size * 0.06)) if hasattr(font, "size") else 6
    for i, line in enumerate(lines):
        width = draw.textlength(line, font=font)
        lx = x if align == "left" else (center_x - width / 2)
        ly = y + i * line_h
        is_last = i == len(lines) - 1
        if accent_last and is_last and " " in line:
            head, tail = line.rsplit(" ", 1)
            head += " "
            draw.text((lx, ly), head, font=font, fill=WHITE, stroke_width=stroke, stroke_fill=BLACK)
            hx = lx + draw.textlength(head, font=font)
            draw.text((hx, ly), tail, font=font, fill=EMBER, stroke_width=stroke, stroke_fill=BLACK)
        elif accent_last and is_last:
            draw.text((lx, ly), line, font=font, fill=EMBER, stroke_width=stroke, stroke_fill=BLACK)
        else:
            draw.text((lx, ly), line, font=font, fill=WHITE, stroke_width=stroke, stroke_fill=BLACK)


def _badge(draw, text, xy, size=30):
    font = _font(size)
    width = draw.textlength(text, font=font)
    pad = 16
    x, y = xy
    draw.rounded_rectangle((x, y, x + width + 2 * pad, y + size + pad + 4), radius=10, fill=EMBER)
    draw.text((x + pad, y + pad / 2), text, font=font, fill=WHITE)
    return width + 2 * pad


# ---------- the three styles ----------

def _style_bold(bg, text, channel):
    img = _darken(bg, _vgrad(20, 215))
    draw = ImageDraw.Draw(img)
    font, lines, line_h = _fit(draw, text, W - 130, 400, start=180)
    total = line_h * len(lines)
    _draw_lines(draw, lines, font, line_h, 65, H - 70 - total)
    draw.rectangle((0, 0, 18, H), fill=EMBER)
    _badge(draw, channel.upper(), (W - 400, 36))
    return img


def _style_cinematic(bg, text, channel):
    img = _darken(bg, _vignette(215))
    img = _darken(img, Image.new("L", (W, H), 70))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, W, 64), fill=BLACK)
    draw.rectangle((0, H - 64, W, H), fill=BLACK)
    font, lines, line_h = _fit(draw, text, W - 220, 360, start=165)
    total = line_h * len(lines)
    top = (H - total) / 2 - 10
    _draw_lines(draw, lines, font, line_h, 0, top, align="center", center_x=W / 2)
    draw.rectangle((W / 2 - 130, top + total + 18, W / 2 + 130, top + total + 28), fill=EMBER)
    small = _font(28)
    draw.text((W / 2 - draw.textlength(channel.upper(), font=small) / 2, H - 52), channel.upper(),
              font=small, fill=EMBER)
    return img


def _style_minimal(bg, text, channel):
    img = _darken(bg, _hgrad(235, 0), color=CHARCOAL)
    draw = ImageDraw.Draw(img)
    font, lines, line_h = _fit(draw, text, 640, 420, start=150)
    total = line_h * len(lines)
    top = (H - total) / 2
    draw.rectangle((70, top - 34, 200, top - 22), fill=EMBER)
    _draw_lines(draw, lines, font, line_h, 70, top)
    small = _font(28)
    draw.text((70, H - 70), channel.upper(), font=small, fill=EMBER)
    return img


STYLES = {"bold": _style_bold, "cinematic": _style_cinematic, "minimal": _style_minimal}


def make_thumbnail(prompt, text, style, out_path, channel="Rise & Remember", seed=None,
                   fallback_query="cinematic sunrise mountains", accent=None, bg_image=None):
    global EMBER
    if accent:
        EMBER = tuple(accent)
    seed = seed if seed is not None else random.randint(1, 10 ** 6)
    if bg_image is not None:
        bg = ImageOps.fit(bg_image.convert("RGB"), (W, H), Image.LANCZOS)
    else:
        bg = get_background(prompt, seed, fallback_query)
    bg = ImageEnhance.Contrast(bg).enhance(1.1)
    bg = ImageEnhance.Color(bg).enhance(1.12)
    fn = STYLES.get(str(style).lower()) or random.choice(list(STYLES.values()))
    img = fn(bg, text.upper().strip() or "RISE", channel)
    img.save(out_path, "JPEG", quality=88, optimize=True)
    return out_path


if __name__ == "__main__":
    for name in STYLES:
        make_thumbnail("test", "He lost everything then rose again", name, f"thumb_{name}.jpg")
        print("wrote", f"thumb_{name}.jpg")
