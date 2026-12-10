"""Schematic, original GIF illustrations for the GENESIS user manual."""
import math
import os
import sys
from PIL import Image, ImageDraw, ImageFont

OUT = os.path.dirname(os.path.abspath(__file__))
S = 2  # supersampling

BG = (24, 28, 37)
PANEL = (31, 36, 48)
PANEL2 = (40, 46, 60)
LINE = (62, 70, 88)
TEXT = (230, 233, 239)
MUTED = (150, 160, 178)
ACCENT = (70, 196, 180)
ACCENT_DIM = (40, 92, 88)
OK = (96, 200, 120)
WARN = (230, 176, 70)
FAIL = (226, 96, 90)

FONT = "C:/Windows/Fonts/segoeui.ttf"
FONT_B = "C:/Windows/Fonts/segoeuib.ttf"
_fonts = {}


def font(size, bold=False):
    key = (size, bold)
    if key not in _fonts:
        _fonts[key] = ImageFont.truetype(FONT_B if bold else FONT, int(size * S))
    return _fonts[key]


class Canvas:
    def __init__(self, w, h, bg=BG):
        self.w, self.h = w, h
        self.im = Image.new("RGB", (w * S, h * S), bg)
        self.d = ImageDraw.Draw(self.im)

    def rect(self, x, y, w, h, fill=None, outline=None, width=1, r=6):
        self.d.rounded_rectangle([x * S, y * S, (x + w) * S, (y + h) * S], radius=r * S,
                                 fill=fill, outline=outline, width=int(width * S))

    def line(self, pts, fill=LINE, width=1):
        self.d.line([(x * S, y * S) for x, y in pts], fill=fill, width=int(width * S))

    def circle(self, cx, cy, r, fill=None, outline=None, width=1):
        self.d.ellipse([(cx - r) * S, (cy - r) * S, (cx + r) * S, (cy + r) * S], fill=fill,
                       outline=outline, width=int(width * S))

    def arc(self, cx, cy, r, a0, a1, fill, width):
        self.d.arc([(cx - r) * S, (cy - r) * S, (cx + r) * S, (cy + r) * S], a0, a1, fill=fill,
                   width=int(width * S))

    def text(self, x, y, s, size=13, fill=TEXT, bold=False, anchor="la"):
        self.d.text((x * S, y * S), s, font=font(size, bold), fill=fill, anchor=anchor)

    def tw(self, s, size=13, bold=False):
        return self.d.textlength(s, font=font(size, bold)) / S

    def poly(self, pts, fill):
        self.d.polygon([(x * S, y * S) for x, y in pts], fill=fill)

    def frame(self):
        return self.im.resize((self.w, self.h), Image.LANCZOS)


def mix(c1, c2, t):
    t = max(0.0, min(1.0, t))
    return tuple(int(a + (b - a) * t) for a, b in zip(c1, c2))


