"""Clutch clips + a song -> finished, checked montage.
  python make_montage.py --song song.mp3                      newest unused Clutch clips, best ones first
  python make_montage.py --song song.mp3 --clips a.mp4 b.mp4  these clips
  --plan       stop after the plan and kill sheet (about a minute): check them before the long render
  --length 40  longest result in seconds      --drop 61.5  where the drop is, if it guessed wrong
  --start 42   begin the song here, instead of just before the drop
  --energy .6  softer effects (1 = normal)    --blur "hanzo0:16,14,210,82"  hide a popup (x,y,w,h in the clip's own pixels)
  --kill "hanzo0:2=531"  move kill no. 2 of a clip to source frame 531
Everything lands in Videos\\Montages\\<name>. The rules live in plan.py."""
import argparse, ctypes, hashlib, json, os, re, shutil, subprocess, sys, tempfile, time, wave, zlib
from bisect import bisect_right
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from functools import lru_cache
import cv2, numpy as np
from . import ESRGAN as ESR, QUIET as LOW, RIFE, beats, ffmpeg, imread, imwrite, kills, plan as rules, wide

W, H, FPS, GRID, SR = 1920, 1080, 60, 240, 48000; STRIP = 24  # GRID: everything is prepared at 240 frames a second
FF = ffmpeg(); OUT = os.path.expanduser(r"~\Videos\Montages")
KEEP_GB, KEEP_DAYS, SPARE_GB = 3, 3, 30                       # prepared frames stay for the next montage of the same clips: at most this much, this long, and only with this much disk free
G = {}                                                         # what the workers need: plan, clips, beat times, folders

EVENTS, SHOWN = False, 0.0

def progress(stage, pct):
    """Tells Clutch how far along we are (only with --events). Never goes backwards."""
    global SHOWN
    if EVENTS and (pct >= SHOWN + 1 or pct in (0, 100)): SHOWN = max(SHOWN, pct); event(stage=stage, pct=int(SHOWN))

def event(**k):
    if EVENTS: print("@@" + json.dumps(k), flush=True)

def setup(g):
    G.clear(); G.update(g); cv2.setNumThreads(1)
    S = G["S"]; G["HITS"] = sorted(b for _, a in S for b, _, h in a if h); G["STARTS"] = [a[0][0] for _, a in S]
    G["CUTS"] = sorted(set(G["STARTS"]) | {x[0] for x in G["INS"]}); G["MELT"] = {tuple(x) for x in G["melt"]}; G["DUP"] = {tuple(x) for x in G["dup"]}
    x, y = np.meshgrid(np.linspace(-1, 1, W), np.linspace(-1, 1, H)); v = np.arange(256) / 255
    G["VIG"] = cv2.merge([(255 * (1 - .32 * np.clip((x * x + y * y) / 2, 0, 1) ** 1.3)).astype(np.uint8)] * 3)
    G["LUT"] = np.clip(255 * (v + .16 * (v - .5) * 4 * v * (1 - v)), 0, 255).astype(np.uint8)
    for f in (hd, still, pace): f.cache_clear()

# ---------- which moment of which clip is on screen ----------
@lru_cache(None)
def pace(c, f0, f1):
    r = G["clips"][c]["fps"] / 30
    w = [.02 if (c, i) in G["DUP"] else min(.8, .22 * r) if (c, i) in G["MELT"] else 1 for i in range(f0, f1)]
    return np.concatenate([[0], np.cumsum(w)]) / sum(w)

def src_at(beat):
    for b, d, c, f in G["INS"]:
        if b <= beat < b + d: return c, f + (beat - b) / d * G["clips"][c]["fps"] / 6
    c, a = G["S"][max(0, bisect_right(G["STARTS"], beat) - 1)]
    for (b0, f0, h0), (b1, f1, h1) in zip(a, a[1:]):
        if beat <= b1:
            u = min(1, max(0, (beat - b0) / (b1 - b0)))
            e = u * u * (3 - 2 * u) if h0 and h1 else 1 - (1 - u) ** 1.7 if h1 else u ** 1.5 if h0 else u   # slow around kills
            e = .3 * u + .7 * e
            # whip through camera flicks at full speed, skip doubled frames, spend the slow motion on clean ones
            return c, f0 + (f1 - f0) * e if f1 - f0 < 3 else float(np.interp(e, pace(c, f0, f1), np.arange(f0, f1 + 1)))
    return c, a[-1][1]

def beat_of(n): return float(np.interp(n / FPS, G["BT"], np.arange(len(G["BT"]))))
def spb_at(b): i = min(max(int(b), 0), len(G["BT"]) - 2); return G["BT"][i + 1] - G["BT"][i]

def shot(n):
    """(clip, [(source frame, step 0..Q, weight)]): exactly which prepared pictures output frame n is made of."""
    beat = beat_of(n); c, f = src_at(beat + 1e-6); c2, f2 = src_at(beat + .5 / FPS / spb_at(beat)); d = G["clips"][c]; Q = GRID // d["fps"]; r = d["fps"] / 30
    v = abs(f2 - f) * 2 if c2 == c else 0
    if v > 8 * r: v = 0                                        # a cut inside one clip, not a ramp
    top = d["n"] - 2; f = min(max(f, 0), top)
    if v > .8 * r:                                             # fast: real motion blur
        k = int(min(14, 5 + 3 * v / r)); real = v >= 5; out = []
        for q in range(k):
            g = min(max(f + v * .9 * ((q + .5) / k - .5), 0), top); g = round(g) if real else round(g * Q) / Q
            out.append((int(g), int(round((g - int(g)) * Q)), 1 / k))
        return c, out
    i = int(f); w = f - i
    if (c, i) in G["MELT"] or (c, i) in G["DUP"]: return c, [(i, Q if w > .5 else 0, 1)]
    k = int(w * Q); w = w * Q - k                              # exact place between two in-between frames keeps slow motion even
    return c, [(i, k, 1)] if w < .04 else [(i, k + 1, 1)] if w > .96 else [(i, k, 1 - w), (i, k + 1, w)]

