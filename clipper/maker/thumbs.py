"""YouTube thumbnails from the best moments of a montage.
  make(title, clips, out_dir, count=3) -> [thumbnail_1.jpg, ...], best first (1280x720, under 2 MB each)
  python -m clipper.maker.thumbs --title "82 92" --out DIR --clips a.mp4 b.mp4
Only real game frames are used: they are cropped, cleaned of HUD, enlarged, graded and titled. Nothing is invented."""
import argparse, glob, os, shutil, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor
import cv2, numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from . import ESRGAN as ESR, QUIET as LOW, imread, imwrite, wide

W, H = 1280, 720                                               # also the coordinates used for every HUD position below
FONTS = ["impact.ttf", "ariblk.ttf", "seguibl.ttf", "segoeuib.ttf", "arialbd.ttf", "malgunbd.ttf", "msyhbd.ttc", "YuGothB.ttc"]
ACCENTS = {"gold": (255, 200, 20), "cyan": (25, 228, 255), "pink": (255, 60, 140), "orange": (255, 125, 20), "lime": (165, 255, 40)}
MULTI = {3: "TRIPLE KILL", 4: "QUAD KILL", 5: "PENTA KILL", 6: "HEXA KILL"}
CHAIN = 4.5                                                    # seconds between kills that Overwatch still counts as one streak
# HUD that never moves: x0, y0, x1, y1 (score bar, kill feed, voice names and chat, notification popup, kill banner, health, abilities)
HUD = [(450, 0, 830, 118), (890, 0, 1280, 172), (0, 262, 318, 455), (0, 0, 230, 125), (500, 488, 790, 600), (0, 585, 330, 720), (585, 600, 695, 720), (930, 590, 1280, 720)]
LAYOUTS = {                                                    # where the kill sits (share of the picture), crop height, title box, alignment
    "left":   dict(at=(.70, .66), h=374, box=(54, 56, 640, 610), align="l"),
    "bottom": dict(at=(.50, .37), h=420, box=(60, 412, 1220, 662), align="c"),
    "right":  dict(at=(.30, .66), h=374, box=(640, 56, 1226, 610), align="r")}

# ---------- choosing frames ----------
def measure(im, prev):
    """How good one 640x360 picture is. The kill is at the crosshair, so the middle counts most."""
    c = im[70:250, 170:470]; hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV); h, s, v = [x.astype(np.float32) for x in cv2.split(hsv)]
    g = cv2.cvtColor(c, cv2.COLOR_BGR2GRAY); lap = np.abs(cv2.Laplacian(g, cv2.CV_32F))
    big = cv2.cvtColor(im[60:300], cv2.COLOR_BGR2HSV); tiles = cv2.resize(lap, (10, 6), interpolation=cv2.INTER_AREA)
    yy, xx = np.mgrid[70:250, 170:470]; r = np.hypot(xx - 320, yy - 180); near = np.exp(-(r / 62) ** 2); near /= near.sum()
    red = ((h < 8) | (h > 170)) & (s > 150) & (v > 130)
    b, gg, rr = [x.astype(np.float32) for x in cv2.split(c)]; rg, yb = rr - gg, (rr + gg) / 2 - b
    return dict(sharp=float(np.sort(tiles.ravel())[-24:].mean()), detail=float((tiles > 5).mean()), mid=float((lap * near).sum()),
                colour=float(np.hypot(rg.std(), yb.std()) + .3 * np.hypot(rg.mean(), yb.mean())), light=float(g.mean()), scene=float(im[50:250, 100:540].mean()), contrast=float(g.std()),
                white=float(((v > 238) & (s < 60)).mean()), smoke=float(((s < 45) & (v > 120) & (cv2.blur(lap, (9, 9)) < 2.5)).mean()), redness=float(red.mean()),
                fire=float((near * (((h < 32) | ((h > 80) & (h < 165))) & (s > 120) & (v > 205))).sum()),
                enemy=float((red & (r > 20) & (r < 85)).mean() * 100), skull=float(red[93:127, 133:167].mean()),
                board=min(float(((big[..., 0] > 85) & (big[..., 0] < 96) & (big[..., 1] > 170) & (big[..., 2] > 70) & (big[..., 2] < 170)).mean()), float(((big[..., 0] > 165) & (big[..., 1] > 150) & (big[..., 2] > 60) & (big[..., 2] < 150)).mean())),
                move=float(cv2.absdiff(im, prev)[40:290].mean()) if prev is not None else 0.)