def ease(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


def button(c, x, y, label, size=12.5, hl=0.0, pressed=False, w=None):
    bw = w or c.tw(label, size) + 22
    fill = mix(PANEL2, ACCENT_DIM, hl)
    if pressed:
        fill = ACCENT
    c.rect(x, y, bw, 28, fill=fill, outline=mix(LINE, ACCENT, hl), width=1 + hl, r=5)
    c.text(x + bw / 2, y + 14, label, size, fill=BG if pressed else TEXT, anchor="mm")
    return bw


def caption_bar(c, text, y=None):
    y = c.h - 34 if y is None else y
    c.rect(0, y, c.w, 34, fill=(18, 21, 28), r=0)
    c.text(c.w / 2, y + 17, text, 13.5, fill=TEXT, anchor="mm")


def save_gif(frames, durations, name):
    # one shared palette for all frames: no flicker
    ks = [round(j * (len(frames) - 1) / 9) for j in range(10)]
    sample = Image.new("RGB", (frames[0].width, frames[0].height * len(ks)))
    for i, k in enumerate(ks):
        sample.paste(frames[k], (0, frames[0].height * i))
    pal = sample.quantize(colors=255, method=Image.FASTOCTREE)
    q = [f.quantize(palette=pal, dither=Image.Dither.NONE) for f in frames]
    path = os.path.join(OUT, name)
    q[0].save(path, save_all=True, append_images=q[1:], duration=durations, loop=0, optimize=True,
              disposal=1)
    print(name, len(frames), "frames", os.path.getsize(path) // 1024, "KB")
    return path


def window_chrome(c, x, y, w, h, title, active_tab):
    c.rect(x, y, w, h, fill=PANEL, outline=LINE, r=10)
    c.rect(x, y, w, 34, fill=(36, 41, 54), r=10)
    c.rect(x, y + 24, w, 10, fill=(36, 41, 54), r=0)
    c.line([(x, y + 34), (x + w, y + 34)], LINE)
    c.text(x + 16, y + 17, title, 13, fill=MUTED, anchor="lm")
    for i in range(3):
        c.circle(x + w - 20 - i * 18, y + 17, 5, fill=LINE)
    tx = x + 16
    for t in ("Status", "Song", "Models"):
        tw = c.tw(t, 13, True) + 28
        on = t == active_tab
        c.rect(tx, y + 44, tw, 28, fill=PANEL2 if on else PANEL, outline=ACCENT if on else LINE,
               width=1, r=5)
        c.text(tx + tw / 2, y + 58, t, 13, fill=TEXT if on else MUTED, bold=on, anchor="mm")
        tx += tw + 6
    c.line([(x + 16, y + 80), (x + w - 16, y + 80)], LINE)


# ---------------------------------------------------------------- GIF A: Status tab install order
def gif_status():
    W, H = 880, 560
    checks = [
        ("Bitwig Studio 6.1.7", "pre"), ("Patchbay", "pre"), ("Framework: Nitro Devices", "pre"),
        ("Device folder in Patchbay", "pre"), ("loopMIDI ports", "pre"),
        ("GENESIS device installed", "install"), ("GENESIS Bridge installed", "install"),
        ("Firewall block rule (58017)", "fw"), ("Anthropic API key", "key"),
    ]
    buttons = ["Install / Update GENESIS", "Set API key", "Open Patchbay", "Open setup guide",
               "Add firewall rule", "Uninstall"]
    # timeline (seconds at 10 fps)
    steps = [  # (button, start frame, caption)
        ("Install / Update GENESIS", 8, "1  Quit Bitwig, then click Install / Update GENESIS"),
        ("UAC", 30, "2  Windows asks to add the firewall rule: click Yes"),
        ("Set API key", 50, "3  Set API key (or run offline)"),
        ("Start AI service", 70, "4  Start AI service"),
    ]
    N = 104
    frames, durs = [], []
    for f in range(N):
        c = Canvas(W, H)
        x0, y0, ww, wh = 20, 16, W - 40, H - 66
        window_chrome(c, x0, y0, ww, wh, "GENESIS", "Status")
        c.text(x0 + 20, y0 + 102, "GENESIS", 20, bold=True, anchor="lm")
        c.text(x0 + 20 + c.tw("GENESIS", 20, True) + 10, y0 + 104, "launcher", 12, fill=MUTED, anchor="lm")
        button(c, x0 + ww - 96, y0 + 88, "Refresh", w=76)
        # checklist table
        ty = y0 + 124
        c.rect(x0 + 20, ty, ww - 40, 28, fill=PANEL2, r=4)
        c.text(x0 + 34, ty + 14, "Status", 12, fill=MUTED, bold=True, anchor="lm")
        c.text(x0 + 120, ty + 14, "Check", 12, fill=MUTED, bold=True, anchor="lm")
        c.text(x0 + 400, ty + 14, "Detail", 12, fill=MUTED, bold=True, anchor="lm")
        for i, (name, kind) in enumerate(checks):
            ry = ty + 30 + i * 24
            if kind == "pre":
                st, col = "OK", OK
            elif kind == "install":
                done = f >= 18 + 4 * (i - 5)
                st, col = ("OK", OK) if done else ("FAIL", FAIL)
            elif kind == "fw":
                st, col = ("OK", OK) if f >= 40 else ("WARN", WARN)
            else:
                st, col = ("OK", OK) if f >= 60 else ("INFO", MUTED)
            flash = 0
            changed_at = {"install": 18 + 4 * (i - 5), "fw": 40, "key": 60}.get(kind)
            if changed_at is not None and 0 <= f - changed_at < 8:
                flash = 1 - (f - changed_at) / 8
            if flash:
                c.rect(x0 + 20, ry, ww - 40, 22, fill=mix(PANEL, ACCENT_DIM, flash), r=3)
            c.circle(x0 + 38, ry + 11, 4, fill=col)
            c.text(x0 + 48, ry + 11, st, 12, fill=col, bold=True, anchor="lm")
            c.text(x0 + 120, ry + 11, name, 12.5, anchor="lm")
            detail = {"OK": "ok", "FAIL": "not installed", "WARN": "not set", "INFO": "missing"}[st]
            c.text(x0 + 400, ry + 11, detail, 12, fill=MUTED, anchor="lm")
        # model row
        my = ty + 30 + len(checks) * 24 + 10
        c.text(x0 + 20, my + 14, "Model:", 12.5, anchor="lm")
        c.rect(x0 + 72, my, 230, 28, fill=PANEL2, outline=LINE, r=4)
        c.text(x0 + 84, my + 14, "Opus 5.5 (default)", 12.5, anchor="lm")
        c.poly([(x0 + 284, my + 11), (x0 + 294, my + 11), (x0 + 289, my + 17)], MUTED)
        c.text(x0 + 314, my + 14, "(applies to the next generation)", 12, fill=MUTED, anchor="lm")
        # buttons row
        by = my + 40
        bx = x0 + 20
        active = None
        for name, start, _ in steps:
            if start <= f < start + 14:
                active = (name, (f - start) / 14)
        for b in buttons:
            hl, pr = 0.0, False
            if active and active[0] == b:
                hl = 1.0
                pr = 0.25 < active[1] < 0.45
            bw = button(c, bx, by, b, 12, hl=hl, pressed=pr)
            bx += bw + 6
        svc_on = f >= 78
        hl, pr = 0.0, False
        if active and active[0] == "Start AI service":
            hl, pr = 1.0, 0.25 < active[1] < 0.45
        label = "Stop AI service" if svc_on else "Start AI service"
        sbw = c.tw("Start AI service", 12) + 22
        button(c, x0 + ww - 20 - sbw, by, label, 12, hl=hl, pressed=pr, w=sbw)
        sy = by + 44
        svc = "Service: running on 127.0.0.1:PORT" if svc_on else "Service: stopped"
        c.circle(x0 + 26, sy + 1, 4, fill=OK if svc_on else MUTED)
        c.text(x0 + 36, sy + 1, svc, 12.5, fill=TEXT if svc_on else MUTED, anchor="lm")
        # UAC prompt overlay (generic)
        if 30 <= f < 46:
            t = ease((f - 30) / 4) if f < 42 else ease((46 - f) / 4)
            ox, oy, ow, oh = W / 2 - 170, 210, 340, 120
            ov = Image.new("RGB", c.im.size, (10, 12, 16))
            c.im.paste(Image.blend(c.im, ov, 0.45 * t))
            c.d = ImageDraw.Draw(c.im)
            c.rect(ox, oy, ow, oh, fill=mix(PANEL, (48, 54, 70), t), outline=mix(PANEL, ACCENT, t), width=1.5, r=8)
            c.text(ox + 18, oy + 26, "Windows (UAC) prompt", 14, fill=mix(PANEL, TEXT, t), bold=True, anchor="lm")
            c.text(ox + 18, oy + 52, "Add the rule GENESIS - block inbound TCP 58017?", 12,
                   fill=mix(PANEL, MUTED, t), anchor="lm")
            pr = 36 <= f < 39
            c.rect(ox + ow - 168, oy + 78, 70, 28, fill=ACCENT if pr else mix(PANEL, ACCENT_DIM, t),
                   outline=mix(PANEL, ACCENT, t), r=5)
            c.text(ox + ow - 133, oy + 92, "Yes", 12.5, fill=BG if pr else mix(PANEL, TEXT, t), anchor="mm")
            c.rect(ox + ow - 90, oy + 78, 70, 28, fill=mix(PANEL, PANEL2, t), outline=mix(PANEL, LINE, t), r=5)
            c.text(ox + ow - 55, oy + 92, "No", 12.5, fill=mix(PANEL, MUTED, t), anchor="mm")
        cap = "Work down the checklist: each line turns green"
        for _, start, text in steps:
            if f >= start:
                cap = text
        if f >= 88:
            cap = "All green: GENESIS is installed and the AI service runs"
        caption_bar(c, cap)
        frames.append(c.frame())
        durs.append(1800 if f == N - 1 else 100)
    return save_gif(frames, durs, "01-genesis-exe-install-order.gif")


# ---------------------------------------------------------------- GIF B: Song tab flow
def gif_song():
    W, H = 880, 580
    rows = [("Key", 0.9, True), ("Scale", 0.85, True), ("Phrase length", 0.8, True),
            ("Density", 0.75, True), ("Grid", 0.7, True), ("Bass activity", 0.65, True),
            ("Pad activity", 0.35, False), ("Counter activity", 0.6, True), ("Genre", 0.3, False)]
    N = 100
    frames, durs = [], []
    for f in range(N):
        c = Canvas(W, H)
        x0, y0, ww, wh = 20, 16, W - 40, H - 66
        window_chrome(c, x0, y0, ww, wh, "GENESIS", "Song")
        ry = y0 + 94
        b1 = 6 <= f < 12
        bw = button(c, x0 + 20, ry, "Choose song...", 12.5, hl=1.0 if b1 else 0, pressed=8 <= f < 10)
        picked = f >= 12
        c.text(x0 + 32 + bw, ry + 14, "reference-track.wav" if picked else "no file chosen", 12.5,
               fill=TEXT if picked else MUTED, anchor="lm")
        # options
        oy = ry + 40
        for i, lab in enumerate(("Whole song (default: a 150 s section, faster)", "Detect notes (slower, better key)")):
            ox = x0 + 20 + i * 330
            c.rect(ox, oy + 4, 14, 14, fill=PANEL2, outline=LINE, r=3)
            c.text(ox + 22, oy + 11, lab, 12, fill=MUTED, anchor="lm")
        # row2
        r2 = oy + 32
        an_hl = 1.0 if 16 <= f < 22 else 0
        aw = button(c, x0 + 20, r2, "Analyze", 12.5, hl=an_hl, pressed=18 <= f < 20)
        cw = button(c, x0 + 26 + aw, r2, "Cancel", 12.5)
        px = x0 + 36 + aw + cw
        prog = ease((f - 20) / 26) if f >= 20 else 0
        c.rect(px, r2 + 9, 220, 10, fill=PANEL2, outline=LINE, r=5)
        if prog > 0:
            c.rect(px, r2 + 9, max(10, 220 * prog), 10, fill=ACCENT, r=5)
        sx = px + 236
        c.text(sx, r2 + 14, "Device slot:", 12.5, anchor="lm")
        c.rect(sx + 78, r2, 44, 28, fill=PANEL2, outline=LINE, r=4)
        c.text(sx + 90, r2 + 14, "1", 12.5, anchor="lm")
        ap_hl = 1.0 if 70 <= f < 78 else 0
        apw = c.tw("Apply ticked to GENESIS", 12.5) + 22
        button(c, x0 + ww - 20 - apw, r2, "Apply ticked to GENESIS", 12.5, hl=ap_hl, pressed=72 <= f < 75, w=apw)
        # status line
        st = ""
        if 20 <= f < 46:
            st = "Analyzing..."
        elif f >= 46:
            st = "Done. Check the ticked rows, then apply them to the device."
        c.text(x0 + 20, r2 + 44, st, 12.5, fill=MUTED, anchor="lm")
        # table
        tyy = r2 + 62
        c.text(x0 + 20, tyy, "Settings (double-click a row to tick or untick it):", 12, fill=MUTED, anchor="lm")
        th = tyy + 12
        c.rect(x0 + 20, th, ww - 40, 26, fill=PANEL2, r=4)
        cols = [(x0 + 34, "Apply"), (x0 + 110, "Setting"), (x0 + 270, "Found"), (x0 + 470, "Confidence")]
        for cx, lab in cols:
            c.text(cx, th + 13, lab, 12, fill=MUTED, bold=True, anchor="lm")
        for i, (name, conf, ticked) in enumerate(rows):
            yy = th + 28 + i * 23
            appear = ease((f - 46 - i * 1.5) / 4)
            if appear <= 0:
                continue
            if name == "Pad activity" and f >= 58:
                ticked = True
            if name == "Pad activity" and 56 <= f < 64:
                c.rect(x0 + 20, yy, ww - 40, 21, fill=mix(PANEL, ACCENT_DIM, appear), r=3)
            col = mix(PANEL, TEXT, appear)
            c.rect(x0 + 40, yy + 4, 13, 13, fill=mix(PANEL, ACCENT, appear) if ticked else PANEL2,
                   outline=mix(PANEL, LINE, appear), r=3)
            if ticked:
                c.line([(x0 + 43, yy + 11), (x0 + 46, yy + 14), (x0 + 51, yy + 7)], BG, 2)
            c.text(x0 + 110, yy + 10, name, 12.5, fill=col, anchor="lm")
            c.rect(x0 + 270, yy + 6, 120, 9, fill=mix(PANEL, PANEL2, appear), r=4)
            c.rect(x0 + 470, yy + 6, 120, 9, fill=mix(PANEL, PANEL2, appear), r=4)
            c.rect(x0 + 470, yy + 6, 120 * conf * appear, 9,
                   fill=mix(PANEL, ACCENT if conf >= 0.5 else WARN, appear), r=4)
        steps = [(0, "1  Choose song... and pick a wav, mp3, flac, ogg or aiff file"),
                 (16, "2  Analyze: the audio is read on this PC, never uploaded"),
                 (46, "3  Check the table: low-confidence rows and Genre start unticked"),
                 (56, "    Double-click a row to tick or untick it"),
                 (68, "4  Apply ticked to GENESIS (the AI service must be running)"),
                 (80, "5  Press NEW COMP on the device to generate in that style")]
        cap = ""
        for s0, t in steps:
            if f >= s0:
                cap = t
        caption_bar(c, cap.strip())
        frames.append(c.frame())
        durs.append(2600 if f == N - 1 else 100)
    return save_gif(frames, durs, "02-song-tab-analyze-apply.gif")


# ---------------------------------------------------------------- GIF C: device panel + reveal timeline
def knob(c, cx, cy, r, val, label, hl=0.0):
    c.circle(cx, cy, r, fill=PANEL2, outline=LINE)
    c.arc(cx, cy, r + 4, 135, 405, LINE, 3)
    c.arc(cx, cy, r + 4, 135, 135 + 270 * val, mix(MUTED, ACCENT, 0.6 + 0.4 * hl), 3)
    a = math.radians(135 + 270 * val)
    c.line([(cx, cy), (cx + math.cos(a) * (r - 4), cy + math.sin(a) * (r - 4))], TEXT, 2)
    c.text(cx, cy + r + 16, label, 11.5, fill=MUTED, anchor="mm")


def gif_device():
    W, H = 880, 600
    knobs = [("Density", 0.44), ("Rotation", 0.0), ("Bass", 0.65), ("Pad", 0.35), ("Counter", 0.25),
             ("Variation", 0.5)]
    btns = ["AI RHYTHM", "NEW MELODY", "NEW COMP", "REVERT"]
    setup = ["Steps", "Division", "Genre", "Key", "Scale", "Phrase Bars", "Pad Voices", "Melody Latency",
             "Pad Latency", "Bass Latency", "Counter Latency"]
    lanes = ["Melody", "Pad", "Bass", "Counter"]
    bars = list(range(6, 15))  # bars 6..14 shown
    # playhead in bars (float): from 6.0 to 14.9 over frames
    N = 120
    press_bar = 7.4
    frames, durs = [], []
    pattern = [1, 0, 0, 1, 0, 1, 0, 0, 1, 0, 1, 0, 0, 1, 0, 0]
    for f in range(N):
        pos = 6.0 + 8.95 * f / (N - 12) if f < N - 12 else 14.95
        c = Canvas(W, H)
        # panel
        px, py, pw, ph = 20, 16, W - 40, 300
        c.rect(px, py, pw, ph, fill=PANEL, outline=LINE, r=10)
        c.text(px + 18, py + 24, "GENESIS", 18, bold=True, anchor="lm")
        c.text(px + 130, py + 25, "CH1 MELODY   CH2 PAD   CH3 BASS   CH4 COUNTER   CH16 STATUS", 11,
               fill=MUTED, anchor="lm")
        # status / step strip
        sx, sy, sw, sh = px + 18, py + 46, 560, 52
        c.rect(sx, sy, sw, sh, fill=(22, 26, 34), outline=LINE, r=6)
        step = int((pos % 1) * 16)
        for i in range(16):
            cx = sx + 16 + i * 28
            on = pattern[i]
            cur = i == step
            fillc = ACCENT if (on and cur) else (mix(PANEL2, ACCENT, 0.35) if on else PANEL2)
            c.rect(cx, sy + 12, 20, 20, fill=fillc, outline=TEXT if cur else LINE, r=4)
        pressed_on = pos >= press_bar
        landed = pos >= 12.0
        status = "READY"
        if pressed_on and not landed:
            status = "WORKING"
        scol = ACCENT if status == "WORKING" else OK
        c.text(sx + sw - 14, sy + 44, status, 11, fill=scol, bold=True, anchor="rm")
        # knobs row
        ky = py + 140
        for i, (lab, v) in enumerate(knobs):
            knob(c, px + 50 + i * 88, ky, 20, v, lab)
        # buttons row
        by = py + 196
        for i, b in enumerate(btns):
            bx = px + 18 + i * 140
            hl = 1.0 if (b == "NEW COMP" and press_bar <= pos < press_bar + 0.35) else 0
            pr = b == "NEW COMP" and press_bar <= pos < press_bar + 0.15
            button(c, bx, by, b, 12, hl=hl, pressed=pr, w=104)
            c.circle(bx + 118, by + 14, 8, fill=PANEL2, outline=LINE)
        c.text(px + 18, by + 50, "REQUESTS REVEAL AT PHRASE BOUNDARIES; REVERT AT NEXT BAR", 10.5, fill=MUTED,
               anchor="lm")
        # setup column
        cx0 = px + 600
        c.line([(cx0 - 14, py + 46), (cx0 - 14, py + ph - 14)], LINE)
        for i, s in enumerate(setup):
            yy = py + 52 + i * 21
            c.text(cx0, yy, s.upper(), 10, fill=MUTED, anchor="lm")
            c.rect(cx0 + 128, yy - 8, 92, 16, fill=PANEL2, outline=LINE, r=3)
        # timeline
        tx, ty, tw_, th = 110, 340, W - 140, 150
        c.text(20, ty - 4, "4-bar phrase", 12, fill=MUTED, anchor="lm")
        bw = tw_ / len(bars)
        for i, b in enumerate(bars):
            x = tx + i * bw
            c.text(x + bw / 2, ty + 2, f"bar {b}", 11, fill=MUTED, anchor="mm")
        for li, lane in enumerate(lanes):
            y = ty + 18 + li * 30
            c.text(20, y + 12, lane, 12.5, anchor="lm")
            for i, b in enumerate(bars):
                x = tx + i * bw
                if b + 1 > pos:
                    fill = PANEL
                    vis = max(0.0, min(1.0, pos - b))
                else:
                    vis = 1.0
                new = landed and b >= 12
                col = ACCENT if new else (88, 98, 120)
                c.rect(x + 2, y + 2, bw - 4, 22, fill=PANEL, outline=LINE, r=3)
                if vis > 0:
                    c.rect(x + 2, y + 2, max(3, (bw - 4) * vis), 22, fill=col, r=3)
        # phrase boundaries
        for b in (8, 12):
            x = tx + (b - bars[0]) * bw
            c.line([(x, ty + 12), (x, ty + 18 + 4 * 30)], WARN if b == 12 else MUTED, 2 if b == 12 else 1)
        # playhead
        phx = tx + (pos - bars[0]) * bw
        c.line([(phx, ty + 10), (phx, ty + 18 + 4 * 30)], TEXT, 2)
        # press marker
        if pos >= press_bar:
            mx = tx + (press_bar - bars[0]) * bw
            c.poly([(mx - 6, ty + 140), (mx + 6, ty + 140), (mx, ty + 132)], ACCENT)
            c.text(mx, ty + 152, "press", 11, fill=ACCENT, anchor="mm")
        lgy = ty + 186
        lx = tx
        for col, lab in (((88, 98, 120), "playing bank"), (ACCENT, "new bank")):
            c.rect(lx, lgy - 7, 22, 14, fill=col, r=3)
            c.text(lx + 30, lgy, lab, 11.5, fill=MUTED, anchor="lm")
            lx += 40 + c.tw(lab, 11.5) + 20
        c.line([(lx + 10, lgy - 9), (lx + 10, lgy + 9)], WARN, 2)
        c.text(lx + 20, lgy, "phrase boundary where the change lands", 11.5, fill=MUTED, anchor="lm")
        cap = "Old material keeps playing while the AI works, unheard"
        if pos < press_bar:
            cap = "Press NEW COMP anywhere in bar 7"
        elif pos < 8:
            cap = "Press NEW COMP anywhere in bar 7: the job starts at bar 8"
        elif pos < 12:
            cap = "Bars 8 to 11 keep playing the old material (status WORKING)"
        else:
            cap = "All four parts switch together at bar 12, the next phrase boundary"
        caption_bar(c, cap)
        frames.append(c.frame())
        durs.append(2000 if f == N - 1 else 100)
    return save_gif(frames, durs, "03-device-press-and-reveal.gif")


# ---------------------------------------------------------------- GIF D: how the parts connect
def box(c, x, y, w, h, title, sub, hl=0.0):
    c.rect(x, y, w, h, fill=mix(PANEL, ACCENT_DIM, hl * 0.6), outline=mix(LINE, ACCENT, hl), width=1 + hl, r=8)
    c.text(x + w / 2, y + h / 2 - (8 if sub else 0), title, 14, bold=True, anchor="mm")
    if sub:
        c.text(x + w / 2, y + h / 2 + 12, sub, 11.5, fill=MUTED, anchor="mm")


def gif_flow():
    W, H = 880, 470
    N = 110
    frames, durs = [], []
    # positions
    exe = (40, 60, 180, 64)
    svc = (40, 230, 180, 64)
    bitwig = (290, 30, 300, 300)
    bridge = (320, 230, 200, 64)
    dev = (320, 80, 200, 64)
    synth = (640, 80, 210, 210)
    other = (40, 372, 180, 46)

    def mid_r(b):
        return (b[0] + b[2], b[1] + b[3] / 2)

    def mid_l(b):
        return (b[0], b[1] + b[3] / 2)

    path_req = [(dev[0] + 60, dev[1] + dev[3]), (dev[0] + 60, bridge[1]),
                (bridge[0] + 60, bridge[1] + 20), (bridge[0], bridge[1] + 20), (svc[0] + svc[2], svc[1] + 20)]
    segs = [
        ("press", [(dev[0] + 60, dev[1] + dev[3]), (dev[0] + 60, bridge[1])], 10, 20),
        ("press", [(bridge[0], bridge[1] + 22), (svc[0] + svc[2], svc[1] + 22)], 20, 32),
        ("bank", [(svc[0] + svc[2], svc[1] + 44), (bridge[0], bridge[1] + 44)], 48, 60),
        ("bank", [(dev[0] + 140, bridge[1]), (dev[0] + 140, dev[1] + dev[3])], 60, 72),
    ]
    for f in range(N):
        c = Canvas(W, H)
        c.rect(*bitwig, fill=(27, 31, 41), outline=LINE, r=12)
        c.text(bitwig[0] + 16, bitwig[1] + 18, "Bitwig Studio 6.1.7 (started through Patchbay)", 12, fill=MUTED,
               anchor="lm")
        hl_dev = 1.0 if (8 <= f < 14 or 72 <= f < 84) else 0
        hl_br = 1.0 if (18 <= f < 22 or 58 <= f < 62) else 0
        hl_svc = 1.0 if 32 <= f < 48 else 0
        hl_syn = 1.0 if f >= 84 else 0
        box(c, *exe, "GENESIS.exe", "starts the service")
        box(c, *svc, "AI service", "127.0.0.1 only", hl_svc)
        box(c, *bridge, "GENESIS Bridge", "controller, TCP 58017", hl_br)
        box(c, *dev, "GENESIS device", "Note FX on the track", hl_dev)
        # synth lanes
        c.rect(*synth, fill=PANEL, outline=mix(LINE, ACCENT, hl_syn), width=1 + hl_syn, r=8)
        c.text(synth[0] + synth[2] / 2, synth[1] + 22, "Your synths", 14, bold=True, anchor="mm")
        for i, (lane, ch) in enumerate((("Melody", 1), ("Pad", 2), ("Bass", 3), ("Counter", 4))):
            yy = synth[1] + 48 + i * 38
            lit = f >= 84 and ((f - 84 + i * 3) // 4) % 3 != 2
            c.rect(synth[0] + 16, yy, synth[2] - 32, 28, fill=mix(PANEL2, ACCENT_DIM, 1 if lit else 0),
                   outline=LINE, r=5)
            c.text(synth[0] + 28, yy + 14, lane, 12.5, anchor="lm")
            c.text(synth[0] + synth[2] - 28, yy + 14, f"ch {ch}", 12, fill=MUTED, anchor="rm")
        # static connectors
        c.line([(exe[0] + 90, exe[1] + exe[3]), (exe[0] + 90, svc[1])], LINE, 1.5)
        c.poly([(exe[0] + 85, svc[1] - 8), (exe[0] + 95, svc[1] - 8), (exe[0] + 90, svc[1])], LINE)
        for name, pts, f0, f1 in segs:
            c.line(pts, LINE, 1.5)
            (xa, ya), (xb, yb) = pts
            if xa == xb:
                d = 1 if yb > ya else -1
                c.poly([(xb - 5, yb - 8 * d), (xb + 5, yb - 8 * d), (xb, yb)], LINE)
            else:
                d = 1 if xb > xa else -1
                c.poly([(xb - 8 * d, yb - 5), (xb - 8 * d, yb + 5), (xb, yb)], LINE)
        # device -> synths
        c.line([(dev[0] + dev[2], dev[1] + 32), (synth[0], dev[1] + 32)], LINE, 1.5)
        c.poly([(synth[0] - 8, dev[1] + 27), (synth[0] - 8, dev[1] + 37), (synth[0], dev[1] + 32)], LINE)
        c.text((dev[0] + dev[2] + synth[0]) / 2, dev[1] + 20, "ch 1-4", 11, fill=MUTED, anchor="mm")
        # labels on links
        c.text((svc[0] + svc[2] + bridge[0]) / 2, svc[1] + 10, "press", 11, fill=MUTED, anchor="mm")
        c.text((svc[0] + svc[2] + bridge[0]) / 2, svc[1] + 58, "new bank", 11, fill=MUTED, anchor="mm")
        c.text(dev[0] + 150, (dev[1] + dev[3] + bridge[1]) / 2, "Bridge - GENESIS 1", 11, fill=MUTED, anchor="lm")
        # firewall
        oth = other
        c.rect(*oth, fill=PANEL, outline=LINE, r=8)
        c.text(oth[0] + oth[2] / 2, oth[1] + oth[3] / 2, "Other computers", 12.5, fill=MUTED, anchor="mm")
        fx = bridge[0] - 5
        c.line([(oth[0] + oth[2], oth[1] + 23), (fx, oth[1] + 23)], FAIL, 1.5)
        c.line([(bridge[0] + 100, bridge[1] + bridge[3]), (bridge[0] + 100, oth[1] + 4)], LINE, 1.5)
        c.rect(fx, oth[1] + 4, 210, 38, fill=PANEL, outline=FAIL, r=6)
        c.text(fx + 105, oth[1] + 23, "Firewall: block inbound TCP 58017", 11.5, fill=FAIL, anchor="mm")
        c.line([(oth[0] + oth[2] + 30, oth[1] + 15), (oth[0] + oth[2] + 46, oth[1] + 31)], FAIL, 2)
        c.line([(oth[0] + oth[2] + 46, oth[1] + 15), (oth[0] + oth[2] + 30, oth[1] + 31)], FAIL, 2)
        # moving packets
        for name, pts, f0, f1 in segs:
            if f0 <= f < f1:
                t = ease((f - f0) / (f1 - f0))
                (xa, ya), (xb, yb) = pts
                x, y = xa + (xb - xa) * t, ya + (yb - ya) * t
                col = TEXT if name == "press" else ACCENT
                c.circle(x, y, 7, fill=col)
        # thinking dots in service
        if 32 <= f < 48:
            for i in range(3):
                on = ((f - 32) // 3) % 3 == i
                c.circle(svc[0] + 76 + i * 14, svc[1] + svc[3] + 14, 3.5, fill=ACCENT if on else LINE)
        cap = "A button press on the device goes through the bridge to the AI service"
        if f >= 32:
            cap = "The AI service writes a new bank in the background, on this PC's 127.0.0.1"
        if f >= 48:
            cap = "The bridge delivers the bank to the device's track input"
        if f >= 72:
            cap = "At the next phrase boundary all four parts play the new bank"
        caption_bar(c, cap)
        frames.append(c.frame())
        durs.append(2000 if f == N - 1 else 100)
    return save_gif(frames, durs, "04-how-the-parts-connect.gif")


if __name__ == "__main__":
    which = sys.argv[1:] or ["a", "b", "c", "d"]
    if "a" in which:
        gif_status()
    if "b" in which:
        gif_song()
    if "c" in which:
        gif_device()
    if "d" in which:
        gif_flow()
