"""Song side: decoding, beat tracking, finding the drop. Lifted from the 82 92 montage."""
import subprocess, sys
import numpy as np
from . import QUIET as LOW, ffmpeg
SR = 48000
FF = ffmpeg()

def onsets(x):
    m = x.mean(1); hop, n = 120, 1024
    fr = np.lib.stride_tricks.sliding_window_view(np.pad(m, n // 2), n)[::hop] * np.hanning(n).astype(np.float32)
    mag = np.log1p(30 * np.abs(np.fft.rfft(fr, axis=1))); d = np.maximum(0, np.diff(mag, axis=0, prepend=mag[:1]))
    lo, al = d[:, :4].mean(1), d.mean(1); return lo / lo.std() + al / al.std(), SR / hop

def snap(x, bt, HITS):
    """Returns {old beat: new beat} for hits whose own beat is weak but which have a strong drum close by."""
    on, r = onsets(x); mv = {}
    for h in HITS:
        t = np.interp(h, np.arange(len(bt)), bt); pk = lambda a, b: (lambda i, j: (on[i:j].max(), (i + on[i:j].argmax()) / r))(int((t + a) * r), int((t + b) * r) + 1)
        here, (best, at) = pk(-.02, .02)[0], pk(-.13, .13)
        print(f"  hit {h}: on the beat {here:.1f}, strongest near {best:.1f} at {1000 * (at - t):+.0f} ms", end="")
        if best > 1.5 * here and abs(at - t) > .03:
            mv[h] = float(np.interp(at, bt, np.arange(len(bt)))); print(f"  -> moved to {mv[h]:.3f}", end="")
        print()
    return mv

def decode(path, start=None, dur=None, stream=0):
    cmd = [FF, "-v", "error"] + (["-ss", str(start)] if start else []) + ["-i", str(path)]
    cmd += (["-t", str(dur)] if dur else []) + ["-map", f"0:a:{stream}", "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"]
    raw = subprocess.run(cmd, stdout=subprocess.PIPE, check=True, creationflags=LOW).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, 2).copy()

def track(x, lo=70, hi=140, prior=92):
    """Tempo by autocorrelation of spectral flux, then dynamic-programming beat tracking."""
    m = x.mean(1); hop, n = 480, 2048
    fr = np.lib.stride_tricks.sliding_window_view(np.pad(m, n // 2), n)[::hop]
    win = np.hanning(n).astype(np.float32); mag = []
    for i in range(0, len(fr), 2000):
        mag.append(np.log1p(30 * np.abs(np.fft.rfft(fr[i:i + 2000] * win, axis=1))[:, :400]))
    mag = np.vstack(mag); r = SR / hop
    d = np.maximum(0, np.diff(mag, axis=0, prepend=mag[:1]))
    on = d.mean(1) + 1.5 * d[:, :8].mean(1)
    k = int(r); on = np.maximum(0, on - np.convolve(on, np.ones(k) / k, "same")); on /= on.std() + 1e-9
    ac = np.fft.irfft(np.abs(np.fft.rfft(on, 2 * len(on))) ** 2)
    lags = np.arange(int(r * 60 / hi), int(r * 60 / lo) + 1); bpm = 60 * r / lags
    sc = (ac[lags] + .5 * ac[2 * lags]) * np.exp(-.5 * (np.log2(bpm / prior) / .4) ** 2)
    j = int(sc.argmax()); P = float(lags[j])
    if 0 < j < len(lags) - 1:
        a, b, c = sc[j - 1:j + 2]; P += .5 * (a - c) / (a - 2 * b + c)
    s = on.copy(); back = np.full(len(on), -1)
    w = np.arange(-int(P * 1.6), -int(P * .6)); pen = -90 * np.log(-w / P) ** 2
    for t in range(int(P * 1.6), len(on)):
        q = s[t + w] + pen; b = int(q.argmax())
        if q[b] > 0: s[t] += q[b]; back[t] = t + w[b]
    t = len(s) - int(P) + int(s[-int(P):].argmax()); out = []
    while t >= 0: out.append(t); t = back[t]
    beats = np.array(out[::-1]) / r
    low = np.array([d[max(0, int(b * r) - 3):int(b * r) + 4, :8].sum() for b in beats])
    return beats, 60 * r / P, low

def pick_drop(x, beats, low, want, DROP, END):
    if want is not None: return int(np.abs(beats - want).argmin())
    phase = int(np.argmax([low[p::4].mean() for p in range(4)]))   # strongest low-end beat = bar start
    e = np.array([np.sqrt((x[int(a * SR):int(b * SR)] ** 2).mean()) for a, b in zip(beats, beats[1:])])
    best, bi = -1e9, None
    for i in range(DROP, len(beats) - (END - DROP) - 1):
        # biggest step up in energy that then holds; bar starts win close calls
        v = .5 * e[i:i + 16].mean() + .5 * e[i:i + 2].mean() - .8 * e[i - 4:i].mean() - .2 * e[i - 1] + .03 * e.mean() * ((i - phase) % 4 == 0)
        if v > best: best, bi = v, i
    if bi is None: sys.exit("Song is too short for this edit.")
    near = low[bi:bi + 4]                          # snap to the first full-strength kick
    return bi + int(np.argmax(near >= .85 * near.max()))

def room(beats, start):
    """Beats left in the song after the one nearest to start."""
    return len(beats) - 1 - int(np.abs(beats - start).argmin())

def grid(x, want, DROP, END, start=None):
    """Steady beat times for the montage, starting DROP beats before the drop, or on the beat nearest to start."""
    beats, bpm, low = track(x)
    if start is not None and END > room(beats, start): sys.exit("There isn't enough of the song left after your start point. Start earlier, or choose fewer clips.")
    d = pick_drop(x, beats, low, want, DROP, END) if start is None else len(beats) - 1 - room(beats, start) + DROP
    if d < DROP or d - DROP + END + 1 > len(beats): sys.exit("The drop is too close to the start or end of the song for this length. Try --drop or a shorter --length.")
    sel = beats[d - DROP:d - DROP + END + 1]; k = np.arange(len(sel)); w = np.ones(len(sel), bool)
    for _ in range(4):
        g = np.polyval(np.polyfit(k[w], sel[w], 1), k); w = np.abs(sel - g) < .03
        if w.sum() < 4: break
    steady = float(w.mean())
    if steady > .8: sel = g
    return sel, bpm, float(beats[d]), steady