def scan(j, d):
    """Look at every frame around each kill of one clip; returns the candidates, the best of each kill with its full picture."""
    out, full = [], {}
    try:
        cap = cv2.VideoCapture(d["path"], cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 3])
        if not cap.isOpened(): raise IOError("cannot open")
        fps = d.get("fps") or 30; n = int(d.get("n") or cap.get(7)); want = {}; st = max(1, round(fps / 30))
        for k, (f, hs, ok) in enumerate(d.get("kills") or []):
            for o in range(-6, 9):                             # 0.2 s before to 0.3 s after
                i = int(f) + o * st
                if 0 <= i < n: want.setdefault(i, (k, o, hs, ok))
        if not want:                                           # no known kill: a spread over the clip
            for i in np.linspace(n * .15, max(0, n - 5), 20).astype(int): want[int(i)] = (-1, 0, False, False)
        prev, pos = None, 0; need = sorted(set(want) | {i - 1 for i in want if i})
        for i in need:
            if i - pos > 3 * fps:                              # long wait: jump there (lands on the exact frame)
                cap.set(cv2.CAP_PROP_POS_FRAMES, i); pos = i
            while pos <= i and cap.grab(): pos += 1
            if pos <= i: break
            ok, big = cap.retrieve()
            if not ok or big is None: continue
            big = wide(big)
            im = cv2.resize(big, (640, 360), interpolation=cv2.INTER_AREA)
            if i in want:
                k, o, hs, ex = want[i]; c = dict(measure(im, prev), clip=j, frame=i, kill=k, off=o, hs=hs, exact=ex, small=im); c["rate"] = rate(c, d); out.append(c)
                best = full.setdefault(k, []); best.append((c["rate"], i, big)); best.sort(key=lambda x: -x[0]); del best[2 if k >= 0 else 4:]
            prev = im
        cap.release()
    except Exception as e: print(f"thumbs: skipped {d.get('path')}: {e}", file=sys.stderr)
    keep = {i: im for b in full.values() for _, i, im in b}
    return [dict(c, full=keep[c["frame"]]) for c in out if c["frame"] in keep]

def rate(c, d):
    up = lambda x, a, b: float(np.clip((x - a) / (b - a), 0, 1))
    s = 1.3 * up(c["sharp"], 6, 26) + .7 * up(c["detail"], .3, .95) + .8 * up(c["mid"], 4, 22) + .8 * up(c["colour"], 22, 80) + .4 * up(c["contrast"], 25, 65)
    s += 1.3 * up(c["fire"], .02, .35) + .3 * up(c["enemy"], .2, 3)
    s += .5 * up(c["skull"], .12, .5) if c["kill"] >= 0 else -1.2
    s -= 2 * up(c["white"], .05, .22) + 1.5 * up(c["smoke"], .12, .4) + 2 * up(c["redness"], .16, .4) + 1.6 * up(80 - c["light"], 0, 50) + .8 * up(c["light"], 165, 215) + 1.2 * up(90 - c["scene"], 0, 45)
    s -= .5 * up(c["move"], 22, 50) + 9 * (c["board"] > .08)         # never the scoreboard: it is a wall of names
    s -= .13 * (max(0, -4 - c["off"]) + max(0, c["off"] - 5))      # long before or after the kill the enemy is often out of the picture
    return s + .35 * bool(c["hs"]) + .15 * bool(c["exact"]) + .7 * min(1, float(d.get("score") or 0) / 6)

def look(im):
    h = cv2.calcHist([cv2.cvtColor(im, cv2.COLOR_BGR2HSV)], [0, 1], None, [12, 4], [0, 180, 0, 256]); h = np.sqrt(h / h.sum()).ravel()
    return h, cv2.resize(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY), (16, 9), interpolation=cv2.INTER_AREA).astype(np.float32).ravel()

