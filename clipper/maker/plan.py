"""The editing rules: turns kills into a beat-by-beat shot list. Change the feel of every future montage here.
A shot is [clip, [[beat, source frame, is_hit], ...]]; the next shot starts on the beat where this one ends."""
DROP = 8                 # beats of intro; the first kill lands on the drop
LEAD, TAIL = .53, .60    # seconds of game shown before the first and after the last kill of a shot
FASTEST = 3.05           # never rush between two kills faster than this many times real speed
SPLIT = 5.0              # a longer wait than this between kills becomes a cut

def order(clips):
    """Best clip opens the drop, second best closes; heroes alternate in between."""
    c = sorted(clips, key=lambda d: (-d["score"], -d["fps"]))
    if len(c) < 3: return c
    first, last, mid = c[0], c[1], c[2:]; out = [first]
    while mid:
        j = next((i for i, d in enumerate(mid) if d["hero"] != out[-1]["hero"]), 0); out.append(mid.pop(j))
    return out + [last]

def gap_beats(sec, spb, at):
    """Beats between two kills: as short as the speed limit allows, always landing on a beat."""
    if at % 1 == 0 and sec / (.5 * spb) <= 1.2: return .5
    for n in ([1, 2, 3, 4, 5, 6] if at % 1 == 0 else [.5, 1.5, 2.5, 3.5, 4.5]):
        if sec / (n * spb) <= FASTEST: return n
    return 6 if at % 1 == 0 else 5.5

def shots_of(d):
    """Split one clip's kills into shots; two kills within 0.12 s count as one hit."""
    out = []
    for f, hs, ok in d["kills"]:
        if out and f - out[-1][-1] < .12 * d["fps"]: continue
        if out and f - out[-1][-1] <= SPLIT * d["fps"]: out[-1].append(f)
        else: out.append([f])
    return out

def main_part(clips, spb):
    S, b, big = [], DROP - 1, [DROP]
    for d in clips:
        fps, runs = d["fps"], shots_of(d)
        for j, ks in enumerate(runs):
            lead = min(ks[0], int(LEAD * fps)); quick = len(runs) > 1 and j > 0 and b % 1 == .5
            a = [[b, ks[0] - lead, 0]]; b += .5 if quick else 1
            a.append([b, ks[0], 1])
            for p, q in zip(ks, ks[1:]): b += gap_beats((q - p) / fps, spb, b); a.append([b, q, 1])
            short = j < len(runs) - 1 and len(ks) == 1 and b % 1 == 0        # quick cut to the same clip's next kill
            t = .5 if short or b % 1 else 1
            tail = min(d["n"] - 4 - ks[-1], int(TAIL * fps * (.65 if t < 1 else 1)))
            if j == len(runs) - 1: big.append(b)
            b += t; a.append([b, ks[-1] + max(2, tail), 0]); S.append([d["id"], a])
    return S, b, big

