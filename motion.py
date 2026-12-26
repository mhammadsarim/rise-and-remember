"""Depth-based 2.5D camera motion plus weather, fire and impact effects (free, runs on the CPU)."""
import math, re, zlib
import cv2
import numpy as np

MODEL = "depth.onnx"
_session = None


def depth_map(rgb):
    """rgb uint8 -> float32 depth of the same size, 0 = far, 1 = near."""
    global _session
    if _session is None:
        import onnxruntime as ort
        _session = ort.InferenceSession(MODEL, providers=["CPUExecutionProvider"])
    h, w = rgb.shape[:2]
    x = cv2.resize(rgb, (518, 518), interpolation=cv2.INTER_CUBIC).astype(np.float32) / 255
    x = (x - np.float32([.485, .456, .406])) / np.float32([.229, .224, .225])
    d = np.squeeze(_session.run(None, {_session.get_inputs()[0].name: x.transpose(2, 0, 1)[None]})[0])
    d = (d - d.min()) / (d.max() - d.min() + 1e-6)
    d = cv2.dilate(d.astype(np.float32), np.ones((7, 7)))          # hides stretched edges around people
    return cv2.resize(cv2.GaussianBlur(d, (0, 0), 3), (w, h)).astype(np.float32)


def effects_for(text):
    t = text.lower()
    table = {"rain": r"\b(rain|raining|storm|stormy|downpour)\b", "snow": r"\b(snow|snowy|blizzard|winter|frost)\b",
             "embers": r"\b(fire|fires|flames?|burning|battle|embers|siege|explosion)\b",
             "fog": r"\b(fog|mist|misty|smoke|smoky|haze)\b", "flicker": r"\b(candles?|torch(es)?|firelight|hearth|lantern)\b",
             "water": r"\b(sea|ocean|waves|river|water|harbou?r)\b",
             "shake": r"\b(battle|charge[ds]?|attack\w*|clash\w*|crash\w*|explo\w+|stormed|collaps\w+)\b"}
    found = [k for k, rx in table.items() if re.search(rx, t)]
    return found or ["dust"]


class Scene:
    def __init__(self, rgb, depth, move, effects, frames, fps=30):
        self.img, self.d, self.move, self.fx, self.n, self.fps = rgb, depth, move, effects, max(frames, 2), fps
        self.h, self.w = rgb.shape[:2]
        self.x, self.y = np.meshgrid(np.arange(self.w, dtype=np.float32), np.arange(self.h, dtype=np.float32))
        r = np.random.default_rng(zlib.crc32(rgb[::97, ::97].tobytes()))
        self.p = r.random((260, 4)).astype(np.float32)
        if "fog" in effects:
            noise = cv2.resize(r.random((9, 16)).astype(np.float32), (self.w, self.h), interpolation=cv2.INTER_CUBIC)
            self.fog = np.clip(noise - .35, 0, 1) * np.clip(1.1 - depth, 0, 1)     # fog stays behind near objects

    def frame(self, k):
        w, h, t = self.w, self.h, k / self.fps
        e = .5 - .5 * math.cos(math.pi * min(k / (self.n - 1), 1))
        s = e * 2 - 1                                  # -1 .. 1
        zoom, push, ox, oy = 1.10, 0.0, 0.0, 0.0
        if self.move == "in": zoom, push = 1.05 + .08 * e, .11 * e
        elif self.move == "out": zoom, push = 1.13 - .08 * e, .11 * (1 - e)
        elif self.move in ("left", "right"): ox = w * .035 * (s if self.move == "right" else -s)
        else: oy = h * .022 * (s if self.move == "down" else -s)
        ox += math.sin(t * 1.3) * w * .004             # gentle hand-held sway
        if "shake" in self.fx and t < .6:
            a = (1 - t / .6) * w * .012
            ox += a * math.sin(t * 71); oy += a * math.cos(t * 57)
        scale = zoom * (1 + push * self.d)             # near things grow faster than far things
        near = self.d - .45
        mx = (self.x - w / 2) / scale + w / 2 - ox * near * 1.6 - ox * .3
        my = (self.y - h / 2) / scale + h / 2 - oy * near * 1.6 - oy * .3
        if "water" in self.fx:
            low = np.clip((self.y / h - .5) * 2, 0, 1)
            mx += low * np.sin(self.y * .045 + t * 3.1) * 3.5
            my += low * np.sin(self.x * .03 + t * 2.3) * 2.5
        out = cv2.remap(self.img, mx.astype(np.float32), my.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
        if "fog" in self.fx:
            f = np.roll(self.fog, int(t * w * .025), axis=1)[..., None] * .55
            out = (out * (1 - f) + 205 * f).astype(np.uint8)
        if "flicker" in self.fx:
            gain = 1 + .05 * math.sin(t * 13) + .035 * math.sin(t * 29 + 1)
            out = cv2.addWeighted(out, gain, out, 0, 0)
        return self.particles(out, t)

    def particles(self, out, t):
        w, h, u = self.w, self.h, self.w / 1080
        for kind in ("rain", "snow", "embers", "dust"):
            if kind not in self.fx:
                continue
            layer = np.zeros_like(out)
            for a, b, c, d in self.p[: {"rain": 260, "snow": 170, "embers": 80, "dust": 55}[kind]]:
                if kind == "rain":
                    x, y = (a * w - t * 160 * u) % w, (b * h + t * h * (1.1 + c)) % h
                    cv2.line(layer, (int(x), int(y)), (int(x - 7 * u), int(y + 38 * u)), (130, 140, 160), max(1, int(2 * u)), cv2.LINE_AA)
                elif kind == "snow":
                    x = (a * w + math.sin(t * 1.5 + d * 6) * 30 * u) % w
                    y = (b * h + t * h * (.07 + .1 * c)) % h
                    cv2.circle(layer, (int(x), int(y)), max(1, int((2 + 5 * d) * u)), (215, 220, 230), -1, cv2.LINE_AA)
                elif kind == "embers":
                    x = (a * w + math.sin(t * 2 + d * 9) * 40 * u) % w
                    y = (b * h - t * h * (.08 + .14 * c)) % h
                    cv2.circle(layer, (int(x), int(y)), max(1, int((2 + 4 * d) * u)), (255, 140 + int(80 * c), 40), -1, cv2.LINE_AA)
                else:
                    x, y = (a * w + t * 18 * u * (c - .3)) % w, (b * h - t * 12 * u * d) % h
                    cv2.circle(layer, (int(x), int(y)), max(1, int((1 + 3 * d) * u)), (110, 95, 70), -1, cv2.LINE_AA)
            if kind == "embers":
                layer = cv2.add(layer, cv2.GaussianBlur(layer, (0, 0), 5 * u))
            out = cv2.add(out, layer)
        return out