def alike(a, b):
    c = float(np.corrcoef(a["look"][1], b["look"][1])[0, 1]); return .5 * float(a["look"][0] @ b["look"][0]) + .5 * max(0, c if c == c else 0)

def choose(cands, count):
    """Best frame first, then the best ones that look different from those already taken."""
    for c in cands: c["look"] = look(c["small"])
    picked, left = [], list(cands)
    while left and len(picked) < count:
        def worth(c):
            p = 0
            for q in picked:
                same = c["clip"] == q["clip"]
                p += (2.5 if same and c["kill"] == q["kill"] else .9 if same else 0) + 1.6 * max(0, alike(c, q) - .45)
            return c["rate"] - p
        b = max(left, key=worth); picked.append(b); left = [c for c in left if c["clip"] != b["clip"] or abs(c["frame"] - b["frame"]) > 5]
    return picked

def streak(d, k):
    """Number of kills in the unbroken streak that kill k belongs to."""
    f = [x[0] / (d.get("fps") or 30) for x in d.get("kills") or []]
    if not 0 <= k < len(f): return 0
    a = b = k
    while a > 0 and f[a] - f[a - 1] <= CHAIN: a -= 1
    while b < len(f) - 1 and f[b + 1] - f[b] <= CHAIN: b += 1
    return b - a + 1

# ---------- picture ----------
def clean(im):
    """Hide names: blur the fixed HUD areas away and paint over floating name plates from the pixels around them."""
    h, w = im.shape[:2]; k = w / W; b, g, r = [x.astype(np.int16) for x in cv2.split(im)]; hide = np.zeros((h, w), np.uint8)
    enemy = r - np.maximum(g, b) - 2 * np.maximum(0, g - b)       # name red leans to pink; fire leans to orange and stays
    size = 2 * int(3 * k) + 1; hat = cv2.getStructuringElement(cv2.MORPH_RECT, (size, size))
    inks = [(enemy, 17, .15, 36), (enemy, 32, .13, 36), (enemy, 50, .13, 36), (np.minimum(g, b) - r, 30, .19, 0), (g - np.maximum(r, b), 30, .19, 0), (np.minimum(np.minimum(r, g), b), 70, .24, 15)]   # enemy, ally, marked and white lettering
    yy, xx = np.mgrid[:h, :w]; mid = np.hypot(xx - w / 2, yy - h / 2) / k; shown = (enemy[mid < 26] > 60).mean() > .3
    for ink, level, many, skull in inks:                        # letters: thin strokes of one ink, many of them side by side in a short flat row with nothing below
        t = (cv2.morphologyEx(np.clip(ink, 0, 255).astype(np.uint8), cv2.MORPH_TOPHAT, hat) > level).astype(np.float32); t[mid < (skull if shown else 0)] = 0
        e = np.zeros((h, w), np.float32); e[:, 1:] = np.abs(np.diff(t, axis=1)); ww, wh = int(34 * k), int(6 * k)
        busy = cv2.blur(e, (ww, wh)) > many / k; below = cv2.warpAffine(cv2.blur(t, (ww, max(1, int(2 * k)))), np.float32([[1, 0, 0], [0, 1, -8 * k]]), (w, h))
        busy = (busy & (below < (.4 if skull == 36 else .12))).astype(np.uint8); _, lab, st, _ = cv2.connectedComponentsWithStats(busy)
        flat = st[:, 3] <= 9 * k; flat[0] = False              # a name is one line; body outlines and explosions are taller
        row = cv2.dilate(flat[lab].astype(np.uint8), np.ones((int(5 * k), int(40 * k)), np.uint8))
        hide |= cv2.dilate(((t > 0) & (row > 0)).astype(np.uint8) * 255, np.ones((int(4 * k) | 1, int(5 * k) | 1), np.uint8))
    t = cv2.morphologyEx((cv2.morphologyEx(np.clip(g - np.maximum(r, b), 0, 255).astype(np.uint8), cv2.MORPH_TOPHAT, hat) > 30).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, int(5 * k)), np.uint8))
    for x, y, bw, bh, a in cv2.connectedComponentsWithStats(t)[2][1:]:      # short green names of marked players
        if 13 * k <= bw <= 90 * k and 4 * k <= bh <= 11 * k and bw > 1.7 * bh and a > .6 * bw * bh: hide[max(0, y - 2):y + bh + 2, max(0, x - 3):x + bw + 3] = 255
    if hide.any(): im = cv2.inpaint(im, hide, 4 * k, cv2.INPAINT_TELEA)
    soft = np.zeros((h, w), np.float32)
    for x0, y0, x1, y1 in HUD: soft[int(y0 * k):int(y1 * k), int(x0 * k):int(x1 * k)] = 1
    soft = cv2.GaussianBlur(cv2.dilate(soft, np.ones((9, 9))), (0, 0), 7 * k)[..., None]
    small = cv2.resize(im, (320, 180), interpolation=cv2.INTER_AREA); far = cv2.resize(cv2.GaussianBlur(small, (0, 0), 3.5), (w, h), interpolation=cv2.INTER_CUBIC)
    return (im * (1 - soft) + far * soft).astype(np.uint8)