def build(clips, spb, length):
    """clips: dicts with id, kills, fps, n, hero, score. Returns the full plan."""
    clips = order(clips); by = {d["id"]: d for d in clips}
    while True:
        S, b, big = main_part(clips, spb)
        F = next(x for x in range(int(-(-b // 1)), int(b) + 6) if x % 4 == 1 and x >= b)   # final kill then lands on a bar start
        if (F + 7) * spb <= length or len(clips) <= 2: break
        clips.remove(min(clips[1:], key=lambda d: d["score"])); by = {d["id"]: d for d in clips}
    # hold the longest-breathing ends a little longer so the finale starts where a new bar needs it
    extra = F - b; ends = [i for i, (c, a) in enumerate(S) if i == len(S) - 1 or S[i + 1][0] != c]
    add = {i: 0 for i in range(len(S))}; k = 0
    while extra > 0:
        q = min(1, extra); add[ends[::-1][k % len(ends)]] += q; extra -= q; k += 1
    shift = 0; old = {}
    for i, (c, a) in enumerate(S):
        for p in a: old[p[0]] = p[0] + shift; p[0] += shift
        if add[i]:
            shift += add[i]; a[-1][0] += add[i]; d = by[c]
            a[-1][1] = min(d["n"] - 4, a[-1][1] + int(.45 * add[i] * d["fps"]))
    big = {old.get(x, x) for x in big}
    allk = [(d["id"], f, hs) for d in clips for f, hs, ok in d["kills"]]
    # intro: slow teasers of the seconds before kills (never the kill), then flashes that double in speed
    slots = [(0, 2), (2, 3), (3, 4), (4, 4.5), (4.5, 5), (5, 5.5), (5.5, 6), (6, 6.25), (6.25, 6.5), (6.5, 6.75), (6.75, 7)]
    span = {2: .57, 1: .42, .5: .27, .25: .17}; seq = clips[1:] + clips[:1]; I = []; seen = {}
    for j, (p, q) in enumerate(slots):
        d = seq[j % len(seq)]; ks = [f for f, *_ in d["kills"]]; m = seen.get(d["id"], 0); seen[d["id"]] = m + 1
        w = int(span[q - p] * d["fps"]); e = ks[m % len(ks)] - int((.25 + .5 * (m // len(ks))) * d["fps"])
        if e - w < 3: e = w + 3
        I.append([d["id"], [[p, e - w, 0], [q, e, 0]]])
    # flashes of other clips in the fast middle of long waits
    ins, last, j = [], -9, 0
    for c, a in S:
        for (b0, f0, h0), (b1, f1, h1) in zip(a, a[1:]):
            if h0 and h1 and b1 - b0 >= 2 and b0 - last >= 3:
                pool = [x for x in allk if x[0] != c] or allk; o = pool[(j * 3 + 1) % len(pool)]; j += 1
                ins.append([b0 + 1.25, .25, o[0], o[1]]); last = b0
    # finale: every kill again as flashes, then the best kill slow, then a freeze
    best = max(clips, key=lambda d: d["score"]); ks = [x for x in best["kills"] if x[1]] or best["kills"]
    pick = ([x for x in ks if x[2]] or ks)[-1]; fk, fps = pick[0], best["fps"]
    others = [x for x in allk if not (x[0] == best["id"] and x[1] == fk)] or allk; stride = max(1, len(others) // 6)
    fl = [others[(i * stride) % len(others)] for i in range(6)]; at = [F, F + .5, F + 1, F + 1.25, F + 1.5, F + 1.75, F + 2]; Z = []
    for i, (c, f, hs) in enumerate(fl):
        L = at[i + 1] - at[i]; n = int((.3 if L == .5 else .17) * by[c]["fps"]); hit = int(at[i] % 1 == 0)
        f0 = f if hit else max(0, f - 2 * by[c]["fps"] // 30); Z.append([c, [[at[i], f0, hit], [at[i + 1], min(by[c]["n"] - 4, f0 + n), 0]]])
    K = F + 3; e = min(best["n"] - 5, fk + int(.43 * fps))
    Z.append([best["id"], [[F + 2, max(0, fk - int(.33 * fps)), 0], [K, fk, 1], [K + 2, e, 0], [K + 4, e + 1, 0]]])
    big.add(K)
    return dict(S=I + S + Z, INS=ins, BIG=sorted(big), FINAL=K, END=K + 4, clips=[d["id"] for d in clips])

def problems(plan, by):
    """Mistakes a plan must never have."""
    out = []; S = plan["S"]
    for (c, a), (c2, a2) in zip(S, S[1:]):
        if abs(a[-1][0] - a2[0][0]) > 1e-6: out.append(f"gap or overlap at beat {a[-1][0]}")
    for c, a in S:
        for (b0, f0, _), (b1, f1, _) in zip(a, a[1:]):
            if b1 <= b0 or f1 < f0: out.append(f"{c}: time runs backwards at beat {b0}")
        if a[0][1] < 0 or a[-1][1] >= by[c]["n"]: out.append(f"{c}: outside the clip")
    for c, a in S:
        for b, f, h in a:
            if h and b * 2 % 1: out.append(f"{c}: kill off the beat at {b}")
    return out
