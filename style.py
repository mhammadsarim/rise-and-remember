"""Mood -> accent color (RGB). Used for caption highlights, channel name and thumbnails."""

EMBER = (255, 90, 31)
MOODS = {
    "war": (255, 176, 32),        # amber gold
    "love": (255, 92, 138),       # rose
    "mystery": (34, 211, 238),    # cyan
    "tragedy": (167, 139, 250),   # violet
    "triumph": (74, 222, 128),    # green
    "wisdom": EMBER,
    "motivation": EMBER,
}


def accent_for(mood):
    return MOODS.get(str(mood or "").strip().lower(), EMBER)


def ass_color(rgb):
    r, g, b = rgb
    return "&H00%02X%02X%02X&" % (b, g, r)