def focus(small):
    """Where the action is: the crosshair, pulled a little towards strong colour and detail around it."""
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV); g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    e = cv2.GaussianBlur(np.abs(cv2.Laplacian(g, cv2.CV_32F)), (0, 0), 6); e = e / (e.max() + 1e-6) + .8 * cv2.GaussianBlur((hsv[..., 1] / 255.) * (hsv[..., 2] / 255.), (0, 0), 6)
    y, x = np.mgrid[:360, :640]; w = e * np.exp(-((x - 320) / 75.) ** 2 - ((y - 180) / 55.) ** 2)
    return 2 * (w * x).sum() / w.sum(), 2 * (w * y).sum() / w.sum()

def cut(im, lay, fx, fy):
    k = im.shape[1] / W; ch = lay["h"]; cw = ch * 16 / 9
    x0 = min(max(0, fx - lay["at"][0] * cw), W - cw); y0 = min(max(0, fy - lay["at"][1] * ch), H - ch)
    a = im[int(y0 * k):int((y0 + ch) * k), int(x0 * k):int((x0 + cw) * k)]
    return a, ((fx - x0) / cw * W, (fy - y0) / ch * H)

def enlarge(parts, tmp):
    """AI enlargement of the few chosen crops; plain Lanczos if the tool is missing, slow or fails."""
    done = {}
    try:
        if os.path.exists(ESR):
            a, b = os.path.join(tmp, "in"), os.path.join(tmp, "out"); os.makedirs(a); os.makedirs(b)
            for i, p in enumerate(parts): imwrite(os.path.join(a, f"{i}.png"), p)
            subprocess.run([ESR, "-i", a, "-o", b, "-n", "realesr-animevideov3", "-s", "2", "-j", "1:1:1"], capture_output=True, timeout=25, creationflags=LOW, check=True)
            for i, p in enumerate(parts):
                x = imread(os.path.join(b, f"{i}.png"))    # trust it only if it is the same picture
                if x is not None and x.shape[0] == 2 * p.shape[0] and cv2.absdiff(cv2.resize(x, p.shape[1::-1], interpolation=cv2.INTER_AREA), p).mean() < 8: done[i] = x
    except Exception as e: print(f"thumbs: using plain enlargement ({type(e).__name__})", file=sys.stderr)
    out = []
    for i, p in enumerate(parts):
        im = cv2.resize(p, (W, H), interpolation=cv2.INTER_LANCZOS4)
        if i in done: im = cv2.addWeighted(cv2.resize(done[i], (W, H), interpolation=cv2.INTER_AREA), .7, im, .3, 0)    # a little of the original keeps it from looking painted
        out.append(im)
    return out

