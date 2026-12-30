"""Clutch clips -> exact kill frames.
Clutch writes a .json next to every clip with the time of each kill, about 0.4 s late. The red skull Overwatch pops on
the crosshair has the same shape every time (bright for ~4 frames at 30 fps, then a fading outline), so it gives the exact frame.
Players can choose another colour for enemies: a clip without a red skull is searched again in every other colour."""
import glob, json, os
import cv2, numpy as np
from .. import looks
from ..editing import shown_frames

SAVED = os.path.expanduser(r"~\Videos\OW Clipper\Saved")
LAG = .40                                                     # Clutch's usual delay, used when the skull is hidden
SHAPE = np.array([5, 42, 66, 72, 38, 17, 14, 12]) / 100       # red share of the crosshair area, 1/30 s apart, kill at index 1

def info(path):
    cap = cv2.VideoCapture(path)
    d = dict(path=path, fps=cap.get(5), n=shown_frames(path, int(cap.get(7)), cap.get(5)), w=int(cap.get(3)), h=int(cap.get(4))); cap.release()
    side = os.path.splitext(path)[0] + ".json"
    m = json.load(open(side, encoding="utf-8")) if os.path.exists(side) else {}
    d["fps"] = 60 if d["fps"] > 45 else 30
    d.update(hero=m.get("hero") or "Unknown", score=round(looks.value(m), 2) if m.get("markers") else 0, title=m.get("title") or m.get("label", "Clip"), montages=m.get("montages") or [],
             marks=[(d["n"] / d["fps"] + x["t_from_end"], bool(x["hs"])) for x in m.get("markers", [])],
             game=m["audio_tracks"].index("game") if "game" in m.get("audio_tracks", []) else None)
    return d

def mark_used(path, name):
    """Puts the "used in montage" tag on a clip in Clutch, leaving everything else about it alone."""
    if not os.path.exists(path): return    # renamed or deleted meanwhile: a tag left here would land on the wrong clip
    side = os.path.splitext(path)[0] + ".json"
    m = json.load(open(side, encoding="utf-8")) if os.path.exists(side) else {}
    m["montages"] = list(dict.fromkeys((m.get("montages") or []) + [name])); tmp = side + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(m, f, indent=2)
    os.replace(tmp, side)

HUES = 18                                                     # colours tried when it isn't red, 20 degrees apart

def hue_shares(c):
    """Share of the area that is vivid, for each colour with its two neighbours."""
    top = c.max(2); vivid = (top > 150) & (top.astype(np.int16) - c.min(2) > 75)
    h = np.bincount(cv2.cvtColor(c, cv2.COLOR_BGR2HSV)[..., 0][vivid] // 10, minlength=HUES)[:HUES] / vivid.size
    return h + np.roll(h, 1) + np.roll(h, -1)

def curves(d, spans):
    """[red share by frame, then the same for each other colour]"""
    cap = cv2.VideoCapture(d["path"]); want = set()
    for a, b in spans: want |= set(range(max(0, int(a * d["fps"])), min(d["n"], int(b * d["fps"]) + 1)))
    out = [{} for _ in range(HUES + 1)]; r = int(34 * d["h"] / 720); cy, cx = d["h"] // 2, d["w"] // 2
    for i in range(max(want, default=-1) + 1):
        if not cap.grab(): break
        if i in want:
            img = cap.retrieve()[1][cy - r:cy + r, cx - r:cx + r]; c = img.astype(np.int16); b, g, q = c[..., 0], c[..., 1], c[..., 2]
            out[0][i] = float(((q > 150) & (q - g > 90) & (q - b > 60)).mean())
            for k, v in enumerate(hue_shares(img)): out[k + 1][i] = float(v)
    cap.release(); return out

def scan(d):
    """Clips saved by hand have no kill times: look for the skull through the whole clip. Strict, so it may miss one but rarely invents one."""
    red, *others = curves(d, [(0, d["n"] / d["fps"])]); found = skulls(d, red)
    if not found:
        found = max((skulls(d, c) for c in others), key=len)
        if len(found) < 2: found = []                         # one lookalike in some colour proves nothing
    return [(f, False, True) for f in found]

def skulls(d, red):
    step = d["fps"] // 30; out = []
    for f in range(step, d["n"] - 7 * step):
        v = [red.get(f + (k - 1) * step) for k in range(len(SHAPE))]
        if None in v: continue
        v = np.array(v); e = float(np.abs(v - SHAPE).mean())
        if v[2:4].min() > .4 and v[5] < .4 and v[0] < .3 and e < .10:
            if out and f - out[-1][0] <= 5 * step: out[-1] = min(out[-1], (f, e), key=lambda x: x[1])
            else: out.append((f, e))
    return [f for f, _ in out]

def find_kills(d):
    """[(source frame, headshot, exact?)]"""
    fps, marks = d["fps"], d["marks"]
    if not marks: return scan(d)
    red, *others = curves(d, [(t - 1.0, t + .3) for t, _ in marks]); out = timed(d, red)
    if not any(ok for *_, ok in out):
        best = max((timed(d, c) for c in others), key=lambda o: sum(ok for *_, ok in o))
        if sum(ok for *_, ok in best) >= 2: out = best
    return out

def timed(d, red):
    fps, marks = d["fps"], d["marks"]; step = fps // 30; out = []; low = -1
    for t, hs in marks:
        best = (9, None)
        for f in range(max(low + 1, int((t - .78) * fps)), int((t - .15) * fps)):
            v = [red.get(f + (k - 1) * step) for k in range(len(SHAPE))]
            if None in v: continue
            v = np.array(v); e = float(np.abs(v - SHAPE).mean()) + .10 * abs(t - LAG - f / fps)
            if v[2:4].min() > .4 and v[5] < .4 and v[0] < .3 and e < best[0]: best = (e, f)
        ok = best[0] < .17
        f = best[1] if ok else max(low + 1, int(round((t - LAG) * fps)))
        out.append((max(0, f), hs, ok)); low = f
    return out

def newest(limit=40):
    p = [x for x in glob.glob(SAVED + r"\**\*.mp4", recursive=True) if os.path.exists(os.path.splitext(x)[0] + ".json")]
    return sorted(p, key=os.path.getmtime, reverse=True)[:limit]

if __name__ == "__main__":
    for p in newest():
        d = info(p); print(d["hero"], os.path.basename(p), f"{d['w']}x{d['h']} {d['fps']} fps", [(f, "HS" if h else "", "exact" if e else "estimated") for f, h, e in find_kills(d)])