# ---------- preparing frames ----------
def path(c, i, q=0):
    Q = GRID // G["clips"][c]["fps"]; return os.path.join(G["clips"][c]["store"], f"{i * Q + q}.jpg")

def needs(N):
    real, gaps = {}, {}
    for n in range(N):
        c, xs = shot(n)
        Q = GRID // G["clips"][c]["fps"]
        for i, q, _ in xs:
            if q in (0, Q): real.setdefault(c, set()).add(i + (q > 0))
            else: gaps.setdefault(c, set()).add(i)
    return real, gaps

STUCK, TOO_LONG = 90, 900                                      # seconds without a new picture, and in all, before a tool is given up on

def tool(*a, watch):
    """Runs a program; watch=(folder, files expected, stage, from %, to %) reports progress from the files it writes. Stops one that hangs or would take forever."""
    t0 = moved = time.time(); had = 0; d, n, stage, x, y = watch
    with tempfile.TemporaryFile() as err:
        p = subprocess.Popen(a, stdout=subprocess.DEVNULL, stderr=err, creationflags=LOW)
        while True:
            try: p.wait(1); break
            except subprocess.TimeoutExpired:
                now = time.time(); k = len(os.listdir(d)); progress(stage, x + (y - x) * min(1, k / max(1, n)))
                if k > had: had, moved = k, now
                if now - moved > STUCK or now - t0 > 60 and (now - t0) * n / max(1, k) > TOO_LONG: p.kill(); p.wait(); raise RuntimeError(os.path.basename(a[0]) + " is too slow on this PC")
        if p.returncode: err.seek(0); raise RuntimeError(os.path.basename(a[0]) + ": " + err.read().decode("utf-8", "replace")[-500:])