def grade(im, at, lay, accent):
    f = im.astype(np.float32); y, x = np.mgrid[:H, :W].astype(np.float32); cx, cy = at
    # local contrast and a brightness that lands in the same place for dark and bright maps
    lab = cv2.cvtColor(im, cv2.COLOR_BGR2LAB); l = lab[..., 0]
    l2 = cv2.createCLAHE(2.2, (6, 4)).apply(l); l = cv2.addWeighted(l, .45, l2, .55, 0).astype(np.float32) / 255
    d2 = ((x - cx) / 400) ** 2 + ((y - cy) / 330) ** 2; sub = np.exp(-d2 ** 1.5)
    m = float((l * sub).sum() / sub.sum()); l = l ** float(np.clip(np.log(.50) / np.log(max(.05, min(.95, m))), .62, 1.35))
    l = l + .55 * (l - .5) * 4 * l * (1 - l) * .5; lab[..., 0] = np.clip(l * 255, 0, 255)
    f = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR).astype(np.float32)
    grey = f @ np.float32([.114, .587, .299]); sat = (f.max(2) - f.min(2)) / (f.max(2) + 1)
    f = grey[..., None] + (f - grey[..., None]) * (1.42 - .32 * sat)[..., None]
    f = np.clip(f, 0, 255)
    # rush lines: everything away from the kill streams outwards and falls back
    acc = f
    for z in (.08, .04, .02, .01, .005): acc = cv2.addWeighted(acc, .5, cv2.warpAffine(acc, np.float32([[1 + z, 0, -cx * z], [0, 1 + z, -cy * z]]), (W, H), borderMode=cv2.BORDER_REPLICATE), .5, 0)
    keep = np.clip(1.25 * sub, 0, 1)[..., None]; f = f * keep + acc * .84 * (1 - keep)
    f += .75 * (f - cv2.GaussianBlur(f, (0, 0), 2.2)) * keep; f = np.clip(f, 0, 255)
    hot = np.clip(f - 165, 0, 255) * 1.5; hot = cv2.resize(cv2.GaussianBlur(cv2.resize(hot, (320, 180)), (0, 0), 7), (W, H)); f = 255 - (255 - f) * (1 - np.clip(hot, 0, 255) / 255 * .55)
    # dark side for the title, a touch of the accent colour in the light
    a = lay["align"]; ramp = np.clip((x - W * .60) / (W * -.42), 0, 1) if a == "l" else np.clip((x - W * .40) / (W * .42), 0, 1) if a == "r" else np.clip((y - H * .55) / (H * .30), 0, 1)
    if a != "c": ramp *= np.clip(1.25 - y / H, .5, 1)           # let the game show through below the title
    ramp = (ramp * ramp * (3 - 2 * ramp))[..., None]; col = np.float32(accent[::-1])
    f = f * (1 - .74 * ramp) + (col * .10 + 4) * .74 * ramp
    edge = np.clip(np.hypot((x - W / 2) / (W * .62), (y - H / 2) / (H * .66)) - .55, 0, 1)[..., None]; f *= 1 - .55 * edge
    side = np.exp(-(((x - (0 if a != "r" else W)) / 420) ** 2 + ((y - H) / 300) ** 2))[..., None]; f = 255 - (255 - f) * (1 - side * col / 255 * .15)
    return np.clip(f, 0, 255).astype(np.uint8)

# ---------- title ----------
def font_for(text):
    """First bold font that has every letter; letters no font has (emoji) are dropped."""
    best = None
    for name in FONTS:
        try: f = ImageFont.truetype(name, 40)
        except OSError: continue
        none = bytes(f.getmask("\U0010fffd")); miss = [c for c in text if not c.isspace() and bytes(f.getmask(c)) == none]
        if best is None or len(miss) < len(best[1]): best = (name, miss)
        if not miss: break
    if best is None: return None, text
    return best[0], "".join(c for c in text if c not in best[1])

def sized(name, s): return ImageFont.truetype(name, s) if name else ImageFont.load_default(s)

def wraps(words, n):
    if n == 1: yield [" ".join(words)]; return
    for i in range(1, len(words) - n + 2):
        for rest in wraps(words[i:], n - 1): yield [" ".join(words[:i])] + rest

