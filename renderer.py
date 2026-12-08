#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
renderer.py — 단어·숙어 목록을 9:16 세로형(1080×1920) 암기 플래시 쇼츠 MP4 로 렌더링.

구성: 인트로 → 단어 카드(문제 → 정답 공개) → 숙어·구문 카드 → 아웃트로
오디오: numpy 합성(코드 패드·아르페지오·킥·햇·차임) + wave → ffmpeg AAC

사용 예
    from renderer import ShortsRenderer
    r = ShortsRenderer(words, idioms, {"badge": "수능 대비", "title": "필수 영단어"})
    r.render("out.mp4", progress=lambda pct, msg: print(pct, msg))
"""
from __future__ import annotations

import math
import os
import subprocess
import sys
import tempfile
import wave
from typing import Callable, Dict, List, Optional

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

W, H = 1080, 1920
FPS = 30
SR = 44100

# ---------------------------------------------------------------- 팔레트
BG_TOP = (9, 12, 26)
BG_BOT = (20, 28, 54)
CARD = (22, 30, 54)
BORDER = (46, 60, 98)
MINT = (72, 227, 180)
GOLD = (255, 198, 74)
WHITE = (245, 248, 255)
MUTED = (156, 168, 198)
DIM = (110, 123, 155)
TRACK = (255, 255, 255, 28)

# 진행 바 최소 치수: 둥근 사각형 반경 6(높이 12)이 유효하려면 폭이 12 이상이어야
# 하고, 화면에서 보이도록 2px 여유를 둔다.
MIN_FILL_W = 14
MIN_SEG_W = 12

# ---------------------------------------------------------------- 폰트 자동 탐색

_KR_CANDIDATES = [
    # Linux (이 환경 / 일반 배포판)
    "/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Regular.otf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKkr-Regular.otf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
    "/usr/share/fonts/truetype/nanum/NanumBarunGothic.ttf",
    # macOS
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "/System/Library/Fonts/Supplemental/AppleGothic.ttf",
    "/Library/Fonts/AppleGothic.ttf",
    "/System/Library/Fonts/HelveticaNeue.ttc",
    # Windows
    r"C:\Windows\Fonts\malgun.ttf",
    r"C:\Windows\Fonts\malgunbd.ttf",
    r"C:\Windows\Fonts\NanumGothic.ttf",
    "C:/Windows/Fonts/malgun.ttf",
]

_EMOJI_CANDIDATES = [
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
    "/usr/share/fonts/noto/NotoColorEmoji.ttf",
    r"C:\Windows\Fonts\seguiemj.ttf",
    "C:/Windows/Fonts/seguiemj.ttf",
    "/System/Library/Fonts/Apple Color Emoji.ttc",
    "/System/Library/Fonts/AppleColorEmoji.ttc",
]

_FONT_DIR_HINTS = [
    "/usr/share/fonts", "/usr/local/share/fonts", os.path.expanduser("~/.fonts"),
    os.path.expanduser("~/Library/Fonts"), "/Library/Fonts", "/System/Library/Fonts",
    r"C:\Windows\Fonts", "C:/Windows/Fonts",
]
_FONT_NAME_HINTS = ("NotoSansCJK", "NotoSansKR", "NanumGothic", "Pretendard",
                    "malgun", "AppleSDGothicNeo", "AppleGothic", "gulim", "batang")


def _find_font(candidates: List[str], name_hints=(), probe_size: int = 24) -> Optional[str]:
    for p in candidates:
        if os.path.exists(p):
            try:
                ImageFont.truetype(p, probe_size)
                return p
            except Exception:
                continue
    if name_hints:
        for root in _FONT_DIR_HINTS:
            if not os.path.isdir(root):
                continue
            for dirpath, _dirnames, filenames in os.walk(root):
                if dirpath.count(os.sep) - root.count(os.sep) > 3:
                    continue
                for fn in filenames:
                    low = fn.lower()
                    if not low.endswith((".ttf", ".otf", ".ttc")):
                        continue
                    if any(h.lower() in low.replace(" ", "") for h in name_hints):
                        p = os.path.join(dirpath, fn)
                        try:
                            ImageFont.truetype(p, probe_size)
                            return p
                        except Exception:
                            continue
    return None


KR_FONT = _find_font(_KR_CANDIDATES, _FONT_NAME_HINTS)
EMOJI_FONT = _find_font(_EMOJI_CANDIDATES, ("NotoColorEmoji", "seguiemj", "AppleColorEmoji"), probe_size=109)


def font_status() -> Dict[str, Optional[str]]:
    return {"korean": KR_FONT, "emoji": EMOJI_FONT}


# ---------------------------------------------------------------- 텍스트 유틸
_fonts: Dict[int, ImageFont.FreeTypeFont] = {}
_emoji: Dict[tuple, Optional[Image.Image]] = {}


def F(size: int) -> ImageFont.FreeTypeFont:
    size = max(8, int(size))
    if size not in _fonts:
        if not KR_FONT:
            raise RuntimeError(
                "한글 폰트를 찾지 못했습니다. Windows는 '맑은 고딕', macOS는 'Apple SD Gothic Neo', "
                "Linux는 'fonts-noto-cjk' 패키지를 설치해 주세요."
            )
        _fonts[size] = ImageFont.truetype(KR_FONT, size)
    return _fonts[size]


def is_emoji(ch: str) -> bool:
    o = ord(ch)
    return (0x1F000 <= o <= 0x1FAFF) or (0x2600 <= o <= 0x27BF) or (0x2B00 <= o <= 0x2BFF) or o in (0x2764, 0x2705)


def emoji_img(ch: str, size: int) -> Optional[Image.Image]:
    key = (ch, size)
    if key in _emoji:
        return _emoji[key]
    img = None
    if EMOJI_FONT:
        try:
            base = ImageFont.truetype(EMOJI_FONT, 109)
            canvas = Image.new("RGBA", (180, 180), (0, 0, 0, 0))
            ImageDraw.Draw(canvas).text((10, 6), ch, font=base, embedded_color=True)
            bb = canvas.getbbox()
            if bb:
                img = canvas.crop(bb)
                nh = max(1, int(size * 0.94))
                nw = max(1, int(img.width * nh / img.height))
                img = img.resize((nw, nh), Image.LANCZOS)
        except Exception:
            img = None
    _emoji[key] = img
    return img


def runs(text: str):
    out = []
    for ch in text:
        e = is_emoji(ch)
        if out and out[-1][1] == e:
            out[-1][0] += ch
        else:
            out.append([ch, e])
    return out


def text_w(text: str, size: int) -> float:
    f = F(size)
    w = 0.0
    for t, e in runs(text):
        if e:
            for ch in t:
                im = emoji_img(ch, size)
                if im:
                    w += im.width + max(2, size * 0.06)
        else:
            w += f.getlength(t)
    return w


def A(c, a):
    return (c[0], c[1], c[2], a)


def mix(c1, c2, t):
    return tuple(int(c1[i] * (1 - t) + c2[i] * t) for i in range(3))


def rich(img, x, ybase, text, size, fill, sw=0, sfill=None, anchor="ls", alpha=255):
    d = ImageDraw.Draw(img, "RGBA")
    w = text_w(text, size)
    cx = x - w / 2 if anchor[0] == "m" else x
    f = F(size)
    for t, e in runs(text):
        if e:
            for ch in t:
                im = emoji_img(ch, size)
                if not im:
                    continue
                img.paste(im, (int(cx), int(ybase - im.height * 0.86)), im)
                cx += im.width + max(2, size * 0.06)
        else:
            d.text((cx, ybase), t, font=f, fill=A(fill, alpha) if len(fill) == 3 else fill,
                   anchor="ls", stroke_width=sw,
                   stroke_fill=A(sfill or fill, alpha) if (sfill or len(fill) == 3) else fill)
            cx += f.getlength(t)


def spaced(s: str, gap: str = " ") -> str:
    return gap.join(list(s))


def wrap_tokens(tokens, size, maxw):
    f = F(size)
    sp = f.getlength(" ")
    lines, cur, curw = [], [], 0.0
    for tk in tokens:
        w = f.getlength(tk)
        add = w if not cur else sp + w
        if cur and curw + add > maxw:
            lines.append(cur)
            cur, curw = [tk], w
        else:
            cur.append(tk)
            curw += add
    if cur:
        lines.append(cur)
    return lines


def fit_para(text, maxw, maxlines, start, minsize, step=2):
    size = start
    while size > minsize:
        lines = wrap_tokens(text.split(), size, maxw)
        if len(lines) <= maxlines:
            return size, lines
        size -= step
    return minsize, wrap_tokens(text.split(), minsize, maxw)


def wrapped_lines(text, size, maxw):
    return wrap_tokens(text.split(), size, maxw)


def fit_text_size(text, maxw, start, floor, step=2):
    size = start
    while size > floor and text_w(text, size) > maxw:
        size -= step
    return max(size, floor)


def draw_example(img, cx, ybase, tokens, size, color, hi_words, lh, hi_color=None, sw_hi=1):
    f = F(size)
    sp = f.getlength(" ")
    hc = hi_color or MINT
    d = ImageDraw.Draw(img, "RGBA")
    for line in tokens:
        widths = [f.getlength(t) for t in line]
        total = sum(widths) + sp * max(0, len(line) - 1)
        x = cx - total / 2
        for t, w in zip(line, widths):
            clean = t.lower().strip('.,;:!?"“”‘’()')
            hot = any(clean.startswith(h.lower()) for h in hi_words if h)
            d.text((x, ybase), t, font=f, fill=(hc if hot else color),
                   anchor="ls", stroke_width=sw_hi if hot else 0,
                   stroke_fill=hc if hot else color)
            x += w + sp
        ybase += lh


def balanced_split(tokens, size, maxw):
    f = F(size)
    best = None
    for k in range(1, len(tokens)):
        left, right = list(tokens[:k]), list(tokens[k:])
        # 줄바꿈 지점이 연산자(+ ~ / =)이면 앞 줄 끝에 붙인다: "+ 형/부" → "how +" / "형/부"
        while right and right[0] in ("+", "~", "/", "=", "·") and left:
            left.append(right.pop(0))
        if not right:
            continue
        l1 = " ".join(left)
        l2 = " ".join(right)
        w1, w2 = f.getlength(l1), f.getlength(l2)
        if max(w1, w2) <= maxw and min(w1, w2) > 0:
            score = max(w1, w2) - 0.25 * min(w1, w2)
            if best is None or score < best[0]:
                best = (score, l1, l2)
    return best


def phrase_layout(phrase, maxw=780, top=94, floor=44):
    toks = phrase.split()
    one = None
    for size in range(top, floor - 1, -2):
        if F(size).getlength(phrase) <= maxw:
            one = size
            break
    if one is not None and one >= 66:
        return one, [phrase]
    if len(toks) > 1:
        for size in range(top, floor - 1, -2):
            b = balanced_split(toks, size, maxw)
            if b:
                return size, [b[1], b[2]]
    if one is not None:
        return one, [phrase]
    return floor, [phrase]


def ease(x):
    x = max(0.0, min(1.0, x))
    return 1 - (1 - x) ** 3


# ---------------------------------------------------------------- 배경 / 카드
def make_bg():
    g = np.linspace(0, 1, H)[:, None, None]
    arr = np.array(BG_TOP, float) * (1 - g) + np.array(BG_BOT, float) * g
    arr = np.broadcast_to(arr, (H, W, 3)).astype(float).copy()
    Xs = np.arange(W)[None, :]
    Ys = np.arange(H)[:, None]
    for cx, cy, r, col, st in ((140, 260, 760, MINT, 0.13),
                               (980, 1760, 720, GOLD, 0.10),
                               (540, 900, 900, (60, 90, 200), 0.10)):
        d2 = ((Xs - cx) ** 2 + (Ys - cy) ** 2) / float(r * r)
        wgt = np.exp(-d2 * 2.3) * st
        arr += np.array(col, float)[None, None, :] * wgt[:, :, None]
    dx = (Xs - W / 2) / (W / 2)
    dy = (Ys - H / 2) / (H / 2)
    vig = 1 - 0.30 * np.clip((dx * dx + dy * dy) * 0.55, 0, 1)
    arr *= vig[:, :, None]
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")


BG = make_bg()
CARD_BOX = (70, 150, 1010, 1560)
CARD_R = 56
_shadow = None


def card_shadow():
    global _shadow
    if _shadow is None:
        lay = Image.new("L", (W, H), 0)
        ImageDraw.Draw(lay).rounded_rectangle((CARD_BOX[0] + 4, CARD_BOX[1] + 18,
                                               CARD_BOX[2] + 4, CARD_BOX[3] + 26), CARD_R, fill=190)
        _shadow = lay.filter(ImageFilter.GaussianBlur(26))
    return _shadow


def frame_base(accent=None, tint=0.0):
    img = BG.copy()
    img.paste((0, 0, 0), (0, 0), card_shadow())
    d = ImageDraw.Draw(img, "RGBA")
    fill = CARD if not accent else mix(CARD, accent, tint)
    d.rounded_rectangle(CARD_BOX, CARD_R, fill=A(fill, 246),
                        outline=A(accent, 150) if accent else A(BORDER, 255),
                        width=3 if accent else 2)
    return img


def D(img):
    return ImageDraw.Draw(img, "RGBA")


def dashed_rrect(img, box, r, color, width=3, dash=16, gap=12, alpha=255):
    x0, y0, x1, y1 = box
    pts = []
    step = 3.0

    def line(xa, ya, xb, yb):
        n = max(1, int(abs(xb - xa) + abs(yb - ya)) // 3)
        for i in range(n):
            t = i / n
            pts.append((xa + (xb - xa) * t, ya + (yb - ya) * t))

    def arc(cx, cy, a0, a1):
        n = max(2, int(abs(a1 - a0) * r / 4))
        for i in range(n):
            a = math.radians(a0 + (a1 - a0) * i / n)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))

    arc(x0 + r, y0 + r, 180, 270)
    line(x0 + r, y0, x1 - r, y0)
    arc(x1 - r, y0 + r, 270, 360)
    line(x1, y0 + r, x1, y1 - r)
    arc(x1 - r, y1 - r, 0, 90)
    line(x1 - r, y1, x0 + r, y1)
    arc(x0 + r, y1 - r, 90, 180)
    line(x0, y1 - r, x0, y0 + r)
    cum = 0.0
    period = dash + gap
    d = ImageDraw.Draw(img, "RGBA")
    prev = pts[0]
    seg_len = 0.0
    for p in pts[1:]:
        seg = math.dist(prev, p)
        t = 0.0
        while t < seg:
            pos = (seg_len + t) % period
            if pos < dash:
                d.line([prev[0] + (p[0] - prev[0]) * t / seg, prev[1] + (p[1] - prev[1]) * t / seg,
                        prev[0] + (p[0] - prev[0]) * min(seg, t + step) / seg,
                        prev[1] + (p[1] - prev[1]) * min(seg, t + step) / seg],
                       fill=A(color, alpha), width=width)
            t += step
        seg_len += seg
        prev = p


def hatch(img, box, r, color, alpha=14, step=26, w=9):
    area = Image.new("L", img.size, 0)
    ImageDraw.Draw(area).rounded_rectangle(box, r, fill=255)
    stripes = Image.new("L", img.size, 0)
    ds = ImageDraw.Draw(stripes)
    x0, y0, x1, y1 = box
    for x in range(int(x0 - (y1 - y0)), int(x1) + 10, step):
        ds.line([(x, y1), (x + (y1 - y0), y0)], fill=alpha, width=w)
    m = ImageChops.multiply(area, stripes)
    img.paste(color, (0, 0), m)


# ---------------------------------------------------------------- 오디오 신스
def adsr_tone(freq, dur, amp, partials=((1.0, 1.0, 1.0),)):
    n = int(dur * SR)
    t = np.arange(n) / SR
    sig = np.zeros(n)
    for mult, a, dec in partials:
        sig += a * np.sin(2 * np.pi * freq * mult * t) * np.exp(-dec * t)
    na = max(1, int(0.004 * SR))
    sig[:na] *= np.linspace(0, 1, na)
    m = np.max(np.abs(sig)) + 1e-9
    return amp * sig / m


def bell(freq, dur=1.0, amp=0.25):
    return adsr_tone(freq, dur, amp, ((1.0, 1.0, 1.6), (2.01, 0.55, 2.4), (3.02, 0.3, 3.4),
                                      (4.18, 0.16, 4.4)))


def pluck(freq, dur=0.45, amp=0.08):
    return adsr_tone(freq, dur, amp, ((1.0, 1.0, 9.0), (2.0, 0.35, 12.0), (3.0, 0.12, 16.0)))


def pad(freq, dur=2.4, amp=0.05):
    n = int(dur * SR)
    t = np.arange(n) / SR
    sig = (np.sin(2 * np.pi * freq * t) * 0.6 + np.sin(2 * np.pi * freq * 1.5 * t) * 0.25 +
           np.sin(2 * np.pi * freq * 2.0 * t) * 0.15 + np.sin(2 * np.pi * freq * 0.5 * t) * 0.3)
    a = int(0.5 * SR)
    r = int(0.6 * SR)
    env = np.ones(n)
    env[:min(a, n)] = np.linspace(0, 1, min(a, n))
    if r < n:
        env[-r:] *= np.linspace(1, 0, r)
    sig = sig * env
    return amp * sig / (np.max(np.abs(sig)) + 1e-9)


def kick(amp=0.18, dur=0.22):
    n = int(dur * SR)
    t = np.arange(n) / SR
    f = 118 * np.exp(-26 * t) + 46
    ph = 2 * np.pi * np.cumsum(f) / SR
    return amp * np.sin(ph) * np.exp(-16 * t)


def hat(amp=0.05, dur=0.06):
    n = int(dur * SR)
    noise = np.random.RandomState(7).randn(n)
    noise = np.diff(np.concatenate([[0], noise]))
    sig = noise * np.exp(-55 * np.arange(n) / SR)
    return amp * sig / (np.max(np.abs(sig)) + 1e-9)


def tick(amp=0.13):
    n = int(0.05 * SR)
    t = np.arange(n) / SR
    s = np.sin(2 * np.pi * 2400 * t) * np.exp(-90 * t) * 0.7
    s += np.sin(2 * np.pi * 1200 * t) * np.exp(-60 * t) * 0.4
    return amp * s


def whoosh(amp=0.13, dur=0.6):
    n = int(dur * SR)
    rs = np.random.RandomState(3)
    x = rs.randn(n)
    k = np.ones(24) / 24
    x = np.convolve(x, k, mode="same")
    env = np.concatenate([np.linspace(0, 1, int(n * 0.55)), np.linspace(1, 0, n - int(n * 0.55))])
    sig = x * env
    return amp * sig / (np.max(np.abs(sig)) + 1e-9)


def riser(amp=0.12, dur=1.5):
    n = int(dur * SR)
    t = np.arange(n) / SR
    ph = 2 * np.pi * np.cumsum(180 + 720 * (t / dur) ** 2) / SR
    s = np.sin(ph) * 0.5 + np.sin(ph * 2) * 0.18
    s *= np.linspace(0, 1, n) ** 1.6
    s *= 1 + 0.25 * np.sin(2 * np.pi * 9 * t)
    return amp * s


PROG = [(220.00, (220.00, 261.63, 329.63)),
        (174.61, (174.61, 220.00, 261.63)),
        (130.81, (130.81, 164.81, 196.00)),
        (196.00, (196.00, 246.94, 293.66))]


# ---------------------------------------------------------------- 렌더러
DEFAULTS = {
    "badge": "오늘의 영단어",
    "title": "수능 필수 영단어",
    "subtitle": "1분 컷 플래시 암기 챌린지 🔥",
    "card_label": "VOCAB FLASH",
    "idiom_label": "BONUS · 숙어 & 구문",
    "day_label": "",
    "include_day": False,
    "seconds_per_word": 2.4,
    "seconds_per_idiom": 1.4,
    "intro_seconds": 2.5,
    "outro_seconds": 2.0,
    "outro_title": "오늘의 {n}개, 완주!",
    "outro_note": "저장해 두고 잘 때 1번만 더 복습",
    "outro_sub": "다음 편에서 또 만나요",
    "fps": FPS,
    "width": W,
    "height": H,
}


class ShortsRenderer:
    def __init__(self, words: List[Dict], idioms: List[Dict], settings: Optional[Dict] = None):
        self.cfg = dict(DEFAULTS)
        if settings:
            self.cfg.update({k: v for k, v in settings.items() if v is not None})

        self.words = [self._norm_word(w) for w in (words or []) if (w.get("word") or "").strip()]
        self.idioms = [self._norm_idiom(i) for i in (idioms or []) if (i.get("phrase") or "").strip()]
        if not self.words and not self.idioms:
            raise ValueError("렌더링할 단어나 숙어가 없습니다.")

        self.fps = int(self.cfg["fps"])
        self.spw = max(1.0, min(6.0, float(self.cfg["seconds_per_word"])))
        self.spi = max(1.0, min(6.0, float(self.cfg["seconds_per_idiom"] or 1.4)))
        self.intro_n = max(15, int(round(float(self.cfg["intro_seconds"]) * self.fps)))
        self.outro_n = max(15, int(round(float(self.cfg["outro_seconds"]) * self.fps)))
        self.word_n = max(20, int(round(self.spw * self.fps)))
        self.idiom_n = max(12, int(round(self.spi * self.fps)))
        self.phase_a = max(8, int(round(self.word_n * 0.46)))
        self.segs = self._timeline()
        self.total_frames = sum(s["n"] for s in self.segs)
        self.cache = None
        self.cancelled = False

        if self.cfg.get("include_day") and self.cfg.get("day_label"):
            day = str(self.cfg["day_label"]).strip()
            if day and day not in str(self.cfg.get("badge", "")):
                b = str(self.cfg.get("badge", "")).strip()
                self.cfg["badge"] = f"{b} | {day}" if b else day

    # ------------------------------------------------------------ 데이터 정리
    @staticmethod
    def _norm_word(w: Dict) -> Dict:
        return {
            "word": str(w.get("word", "")).strip(),
            "pos": str(w.get("pos", "") or "").strip()[:6],
            "meaning": str(w.get("meaning", "") or "").strip(),
            "example": str(w.get("example", "") or "").strip(),
            "translation": str(w.get("translation", "") or "").strip(),
        }

    @staticmethod
    def _norm_idiom(i: Dict) -> Dict:
        return {
            "phrase": str(i.get("phrase", "")).strip(),
            "meaning": str(i.get("meaning", "") or "").strip(),
            "example": str(i.get("example", "") or "").strip(),
            "translation": str(i.get("translation", "") or "").strip(),
            "point": str(i.get("point", "") or "").strip(),
        }

    def _timeline(self) -> List[Dict]:
        segs = [dict(kind="intro", idx=0, start=0, n=self.intro_n)]
        f = self.intro_n
        for i in range(len(self.words)):
            segs.append(dict(kind="word", idx=i, start=f, n=self.word_n))
            f += self.word_n
        for k in range(len(self.idioms)):
            segs.append(dict(kind="idiom", idx=k, start=f, n=self.idiom_n))
            f += self.idiom_n
        segs.append(dict(kind="outro", idx=0, start=f, n=self.outro_n))
        return segs

    def duration(self) -> float:
        return self.total_frames / self.fps

    def _accent(self, i: int):
        return MINT if i % 2 == 0 else GOLD

    def _seg_at(self, fi: int) -> Dict:
        for s in self.segs:
            if s["start"] <= fi < s["start"] + s["n"]:
                return s
        return self.segs[-1]

    # ------------------------------------------------------------ 공통 요소
    def header(self, img, left, right, right_color, left_color=DIM):
        d = D(img)
        d.text((146, 272), left, font=F(29), fill=left_color, anchor="ls")
        d.text((934, 272), right, font=F(38), fill=right_color, anchor="rs")

    def progress_track(self, img, segs=0):
        d = D(img)
        # 칸 수가 너무 많으면(구간 폭이 MIN_SEG_W 미만) 칸을 그리면 폭이 0 이하로
        # 뒤집혀 rounded_rectangle 이 ValueError 로 죽는다. 그때는 통짜 트랙으로 대체한다.
        n = int(segs or 0)
        gap = 10
        sw = (800 - gap * (n - 1)) / n if n else 0
        if n > 1 and sw >= MIN_SEG_W:
            for k in range(n):
                a = 140 + k * (sw + gap)
                d.rounded_rectangle((a, 300, a + sw, 312), 6, fill=TRACK)
        else:
            d.rounded_rectangle((140, 300, 940, 312), 6, fill=TRACK)
        return max(0.0, sw)

    def progress_fill(self, img, frac, color):
        if frac <= 0:
            return
        x1 = 140 + 800 * min(1.0, frac)
        # 반경 6 짧은 변(높이 12) 기준 최소 폭 14px 를 보장한다: Pillow 버전이
        # 둥근 사각형 반경 검증을 넣더라도(radius <= 폭/2) 죽지 않게 한다.
        if x1 - 140 < MIN_FILL_W:
            x1 = 140 + MIN_FILL_W
        D(img).rounded_rectangle((140, 300, x1, 312), 6, fill=A(color, 235))

    def timer_bar(self, img, frac, color, y=1506):
        d = D(img)
        d.rounded_rectangle((140, y, 940, y + 7), 4, fill=(255, 255, 255, 22))
        if frac > 0:
            x1 = 140 + 800 * frac
            if x1 - 140 >= 4:
                d.rounded_rectangle((140, y, x1, y + 7), 4, fill=A(color, 220))

    # ------------------------------------------------------------ 단어 카드
    def build_word_a(self, i: int):
        w = self.words[i]
        acc = self._accent(i)
        img = frame_base()
        self.header(img, self.cfg["card_label"], f"{i + 1:02d} / {len(self.words)}", WHITE, MUTED)
        self.progress_track(img)

        d = D(img)
        if w["pos"]:
            pw = F(33).getlength(w["pos"]) + 66
            d.rounded_rectangle((540 - pw / 2, 392, 540 + pw / 2, 458), 33,
                                fill=A(acc, 30), outline=A(acc, 160), width=2)
            d.text((540, 440), w["pos"], font=F(33), fill=acc, anchor="ms")

        size = fit_text_size(w["word"], 830, 152, 70, step=4)
        rich(img, 540, 640, w["word"], size, WHITE, sw=max(1, size // 46), anchor="ms")

        if w["example"]:
            d.rounded_rectangle((140, 790, 940, 1205), 34, fill=(255, 255, 255, 12),
                                outline=(255, 255, 255, 26), width=2)
            d.text((182, 858), spaced("EXAMPLE", " "), font=F(24), fill=DIM, anchor="ls")
            fsize, lines = fit_para(w["example"], 690, 3, 58, 34)
            lh = fsize * 1.42
            y0 = 1032 - (len(lines) - 1) * lh / 2 + fsize * 0.36
            draw_example(img, 540, y0, lines, fsize, (214, 224, 246), [w["word"]], lh,
                         hi_color=acc, sw_hi=1)
            box = (140, 1246, 940, 1466)
            label_y, puzzle_y = 1318, 1420
        else:
            box = (140, 790, 940, 1466)
            label_y, puzzle_y = 940, 1130

        d = D(img)
        d.rounded_rectangle(box, 34, fill=(255, 255, 255, 10))
        hatch(img, box, 34, (255, 255, 255), alpha=7, step=46, w=8)
        dashed_rrect(img, box, 34, acc, width=3, dash=18, gap=14, alpha=170)
        d = D(img)
        d.text((540, label_y), spaced("MEANING", " "), font=F(24), fill=A(acc, 210), anchor="ms")
        rich(img, 540, puzzle_y, "뜻은? 🤔", 62, WHITE, anchor="ms")
        self.timer_bar(img, 0, acc)
        return img

    def build_word_b(self, i: int):
        w = self.words[i]
        acc = self._accent(i)
        img = frame_base(accent=acc, tint=0.10)
        self.header(img, self.cfg["card_label"], f"{i + 1:02d} / {len(self.words)}", acc, MUTED)
        self.progress_track(img)

        d = D(img)
        if w["pos"]:
            pw = F(31).getlength(w["pos"]) + 60
            d.rounded_rectangle((540 - pw / 2, 360, 540 + pw / 2, 420), 30, fill=A(acc, 26),
                                outline=A(acc, 120), width=2)
            d.text((540, 404), w["pos"], font=F(31), fill=acc, anchor="ms")
        size = fit_text_size(w["word"], 820, 100, 56, step=3)
        rich(img, 540, 512, w["word"], size, A(acc, 255), sw=max(1, size // 50), anchor="ms")

        if w["example"]:
            d.line([(300, 872), (780, 872)], fill=A(acc, 60), width=2)
            d.text((182, 920), spaced("EXAMPLE", " "), font=F(23), fill=DIM, anchor="ls")
            fsize, lines = fit_para(w["example"], 700, 3, 44, 30)
            lh2 = fsize * 1.38
            y0 = 1048 - (len(lines) - 1) * lh2 / 2 + fsize * 0.36
            draw_example(img, 540, y0, lines, fsize, (196, 208, 234), [w["word"]], lh2,
                         hi_color=acc, sw_hi=0)
            panel = (140, 1150, 940, 1436)
            label_y, text_top = 1206, 1300
        else:
            panel = (140, 640, 940, 1420)
            label_y, text_top = 760, 980

        d.rounded_rectangle(panel, 32, fill=A(acc, 20), outline=A(acc, 60), width=2)
        d.text((540, label_y), spaced("해석" if w["translation"] else "뜻", " "), font=F(23),
               fill=A(acc, 200), anchor="ms")
        if w["example"]:
            # 예문이 있으면 아래 패널에 해석을, 없으면 뜻은 정답 공개 레이어가 그린다
            ko = w["translation"] or w["meaning"]
            ksize = 52
            kl = wrapped_lines(ko, ksize, 700)
            while len(kl) > 2 and ksize > 38:
                ksize -= 2
                kl = wrapped_lines(ko, ksize, 700)
            klh = ksize * 1.36
            yb = text_top - (len(kl) - 1) * klh / 2 + ksize * 0.34
            for line in kl:
                rich(img, 540, yb, " ".join(line), ksize, WHITE, anchor="ms")
                yb += klh
        self.timer_bar(img, 0, acc)
        return img

    def meaning_layer(self, i: int):
        w = self.words[i]
        acc = self._accent(i)
        mean = w["meaning"] or w["translation"] or "—"
        size, lines, best = 72, None, -1.0
        for cand in range(104, 71, -2):
            cl = wrapped_lines(mean, cand, 740)
            if len(cl) > 2:
                continue
            block = len(cl) * cand * 1.38 + cand * 0.30
            if block <= 244 and block > best:
                size, lines, best = cand, cl, block
        if lines is None:
            size = 72
            lines = wrapped_lines(mean, size, 740)
        lh = int(size * 1.38)
        heights = int(lh * len(lines) + size * 0.35)
        widest = max(text_w(" ".join(l), size) for l in lines)
        cw = int(widest + 40)
        lay = Image.new("RGBA", (max(10, cw), max(10, heights)), (0, 0, 0, 0))
        yb = int(size * 0.92)
        for line in lines:
            rich(lay, cw / 2, yb, " ".join(line), size, WHITE, sw=max(1, size // 44), anchor="ms")
            yb += lh
        return lay, acc

    def paste_center(self, base, layer, cx, cy, scale=1.0, alpha=1.0):
        lay = layer
        if abs(scale - 1.0) > 1e-3:
            lay = lay.resize((max(1, int(lay.width * scale)), max(1, int(lay.height * scale))),
                             Image.LANCZOS)
        if alpha < 0.999:
            lay = lay.copy()
            lay.putalpha(lay.getchannel("A").point(lambda v: int(v * alpha)))
        base.paste(lay, (int(cx - lay.width / 2), int(cy - lay.height / 2)), lay)

    # ------------------------------------------------------------ 숙어 카드
    def build_idiom(self, k: int):
        it = self.idioms[k]
        acc = GOLD
        img = frame_base(accent=acc, tint=0.09)
        self.header(img, self.cfg["idiom_label"], f"{k + 1} / {len(self.idioms)}", acc, MUTED)
        n = len(self.idioms)
        sw = self.progress_track(img, segs=n) if n > 1 else 0
        if n > 1 and sw >= MIN_SEG_W:
            d = D(img)
            gap = 10
            for j in range(k + 1):
                a = 140 + j * (sw + gap)
                d.rounded_rectangle((a, 300, a + sw, 312), 6, fill=A(acc, 235))
        else:
            d = D(img)
            d.rounded_rectangle((140, 300, 940, 312), 6, fill=A(acc, 235))

        size, lines = phrase_layout(it["phrase"])
        lh = size * 1.22
        yb = 592 if len(lines) == 1 else 552
        for line in lines:
            rich(img, 540, yb, line, size, acc, sw=max(1, size // 48), anchor="ms")
            yb += lh

        dy = 0 if len(lines) == 1 else 44
        if it["meaning"]:
            msize = fit_text_size(it["meaning"], 780, 58, 34)
            rich(img, 540, 770 + dy, it["meaning"], msize, WHITE, anchor="ms")

        d.line([(300, 838 + dy), (780, 838 + dy)], fill=A(acc, 60), width=2)

        if it["example"]:
            has_tr = bool(it["translation"])
            if it["point"]:
                panel_bottom = 1150 + dy
            elif has_tr:
                panel_bottom = 1215 + dy
            else:
                panel_bottom = 1270 + dy
            d.rounded_rectangle((140, 884 + dy, 940, panel_bottom), 32, fill=(255, 255, 255, 12),
                                outline=(255, 255, 255, 24), width=2)
            label_y = 940 + dy
            d.text((182, label_y), spaced("EXAMPLE"), font=F(23), fill=DIM, anchor="ls")
            fsize, elines = fit_para(it["example"], 700, 3, 46, 28)
            lh3 = fsize * 1.38
            center_y = (label_y + 24 + panel_bottom - 22) / 2
            y0 = center_y - (len(elines) - 1) * lh3 / 2 + fsize * 0.36
            draw_example(img, 540, y0, elines, fsize, (212, 222, 244),
                         [tok for tok in it["phrase"].replace("~", " ").split() if tok.isalpha()],
                         lh3, hi_color=acc, sw_hi=0)
            if has_tr:
                tsize, tlines = fit_para(it["translation"], 720, 2, 36, 26)
                tlh = tsize * 1.36
                base_y = 1230 if it["point"] else 1278
                ty = base_y + dy - (len(tlines) - 1) * tlh / 2 + tsize * 0.3
                for line in tlines:
                    rich(img, 540, ty, " ".join(line), tsize, (186, 198, 226), anchor="ms")
                    ty += tlh
            if it["point"]:
                d.rounded_rectangle((140, 1320, 940, 1408), 22, fill=A(acc, 22))
                d.text((168, 1373), "POINT", font=F(22), fill=acc, anchor="ls")
                pw = F(22).getlength("POINT")
                psize = fit_text_size(it["point"], 700, 34, 22)
                d.text((168 + pw + 24, 1373), it["point"], font=F(psize),
                       fill=(246, 238, 214), anchor="ls")
        else:
            d.rounded_rectangle((140, 884 + dy, 940, 1280 + dy), 32, fill=A(acc, 20),
                                outline=A(acc, 60), width=2)
            d.text((540, 960 + dy), spaced("MEANING"), font=F(23), fill=A(acc, 200), anchor="ms")
            msize = fit_text_size(it["meaning"] or it["translation"], 740, 62, 34)
            ml = wrapped_lines(it["meaning"] or it["translation"], msize, 720)
            my = 1080 + dy - (len(ml) - 1) * msize * 1.34 / 2
            for line in ml:
                rich(img, 540, my, " ".join(line), msize, WHITE, anchor="ms")
                my += msize * 1.34
            if it["point"]:
                d.rounded_rectangle((140, 1320, 940, 1408), 22, fill=A(acc, 22))
                d.text((168, 1373), "POINT", font=F(22), fill=acc, anchor="ls")
                pw = F(22).getlength("POINT")
                d.text((168 + pw + 24, 1373), it["point"], font=F(34),
                       fill=(246, 238, 214), anchor="ls")

        self.timer_bar(img, 0, acc)
        return img

    # ------------------------------------------------------------ 인트로 / 아웃트로
    def build_intro_frame(self, fi: int):
        t = fi / max(1, self.intro_n)
        img = BG.copy()
        d = D(img)
        rp = ease(t / 0.55)
        rr = int(300 + 420 * rp)
        d.ellipse((540 - rr, 980 - rr, 540 + rr, 980 + rr), outline=A(MINT, int(46 * (1 - rp))), width=3)
        d.ellipse((540 - rr + 40, 980 - rr + 40, 540 + rr - 40, 980 + rr - 40),
                  outline=A(GOLD, int(28 * (1 - rp))), width=2)

        badge = str(self.cfg.get("badge") or "").strip()
        y_shift = 0
        if badge:
            a1 = ease((t - 0.06) / 0.30)
            if a1 > 0:
                bsize = fit_text_size(badge, 780, 34, 22)
                bw = F(bsize).getlength(badge) + 84
                by = 560 + int(22 * (1 - a1))
                d.rounded_rectangle((540 - bw / 2, by - 44, 540 + bw / 2, by + 44), 44,
                                    fill=A((14, 20, 38), int(230 * a1)),
                                    outline=A(MINT, int(190 * a1)), width=2)
                d.text((540, by + 12), badge, font=F(bsize), fill=A((196, 240, 228), int(255 * a1)),
                       anchor="ms")
        else:
            y_shift = 60

        title = str(self.cfg.get("title") or "").strip()
        a2 = ease((t - 0.18) / 0.34)
        if a2 > 0 and title:
            tsize = fit_text_size(title, 900, 108, 52, step=4)
            y = 730 + y_shift + int(34 * (1 - a2))
            rich(img, 540, y, title, tsize, A(WHITE, int(255 * a2)), sw=max(1, tsize // 42),
                 anchor="ms", alpha=int(255 * a2))

        # 두 번째 줄: 숫자 강조 (예: 20 + 숙어 5)
        a3 = ease((t - 0.30) / 0.34)
        if a3 > 0:
            y = 900 + y_shift + int(34 * (1 - a3))
            n_w, n_i = len(self.words), len(self.idioms)
            if n_i:
                s1, s2, s3 = f"{n_w}", " + ", f"숙어 {n_i}"
            else:
                s1, s2, s3 = f"{n_w}", "", "개 단어"
            f1, f2, f3 = F(132), F(92), F(132)
            tw = f1.getlength(s1) + f2.getlength(s2) + f3.getlength(s3)
            scale = min(1.0, 900 / max(1.0, tw))
            to_draw = [(s1, f1, MINT), (s2, f2, (142, 157, 192)), (s3, f3, GOLD)]
            al = int(255 * a3)
            x = 540 - tw * scale / 2
            for txt, fnt, col in to_draw:
                d.text((x, y), txt, font=fnt, fill=A(col, al), anchor="ls")
                x += fnt.getlength(txt) * scale

        a4 = ease((t - 0.44) / 0.28)
        if a4 > 0:
            half = int(180 * a4)
            d.line([(540 - half, 990 + y_shift), (540 + half, 990 + y_shift)],
                   fill=A((255, 255, 255), int(80 * a4)), width=2)

        sub = str(self.cfg.get("subtitle") or "").strip()
        a5 = ease((t - 0.50) / 0.34)
        if a5 > 0 and sub:
            ssize = fit_text_size(sub, 860, 47, 28)
            y = 1078 + y_shift + int(26 * (1 - a5))
            rich(img, 540, y, sub, ssize, A((222, 231, 250), int(255 * a5)), anchor="ms",
                 alpha=int(255 * a5))

        a6 = ease((t - 0.62) / 0.34)
        if a6 > 0:
            total_s = int(round(self.duration()))
            items = [("VOCAB", str(len(self.words)), MINT)]
            if self.idioms:
                items.append(("IDIOM", str(len(self.idioms)), GOLD))
            items.append(("TIME", f"{total_s} SEC", (150, 175, 255)))
            widths = [max(F(26).getlength(lab) + F(30).getlength(val) + 60, 190) for lab, val, _ in items]
            total = sum(widths) + 22 * (len(items) - 1)
            x = 540 - total / 2
            y0 = 1190 + y_shift + int(24 * (1 - a6))
            for (lab, val, col), cw in zip(items, widths):
                d.rounded_rectangle((x, y0, x + cw, y0 + 96), 24, fill=A((255, 255, 255), int(16 * a6)),
                                    outline=A(col, int(90 * a6)), width=2)
                d.text((x + 26, y0 + 38), lab, font=F(25), fill=A((160, 174, 204), int(235 * a6)),
                       anchor="ls")
                d.text((x + 26, y0 + 83), val, font=F(33), fill=A(col, int(255 * a6)), anchor="ls")
                x += cw + 22

        a7 = ease((t - 0.72) / 0.30)
        if a7 > 0:
            foot = f"단어 하나 {self.spw:.1f}초 · 정답은 바로 공개"
            d.text((540, 1400 + y_shift), foot, font=F(30),
                   fill=A((138, 152, 184), int(255 * a7)), anchor="ms")
        return img

    def build_outro_frame(self, fi: int):
        t = fi / max(1, self.outro_n)
        img = BG.copy()
        d = D(img)
        badge = str(self.cfg.get("badge") or "").strip()
        if badge:
            ab = ease(t / 0.18)
            if ab > 0:
                bsize = fit_text_size(badge, 780, 31, 20)
                bw = F(bsize).getlength(badge) + 74
                d.rounded_rectangle((540 - bw / 2, 452, 540 + bw / 2, 528), 38,
                                    fill=A((14, 20, 38), int(210 * ab)),
                                    outline=A((120, 140, 180), int(120 * ab)), width=2)
                d.text((540, 505), badge, font=F(bsize), fill=A((188, 202, 230), int(240 * ab)),
                       anchor="ms")
        a0 = ease(t / 0.22)
        rr = 96
        cy = 800
        d.ellipse((540 - rr, cy - rr, 540 + rr, cy + rr), outline=A(MINT, int(220 * a0)), width=7)
        p = ease((t - 0.06) / 0.30)
        if p > 0:
            pts = [(540 - 44, cy + 2), (540 - 12, cy + 36), (540 + 46, cy - 34)]
            strokes = [(pts[0], pts[1]), (pts[1], pts[2])]
            lengths = [math.dist(a_, b_) for a_, b_ in strokes]
            want = sum(lengths) * p
            acc_len = 0.0
            for (a_, b_), L in zip(strokes, lengths):
                if want <= acc_len:
                    break
                f = min(1.0, (want - acc_len) / L)
                d.line([a_, (a_[0] + (b_[0] - a_[0]) * f, a_[1] + (b_[1] - a_[1]) * f)],
                       fill=A(MINT, 255), width=11, joint="curve")
                acc_len += L

        total = len(self.words) + len(self.idioms)
        a1 = ease((t - 0.18) / 0.30)
        if a1 > 0:
            line = str(self.cfg["outro_title"]).format(n=total)
            tsize = fit_text_size(line, 880, 92, 44)
            rich(img, 540, 1046 + int(30 * (1 - a1)), line, tsize, A(WHITE, int(255 * a1)),
                 sw=2, anchor="ms", alpha=int(255 * a1))
        a2 = ease((t - 0.30) / 0.30)
        if a2 > 0:
            s1 = f"영단어 {len(self.words)}"
            s2 = f" + 숙어·구문 {len(self.idioms)}" if self.idioms else ""
            f1 = F(50)
            tw = f1.getlength(s1) + f1.getlength(s2)
            x = 540 - tw / 2
            d.text((x, 1146), s1, font=f1, fill=A(MINT, int(255 * a2)), anchor="ls")
            if s2:
                d.text((x + f1.getlength(s1), 1146), s2, font=f1, fill=A(GOLD, int(255 * a2)),
                       anchor="ls")
        a3 = ease((t - 0.42) / 0.32)
        if a3 > 0:
            d.rounded_rectangle((200, 1230, 880, 1392), 30, fill=A((255, 255, 255), int(14 * a3)),
                                outline=A((255, 255, 255), int(30 * a3)), width=2)
            note = str(self.cfg.get("outro_note") or "")
            sub = str(self.cfg.get("outro_sub") or "")
            if note:
                d.text((540, 1294), note, font=F(fit_text_size(note, 640, 42, 24)),
                       fill=A((236, 242, 255), int(255 * a3)), anchor="ms")
            if sub:
                d.text((540, 1354), sub, font=F(fit_text_size(sub, 640, 32, 20)),
                       fill=A((150, 164, 196), int(255 * a3)), anchor="ms")
        return img

    # ------------------------------------------------------------ 프레임
    def render_frame(self, fi: int):
        s = self._seg_at(fi)
        if s["kind"] == "intro":
            return self.build_intro_frame(fi - s["start"])
        if s["kind"] == "outro":
            return self.build_outro_frame(fi - s["start"])
        if s["kind"] == "idiom":
            k = s["idx"]
            img = self.cache["idiom"][k].copy()
            p = (fi - s["start"]) / s["n"]
            self.timer_bar(img, 1 - p, GOLD)
            return img
        i = s["idx"]
        off = fi - s["start"]
        acc = self._accent(i)
        n_words = len(self.words)
        if off < self.phase_a:
            img = self.cache["a"][i].copy()
            p = off / self.phase_a
            self.progress_fill(img, (i + 0.5 * p) / n_words, acc)
            self.timer_bar(img, 1 - p, acc)
            return img
        img = self.cache["b"][i].copy()
        off2 = off - self.phase_a
        n2 = s["n"] - self.phase_a
        p = off2 / max(1, n2)
        self.progress_fill(img, (i + 0.5 + 0.5 * p) / n_words, acc)
        self.timer_bar(img, 1 - p, acc)
        layer, _ = self.cache["m"][i]
        pop = min(1.0, off2 / 7.0)
        scale = 0.90 + 0.10 * ease(pop)
        alpha = min(1.0, off2 / 3.0)
        y = 712 if self.words[i]["example"] else 980
        self.paste_center(img, layer, 540, y, scale=scale, alpha=alpha)
        return img

    def build_cache(self, progress: Optional[Callable[[float, str], None]] = None):
        cache = {"a": [], "b": [], "m": [], "idiom": []}
        n = len(self.words) + len(self.idioms)
        done = 0
        for i in range(len(self.words)):
            cache["a"].append(self.build_word_a(i))
            cache["b"].append(self.build_word_b(i))
            cache["m"].append(self.meaning_layer(i))
            done += 1
            if progress:
                progress(done / max(1, n), f"카드 준비 {done}/{n}")
        for k in range(len(self.idioms)):
            cache["idiom"].append(self.build_idiom(k))
            done += 1
            if progress:
                progress(done / max(1, n), f"카드 준비 {done}/{n}")
        self.cache = cache

    # ------------------------------------------------------------ 오디오
    def build_audio(self, path: str) -> float:
        n_total = int(math.ceil(self.total_frames / self.fps * SR))
        L = np.zeros(n_total)
        R = np.zeros(n_total)

        def add(t, sig, pan=0.0):
            i = int(t * SR)
            if i >= n_total:
                return
            if i < 0:
                sig = sig[-i:]
                i = 0
            seg = sig[: n_total - i]
            gl = 1.0 - max(0.0, pan) * 0.5
            gr = 1.0 + min(0.0, pan) * 0.5
            L[i:i + len(seg)] += seg * gl
            R[i:i + len(seg)] += seg * gr

        intro_s = self.intro_n / self.fps
        # 인트로
        add(0.02, kick(0.20, 0.35))
        add(0.05, riser(0.15, max(0.6, min(1.9, intro_s * 0.8))))
        for j, f in enumerate((220.0, 277.18, 329.63, 440.0)):
            add(0.30 + j * 0.20, pluck(f, 0.8, 0.09), pan=(-0.3 if j % 2 else 0.3))
        add(max(0.6, intro_s * 0.44), bell(880, 1.2, 0.13), pan=0.15)
        add(max(0.62, intro_s * 0.45), bell(1318.5, 1.0, 0.09), pan=-0.15)

        # 단어 구간
        t_words = intro_s
        for i in range(len(self.words)):
            t0 = t_words + i * self.spw
            root, triad = PROG[(i // 4) % 4]
            for f in triad:
                add(t0, pad(f, self.spw + 0.05, 0.045))
            steps = [0, 1, 2, 1, 2, 0, 1, 2]
            for s_i, s in enumerate(steps):
                f = triad[s] * 2
                add(t0 + s_i * self.spw / 8, pluck(f, 0.34, 0.055), pan=(-0.25 if s_i % 2 else 0.25))
            add(t0, kick(0.16, 0.2))
            add(t0 + self.spw * 0.46, kick(0.09, 0.18))
            add(t0 - 0.02, tick(0.11), pan=0.1)
            hi = 1318.5 if i % 2 == 0 else 1174.66
            add(t0 + self.spw * 0.46, bell(hi, 0.95, 0.20), pan=0.12)
            add(t0 + self.spw * 0.50, bell(hi * 1.5, 0.85, 0.09), pan=-0.12)
            for h in range(4):
                add(t0 + h * self.spw / 4, hat(0.03), pan=(0.2 if h % 2 else -0.2))

        # 숙어 구간
        t_id = intro_s + len(self.words) * self.spw
        if self.idioms:
            add(t_id - 0.45, whoosh(0.14, 0.8))
            add(t_id, bell(1046.5, 1.0, 0.16))
            root, triad = PROG[1]
            for f in triad:
                add(t_id, pad(f, min(6.5, self.spi * len(self.idioms) + 0.4), 0.04))
            for k in range(len(self.idioms)):
                t0 = t_id + k * self.spi
                add(t0, kick(0.13, 0.2))
                add(t0 - 0.02, tick(0.10))
                add(t0 + 0.05, bell(1568.0, 0.8, 0.13), pan=0.2)
                for s_i, f in enumerate((triad[1] * 2, triad[2] * 2, triad[0] * 2, triad[2] * 2)):
                    add(t0 + s_i * self.spi / 4, pluck(f, 0.32, 0.05), pan=(-0.2 if s_i % 2 else 0.2))

        # 아웃트로
        t_out = intro_s + len(self.words) * self.spw + len(self.idioms) * self.spi
        add(t_out - 0.4, whoosh(0.12, 0.7))
        add(t_out, kick(0.17, 0.3))
        for f in (261.63, 329.63, 392.00, 523.25):
            add(t_out + 0.05, pad(f, 2.6, 0.05))
        for j, f in enumerate((523.25, 659.26, 783.99, 1046.5)):
            add(t_out + 0.10 + j * 0.12, bell(f, 1.2, 0.12), pan=(-0.2 + 0.13 * j))

        fade = min(n_total, int(0.9 * SR))
        env = np.ones(n_total)
        if fade:
            env[-fade:] = np.linspace(1, 0, fade)
        head = min(n_total, int(0.02 * SR))
        env[:head] = np.linspace(0, 1, head)
        L *= env
        R *= env
        peak = max(np.max(np.abs(L)), np.max(np.abs(R))) if n_total else 0
        if peak > 0:
            g = 0.90 / peak
            L *= g
            R *= g
        st16 = np.clip(np.stack([L, R], axis=1) * 32767, -32768, 32767).astype(np.int16)
        with wave.open(path, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(SR)
            wf.writeframes(st16.tobytes())
        return n_total / SR

    # ------------------------------------------------------------ 렌더 실행
    def render(self, out_path: str, progress: Optional[Callable[[float, str], None]] = None,
               wav_path: Optional[str] = None) -> Dict:
        """MP4 렌더링. progress(ratio 0~1, message) 로 진행 상황을 알린다."""
        if not KR_FONT:
            raise RuntimeError("한글 폰트를 찾지 못해 렌더링할 수 없습니다.")

        def report(r, msg):
            if progress:
                progress(max(0.0, min(1.0, r)), msg)

        os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)

        report(0.02, "카드 이미지 준비 중")
        self.build_cache(lambda r, m: report(0.02 + 0.18 * r, m))

        tmpdir = tempfile.mkdtemp(prefix="vss_")
        wav = wav_path or os.path.join(tmpdir, "audio.wav")
        report(0.21, "오디오 합성 중")
        dur = self.build_audio(wav)

        try:
            import imageio_ffmpeg
            ff = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            ff = "ffmpeg"
        cmd = [ff, "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(self.fps),
               "-i", "-", "-i", wav,
               "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
               "-profile:v", "high", "-level", "4.2", "-g", "60",
               "-c:a", "aac", "-b:a", "160k", "-ar", "44100",
               "-shortest", "-movflags", "+faststart", out_path]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE)
        try:
            for fi in range(self.total_frames):
                if self.cancelled:
                    break
                img = self.render_frame(fi)
                proc.stdin.write(img.tobytes())
                if fi % 15 == 0:
                    report(0.22 + 0.76 * (fi + 1) / self.total_frames,
                           f"영상 인코딩 {fi + 1}/{self.total_frames} 프레임")
            proc.stdin.close()
        except BrokenPipeError:
            pass
        err = proc.stderr.read().decode("utf-8", "ignore")
        rc = proc.wait()
        if self.cancelled:
            raise RuntimeError("rendering cancelled")
        if rc != 0:
            raise RuntimeError(f"ffmpeg 오류 (rc={rc}): {err[-1200:]}")
        report(1.0, "완료")
        try:
            if not wav_path and os.path.exists(wav):
                os.remove(wav)
            os.rmdir(tmpdir)
        except Exception:
            pass
        return {"path": out_path, "duration": round(dur, 2), "frames": self.total_frames,
                "width": W, "height": H, "fps": self.fps,
                "size": os.path.getsize(out_path) if os.path.exists(out_path) else 0}

    # ------------------------------------------------------------ 미리보기 스틸
    def still(self, kind: str = "word_b", idx: int = 0) -> Image.Image:
        """특정 카드의 정지 이미지(미리보기·테스트용)."""
        if self.cache is None:
            self.build_cache()
        if kind == "intro":
            return self.build_intro_frame(int(self.intro_n * 0.62))
        if kind == "outro":
            return self.build_outro_frame(int(self.outro_n * 0.75))
        if kind == "word_a":
            return self.build_word_a(min(idx, len(self.words) - 1))
        if kind == "idiom":
            return self.build_idiom(min(idx, max(0, len(self.idioms) - 1)))
        i = min(idx, len(self.words) - 1)
        img = self.build_word_b(i).copy()
        layer, _ = self.cache["m"][i]
        self.paste_center(img, layer, 540, 712 if self.words[i]["example"] else 1000)
        self.progress_fill(img, (i + 1) / len(self.words), self._accent(i))
        return img


# ---------------------------------------------------------------- CLI
def _demo():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import json
    words = [
        {"word": "ubiquitous", "pos": "형", "meaning": "어디에나 있는, 편재하는",
         "example": "Smartphones have become ubiquitous in modern classrooms.",
         "translation": "스마트폰은 현대 교실 어디에나 존재하게 되었다."},
        {"word": "catalyst", "pos": "명", "meaning": "촉매, 기폭제",
         "example": "The discovery served as a catalyst for rapid industrial innovation.",
         "translation": "그 발견은 급속한 산업 혁신의 촉매 역할을 했다."},
    ]
    idioms = [{"phrase": "in light of", "meaning": "~에 비추어 볼 때",
               "example": "In light of recent findings, the hypothesis needs revision.",
               "translation": "최근 연구 결과에 비추어 볼 때, 그 가설은 수정이 필요하다.", "point": ""}]
    data = json.load(open(sys.argv[1], encoding="utf-8")) if len(sys.argv) > 1 else None
    if data:
        words = data.get("words", words)
        idioms = data.get("idioms", idioms)
    r = ShortsRenderer(words, idioms)
    print(r.render("demo_out.mp4", progress=lambda p, m: print(f"{p*100:5.1f}% {m}", flush=True)))


if __name__ == "__main__":
    _demo()