def between(todo, raw, light, a, b):
    """In-between frames without the AI tool: follow how the picture moves from one real frame to the next."""
    gy, gx = np.mgrid[:H, :W].astype(np.float32); jobs = [(c, i) for c in todo for i in sorted(todo[c])]; done = 0
    def one(ci):
        c, i = ci; Q = GRID // G["clips"][c]["fps"]; p, q = imread(raw(c, i)), imread(raw(c, i + 1))
        s = [cv2.resize(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY), (W // 2, H // 2), interpolation=cv2.INTER_AREA) for im in (p, q)]
        flow = cv2.resize(cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_FAST).calc(*s, None), (W, H)) * 2
        for k in reversed(range(1, Q)):                        # step 1 last: it marks a gap as complete
            t = k / Q; u = cv2.remap(p, gx - t * flow[..., 0], gy - t * flow[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            v = cv2.remap(q, gx + (1 - t) * flow[..., 0], gy + (1 - t) * flow[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            jpg(path(c, i, k), cv2.addWeighted(u, 1 - t, v, t, 0))
    with ThreadPoolExecutor(2 if light else 6) as ex:
        for f in as_completed([ex.submit(one, j) for j in jobs]): f.result(); done += 1; progress("Making slow motion", a + (b - a) * done / len(jobs))

def jpg(p, im): t = p + ".part.jpg"; imwrite(t, im, [cv2.IMWRITE_JPEG_QUALITY, 97]); os.replace(t, p)

def runs(s):
    s = sorted(s); out = []; st = None
    for p, q in zip(s, s[1:] + [None]):
        st = p if st is None else st
        if q != p + 1: out.append((st, p)); st = None
    return out

def store(d, root):
    """The folder with a clip's prepared frames. Another file, a changed file or another --blur gets another folder."""
    st = os.stat(d["path"]); key = f"1|{W}x{H}@{GRID}|{os.path.normcase(os.path.abspath(d['path']))}|{st.st_size}|{st.st_mtime_ns}|{d['fps']}|{d.get('blur', [])}"
    return os.path.join(root, hashlib.sha1(key.encode()).hexdigest()[:20])

def tidy(root, room=False):
    """Deletes prepared frames that are old, too many, or in the way of free space, oldest first. Never those of a montage being made: they hold a .use file."""
    if not os.path.isdir(root): return
    full = room or shutil.disk_usage(root).free < SPARE_GB * 1e9; total = 0; now = time.time()
    for x in sorted((x for x in os.scandir(root) if x.is_dir()), key=lambda x: -x.stat().st_mtime):
        fs = [(f.name, f.stat()) for f in os.scandir(x.path)]; total += sum(s.st_size for _, s in fs)
        if any(n.endswith(".use") and now - s.st_mtime < 6 * 3600 for n, s in fs): continue
        if full or total > KEEP_GB * 1e9 or now - x.stat().st_mtime > KEEP_DAYS * 86400: total -= sum(s.st_size for _, s in fs); shutil.rmtree(x.path, ignore_errors=True)

def prepare(real, gaps, work, light):
    """Real frames at 1080p (enlarged with AI only if the clip is smaller), and in-between frames only where slow motion needs them.
    work keeps the lossless real frames between calls. They are BMP: the AI tools read it too, and it is many times faster than PNG."""
    raw = lambda c, i: os.path.join(work, "r", f"{c}_{i:06d}.bmp"); todo, want = {}, {}
    for c in set(real) | set(gaps):
        g = {i for i in gaps.get(c, ()) if not os.path.exists(path(c, i, 1))}
        f = {i for i in real.get(c, set()) | g | {i + 1 for i in g} if not os.path.exists(path(c, i))}
        if g: todo[c] = g
        if w := f | {i for i in g | {i + 1 for i in g} if not os.path.exists(raw(c, i))}: want[c] = w
    if not todo and not want: return 0
    for d in ("s", "b", "x", "y"): shutil.rmtree(os.path.join(work, d), ignore_errors=True)   # work is this engine's own temp folder
    for d in ("s", "b", "r"): os.makedirs(os.path.join(work, d), exist_ok=True)
    def pull(c):
        d = G["clips"][c]; cap = cv2.VideoCapture(d["path"]); got = []; os.makedirs(d["store"], exist_ok=True)
        for i in range(max(want[c]) + 1):
            if not cap.grab(): break
            if i in want[c]:
                im = cap.retrieve()[1]; got.append((c, i))
                for x, y, w, h in d.get("blur", []): im[y:y + h, x:x + w] = cv2.GaussianBlur(im[y:y + h, x:x + w], (0, 0), 16)
                im = wide(im); to = os.path.join(work, "s", f"{c}_{i:06d}.bmp") if im.shape[0] < H else raw(c, i); imwrite(to, im)
        cap.release(); return got
    with ThreadPoolExecutor(3 if light else 6) as ex: new = sum(ex.map(pull, want), [])
    j = "1:1:2" if light else "2:2:4"
    if os.listdir(os.path.join(work, "s")):
        try: tool(ESR, "-i", os.path.join(work, "s"), "-o", os.path.join(work, "b"), "-n", "realesr-animevideov3", "-s", "2", "-j", j, watch=(os.path.join(work, "b"), len(os.listdir(os.path.join(work, "s"))), "Sharpening older clips", 12, 35))
        except (OSError, RuntimeError) as e:
            print("enlarging without the AI tool:", e, flush=True); shutil.rmtree(os.path.join(work, "b"), ignore_errors=True)
            for f in os.listdir(os.path.join(work, "s")): os.replace(os.path.join(work, "s", f), os.path.join(work, "r", f))
    def finish(ci):
        c, i = ci; p = raw(c, i); big = os.path.join(work, "b", f"{c}_{i:06d}.png"); up = os.path.exists(big); im = imread(big if up else p)
        if im.shape[:2] != (H, W): im = cv2.resize(im, (W, H), interpolation=cv2.INTER_AREA if im.shape[0] > H else cv2.INTER_CUBIC); up = True
        if up: imwrite(p, im)
        if not os.path.exists(path(c, i)): jpg(path(c, i), im)
    with ThreadPoolExecutor(3 if light else 8) as ex: list(ex.map(finish, new))
    for d in ("s", "b"): shutil.rmtree(os.path.join(work, d), ignore_errors=True)
    done = 0; total = max(1, sum(len(g) for g in todo.values()))
    for Q in sorted({GRID // G["clips"][c]["fps"] for c in todo}):   # all stretches in one go: starting the tool takes seconds, the few useless frames between two stretches do not
        x, y = os.path.join(work, "x"), os.path.join(work, "y"); os.makedirs(x); os.makedirs(y); seq = []
        for c in todo:
            if GRID // G["clips"][c]["fps"] == Q:
                for a, b in runs(todo[c]): seq += [(c, i, i <= b) for i in range(a, b + 2)]   # gaps a..b use real frames a..b+1
        for k, (c, i, _) in enumerate(seq): os.link(raw(c, i), os.path.join(x, f"{k:06d}.bmp"))
        n = sum(u for *_, u in seq); a, b = (35 + 27 * v / total for v in (done, done + n)); done += n
        try: tool(RIFE, "-i", x, "-o", y, "-n", str(len(seq) * Q), "-m", "rife-v4.6", "-f", "%08d.jpg", "-j", j, watch=(y, len(seq) * Q, "Making slow motion", a, b)); names = sorted(os.listdir(y))
        except (OSError, RuntimeError) as e: names = []; print("slow motion without the AI tool:", e, flush=True)
        if len(names) != len(seq) * Q:                         # no usable graphics card, or it left frames out
            between({c: g for c, g in todo.items() if GRID // G["clips"][c]["fps"] == Q}, raw, light, a, b); names = []
        for z in reversed(range(len(names))):                  # step 1 last: it marks a gap as complete
            c, i, u = seq[z // Q]
            if u and z % Q: os.replace(os.path.join(y, names[z]), path(c, i, z % Q))
        shutil.rmtree(x, ignore_errors=True); shutil.rmtree(y, ignore_errors=True)
    return len(new)

SEEN = {}                                                      # measurements of flaws(), so another round only looks at new frames

def flaws(gaps):
    """Camera flicks whose in-between frames melted, and frames the recorder saved twice."""
    def look(j):
        c, i = j; Q = GRID // G["clips"][c]["fps"]
        x, m, y = (imread(p, cv2.IMREAD_REDUCED_GRAYSCALE_2)[80:430, 60:900] for p in (path(c, i), path(c, i, Q // 2), path(c, i + 1)))
        s = lambda im: float(np.abs(cv2.Laplacian(im, cv2.CV_32F)).mean())
        return c, i, s(m) / max(1e-6, min(s(x), s(y))), float(cv2.absdiff(x, y).mean())
    with ThreadPoolExecutor(6) as ex: 
        jobs = [(c, i) for c in gaps for i in sorted(gaps[c]) if os.path.exists(path(c, i, 1))]
        for r in ex.map(look, [k for k in jobs if k not in SEEN]): SEEN[r[:2]] = r
    res = [SEEN[k] for k in jobs]
    move = {(c, i): d for c, i, _, d in res}
    dup = [k for k, d in move.items() if (a := move.get((k[0], k[1] - 1))) and (b := move.get((k[0], k[1] + 1))) and min(a, b) > 1 and d < .3 * min(a, b)]
    return [(c, i) for c, i, r, d in res if r < .72 and d > 15], dup

# ---------- picture ----------
@lru_cache(40)
def hd(c, i, q=0):
    im = imread(path(c, i, q))
    if im is None: raise FileNotFoundError(path(c, i, q))
    return im

@lru_cache(12)
def still(c, i):
    b, g, r = cv2.split(cv2.absdiff(hd(c, i), hd(c, i + 1))); d = cv2.max(cv2.max(b, g), r)   # on-screen text and numbers stay straight instead of bending with the scene
    m = cv2.morphologyEx((cv2.blur(d, (5, 5)) < 7).astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)).astype(np.float32)
    return cv2.GaussianBlur(m, (0, 0), 1.2)[..., None]

def step(c, i, q):
    """One step as (picture, None, None), or as (in-between picture, real picture, how much of the real one to show)."""
    Q = GRID // G["clips"][c]["fps"]
    if q in (0, Q): return hd(c, i + (q > 0)), None, None
    return hd(c, i, q), hd(c, i + (2 * q > Q)), still(c, i)

def blend(xs):
    """Adds up [(step, weight)] in thin strips: the same sums as on whole pictures, but they fit in the processor's fast memory."""
    if len(xs) == 1 and xs[0][0][1] is None: return xs[0][0][0]
    out = np.empty((H, W, 3), np.uint8); m, r, x, y, acc = (np.empty((STRIP, W, 3), np.float32) for _ in range(5)); u = np.empty((STRIP, W, 3), np.uint8)
    for t in range(0, H, STRIP):
        s = slice(t, t + STRIP); acc.fill(0)
        for (a, b, k), w in xs:
            a = a[s]
            if b is not None:
                cv2.merge([k[s]] * 3, m); np.subtract(1, m, out=r); cv2.multiply(a, r, x, 1, cv2.CV_32F); cv2.multiply(b[s], m, y, 1, cv2.CV_32F); cv2.add(x, y, x); np.copyto(u, x, casting="unsafe"); a = u
            if len(xs) > 1: np.copyto(x, a); cv2.scaleAdd(x, w, acc, acc)
        if len(xs) > 1: np.add(acc, .5, out=acc); np.clip(acc, 0, 255, out=acc); np.copyto(out[s], acc, casting="unsafe")
        else: out[s] = a
    return out

def frame(n):
    beat = beat_of(n); spb = spb_at(beat); t = n / FPS; en = G["energy"]; DROP, F, END, HITS, CUTS = rules.DROP, G["FINAL"], G["END"], G["HITS"], G["CUTS"]
    c, xs = shot(n)
    im = blend([(step(c, i, q), w) for i, q, w in xs])
    i = bisect_right(HITS, beat + 1e-6) - 1; dt = (beat - HITS[i]) * spb if i >= 0 else 9
    big = i >= 0 and any(abs(HITS[i] - x) < .2 for x in G["BIG"])
    ct = (beat - CUTS[bisect_right(CUTS, beat + 1e-6) - 1]) * spb
    hit = np.exp(-dt * 9) * (1.5 if big else 1) * en; pulse = np.exp(-(beat % 1) * spb * 10) if DROP <= beat < F else 0
    z = 1.05 + .10 * hit + .018 * pulse * en + .16 * np.exp(-ct * 22) * (beat > 4) * en      # zoom only: a fast shake looks like lag
    if beat < 4: z += .02 * beat
    if beat > F: z += .035 * (beat - F)
    im = cv2.warpAffine(im, cv2.getRotationMatrix2D((W / 2, H / 2), 0, z), (W, H), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)
    im = cv2.addWeighted(im, 1.18, cv2.GaussianBlur(im, (0, 0), 1.6), -.18, 0)
    sp = int(round(10 * hit)) if dt < .35 else 0
    if sp > 1: b, g, r = cv2.split(im); im = cv2.merge([np.roll(b, -sp, 1), g, np.roll(r, sp, 1)])
    im = cv2.LUT(im, G["LUT"]); grey = cv2.cvtColor(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    sat = .25 if beat < DROP - 1 else 1.18
    if beat > F + .5: sat = max(.35, 1.18 - .45 * (beat - F - .5))
    im = cv2.multiply(cv2.addWeighted(im, sat, grey, 1 - sat, 0), G["VIG"], scale=1 / 255)
    fl = (.7 if big else .42) * np.exp(-dt * 38) * en
    if beat < DROP: fl = max(fl, .16 * np.exp(-ct * 26) * (beat > 4) * en)
    if fl > .02: im = cv2.convertScaleAbs(im, alpha=1 + .5 * fl, beta=150 * fl)
    bar = 118 if beat < DROP - 1 else int(118 * max(0, 1 - (beat - DROP + 1)) ** 2)
    if beat > F: bar = int(118 * min(1, (beat - F) / 1.5))
    if bar: im[:bar] = 0; im[H - bar:] = 0
    fade = min(1, t / .35) * min(1, max(0, (END - .15 - beat) / 1.2))
    return cv2.convertScaleAbs(im, alpha=fade) if fade < 1 else im

def chunk(a):
    k, n0, n1, tmp = a; out = os.path.join(tmp, f"p{k:03d}.mp4")
    p = subprocess.Popen([FF, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
        "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-threads", "2", "-pix_fmt", "yuv420p",
        "-video_track_timescale", "60000", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", out], stdin=subprocess.PIPE, creationflags=LOW)
    for n in range(n0, n1): p.stdin.write(frame(n).data)
    p.stdin.close()
    if p.wait(): raise RuntimeError("encode failed")
    return out

# ---------- sound ----------
def soundtrack(mus, N, wav, muffle=True):
    L = int(N / FPS * SR); mix = np.zeros((L, 2), np.float32); mus = mus[:L]; mix[:len(mus)] = mus * (.85 / max(1e-6, np.abs(mus).max()))
    bt = G["BT"]; at = lambda b: float(np.interp(b, np.arange(len(bt)), bt)); tt = np.arange(L) / SR
    sp = np.fft.rfft(mix, axis=0); fq = np.fft.rfftfreq(L, 1 / SR)          # muffled intro that opens up into the drop
    dull = np.fft.irfft(sp / np.sqrt(1 + (fq / 700) ** 6)[:, None], L, axis=0).astype(np.float32)
    op = np.clip((tt - at(4)) / (at(7.75) - at(4)), 0, 1)[:, None].astype(np.float32) ** 2; mix = dull * (1 - op) * .9 + mix * op if muffle else mix   # a part you chose sounds like the song from its first beat
    dip = np.ones(L, np.float32); rng = np.random.default_rng(3); fx = np.zeros(L, np.float32)
    for h in G["HITS"]:
        big = any(abs(h - q) < .2 for q in G["BIG"]); th = at(h); w, d = (.14, .5) if big else (.09, .7); i, j = max(0, int((th - w) * SR)), int(th * SR)
        u = np.linspace(0, 1, j - i); dip[i:j] = np.minimum(dip[i:j], 1 - (1 - d) * np.minimum(1, np.minimum(u / .3, (1 - u) / .06)))
        if big:
            q = np.arange(int(.5 * SR)) / SR; s = .34 * np.sin(2 * np.pi * (44 * q + 3 * (1 - np.exp(-q * 22)))) * np.exp(-q * 8) * np.minimum(1, q / .002)
            e = min(L, j + len(s)); fx[j:e] += s[:e - j]; k = int(.42 * SR); nz = np.fft.rfft(rng.standard_normal(k)); f2 = np.fft.rfftfreq(k, 1 / SR)
            nz = np.fft.irfft(nz * ((f2 > 500) & (f2 < 6000)), k); nz /= np.abs(nz).max(); g0 = max(0, j - k)
            fx[g0:j] += (.13 * nz * np.linspace(0, 1, k) ** 3)[k - (j - g0):]
    mix = mix * dip[:, None] * .86 + fx[:, None]
    for c, a in G["S"]:                                        # the real hit sound, only from Clutch's game-only track (never voice chat)
        d = G["clips"][c]
        if d["game"] is None: continue
        for b, f, h in a:
            if not h: continue
            g = beats.decode(d["path"], max(0, f / d["fps"] - .06), .55, d["game"]); m = np.arange(len(g))
            g *= (np.minimum(1, m / (.02 * SR)) * np.clip((len(g) - m) / (.35 * SR), 0, 1) * .3 / max(.05, np.abs(g).max()))[:, None]
            i = max(0, int((at(b) - .06) * SR)); g = g[:L - i]; mix[i:i + len(g)] += g
    fo = int(1.2 * SR); mix[-fo:] *= np.linspace(1, 0, fo)[:, None]
    if np.abs(mix).max() > 1: mix = np.tanh(mix * 1.05) / np.tanh(1.05)
    mix *= min(1, .94 / np.abs(mix).max())
    with wave.open(wav, "wb") as w: w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR); w.writeframes((mix * 32767).astype("<i2").tobytes())

# ---------- checks ----------
def any_of(ns):
    """An ffmpeg test for these frame numbers. In groups: ffmpeg refuses a sum of more than about 100 parts."""
    e = [f"eq(n,{n})" for n in ns]; return "+".join("(" + "+".join(e[i:i + 30]) + ")" for i in range(0, len(e), 30))

def check(video, N, sheet):
    """Measures the finished file. Returns (lines, list of failures). The same reading also makes the sheet with the frames right around every kill."""
    ns = [int(np.interp(b, np.arange(len(G["BT"])), G["BT"]) * FPS) for b in G["HITS"]]; pick = any_of(n + o for n in ns for o in (-3, 1, 4))
    w, h, K = 480, 270, 4; p = subprocess.Popen([FF, "-v", "error", "-threads", "4", "-y", "-i", video, "-filter_complex", f"[0:v]split[a][b];[a]scale={w}:{h}[small];[b]select='{pick}',scale=320:-2,tile=9x{-(-len(ns) // 3)}[sheet]",
        "-map", "[small]", "-pix_fmt", "gray", "-f", "rawvideo", "-", "-map", "[sheet]", "-frames:v", "1", "-fps_mode", "vfr", sheet], stdout=subprocess.PIPE, creationflags=LOW)
    win = cv2.createHanningWindow((w, h - 80), cv2.CV_32F); prev = None; mv, df, lum = [], [], []
    while len(b := p.stdout.read(w * h)) == w * h:
        f = np.frombuffer(b, np.uint8).reshape(h, w)[40:h - 40].astype(np.float32); lum.append(f.mean())
        if prev is not None: (x, y), r = cv2.phaseCorrelate(prev, f, win); mv.append((x * K, y * K, r)); df.append(np.abs(f - prev).mean())
        prev = f
    p.wait()
    if len(mv) < 2: return ["FAIL the finished video couldn't be read, so it wasn't checked"], ["reading the finished video"]
    mv, df, lum = np.array(mv), np.array(df), np.array(lum); s = np.hypot(mv[:, 0], mv[:, 1]); ok = (mv[:, 2] > .08) & (s < 160)
    cos = (mv[:-1, :2] * mv[1:, :2]).sum(1) / (s[:-1] * s[1:] + 1e-6); end = int(G["BT"][int(G["FINAL"])] * FPS)
    back = int((ok[:-1] & ok[1:] & (s[:-1] > 4) & (s[1:] > 4) & (cos < -.3)).sum())
    near = np.array([np.median(df[max(0, i - 4):i + 5]) for i in range(len(df))]); st = np.nonzero((df < .25 * near) & (near > 1))[0]; st = st[st < end]
    run = max((b - a + 1 for a, b in runs(st)), default=0) if len(st) else 0; black = int((lum[30:end] < 3).sum())
    e = subprocess.run([FF, "-hide_banner", "-nostats", "-i", video, "-vn", "-af", "ebur128=peak=true:framelog=quiet", "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=LOW).stderr
    lufs = float(re.findall(r"I:\s+(-?[\d.]+) LUFS", e)[-1]); peak = float(re.findall(r"Peak:\s+(-?[\d.]+) dBFS", e)[-1]); sec = N / FPS
    tests = [("frames in the file", len(lum), abs(len(lum) - N) <= 1), ("snap-backs per second (lag feel)", round(back / sec, 2), back / sec <= 1.8),
             ("one-frame pauses", len(st), len(st) <= max(3, sec / 8)), ("longest pause in frames", run, run <= 2), ("black frames", black, black == 0),
             ("loudness LUFS", lufs, -14.5 <= lufs <= -8), ("peak dBFS", peak, peak <= -.3)]
    return [f"{'ok  ' if t else 'FAIL'} {a}: {v}" for a, v, t in tests], [a for a, _, t in tests if not t]

# ---------- helpers for a person to look at ----------
def kill_sheet(ds, out):
    rows = []
    for d in ds:
        cap = cv2.VideoCapture(d["path"]); r = d["fps"] / 30; want = {}
        for j, (f, hs, ok) in enumerate(d["kills"]):
            for k, o in enumerate((-4, 0, 3, 8)): want.setdefault(max(0, f + int(o * r)), []).append((j, k))
        cells = {}
        for i in range(max(want) + 1):
            if not cap.grab(): break
            if i in want:
                im = cv2.resize(wide(cap.retrieve()[1]), (400, 225), interpolation=cv2.INTER_AREA)
                for jk in want[i]: cells[jk] = im.copy()
        cap.release()
        for j, (f, hs, ok) in enumerate(d["kills"]):
            row = np.hstack([cells.get((j, k), np.zeros((225, 400, 3), np.uint8)) for k in range(4)])
            cv2.putText(row, f"{d['id']} kill {j + 1} frame {f} {'HEADSHOT ' if hs else ''}{'exact' if ok else 'ESTIMATED'}", (8, 20), 0, .55, (0, 0, 0), 4); cv2.putText(row, f"{d['id']} kill {j + 1} frame {f} {'HEADSHOT ' if hs else ''}{'exact' if ok else 'ESTIMATED'}", (8, 20), 0, .55, (255, 255, 255) if ok else (0, 200, 255), 1)
            rows.append(row)
    if len(rows) % 2: rows.append(np.zeros_like(rows[0]))
    cv2.imencode(".jpg", np.vstack([np.hstack(rows[i:i + 2]) for i in range(0, len(rows), 2)]), [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tofile(out)

def thumbnail(title, out):
    from PIL import Image, ImageDraw, ImageFont, ImageFilter
    c, a = G["S"][-1]; k = a[1][1]; im = Image.fromarray(hd(c, k)[..., ::-1]).resize((1408, 792)).crop((64, 36, 1344, 756)).filter(ImageFilter.UnsharpMask(3, 90))
    f = ImageFont.truetype("impact.ttf", 170 if len(title) < 9 else 110 if len(title) < 16 else 78); layer = Image.new("RGBA", im.size); d = ImageDraw.Draw(layer)
    d.text((56, 40), title.upper(), font=f, fill="white", stroke_width=9, stroke_fill=(12, 10, 30)); y = d.textbbox((56, 40), title.upper(), font=f)[3] + 16
    s = ImageFont.truetype("impact.ttf", 58); b = d.textbbox((72, y + 8), "OVERWATCH MONTAGE", font=s); d.rectangle((56, y, b[2] + 16, b[3] + 12), fill=(35, 225, 215)); d.text((72, y + 8), "OVERWATCH MONTAGE", font=s, fill=(12, 10, 30))
    im = im.convert("RGBA"); im.alpha_composite(layer); im.convert("RGB").save(out, quality=92)

def thumbnails(title, clips, out):
    try:
        from . import thumbs
        pics = thumbs.make(title, clips, out)
        if pics: return pics
    except Exception as e: print("thumbnail maker failed, using the simple one:", e, flush=True)
    p = os.path.join(out, "thumbnail.jpg"); thumbnail(title, p); return [p]

def youtube_text(title, artist, clips, out):
    h = list(dict.fromkeys(d["hero"] for d in clips)); song = f"{artist} – {title}" if artist else title
    open(out, "w", encoding="utf-8").write(f"""TITLE
{title} | Overwatch Montage ({', '.join(h)})

DESCRIPTION
Overwatch montage synced to "{title}"{' by ' + artist if artist else ''}.

Heroes: {', '.join(h)}
Best watched in 1080p60 with headphones 🎧

Which clip was your favorite? Let me know in the comments.

Song: {song}
All music rights belong to their respective owners.
Overwatch is a trademark of Blizzard Entertainment.

#Overwatch #OverwatchMontage #{re.sub(r'[\W_]', '', h[0])}

TAGS
overwatch,overwatch montage,overwatch 2,{','.join(x.lower() for x in h)},{title.lower()},beat sync montage,1080p 60fps
""")

def song_tags(song):
    t = subprocess.run([FF, "-v", "error", "-i", song, "-f", "ffmetadata", "-"], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=LOW).stdout.split("\n[")[0]
    return {k.lower(): re.sub(r"\\(.)", r"\1", v).strip() for k, v in re.findall(r"^(title|artist)=(.*)$", t, re.M | re.I)}

def able(most):
    """Fewer workers on a PC with fewer cores or less free memory: each needs about 0.9 GB."""
    n = min(most, max(1, (os.cpu_count() or 4) // 2))
    if os.name == "nt":
        m = (ctypes.c_ulonglong * 8)(); ctypes.cast(m, ctypes.POINTER(ctypes.c_ulong))[0] = 64
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(m): n = min(n, max(1, int((m[2] - 1.5e9) / .9e9)))
    return n

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--song", required=True); ap.add_argument("--clips", nargs="*"); ap.add_argument("--name"); ap.add_argument("--length", type=float, default=45)
    ap.add_argument("--drop", type=float); ap.add_argument("--start", type=float); ap.add_argument("--energy", type=float, default=1); ap.add_argument("--plan", action="store_true"); ap.add_argument("--reuse", action="store_true", help="allow clips used in earlier montages")
    ap.add_argument("--blur", action="append", default=[]); ap.add_argument("--kill", action="append", default=[]); ap.add_argument("--workers", type=int); ap.add_argument("--events", action="store_true", help="progress lines for Clutch"); ap.add_argument("--overwrite", action="store_true", help="replace the finished montage of this name"); ap.add_argument("--no-tag", action="store_true", help="test run: don't mark the clips as used"); ap.add_argument("--keep", action="store_true", help="keep the prepared frames")
    ap.add_argument("--out", help="folder for montages"); global EVENTS, OUT
    o = ap.parse_args(); EVENTS = o.events; OUT = os.path.abspath(o.out or OUT); progress("Finding kills", 1); t0 = time.time(); say = lambda *a: print(f"[{time.time() - t0:4.0f}s]", *a, flush=True)
    light = "Overwatch.exe" in subprocess.run(["tasklist", "/fi", "imagename eq Overwatch.exe"], capture_output=True, text=True, errors="replace", creationflags=LOW).stdout
    workers = o.workers or able(3 if light else 8); say("Overwatch is open: going easy on the PC" if light else "using the full PC")
    tags = song_tags(o.song)
    title = re.sub(r"\s*[\(\[].*", "", tags.get("title") or re.sub(r"^\d+[ .-]+", "", os.path.splitext(os.path.basename(o.song))[0])).strip()
    name = re.sub(r'[<>:"/\\|?*]', "", o.name or f"{title} montage").strip(); out = os.path.join(OUT, name); os.makedirs(out, exist_ok=True)

    if not o.overwrite and (os.path.exists(os.path.join(out, f"{name} (1080p60).mp4")) or any(e.is_dir() for e in os.scandir(out))):    # never replace a finished montage by accident, or mix one into a folder of them
        k = 2
        while os.path.exists(os.path.join(OUT, f"{name} {k}")): k += 1
        name = f"{name} {k}"; out = os.path.join(OUT, name); os.makedirs(out)
    pool = [os.path.abspath(p) for p in o.clips] if o.clips else [p for p in kills.newest() if o.reuse or not set(kills.info(p)["montages"]) - {name}]
    ds = [kills.info(p) for p in pool]
    if not o.clips: ds = sorted(ds, key=lambda d: (-(d["score"] + (1.5 if d["fps"] == 60 else 0))))[:9]
    if not ds: sys.exit("Every saved clip has already been in a montage. Save new ones with Clutch, or choose older clips to use again (--clips or --reuse).")
    with ThreadPoolExecutor(4) as ex:
        for d, k in zip(ds, ex.map(kills.find_kills, ds)): d["kills"] = k
    for d in ds:
        if not d["kills"]: say("skipped, no kill found in it:", os.path.basename(d["path"]))
    ds = [d for d in ds if d["kills"]]
    if not ds: sys.exit("None of these clips has a kill the engine can find.")
    for i, d in enumerate(ds): d["id"] = re.sub(r"[^a-z0-9]", "", d["hero"].lower()) + str(i); d["score"] = d["score"] or .5 * len(d["kills"])
    by = {d["id"]: d for d in ds}
    for s in o.kill: c, j, f = re.fullmatch(r"(\w+):(\d+)=(\d+)", s).groups(); k = by[c]["kills"]; k[int(j) - 1] = (int(f), k[int(j) - 1][1], True); k.sort()
    for s in o.blur: c, r = s.split(":"); by[c].setdefault("blur", []).append([int(x) for x in r.split(",")])
    say(len(ds), "clips,", sum(len(d["kills"]) for d in ds), "kills,", sum(not k[2] for d in ds for k in d["kills"]), "estimated"); kill_sheet(ds, os.path.join(out, "kills.jpg"))

    progress("Listening to the song", 5)
    try: x = beats.decode(o.song)
    except Exception: sys.exit("That song file can't be played. Try another file, like an mp3 or m4a.")
    if len(x) < 20 * SR: sys.exit("That song is too short: it needs at least 20 seconds.")
    found, bpm, _ = beats.track(x); longest = o.length if o.start is None else min(o.length, beats.room(found, o.start) * 60 / bpm)   # near the end of the song it gets shorter
    P = rules.build(ds, 60 / bpm, longest); BT, bpm, drop, steady = beats.grid(x, o.drop, rules.DROP, P["END"], o.start)
    say(f"song {bpm:.1f} BPM, drop at {drop:.1f}s, {100 * steady:.0f}% of beats on a steady grid"); start = BT[0]; mus = x[int(start * SR):int((BT[-1] + .1) * SR)]; BT = BT - start
    bad = rules.problems(P, by)
    if bad: sys.exit("The plan has mistakes: " + "; ".join(bad[:5]))
    hits = sorted(b for _, a in P["S"] for b, _, h in a if h); mv = beats.snap(mus, BT, hits)
    P["S"] = [[c, [[mv.get(b, b) if h else b, f, h] for b, f, h in a]] for c, a in P["S"]]; N = int(BT[-1] * FPS)
    keep = {c for c, _ in P["S"]} | {i[2] for i in P["INS"]}
    json.dump(dict(P, clips={c: by[c] for c in keep}, song=os.path.abspath(o.song), drop=drop, bpm=bpm, seconds=N / FPS), open(os.path.join(out, "plan.json"), "w", encoding="utf-8"), indent=1)
    say(f"plan: {N / FPS:.1f}s, {len(P['S'])} shots, {len(hits)} hits, {len(keep)} clips"); youtube_text(title, tags.get("artist", ""), [by[c] for c in P["clips"]], os.path.join(out, "youtube.txt"))
    if o.plan: say("plan only. Look at kills.jpg, then run again without --plan:", out); return

    cache = os.path.join(OUT, ".cache"); clips = os.path.join(cache, "clips"); os.makedirs(clips, exist_ok=True)
    if os.name == "nt": ctypes.windll.kernel32.SetFileAttributesW(cache, 2)   # hidden
    base = os.path.join(cache, re.sub(r"[^A-Za-z0-9]+", "_", name) + f"_{zlib.crc32(name.encode()):08x}"); shutil.rmtree(base, ignore_errors=True)   # this engine's own cache. Plain letters: OpenCV can't save to a path like "beyoncé"
    for c in keep: by[c]["store"] = store(by[c], clips); os.makedirs(by[c]["store"], exist_ok=True); open(os.path.join(by[c]["store"], f"{os.getpid()}.use"), "w").close()
    setup(dict(P, clips={c: by[c] for c in keep}, BT=BT, melt=[], dup=[], energy=o.energy)); shared = dict(P, clips=G["clips"], BT=BT, energy=o.energy)
    for x in os.scandir(cache):                                # work left by a cancelled run
        if x.is_dir() and x.path != clips and time.time() - x.stat().st_mtime > 6 * 3600: shutil.rmtree(x.path, ignore_errors=True)
    tidy(clips)
    if shutil.disk_usage(OUT).free < 15e9: tidy(clips, True)
    if shutil.disk_usage(OUT).free < 15e9: sys.exit("Less than 15 GB free: make some room first.")
    progress("Preparing clips", 9); melt, dup = [], []
    for k in range(4):                                         # flicks change the pacing, which can ask for a few more frames
        real, gaps = needs(N); n = prepare(real, gaps, os.path.join(base, "work"), light); say(f"prepared {n} source frames"); m, u = flaws(gaps)
        if k and set(m) <= set(melt) and set(u) <= set(dup): break
        melt, dup = sorted(set(melt) | set(m)), sorted(set(dup) | set(u)); setup(dict(shared, melt=melt, dup=dup))
    real, gaps = needs(N); prepare(real, gaps, os.path.join(base, "work"), light); shutil.rmtree(base, ignore_errors=True); say(f"{len(melt)} camera flicks sped up, {len(dup)} doubled frames skipped")
    video = os.path.join(out, f"{name} (1080p60).mp4")
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(1) as side:
        pics = None if light else side.submit(thumbnails, title, [by[c] for c in P["clips"]], out)   # next to the rendering, unless a game is open
        wav = os.path.join(tmp, "a.wav"); soundtrack(mus, N, wav, o.start is None); e = np.linspace(0, N, workers * 3 + 1).astype(int)
        with ProcessPoolExecutor(workers, initializer=setup, initargs=(dict(shared, melt=melt, dup=dup),)) as ex: 
            work = [sum(1 + len(shot(n)[1]) for n in range(a, b)) for a, b in zip(e, e[1:])]   # heaviest part first, so no worker is left with a long one at the end
            jobs = {ex.submit(chunk, (k, e[k], e[k + 1], tmp)): k for k in sorted(range(len(work)), key=lambda k: -work[k])}; parts = [None] * len(work)
            for d, f in enumerate(as_completed(jobs), 1):
                if f.exception(): ex.shutdown(cancel_futures=True)
                parts[jobs[f]] = f.result(); progress("Editing the video", 62 + 30 * d / len(work))
        lst = os.path.join(tmp, "l.txt"); open(lst, "w", encoding="utf-8").write("".join("file '" + p.replace("\\", "/") + "'\n" for p in parts))
        subprocess.run([FF, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-i", wav, "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-af", "alimiter=limit=0.89:level=false:attack=2:release=60", "-ar", "48000", "-c:a", "aac", "-b:a", "320k", "-movflags", "+faststart", video], check=True, creationflags=LOW)
        say("rendered"); progress("Making thumbnails", 93); pics = pics.result() if pics else thumbnails(title, [by[c] for c in P["clips"]], out)
    progress("Checking the result", 95); phone = os.path.join(out, f"{name} (phone).mp4"); copy = lambda: subprocess.run([FF, "-y", "-v", "error", "-i", video, "-c:v", "libx264", "-preset", "medium", "-crf", "23", "-maxrate", "9M", "-bufsize", "18M", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", phone], creationflags=LOW)
    with ThreadPoolExecutor(1) as side:                        # the phone copy is made during the checks, and thrown away if one fails
        made = None if light else side.submit(copy); lines, bad = check(video, N, os.path.join(out, "check.jpg"))
    open(os.path.join(out, "report.txt"), "w", encoding="utf-8").write("\n".join(lines)); print("\n".join(lines))
    if not bad:
        progress("Making the phone copy", 97)
        if made: made.result()
        else: copy()
    if bad and os.path.exists(phone): os.remove(phone)
    for c in keep: os.remove(os.path.join(by[c]["store"], f"{os.getpid()}.use"))
    if not bad and not o.keep: tidy(clips)
    if not o.no_tag:                                           # last, so a cancelled montage never marks clips
        for c in keep: kills.mark_used(by[c]["path"], name)
        say(f"marked {len(keep)} clips as used in Clutch")
    say("FAILED: " + ", ".join(bad) if bad else "all checks passed", "->", out); progress("Done", 100)
    event(done=True, video=video, folder=out, thumbnails=[str(x) for x in pics], youtube=os.path.join(out, "youtube.txt"), failed_checks=bad); sys.exit(2 if bad and not EVENTS else 0)

def run():
    for x in (sys.stdout, sys.stderr): x.reconfigure(encoding="utf-8", errors="replace")   # song names go through here
    try: main()
    except SystemExit as e:
        if isinstance(e.code, str): event(error=e.code)
        raise
    except Exception as e: event(error=f"The montage stopped: {e}"); raise