def fit(title, name, bw, bh, most):
    """Line breaks and letter size that fill the box best."""
    f = sized(name, 100); lh = .94
    def size(ls): return min(bw / max(f.getlength(t) for t in ls) * 100, bh / (len(ls) * lh), 520)
    words = title.split(); opts = [ls for n in range(1, min(4, len(words)) + 1) for ls in wraps(words, n)] if len(words) < 14 else []
    if len(words) >= 14:
        import textwrap; opts = [textwrap.wrap(title, w) for w in (12, 16, 22)]
    best = max(opts, key=lambda ls: size(ls) * (1 - .03 * len(ls)) * (1 - .12 * (1 - min(map(f.getlength, ls)) / max(map(f.getlength, ls)))))
    if size(best) < most:                                      # one endless word: break it, that beats tiny letters
        t = title
        for n in (2, 3, 4):
            k = -(-len(t) // n); ls = [t[i:i + k].strip() for i in range(0, len(t), k)]
            if size(ls) > size(best) * 1.15: best = ls
    return best, int(size(best))

def write(im, title, label, lay, accent):
    S = 2; x0, y0, x1, y1 = [v * S for v in lay["box"]]; a = lay["align"]; name, title = font_for(title.upper())
    title = " ".join(title.split()) or "MONTAGE"; tag = sized(name, 40 * S); room = 78 * S; skew = .13
    lines, s = fit(title, name, (x1 - x0) * .93, y1 - y0 - room, 62 * S); f = sized(name, s)
    box = f.getbbox("H"); cap = box[3] - box[1]; step = int(cap * 1.17); tall = step * (len(lines) - 1) + cap
    layer = Image.new("L", (W * S, H * S)); white = ImageDraw.Draw(layer); hue = Image.new("L", layer.size); second = ImageDraw.Draw(hue)
    top = y1 - tall if a == "c" else y0 + room if a == "l" else y0 + room
    at = []
    for i, t in enumerate(lines):
        w = f.getlength(t); px = x0 if a == "l" else x1 - w if a == "r" else (x0 + x1 - w) / 2; py = top + i * step
        at.append(px); (second if len(lines) > 1 and i == len(lines) - 1 else white).text((px, py - box[1]), t, font=f, fill=255)
    tw = tag.getlength(label); tb = tag.getbbox("H"); th = tb[3] - tb[1]; pad = 13 * S; tx = min(at) if a == "l" else x1 - tw - 2 * pad if a == "r" else (W * S - tw) / 2 - pad
    ty = top - th - 2 * pad - 22 * S; plate = Image.new("L", layer.size); ImageDraw.Draw(plate).rectangle((tx, ty, tx + tw + 2 * pad, ty + th + 2 * pad), fill=255)
    word = Image.new("L", layer.size); ImageDraw.Draw(word).text((tx + pad, ty + pad - tb[1]), label, font=tag, fill=255)
    mid = (top + tall / 2); lean = lambda m: np.asarray(m.transform(layer.size, Image.AFFINE, (1, skew, -skew * mid, 0, 1, 0), Image.BICUBIC).resize((W, H), Image.LANCZOS), np.float32) / 255
    white, hue, plate, word = map(lean, (layer, hue, plate, word)); every = np.maximum(white, hue); k = max(3, int(s / S * .045))
    grow = lambda m, r: cv2.GaussianBlur(cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))), (0, 0), .7)
    out = im.astype(np.float32); col = np.float32(accent[::-1]); ink = col * .05 + 6
    def lay_on(m, c, o=1.): nonlocal out; m = np.clip(m * o, 0, 1)[..., None]; out = out * (1 - m) + c * m
    solid = grow(every, k); deep = solid.copy(); d = max(4, int(s / S * .05))
    for i in range(1, d + 1): deep = np.maximum(deep, np.roll(solid, (i, i // 2), (0, 1)))
    both = np.maximum(deep, plate)
    lay_on(cv2.GaussianBlur(both, (0, 0), 26), col * .75, .55); lay_on(np.roll(cv2.GaussianBlur(both, (0, 0), 9), 8, 0), 0, .85)
    lay_on(deep, ink); y = np.linspace(0, 1, H, dtype=np.float32)[:, None, None]; t0, t1 = top / S / H, (top + tall) / S / H; g = np.clip((y - t0) / (t1 - t0), 0, 1)
    lay_on(white, np.float32([255, 255, 255]) * (1 - .12 * g)); lay_on(hue, np.clip(col * (1.06 - .1 * g) + 14, 0, 255)); lay_on(plate, col); lay_on(word, ink)
    return np.clip(out, 0, 255).astype(np.uint8)

def save(im, path):
    for q in (94, 90, 85, 78, 68):
        Image.fromarray(im[..., ::-1]).save(path, quality=q, subsampling=0, optimize=True)
        if os.path.getsize(path) < 1_900_000: break
    return path

def accents(shots):
    """A different accent for each picture, the one that stands out most from its own colours."""
    out, left = [], dict(ACCENTS)
    for im in shots:
        left = left or dict(ACCENTS); hsv = cv2.cvtColor(im, cv2.COLOR_BGR2HSV); w = (hsv[..., 1].astype(float) * hsv[..., 2]).ravel()
        hist = np.bincount(hsv[..., 0].ravel(), w, 180); hist /= hist.sum() + 1e-6
        def clash(rgb):
            h = cv2.cvtColor(np.uint8([[rgb[::-1]]]), cv2.COLOR_BGR2HSV)[0, 0, 0]; d = np.abs(np.arange(180) - float(h)); return float((hist * np.exp(-(np.minimum(d, 180 - d) / 14) ** 2)).sum())
        n = min(left, key=lambda a: clash(left[a]) + .06 * list(ACCENTS).index(a)); out.append(left.pop(n))
    return out

def make(title, clips, out_dir, count=3):
    if count < 1: return []
    old = cv2.getNumThreads(); cv2.setNumThreads(1); tmp = tempfile.mkdtemp(prefix="thumbs_")
    try:
        os.makedirs(out_dir, exist_ok=True)
        picks = choose([c for j, d in enumerate(clips) for c in scan(j, d)], count)
        if not picks: return []
        lays = [list(LAYOUTS.values())[i % 3] for i in range(count)]; jobs = [(picks[i % len(picks)], lays[i]) for i in range(count)]   # too few frames: same moment, other layout
        parts = [cut(clean(c["full"]), l, *focus(c["small"])) for c, l in jobs]
        big = enlarge([p for p, _ in parts], tmp); cols = accents(big); told = set(); labels = []
        run = [streak(clips[c["clip"]], c["kill"]) for c, _ in jobs]; plain = min(range(count), key=lambda i: (run[i], i % 3 != 1))
        for i, (c, _) in enumerate(jobs):                      # one is always plain, so the set gives a real choice
            n = run[i]; use = (i != plain or count == 1) and c["clip"] not in told and n in MULTI
            labels.append(MULTI[n] if use else "OVERWATCH MONTAGE"); told |= {c["clip"]} if use else set()
        def finish(i):
            l = jobs[i][1]; im = write(grade(big[i], parts[i][1], l, cols[i]), str(title), labels[i], l, cols[i]); return save(im, os.path.join(out_dir, f"thumbnail_{i + 1}.jpg"))
        with ThreadPoolExecutor(3) as ex: out = list(ex.map(finish, range(count)))
        make.picks = [(clips[c["clip"]]["path"], c["frame"], c["kill"], round(c["rate"], 2)) for c, _ in jobs]
        return out
    finally: shutil.rmtree(tmp, ignore_errors=True); cv2.setNumThreads(old)

def main():
    from . import kills
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--title", required=True); ap.add_argument("--out", required=True); ap.add_argument("--clips", nargs="+", required=True); ap.add_argument("--count", type=int, default=3)
    o = ap.parse_args(); t = time.time(); clips = []
    if os.name == "nt":
        import ctypes; k = ctypes.windll.kernel32; k.GetCurrentProcess.restype = ctypes.c_void_p; k.SetPriorityClass(ctypes.c_void_p(k.GetCurrentProcess()), 0x4000)
    cv2.setNumThreads(2)
    for p in o.clips:
        try: d = kills.info(p); d["kills"] = kills.find_kills(d); clips.append(d)
        except Exception as e: print(f"skipped {p}: {e}", file=sys.stderr)
    t1 = time.time(); out = make(o.title, clips, o.out, o.count)
    if not out: sys.exit("No usable frame in these clips.")
    for p, w in zip(out, make.picks): print(p, "|", os.path.basename(w[0]), "frame", w[1], "kill", w[2] + 1, "rating", w[3])
    print(f"finding kills {t1 - t:.1f} s, thumbnails {time.time() - t1:.1f} s")

if __name__ == "__main__": main()
