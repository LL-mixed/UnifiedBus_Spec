"""figvec -- structural vectoriser: flat-colour / line-art diagram bitmap -> TikZ.

Pipeline: palette -> text glyph extraction (Vision OCR boxes) -> per colour:
solid shapes (opening) -> H/V strokes (run grouping) -> residual (skeleton paths /
contour shapes) -> TikZ; text calibrated from a probe render; verify vs original.
Coordinates: source pixels (x right, y down -> emitted as -y).
"""
import json, math, os, re, shutil, subprocess, sys, unicodedata
import numpy as np
import cv2
from scipy import ndimage
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import load_png, ocr, art, print_art

XELATEX = os.path.expanduser("~/texlive/bin/universal-darwin/xelatex")
REPO = "/Volumes/repos/docs/ub_spec2.1"
TMPDIR = "/tmp/svgpilot/fkwork"
PT_PER_BP = 72.27 / 72.0


def hexc(c):
    return "%02X%02X%02X" % tuple(int(round(min(255, max(0, v)))) for v in c)


# ------------------------------------------------------------------ palette
def thick_pct(mask, q):
    """q-th percentile (over ink pixels) of the local thickness estimate used by max_thickness."""
    m = np.pad(mask, 1, constant_values=False)
    d = 2.0 * ndimage.distance_transform_edt(m)[1:-1, 1:-1]
    return float(np.percentile(d[mask], q)) if mask.any() else 0.0


_CONF_SETS = [
    ("B", "R", "P"), ("D", "O", "0", "Q", "U"), ("G", "C", "6", "E"), ("S", "5"), ("Z", "2"), ("I", "l", "1", "|", "t"),
    ("U", "V", "Y"), ("N", "M", "W"), ("K", "X"), ("A", "4"), ("E", "F"), ("T", "Y", "F"), ("J", "U"), ("b", "h", "k"),
    ("n", "m", "r"), ("c", "e", "o"), ("a", "o", "e"), ("u", "v", "y"), ("x", "z"), ("3", "8", "9"), ("5", "6"),
]


def _dashed_rule(mask):
    """True for a component made of >= 3 equal short bars stacked across it with empty gaps:
    a piece of a dotted / dashed rule (a letter never has three unconnected bars)."""
    for m in (mask, mask.T):
        h, w = m.shape
        if h < 10 or w < 6:
            continue
        full = m.sum(axis=1) >= 0.8 * w
        blocks = []
        r = 0
        while r < h:
            if full[r]:
                e = r
                while e + 1 < h and full[e + 1]:
                    e += 1
                blocks.append((r, e + 1))
                r = e + 1
            else:
                r += 1
        if len(blocks) >= 3 and max(e - b for b, e in blocks) <= 5:
            if not any(m[e1:b2].any() for (b1, e1), (b2, e2) in zip(blocks, blocks[1:])):
                return True
    return False


def _glyph_groups(comps, text, masks=None):
    """comps: [(x, y, w, h, area)] ink components of one OCR box (any common frame);
    masks: the components' own pixel masks (same order) or None.
    Drops rule / border fragments caught by the box and splits a row of widely spaced digits into
    its numbers.  Returns (comps, groups) with groups = None, or the group index of every returned
    component when the row was split."""
    big = [c for c in comps if c[3] >= 8 and c[2] >= 3]
    if not big:
        return comps, None

    def solid(c):
        x, y, w, h, a = c
        return max(w, h) > 6 and a >= 0.85 * w * h     # a filled rectangle: a rule piece, or a plain stem

    flats = [c for c in comps if solid(c) and c[2] >= 2.5 * c[3]]
    bars = [c for c in comps if solid(c) and c[3] >= 1.6 * c[2]]
    wide = [c for c in big if c[2] > 0.35 * c[3]]
    stubs = []
    if wide:                                          # a narrow piece sticking out of the band of the real glyphs:
        wt, wb = min(c[1] for c in wide), max(c[1] + c[3] for c in wide)   # a rule end under a digit ('15' above
        stubs = [c for c in big if c[2] <= max(4.0, 0.35 * c[3])           # a cell border), not a letter
                 and (c[1] < wt - 3 or c[1] + c[3] > wb + 3)]
    big = [c for c in big if c not in stubs]
    # a rule running along the top (bottom) edge of a wide component, with the next row's type hanging under
    # it ('T'-like letters have their bar grown to the stem, no empty row below it)
    others = [c for c in big if c[2] < 1.5 * c[3]]
    if masks is not None and others:
        hh = max(c[3] for c in others)
        more = []
        for k, c in enumerate(comps):
            if c not in big or c in stubs or c[2] < 1.5 * hh or c[2] <= 1.5 * c[3]:
                continue
            M = masks[k].astype(bool)
            for edge in (M[:2], M[::-1][:2]):
                if edge.mean(axis=1).max() >= 0.85 and M[2:5].mean() < 0.30:
                    more.append(c)
                    break
        if more:
            stubs = stubs + more
            big = [c for c in big if c not in more]
    rest = [c for c in big if c not in flats and c not in bars]
    if rest:
        top = min(c[1] for c in rest)
        bot = max(c[1] + c[3] for c in rest)           # text band without the rule pieces
    else:
        top = min(c[1] for c in big)
        bot = max(c[1] + c[3] for c in big)
    hb = float(bot - top)
    drop = set(stubs)
    for k, c in enumerate(comps):
        if masks is not None and _dashed_rule(masks[k]):
            drop.add(c)                                # a dotted / dashed rule piece
    for c in flats:
        if c[2] >= 0.6 * hb:                           # wider than any dash of this text: a rule piece
            drop.add(c)
    # a stem the OCR left out of the text (the dropped first 'I' of "Interrupt") is not a border: it is
    # as high as the text band and sits a glyph gap away from the text, with no further glyph beyond it
    hs = sorted(c[3] for c in rest) or sorted(c[3] for c in big)
    tall = hs[int(0.75 * (len(hs) - 1))]
    em = tall / (0.72 if re.search("[A-Z0-9bdfhkl|([]", text or "") else 0.52)

    def beside(c, side):
        x, y, w, h, a = c
        near = [b for b in rest if (b[0] >= x + w if side == 0 else b[0] + b[2] <= x)]
        if not near:
            return False
        gap = (min(b[0] for b in near) - (x + w)) if side == 0 else (x - max(b[0] + b[2] for b in near))
        ov = min(y + h, max(b[1] + b[3] for b in near)) - max(y, min(b[1] for b in near))
        return -1 <= gap <= 0.30 * em and ov >= 0.7 * h

    nb = sum((text or "").count(ch) for ch in "Il1|ij!")   # plain stems the text itself may have
    for c in sorted(bars, key=lambda c: -c[3]):
        if len([b for b in bars if b not in drop]) <= nb:
            break
        if 0.70 * hb <= c[3] <= 1.25 * hb and c[2] <= 0.30 * c[3] and (beside(c, 0) or beside(c, 1)):
            continue                                   # a stem glyph: part of the text
        drop.add(c)                                    # more stems than letters: a border piece
    kept = []
    for c in comps:
        x, y, w, h, a = c
        if c in drop:
            continue
        if len(big) >= 2 and ((w >= 2.5 * hb and h <= 4) or (h >= 1.45 * hb and w <= 4)):
            continue                                   # a rule or border inside the box
        thin = h < 8 or w < 3                   # anything below glyph size (a dot, a dash, a speck)
        cy = y + h / 2.0
        if thin and (cy < top - 0.10 * hb or cy > bot + 0.10 * hb):
            near_band = top - 0.25 * hb <= cy <= bot + 0.25 * hb    # an i / j dot sits close to its stem;
            stacked = near_band and any(b is not c and min(x + w, b[0] + b[2]) - max(x, b[0]) >= 0.5 * min(w, b[2])
                                        for b in big)                # a speck of the next row sits further off
            if max(w, h) >= 0.5 * hb or not stacked:
                continue                               # a dash / border away from the text band
        kept.append(c)
    kbig = [c for c in kept if c[3] >= 8 and c[2] >= 3]
    if not kbig or not (text or "").strip():
        return kept, None
    if not re.fullmatch(r"[0-9OoIl|,\s]+", text.strip()):
        return kept, None                              # words are never split by gaps
    kept.sort(key=lambda c: c[0])
    groups, gid, prev = [], -1, None
    for c in kept:
        if prev is None or c[0] - prev >= 0.33 * em:
            gid += 1
        groups.append(gid)
        prev = c[0] + c[2] if prev is None else max(prev, c[0] + c[2])
    if gid < 1:
        return kept, None
    return kept, groups


def max_thickness(mask):
    if not mask.any():
        return 0.0
    # 2 x distance to the nearest background pixel (inside a zero border) ~ line thickness + 1 px;
    # cv2 5.1 distanceTransform returns garbage on this machine, hence scipy
    return 2.0 * float(ndimage.distance_transform_edt(np.pad(mask, 1, constant_values=False)).max())


def thick_map(mask):
    """local ink thickness of every pixel of a mask: 2 x the distance to the nearest background pixel
    (inside a zero border), ~ line thickness + 1 px; 0 where there is no ink."""
    if not mask.any():
        return np.zeros(mask.shape, np.float32)
    return 2.0 * ndimage.distance_transform_edt(np.pad(mask, 1, constant_values=False))[1:-1, 1:-1]


INK_MAX = 222        # a pixel whose darkest channel is at least this bright carries no ink
SOFT = {"p027_f0"}              # line art whose strokes are soft (a re-sampled bitmap): drawn as nested bands of tone
SOFT_DARK = (-0.75, -0.5, -0.25)         # soft strokes: zones darker than the colour itself (type over a tint)
SOFT_LEVELS = (0.87, 0.62, 0.42, 0.27)     # soft strokes: zones of distance towards white (0 = the colour, 1 = white), rim to core
SOFT_OWN = 0.12                            # soft strokes: the zone of a family's own colour, +/- this far on the axis colour -> white

def assign(img, cen):
    flat = img.reshape(-1, 3).astype(np.float32)
    white = flat.min(axis=1) >= 236
    if len(cen) == 0:
        return np.full(img.shape[:2], -1, np.int16)
    d = ((flat[:, None, :] - cen[None, :, :]) ** 2).sum(axis=2)
    lab = d.argmin(axis=1).astype(np.int16)
    far = np.sqrt(d.min(axis=1)) > 110          # nearer to white than to any palette colour
    lab[white | far] = -1
    return lab.reshape(img.shape[:2])


def palette(img, kmax=12, maxdist=40.0, seed=1):
    """k-means on non-white pixels, then drop thin fringe clusters that lie between
    two larger colours (or white): antialiasing blends, not real colours."""
    H, W = img.shape[:2]
    flat = img.reshape(-1, 3).astype(np.float32)
    ink = flat[(flat.min(axis=1) < 236)]
    if len(ink) == 0:
        return np.zeros((0, 3), np.float32), np.full((H, W), -1, np.int16)
    rng = np.random.default_rng(seed)
    samp = ink[rng.choice(len(ink), min(len(ink), 120000), replace=False)]
    cen = None
    cv2.setRNGSeed(int(seed))                     # reproducible clustering
    for k in range(1, kmax + 1):
        crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 40, 0.5)
        _, lab, cen = cv2.kmeans(samp, k, None, crit, 4, cv2.KMEANS_PP_CENTERS)
        d = np.sqrt(((samp - cen[lab.ravel()]) ** 2).sum(axis=1))
        if np.percentile(d, 95) <= maxdist:
            break
    cen = cen.astype(np.float32)
    lab = assign(img, cen)
    for _ in range(12):
        cnt = np.bincount(lab[lab >= 0] + 1, minlength=cen.shape[0] + 1)[1:]
        share = cnt / float(H * W)
        if cen.shape[0] <= 1:
            break
        order = list(np.argsort(-share))
        dropped = False
        for pos in range(len(order) - 1, 0, -1):
            i = order[pos]
            if share[i] >= 0.02:                       # candidates: clusters below 2 % of the image
                continue
            mi = (lab == i)
            if not mi.any() or thick_pct(mi, 97) > 3.5:      # fringe pixels are 1-2 px thick almost everywhere
                continue
            pts = img[mi].astype(np.float32)
            ends = [cen[a] for a in order[:pos]] + [np.full(3, 255.0, np.float32)]
            drop = False
            for ia in range(len(ends)):
                for ib in range(ia + 1, len(ends)):
                    a, b = ends[ia], ends[ib]
                    ab = b - a; L2 = float((ab ** 2).sum())
                    if L2 < 400:
                        continue
                    t = ((pts - a) @ ab) / L2
                    if t.mean() <= 0.04 or t.mean() >= 0.96:
                        continue
                    perp = np.sqrt(np.maximum(0, ((pts - a) ** 2).sum(axis=1) - (t * t) * L2))
                    if np.median(perp) >= 24:
                        continue
                    # a fringe of blends spreads along the segment; a real thin light line has one colour
                    spread = float(np.percentile(t, 75) - np.percentile(t, 25))
                    if share[i] < 0.006 or (share[i] < 0.02 and spread > 0.06 and np.median(perp) < 10):
                        drop = True; break
                if drop:
                    break
            if drop:
                cen = np.delete(cen, i, axis=0)
                lab = assign(img, cen)
                dropped = True
                break
        if not dropped:
            break
    return cen, lab


# ------------------------------------------------------------------ strokes
def runs_of(row, lmin):
    idx = np.flatnonzero(np.diff(np.concatenate(([0], row.astype(np.int8), [0]))))
    starts, ends = idx[0::2], idx[1::2]
    return [(int(a), int(b - 1)) for a, b in zip(starts, ends) if b - a >= lmin]


def strokes(M, lmin=6, axis=0):
    """runs grouped along the scan direction. axis=0: horizontal strokes (scan rows).
    A run joins an active group when it overlaps the group's core (most common extent);
    groups whose extent grows/shrinks steadily (arrowheads, wedges) are discarded.
    returns list of dict(x0,x1,y0,y1) in image coords."""
    if axis == 1:
        M = M.T
    active, groups = [], []
    for y in range(M.shape[0]):
        rr = runs_of(M[y], lmin)
        used = [False] * len(rr)
        nxt = []
        for g in active:
            best = None
            cx0, cx1 = g["core"]
            for i, (a, b) in enumerate(rr):
                if used[i]:
                    continue
                ov = min(b, cx1) - max(a, cx0) + 1
                if ov < 0.6 * min(b - a + 1, cx1 - cx0 + 1) or ov < 0.4 * max(b - a + 1, cx1 - cx0 + 1):
                    continue
                if best is None or ov > best[1]:
                    best = (i, ov)
            if best is not None:
                used[best[0]] = True
                e = rr[best[0]]
                g["mem"].append(e)
                g["y1"] = y
                if g["mem"].count(e) > g["mem"].count(g["core"]):
                    g["core"] = e
                nxt.append(g)
            else:
                groups.append(g)
        for i, e in enumerate(rr):
            if not used[i]:
                nxt.append(dict(core=e, mem=[e], y0=y, y1=y))
        active = nxt
    out = []
    for g in groups + active:
        lens = [b - a for a, b in g["mem"]]
        tapered = len(lens) >= 4 and abs(lens[0] - lens[-1]) >= max(4.0, 0.3 * max(lens)) and (all(lens[i + 1] >= lens[i] for i in range(len(lens) - 1)) or all(lens[i + 1] <= lens[i] for i in range(len(lens) - 1)))
        if tapered:
            continue
        x0, x1 = g["core"]
        d = dict(x0=x0, x1=x1, y0=g["y0"], y1=g["y1"])
        if axis == 1:
            d = dict(x0=d["y0"], x1=d["y1"], y0=d["x0"], y1=d["x1"])
        out.append(d)
    return out


def cov(img, c, bg=None):
    c = np.asarray(c, np.float32)
    bg = np.full(3, 255.0, np.float32) if bg is None else np.asarray(bg, np.float32)
    ab = c - bg; L2 = float((ab ** 2).sum())
    if L2 < 1:
        return np.zeros(img.shape[:2], np.float32)
    return np.clip(((img.astype(np.float32) - bg) @ ab) / L2, 0.0, 1.0)


# ------------------------------------------------------------------ skeleton
def skeleton(mask):
    img = (mask.astype(np.uint8))
    changed = True
    while changed:
        changed = False
        for step in (0, 1):
            P = np.pad(img, 1)
            p2 = P[:-2, 1:-1]; p3 = P[:-2, 2:]; p4 = P[1:-1, 2:]; p5 = P[2:, 2:]
            p6 = P[2:, 1:-1]; p7 = P[2:, :-2]; p8 = P[1:-1, :-2]; p9 = P[:-2, :-2]
            seq = [p2, p3, p4, p5, p6, p7, p8, p9, p2]
            B = sum(s.astype(np.uint8) for s in seq[:8])
            A = sum(((seq[k] == 0) & (seq[k + 1] == 1)).astype(np.uint8) for k in range(8))
            if step == 0:
                c1 = ((p2 & p4 & p6) == 0) & ((p4 & p6 & p8) == 0)
            else:
                c1 = ((p2 & p4 & p8) == 0) & ((p2 & p6 & p8) == 0)
            rem = (img == 1) & (B >= 2) & (B <= 6) & (A == 1) & c1
            if rem.any():
                img[rem] = 0; changed = True
    return img.astype(bool)


NB8 = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]


def thin1(sk):
    """Zhang-Suen leaves even-width strokes two pixels thick; drop pixels whose
    neighbours form one connected arc, so the result is 8-connected and 1 px wide."""
    P = np.pad(sk.astype(bool), 1)
    ring = [(-1, -1), (-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1)]
    ys, xs = np.nonzero(P[1:-1, 1:-1])
    for it in range(40):
        removed = 0
        order = range(len(ys)) if it % 2 == 0 else range(len(ys) - 1, -1, -1)
        for i in order:
            y, x = ys[i], xs[i]
            if not P[y + 1, x + 1]:
                continue
            nb = [bool(P[y + 1 + dy, x + 1 + dx]) for dy, dx in ring]
            k = sum(nb)
            if k < 2 or k > 6:
                continue
            if sum(1 for j in range(8) if nb[j] and not nb[j - 1]) == 1:
                P[y + 1, x + 1] = False
                removed += 1
        if removed == 0:
            break
    return P[1:-1, 1:-1]


def trace_paths(sk):
    """skeleton (bool) -> list of paths [(x,y), ...] between nodes (endpoints/junctions)."""
    H, W = sk.shape
    pts = set(zip(np.nonzero(sk)[0].tolist(), np.nonzero(sk)[1].tolist()))
    deg = {}
    for (y, x) in pts:
        deg[(y, x)] = sum(1 for dy, dx in NB8 if (y + dy, x + dx) in pts)
    nodepx = {p for p in pts if deg[p] != 2}
    # union node pixels that touch (junction blobs)
    parent = {p: p for p in nodepx}
    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]; a = parent[a]
        return a
    for (y, x) in nodepx:
        for dy, dx in NB8:
            q = (y + dy, x + dx)
            if q in nodepx:
                ra, rb = find((y, x)), find(q)
                if ra != rb:
                    parent[rb] = ra
    node_of = {p: find(p) for p in nodepx}
    edges = {}
    for p in nodepx:
        for dy, dx in NB8:
            q = (p[0] + dy, p[1] + dx)
            if q in pts and deg[q] == 2:
                path = [p, q]; prev = p; cur = q
                while True:
                    nxts = [(cur[0] + dy2, cur[1] + dx2) for dy2, dx2 in NB8]
                    nxts = [r for r in nxts if r in pts and r != prev and not (deg[r] == 2 and r in path)]
                    if not nxts:
                        break
                    nxt = nxts[0] if len(nxts) == 1 else min(nxts)
                    path.append(nxt)
                    if deg[nxt] != 2:
                        break
                    prev, cur = cur, nxt
                a = node_of[p]; b = node_of.get(path[-1], None)
                if b is None:
                    continue
                key = (a, b) if a <= b else (b, a)
                if key[0] == key[1] and len(path) <= 3:
                    continue
                edges.setdefault(key, []).append(path if a <= b else path[::-1])
    paths = []
    for key, lst in edges.items():
        lst.sort(key=len, reverse=True)
        paths.append((key[0], key[1], lst[0]))
        for extra in lst[1:]:
            if len(extra) > 12:
                paths.append((key[0], key[1], extra))
    # isolated cycles (all deg 2)
    used = set()
    for _, _, p in paths:
        used.update(p)
    rest = [p for p in pts if p not in used]
    restset = set(rest)
    while rest:
        start = rest[0]; path = [start]; cur = start; prev = None
        while True:
            nxts = [(cur[0] + dy, cur[1] + dx) for dy, dx in NB8]
            nxts = [r for r in nxts if r in restset and r != prev]
            if not nxts:
                break
            nxt = nxts[0] if len(nxts) == 1 else min(nxts)
            if nxt == start:
                break
            path.append(nxt); prev, cur = cur, nxt
            if nxt in path[:-1]:
                break
        for p in path:
            restset.discard(p)
        rest = [p for p in rest if p in restset]
        if len(path) > 3:
            paths.append((start, start, path))
    return paths


def rare_colours(img, cen, min_px=120, far=45.0):
    """centres of the colours the palette has no place for: the ink pixels farther than `far` from every
    palette colour (a small badge, a narrow tinted band - too few pixels for a cluster of their own), grouped
    in up to 6 clusters; those with fewer than min_px pixels are left out"""
    flat = img.reshape(-1, 3).astype(np.float32)
    ink = flat[flat.min(axis=1) < 236]
    if not len(ink) or not len(cen):
        return np.zeros((0, 3), np.float32)
    d = np.sqrt(((ink[:, None, :] - np.asarray(cen, np.float32)[None]) ** 2).sum(axis=2)).min(axis=1)
    px = ink[d > far]
    if len(px) < min_px:
        return np.zeros((0, 3), np.float32)
    k = int(min(6, max(1, len(px) // 400)))
    cv2.setRNGSeed(1)
    _, lab_, c2 = cv2.kmeans(px, k, None, (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 2.0), 3, cv2.KMEANS_PP_CENTERS)
    keep = np.bincount(lab_.ravel(), minlength=k) >= min_px
    return c2[keep].astype(np.float32)


def prune(paths, minlen):
    """remove short spurs at junctions (paths with a junction end and short length)."""
    changed = True
    paths = list(paths)
    while changed:
        changed = False
        cnt = {}
        for a, b, p in paths:
            cnt[a] = cnt.get(a, 0) + 1; cnt[b] = cnt.get(b, 0) + 1
        keep = []
        for a, b, p in paths:
            if a != b and len(p) < minlen and (cnt.get(a, 0) > 1 or cnt.get(b, 0) > 1):
                changed = True
                continue
            keep.append((a, b, p))
        paths = keep
    return paths


def extend_ends(pts, e):
    """prolong an open polyline by e px at both ends (skeleton ends stop half a stroke width short)."""
    if len(pts) < 2 or e <= 0:
        return list(pts)
    out = [tuple(map(float, p)) for p in pts]
    (x0, y0), (x1, y1) = out[0], out[1]
    L = math.hypot(x1 - x0, y1 - y0)
    if L > 0:
        out[0] = (x0 - e * (x1 - x0) / L, y0 - e * (y1 - y0) / L)
    (x0, y0), (x1, y1) = out[-1], out[-2]
    L = math.hypot(x1 - x0, y1 - y0)
    if L > 0:
        out[-1] = (x0 - e * (x1 - x0) / L, y0 - e * (y1 - y0) / L)
    return out


def path_polylines(mask, prune_px=5.0):
    sk = thin1(skeleton(mask))
    paths = trace_paths(sk)
    paths = prune(paths, prune_px)
    dt = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 3)
    out = []
    for a, b, p in paths:
        arr = np.array([[x, y] for y, x in p], np.int32).reshape(-1, 1, 2)
        ap = cv2.approxPolyDP(arr, 1.0, False).reshape(-1, 2)
        w = float(np.median([2 * dt[y, x] for y, x in p])) if len(p) else 2.0
        if len(p) < 3 and len(ap) < 2:
            continue
        closed = (a == b)
        out.append(dict(pts=[(int(x), int(y)) for x, y in ap], width=max(0.8, w), closed=closed, n=len(p)))
    return out


# ------------------------------------------------------------------ shapes
def model_mask(kind, params, shape, ss=4):
    H, W = shape
    big = np.zeros((H * ss, W * ss), np.uint8)
    if kind == "poly":
        cv2.fillPoly(big, [np.round((np.asarray(params, np.float64) + 0.5) * ss).astype(np.int32)], 1)
    elif kind == "ellipse":
        cx, cy, rx, ry = params
        cv2.ellipse(big, (int(round((cx + 0.5) * ss)), int(round((cy + 0.5) * ss))),
                    (int(round(rx * ss)), int(round(ry * ss))), 0, 0, 360, 1, -1)
    return big.reshape(H, ss, W, ss).mean(axis=(1, 3))


def soft_iou(m, model):
    m = m.astype(np.float64)
    return float(np.minimum(m, model).sum() / max(1e-9, np.maximum(m, model).sum()))


def rrect_poly(x0, y0, x1, y1, r):
    pts = []
    for (cx, cy, a0) in ((x1 - r, y0 + r, -90), (x1 - r, y1 - r, 0), (x0 + r, y1 - r, 90), (x0 + r, y0 + r, 180)):
        for a in range(a0, a0 + 91, 15):
            pts.append((cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a))))
    return pts


def axis_aligned(poly, tol=2.5):
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        if abs(a[0] - b[0]) > tol and abs(a[1] - b[1]) > tol:
            return False
    return True


def subpix_rect(img, col, x0, y0, x1, y1, bgfun=None):
    """refine an axis-aligned rectangle (x1,y1 exclusive) to sub-pixel edges using coverage."""
    x0, y0, x1, y1 = int(x0), int(y0), int(x1), int(y1)
    H, W = img.shape[:2]
    t = cov(img, col)
    fr = slice(int(y0 + 0.2 * (y1 - y0)), int(y0 + 0.8 * (y1 - y0)))
    fc = slice(int(x0 + 0.2 * (x1 - x0)), int(x0 + 0.8 * (x1 - x0)))
    L = x0 - float(t[fr, x0 - 1].mean()) if x0 >= 1 else x0
    R = x1 + float(t[fr, x1].mean()) if x1 < W else x1
    T = y0 - float(t[y0 - 1, fc].mean()) if y0 >= 1 else y0
    B = y1 + float(t[y1, fc].mean()) if y1 < H else y1
    return L, T, R, B


def outline(mask, delta=0.5, ss=8, eps=1.0):
    """outlines of a mask, pushed `delta` px outward, in mask pixel coords (pixel p spans [p,p+1)).
    returns (list_of_outer_contours, holes_per_outer) with float (x,y) vertices."""
    big = cv2.resize(mask.astype(np.uint8), (mask.shape[1] * ss, mask.shape[0] * ss), interpolation=cv2.INTER_NEAREST)
    k = int(round(delta * ss))
    if k > 0:
        big = cv2.dilate(big, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * k + 1, 2 * k + 1)))
    cnts, hier = cv2.findContours(big, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if len(cnts) == 0:
        return [], []
    hier = hier[0]
    def tr(c):
        c = cv2.approxPolyDP(c, eps * ss, True).reshape(-1, 2).astype(np.float64)
        return [((p[0] + 0.5) / ss, (p[1] + 0.5) / ss) for p in c]
    n = len(cnts)
    holes = [[] for _ in range(n)]
    for i in range(n):
        j = hier[i][3]
        if j >= 0:
            holes[j].append(tr(cnts[i]))
    outers = [(i, tr(cnts[i])) for i in range(n) if hier[i][3] < 0]
    return outers, holes


def poly_area(pts):
    n = len(pts)
    return abs(0.5 * sum(pts[i - 1][0] * pts[i][1] - pts[i][0] * pts[i - 1][1] for i in range(n)))


def is_convex(pts):
    n = len(pts)
    if n < 3:
        return False
    sg = 0
    for i in range(n):
        ax, ay = pts[i]; bx, by = pts[(i + 1) % n]; cx, cy = pts[(i + 2) % n]
        cr = (bx - ax) * (cy - by) - (by - ay) * (cx - bx)
        if abs(cr) > 1e-6:
            sg = sg + (1 if cr > 0 else -1) if sg >= 0 else sg - (1 if cr < 0 else -1)
            if (sg > 0 and cr < 0) or (sg < 0 and cr > 0):
                return False
    return True


_DBG = [int(v) for v in os.environ.get("FIGVEC_DBG", "0,0,0,0").split(",")]     # x0,y0,x1,y1: report on the components of this box


def classify_shape(comp, ox, oy, img, col):
    """comp: uint8 mask (canvas starting at ox,oy). returns dict(kind=..., col-less) or None.
    Coordinates are absolute image pixels (pixel p spans [p,p+1)); polygons run along the
    50%-coverage outline pushed half a pixel outward."""
    (outers, holes), = [outline(comp, 0.5)]
    if not outers:
        return None
    oi, outer = max(outers, key=lambda t: poly_area(t[1]))
    holes = holes[oi]
    xs, ys = [p[0] for p in outer], [p[1] for p in outer]
    x0, y0, x1, y1 = min(xs) - 0.5, min(ys) - 0.5, max(xs) + 0.5, max(ys) + 0.5
    w, h = x1 - x0, y1 - y0
    fill = comp.sum() / max(1.0, w * h)
    res = dict(kind=None, bbox=(x0 + ox, y0 + oy, x1 + ox, y1 + oy))
    dp = cv2.approxPolyDP(np.array(outer, np.float32).reshape(-1, 1, 2), 1.5, True).reshape(-1, 2)
    npts = [p for p in outer]
    # plain rectangle
    if len(dp) == 4 and axis_aligned(dp.tolist()) and not holes and fill > 0.97:
        L, T, R, B = subpix_rect(img, col, int(math.floor(x0)) + ox, int(math.floor(y0)) + oy, int(math.ceil(x1)) + ox, int(math.ceil(y1)) + oy)
        res.update(kind="rect", rect=(L, T, R, B))
        return res
    # rounded rectangle
    if not holes and w >= 12 and h >= 12 and fill > 0.90:
        rs = []
        for (cx, cy, sx, sy) in ((0, 0, 1, 1), (w - 1, 0, -1, 1), (0, h - 1, 1, -1), (w - 1, h - 1, -1, -1)):
            cx, cy = int(cx), int(cy)
            jy = next((j for j in range(int(min(w, h) // 2 + 1)) if comp[cy + sy * j, cx]), None)
            jx = next((j for j in range(int(min(w, h) // 2 + 1)) if comp[cy, cx + sx * j]), None)
            if jx is None or jy is None:
                rs = []; break
            rs.append((jx + jy) / 2.0)
        if rs:
            r = float(np.median(rs))
            if 2.0 <= r <= min(w, h) / 2:
                m = model_mask("poly", rrect_poly(x0, y0, x1, y1, r), comp.shape)
                if soft_iou(comp, m) >= 0.975:
                    res.update(kind="rrect", rect=(x0 + ox, y0 + oy, x1 + ox, y1 + oy), r=r)
                    return res
    # ellipse
    if not holes and w >= 8 and h >= 8 and 0.68 <= fill <= 0.86:
        m = model_mask("ellipse", (x0 + w / 2.0, y0 + h / 2.0, w / 2.0, h / 2.0), comp.shape)
        if soft_iou(comp, m) >= 0.975:
            res.update(kind="ellipse", c=(x0 + w / 2.0 + ox, y0 + h / 2.0 + oy), rx=w / 2.0, ry=h / 2.0)
            return res
    # simple polygon (triangle, parallelogram, ...)
    for eps in (2.5, 1.8):
        dp2 = cv2.approxPolyDP(np.array(outer, np.float32).reshape(-1, 1, 2), eps, True).reshape(-1, 2).astype(np.float64)
        if 3 <= len(dp2) <= 14 and not holes:
            m = model_mask("poly", dp2 + 0.5, comp.shape)
            if soft_iou(comp, m) >= 0.975:
                res.update(kind="poly", pts=[(float(p[0] + ox), float(p[1] + oy)) for p in dp2], convex=bool(is_convex(dp2.tolist())))
                return res
    # rectangle ring (thick border)
    if len(dp) == 4 and axis_aligned(dp.tolist()) and len(holes) == 1:
        hp = cv2.approxPolyDP(np.array(holes[0], np.float32).reshape(-1, 1, 2), 1.5, True).reshape(-1, 2)
        if len(hp) == 4 and axis_aligned(hp.tolist()):
            hx0, hy0, hx1, hy1 = hp[:, 0].min(), hp[:, 1].min(), hp[:, 0].max(), hp[:, 1].max()
            sides = [hx0 - x0, hy0 - y0, x1 - hx1, y1 - hy1]
            if max(sides) - min(sides) <= 2.5:
                wd = float(np.mean(sides))
                res.update(kind="restring", rect=(x0 + wd / 2 + ox, y0 + wd / 2 + oy, x1 - wd / 2 + ox, y1 - wd / 2 + oy), width=wd)
                return res
    # general filled path
    res.update(kind="fill", outer=[(float(p[0] + ox), float(p[1] + oy)) for p in outer],
               holes=[[(float(p[0] + ox), float(p[1] + oy)) for p in hh] for hh in holes])
    return res


def stroke_refine(img, col, g):
    """sub-pixel geometry of an H/V stroke group (dict x0,x1,y0,y1 inclusive indices)."""
    H, W = img.shape[:2]
    t = cov(img, col)
    x0, x1, y0, y1 = g["x0"], g["x1"], g["y0"], g["y1"]

    def fringe(v):
        v = float(v)
        return v if 0.0 < v <= 0.6 else 0.0

    xa = int(x0 + 0.1 * (x1 - x0 + 1)); xb = int(x0 + 0.9 * (x1 - x0 + 1)) + 1
    ya = int(y0 + 0.1 * (y1 - y0 + 1)); yb = int(y0 + 0.9 * (y1 - y0 + 1)) + 1
    left = x0 - (fringe(t[ya:yb, x0 - 1].mean()) if x0 >= 1 else 0.0)
    right = x1 + 1 + (fringe(t[ya:yb, x1 + 1].mean()) if x1 + 1 < W else 0.0)
    above = y0 - (fringe(t[y0 - 1, xa:xb].mean()) if y0 >= 1 else 0.0)
    below = y1 + 1 + (fringe(t[y1 + 1, xa:xb].mean()) if y1 + 1 < H else 0.0)
    return dict(a=left, b=right, top=above, bot=below)


# ------------------------------------------------------------------ figure
def _cw(ch):
    o = ord(ch)
    if ch == " ":
        return 0.30
    if o >= 0x2E80 or ch in "“”‘’—…·":
        return 1.0
    if ch in ".,:;'|!ilI":
        return 0.30
    if ch in "mwMW@%":
        return 0.85
    if ch == "1":
        return 0.36
    if ch.isdigit() or ch.isupper():
        return 0.62
    if ch.islower():
        return 0.53
    return 0.45


def fix_label_text(text, w, h):
    """Drop OCR artefacts glued to a label: compare the ink box with the width expected
    for the characters (em estimated from CJK height or cap height)."""
    cjk = any(ord(c) >= 0x2E80 for c in text)
    em = h / (0.95 if cjk else 0.74)
    exp = sum(_cw(c) for c in text) * em
    ratio = w / max(1.0, exp)
    if 0.78 <= ratio <= 1.28:
        return text, None
    best = (abs(math.log(ratio)), text, None)
    for k in range(1, min(4, len(text))):
        for cand, what in ((text[:-k], "trim tail"), (text[k:], "trim head")):
            if not cand.strip():
                continue
            r = w / max(1.0, sum(_cw(c) for c in cand) * em)
            if 0.78 <= r <= 1.28 and abs(math.log(r)) < best[0]:
                best = (abs(math.log(r)), cand, what)
    return best[1], best[2] if best[2] else ("width ratio %.2f unexplained" % ratio)



# ---------------------------------------------------------------- arrow heads (solid triangles)
def _run_at(row, lo, hi):
    """maximal True run in a 1-D boolean row overlapping [lo, hi] (inclusive); None if empty"""
    lo, hi = max(0, lo), min(len(row) - 1, hi)
    if hi < lo or not row[lo:hi + 1].any():
        return None
    c = lo + int(np.flatnonzero(row[lo:hi + 1])[0])
    a = c
    while a > 0 and row[a - 1]:
        a -= 1
    b = c
    while b < len(row) - 1 and row[b + 1]:
        b += 1
    return a, b


def _profile(M, r0, lo, hi, step, limit):
    """list of (row, start, end) walking from row r0 in direction step while the run stays connected"""
    out, r = [], r0
    while 0 <= r < M.shape[0] and abs(r - r0) <= limit:
        run = _run_at(M[r], lo - 1, hi + 1)
        if run is None:
            break
        out.append((r, run[0], run[1]))
        lo, hi = run
        r += step
    return out


def _edge_x(covr, s, e, left=True):
    """sub-pixel x of the 50% edge of run [s, e] in a coverage row"""
    if left:
        if s <= 0:
            return float(s)
        c1, c2 = float(covr[s - 1]), float(covr[s])
        return (s - 0.5) + (0.5 - c1) / (c2 - c1) if c2 > c1 + 1e-6 else float(s)
    if e >= len(covr) - 1:
        return float(e + 1)
    c1, c2 = float(covr[e + 1]), float(covr[e])
    return (e + 0.5) - (0.5 - c1) / (c2 - c1) if c2 > c1 + 1e-6 else float(e + 1)


def _triangle_up(M, cv_, rc0, rc1):
    """try to read a solid triangle in an upright patch: taper towards -y, base towards +y.
    rc0/rc1 = row range of the thick core. Returns ((tip), (base left), (base right), (base row, s, e)) in (row, col)."""
    H, W = M.shape
    tip = _profile(M, rc0 - 1, 0, W - 1, -1, 60)
    base = _profile(M, rc1 + 1, 0, W - 1, 1, 60)
    top = _run_at(M[rc0], 0, W - 1)
    if top is None or not tip:
        return None
    rows = []
    for r in range(rc0, rc1 + 1):
        run = _run_at(M[r], 0, W - 1)
        if run:
            rows.append((r, run[0], run[1]))
    chain = list(reversed(tip)) + rows + base
    chain = [q for q in chain if top[0] - 1 <= (q[1] + q[2]) / 2.0 <= top[1] + 1]
    if len(chain) < 5:
        return None
    wid = [q[2] - q[1] + 1 for q in chain]
    if wid[0] > 2 or min(wid) > 2:
        return None
    n_tip = len(tip)
    for i in range(1, min(n_tip, len(wid))):           # taper: widths non-increasing towards the tip (1px noise)
        if wid[i] > wid[i - 1] + 2:
            return None
    imax = len(wid) - 1 - int(np.argmax(wid[::-1]))   # last row of the maximum width
    wmax = wid[imax]
    if wmax < 8:
        return None
    if imax < len(chain) - 1 and wid[imax + 1] >= 0.8 * wmax:
        return None                                  # stays wide: a bar, not a triangle
    chain, wid = chain[:imax + 1], wid[:imax + 1]
    r_base, s_b, e_b = chain[-1]
    rr, xl, xr = [], [], []
    for (r, s, e), w in zip(chain, wid):
        if 4 <= w <= wmax - 1:
            rr.append(r + 0.5)
            xl.append(_edge_x(cv_[r], s, e, True))
            xr.append(_edge_x(cv_[r], s, e, False))
    if len(rr) < 3:
        return None
    pl = np.polyfit(rr, xl, 1)
    pr = np.polyfit(rr, xr, 1)
    if not (pl[0] < -0.12 and pr[0] > 0.12):       # taper towards -y: left edge moves right, right edge moves left
        return None
    y_tip = (pr[1] - pl[1]) / (pl[0] - pr[0])
    if not (chain[0][0] - 3 <= y_tip <= chain[0][0] + 2.5):
        return None
    rb = r_base + 1
    if rb >= H:
        return None
    xs = [c for c in range(W) if M[r_base, c] and not M[rb, c]]
    cb = float(np.median(cv_[rb, xs])) if xs else 0.0
    y_base = (r_base + 0.5) + (0.5 - cb)
    return (y_tip, pl[0] * y_tip + pl[1]), (y_base, pl[0] * y_base + pl[1]), (y_base, pr[0] * y_base + pr[1]), (r_base, s_b, e_b)


def tapered_lines(M, cv_, min_len=12, max_th=18.0):
    """thin monotone components whose thickness changes along their length (kite-tailed arrows,
    wedge tails): one filled polygon between the sub-pixel top and bottom profiles."""
    H, W = M.shape
    out = []
    n, cc, st, _ = cv2.connectedComponentsWithStats(M.astype(np.uint8), connectivity=8)
    for k in range(1, n):
        x, y, w, h, a = [int(v) for v in st[k]]
        for axis in (0, 1):                                    # 0: runs along x, 1: along y
            L, T_ = (w, h) if axis == 0 else (h, w)
            if L < min_len or L < 2.5 * T_ or T_ > max_th:
                continue
            sub = (cc[y:y + h, x:x + w] == k)
            covs = np.pad(cv_[y:y + h, x:x + w], 1, mode="constant")      # covs[i+1, j+1] <-> sub[i, j]
            if axis == 1:
                sub, covs = sub.T, covs.T
            oy, ox = (y, x) if axis == 0 else (x, y)
            prof = sub.sum(axis=0)
            starts = (sub[1:] & ~sub[:-1]).sum(axis=0) + sub[0]
            if (starts != 1).any() or (prof < 1).any():
                continue                                       # not a single run per column
            third = max(1, L // 3)
            med = float(np.median(prof))
            if max(prof[:third].max(), prof[-third:].max()) < 1.6 * med or med < 1.0:
                continue                                       # uniform thickness: plain stroke
            top, bot = [], []
            for j in range(L):
                rows = np.flatnonzero(sub[:, j])
                f0, f1 = int(rows[0]), int(rows[-1])
                tot = float(covs[f0:f1 + 3, j + 1].sum())         # rows f0-1 .. f1+1
                t0 = f0 - min(1.0, max(0.0, float(covs[f0, j + 1])))
                top.append(t0)
                bot.append(t0 + max(1.0, min(float(f1 - f0 + 2), tot)))
            xx = np.arange(L, dtype=np.float64)
            poly = np.concatenate([np.stack([xx, np.array(top)], axis=1), np.stack([xx[::-1], np.array(bot)[::-1]], axis=1)])
            dp = cv2.approxPolyDP(poly.astype(np.float32).reshape(-1, 1, 2), 0.6, True).reshape(-1, 2).astype(np.float64)
            pts = [(float(px + ox), float(py + oy)) for px, py in dp]
            if axis == 1:
                pts = [(py_, px_) for (px_, py_) in pts]
            mask = np.zeros((H, W), bool)
            mask[y:y + h, x:x + w] = (cc[y:y + h, x:x + w] == k)
            out.append(dict(t="poly", pts=pts, convex=False, mask=mask))
            break
    return out


def _unrot(res, rot, Hp, Wp):
    """map (row, col) points of a rot90(patch, rot) frame back to the patch frame"""
    def mp(pt):
        r, c = pt
        if rot == 0:
            return (r, c)
        if rot == 1:
            return (c, Wp - 1 - r)
        if rot == 2:
            return (Hp - 1 - r, Wp - 1 - c)
        return (Hp - 1 - c, r)            # rot90(patch, 3): B[r, c] = A[Hp-1-c, r]
    tip, p1, p2, (rb, sb, eb) = res
    return mp(tip), mp(p1), mp(p2), (mp((rb, sb)), mp((rb, eb)))


def find_heads(M, cv_, max_box=60):
    """solid triangular blobs (arrow heads). Returns list of dict(tip, p1, p2, tri, stem):
    tip/p1/p2 = (x, y) floats in image pixels; tri / stem = full-size boolean masks (stem = the line
    continuing under the head)."""
    H, W = M.shape
    core = cv2.morphologyEx(M.astype(np.uint8), cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))).astype(bool)
    n, cc, st, _ = cv2.connectedComponentsWithStats(core.astype(np.uint8), connectivity=8)
    found = []
    for k in range(1, n):
        x, y, w, h, a = [int(v) for v in st[k]]
        if a < 14 or w > max_box or h > max_box:
            continue
        pad = 48
        x0, y0, x1, y1 = max(0, x - pad), max(0, y - pad), min(W, x + w + pad), min(H, y + h + pad)
        Mp = M[y0:y1, x0:x1].copy()
        Cp = (cc[y0:y1, x0:x1] == k)
        for rot in range(4):
            Mr, Cr = np.rot90(Mp, rot), np.rot90(Cp, rot)
            Cv = np.rot90(cv_[y0:y1, x0:x1], rot)
            rws = np.flatnonzero(Cr.any(axis=1))
            res = _triangle_up(Mr, Cv, int(rws.min()), int(rws.max()))
            if res is None:
                continue
            Hp, Wp = Mp.shape
            tip, p1, p2, (bs, be) = _unrot(res, rot, Hp, Wp)
            rb, sb, eb = res[3]
            tri = np.zeros(Mr.shape, np.uint8)
            for r in range(int(math.floor(res[0][0])), rb + 1):
                run = _run_at(Mr[r], sb - 1, eb + 1)
                if run:
                    lo = max(run[0], int(math.floor(res[0][1])) - 1) if r < int(math.floor(res[0][0])) + 2 else run[0]
                    tri[r, lo:run[1] + 1] = 1
            stem = np.zeros(Mr.shape, np.uint8)
            run = _run_at(Mr[min(Hp - 1, rb + 1)], sb - 1, eb + 1)
            ss, se = run if run else (sb, eb)
            stem[:rb + 2, ss:se + 1] = 1
            back = (4 - rot) % 4
            full_t = np.zeros((H, W), bool)
            full_s = np.zeros((H, W), bool)
            full_t[y0:y1, x0:x1] = np.rot90(tri, back).astype(bool)
            full_s[y0:y1, x0:x1] = np.rot90(stem, back).astype(bool)
            found.append(dict(t="head", tip=(tip[1] + x0, tip[0] + y0), p1=(p1[1] + x0, p1[0] + y0),
                              p2=(p2[1] + x0, p2[0] + y0), tri=full_t, stem=full_s))
            break
    return found


class Fig:
    def __init__(self, path, unit_pt=0.21601):
        self.path = path
        self.name = os.path.splitext(os.path.basename(path))[0]
        self.img = load_png(path)
        self.H, self.W = self.img.shape[:2]
        self.unit = unit_pt            # TeX pt per source pixel
        self.cen, self.lab = palette(self.img)
        self.ocr = ocr(path)
        self.warn = []
        self.T, self.labels = self.text_glyphs()
        self.prims = []
        self.stats = {}
        self.extra_cols = []

    def col_name(self, c):
        """TikZ colour name for an RGB value: nearest palette entry, or a registered extra colour."""
        d = ((self.cen - np.asarray(c, np.float32)) ** 2).sum(axis=1)
        i = int(d.argmin()) if len(d) else -1
        if i >= 0 and d[i] <= 40.0 ** 2:
            return "fc%d" % i
        for j, e in enumerate(self.extra_cols):
            if e["rgb"] == tuple(int(round(v)) for v in c):
                return "ft%d" % j
        self.extra_cols.append(dict(rgb=tuple(int(round(v)) for v in c), col=np.asarray(c, np.float32)))
        return "ft%d" % (len(self.extra_cols) - 1)

    def nearest_col(self, c):
        d = ((self.cen - np.asarray(c, np.float32)) ** 2).sum(axis=1)
        return int(d.argmin())

    # ---------------- text
    def _vertical_boxes(self, o):
        """A tall OCR box is a label set in vertical type.  OCR is run again on both 90 degree rotations
        of its neighbourhood; the lines it reads there are mapped back to image-frame boxes.
        Vision reads the text in either orientation, so the orientation is NOT decided here: the label
        gets rots = the rotations on which OCR read something and the glyph match picks one later.
        Returns [(box dict with rot, rots)] or [] if none."""
        x0, y0 = int(max(0, o["x0"] - 8)), int(max(0, o["y0"] - 8))
        x1, y1 = int(min(self.W, o["x1"] + 8)), int(min(self.H, o["y1"] + 8))
        if x1 - x0 < 8 or y1 - y0 < 8:
            return []
        crop = self.img[y0:y1, x0:x1]
        h, w = crop.shape[:2]
        res = {}
        for k in (1, 3):
            B = np.ascontiguousarray(np.rot90(crop, k))
            tmp = os.path.join(TMPDIR, "_ocr_rot%d_%d.png" % (k, os.getpid()))
            cv2.imwrite(tmp, cv2.cvtColor(B, cv2.COLOR_RGB2BGR))
            rows = [r for r in ocr(tmp) if r["text"]]
            sc = sum(r["conf"] * len(r["text"]) for r in rows)
            if sc <= 0:
                continue
            out = []
            for r in rows:
                if k == 1:      # B[r', c'] = C[c', w-1-r']
                    bx = (x0 + (w - 1 - r["y1"]), x0 + (w - 1 - r["y0"]))
                    by = (y0 + r["x0"], y0 + r["x1"])
                else:           # B[r', c'] = C[h-1-c', r']
                    bx = (x0 + r["y0"], x0 + r["y1"])
                    by = (y0 + (h - 1 - r["x1"]), y0 + (h - 1 - r["x0"]))
                out.append(dict(x0=bx[0], x1=bx[1], y0=by[0], y1=by[1], conf=r["conf"], text=r["text"], rot=k))
            res[k] = (sc, out)
        if not res:
            return []
        rots = sorted(res)
        kbest = max(res, key=lambda k: (res[k][0], -k))
        for b in res[kbest][1]:
            b["rots"] = list(rots)
        return res[kbest][1]

    def _ocr_extra(self, boxes):
        """text the first OCR pass missed: the source is enlarged 2x and 3x and read again; boxes that do
        not overlap a first-pass box are returned (image coordinates), in reading order."""
        out = []
        for k in (2, 3):
            fn = os.path.join(TMPDIR, "_ocr_up%d_%d.png" % (k, os.getpid()))
            big = cv2.resize(self.img, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
            cv2.imwrite(fn, big[:, :, ::-1])
            for r in ocr(fn):
                out.append(dict(r, x0=r["x0"] / k, x1=r["x1"] / k, y0=r["y0"] / k, y1=r["y1"] / k, rot=0, extra=True))
        try:
            os.remove(fn)
        except OSError:
            pass

        def overlap(a, b):
            ix = min(a["x1"], b["x1"]) - max(a["x0"], b["x0"])
            iy = min(a["y1"], b["y1"]) - max(a["y0"], b["y0"])
            return max(0.0, ix) * max(0.0, iy)

        keep = []
        for e in sorted(out, key=lambda r: (round(r["y0"] / 8.0), r["x0"])):
            if not re.search(r"[A-Za-z0-9\u4e00-\u9fff]", e["text"]):
                continue          # arrows, dashes ... read as symbols are graphics, not a missed label
            ae = max(1.0, (e["x1"] - e["x0"]) * (e["y1"] - e["y0"]))
            if any(overlap(e, b) / ae > 0.30 for b in boxes) or any(overlap(e, b) / ae > 0.30 for b in keep):
                continue
            keep.append(e)
        return keep

    def band_reads(self, u, reps=2, vmargin=8):
        """the strip around a turned line, turned both ways and read (each way several times: the OCR of
        turned type wavers); returns dicts x0, x1, y0, y1, conf, text, rot in image coordinates"""
        x0, y0 = int(max(0, u["x0"] - self._band_side(u))), int(max(0, u["y0"] - vmargin))
        x1, y1 = int(min(self.W, u["x1"] + self._band_side(u))), int(min(self.H, u["y1"] + vmargin))
        crop = self.img[y0:y1, x0:x1]
        h, w = crop.shape[:2]
        out = []
        for k in (1, 3) * int(reps):
            B = np.ascontiguousarray(np.rot90(crop, k))
            fn = os.path.join(TMPDIR, "_ocr_rotband%d_%d.png" % (k, os.getpid()))
            cv2.imwrite(fn, cv2.cvtColor(cv2.resize(B, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC), cv2.COLOR_RGB2BGR))
            try:
                rows = [r for r in ocr(fn) if r["text"]]
            finally:
                try:
                    os.remove(fn)
                except OSError:
                    pass
            for r in rows:
                if k == 1:
                    bx = (x0 + (w - 1 - r["y1"] / 4.0), x0 + (w - 1 - r["y0"] / 4.0))
                    by = (y0 + r["x0"] / 4.0, y0 + r["x1"] / 4.0)
                else:
                    bx = (x0 + r["y0"] / 4.0, x0 + r["y1"] / 4.0)
                    by = (y0 + (h - 1 - r["x1"] / 4.0), y0 + (h - 1 - r["x0"] / 4.0))
                out.append(dict(x0=bx[0], x1=bx[1], y0=by[0], y1=by[1], conf=r["conf"], text=r["text"], rot=k))
        return out

    @staticmethod
    def _band_side(u):
        return min(3 * min(u["y1"] - u["y0"], u["x1"] - u["x0"]), 120)     # room for the line to be read as a line

    def _rot_pass(self, boxes):
        """Vertical type that the first OCR pass cut into a stack of single characters: short boxes that sit
        on top of each other in one column are read again from a band around them turned by 90 degrees,
        both ways.  When the turned band yields a line through the stack, the stack is replaced by it."""
        def inter(a, b):
            return max(0.0, min(a["x1"], b["x1"]) - max(a["x0"], b["x0"])) * max(0.0, min(a["y1"], b["y1"]) - max(a["y0"], b["y0"]))

        def nch(t):
            return len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]", t))

        weak = [i for i, b in enumerate(boxes)
                if not b.get("rot") and 1 <= nch(b["text"]) <= 2 and not b.get("split")]
        parent = list(range(len(boxes)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        for a in range(len(weak)):
            for c in range(a + 1, len(weak)):
                A, B = boxes[weak[a]], boxes[weak[c]]
                ox = min(A["x1"], B["x1"]) - max(A["x0"], B["x0"])
                ha, hb = A["y1"] - A["y0"], B["y1"] - B["y0"]
                gap = max(A["y0"], B["y0"]) - min(A["y1"], B["y1"])
                if not (ox >= 0.6 * min(A["x1"] - A["x0"], B["x1"] - B["x0"]) and gap <= 1.5 * min(ha, hb) and abs(ha - hb) <= 0.6 * max(ha, hb)):
                    continue
                top, bot = (A, B) if A["y1"] <= B["y0"] else (B, A)
                if gap > 0.6 * min(ha, hb):          # a wider gap joins only when no rule runs between the two
                    cx0, cx1 = int(max(A["x0"], B["x0"])), int(min(A["x1"], B["x1"]))
                    between = self.img[int(top["y1"]) + 1:int(bot["y0"]), cx0:cx1].min(axis=2) < 120
                    if between.size and (between.mean(axis=1) > 0.6).any():
                        continue
                if True:
                    ra, rc = find(weak[a]), find(weak[c])
                    if ra != rc:
                        parent[rc] = ra
        tall = [i for i, b in enumerate(boxes)                        # one tall box over a whole vertical word
                if not b.get("rot") and (b["y1"] - b["y0"]) > 2.2 * (b["x1"] - b["x0"]) and nch(b["text"]) >= 2]
        groups = {}
        for i in weak:
            groups.setdefault(find(i), []).append(i)
        for i in tall:
            if i not in weak:
                groups[("tall", i)] = [i]
        drop, add = set(), []
        for key, mem in groups.items():
            if len(mem) < 2 and not isinstance(key, tuple):
                continue
            need = max(len(mem), nch(boxes[mem[0]]["text"])) if len(mem) == 1 else len(mem)
            u = dict(x0=min(boxes[i]["x0"] for i in mem), x1=max(boxes[i]["x1"] for i in mem),
                     y0=min(boxes[i]["y0"] for i in mem), y1=max(boxes[i]["y1"] for i in mem))
            hgt = u["y1"] - u["y0"]
            side = min(3 * hgt, 120)                      # room for the turned line to be read as a line
            x0, y0 = int(max(0, u["x0"] - side)), int(max(0, u["y0"] - 8))
            x1, y1 = int(min(self.W, u["x1"] + side)), int(min(self.H, u["y1"] + 8))
            crop = self.img[y0:y1, x0:x1]
            h, w = crop.shape[:2]
            best = None
            rots, reads = [], []
            for k in (1, 3, 1, 3):                   # two readings each way: the OCR of turned type wavers
                B = np.ascontiguousarray(np.rot90(crop, k))
                fn = os.path.join(TMPDIR, "_ocr_rotstack%d_%d.png" % (k, os.getpid()))
                cv2.imwrite(fn, cv2.cvtColor(cv2.resize(B, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC), cv2.COLOR_RGB2BGR))
                try:
                    rows = [r for r in ocr(fn) if r["text"]]
                finally:
                    try:
                        os.remove(fn)
                    except OSError:
                        pass
                for r in rows:
                    if k == 1:      # B[r', c'] = C[c', w-1-r']
                        bx = (x0 + (w - 1 - r["y1"] / 4.0), x0 + (w - 1 - r["y0"] / 4.0))
                        by = (y0 + r["x0"] / 4.0, y0 + r["x1"] / 4.0)
                    else:           # B[r', c'] = C[h-1-c', r']
                        bx = (x0 + r["y0"] / 4.0, x0 + r["y1"] / 4.0)
                        by = (y0 + (h - 1 - r["x1"] / 4.0), y0 + (h - 1 - r["x0"] / 4.0))
                    b = dict(x0=bx[0], x1=bx[1], y0=by[0], y1=by[1], conf=r["conf"], text=r["text"], rot=k)
                    au, ab = (u["x1"] - u["x0"]) * hgt, (b["x1"] - b["x0"]) * (b["y1"] - b["y0"])
                    cov = inter(b, u) / max(1.0, au)          # how much of the stacked characters the line covers
                    if nch(b["text"]) >= need and inter(b, u) / max(1.0, ab) >= 0.5 and cov >= 0.6:
                        rots.append(k)
                        if best is None or (cov, r["conf"] * nch(b["text"])) > (best["cov"], best["conf"] * nch(best["text"])):
                            best = dict(b, cov=cov)
                        reads.append(b["text"])
            if best is not None:
                best = dict(best, rots=[1, 3], rr_rot=list(reads))     # either way round: the glyph match decides
                al = lambda t: re.sub(r"[^A-Za-z0-9]", "", t)          # noqa: E731
                und = [t for t in reads if "_" in t and al(t) == al(best["text"])]
                if und:                       # the same word with its underscore: E_Bit rather than E Bit
                    best = dict(best, text=und[0])
                add.append(best)
                drop.update(mem)
                drop.update(i for i, o in enumerate(boxes)              # other single characters lying on the line
                            if not o.get("rot") and nch(o["text"]) <= 2 and not o.get("split")
                            and inter(best, o) / max(1.0, (o["x1"] - o["x0"]) * (o["y1"] - o["y0"])) >= 0.6)
        # a new box must not sit on a real horizontal label that is not part of a stack
        keep_add = []
        for b in add:
            if any(i not in drop and inter(b, o) / max(1.0, (o["x1"] - o["x0"]) * (o["y1"] - o["y0"])) > 0.3 for i, o in enumerate(boxes)):
                continue
            keep_add.append(b)
        out = [b for i, b in enumerate(boxes) if i not in drop]
        for i in tall:                               # a tall box of the first pass that no reading replaced:
            b = boxes[i]                             # vertical type read top to bottom; the turn is found by the glyphs
            if i not in drop and (b["y1"] - b["y0"]) > 3.0 * (b["x1"] - b["x0"]) and " " not in b["text"].strip():
                out[out.index(b)] = dict(b, rot=1, rots=[1, 3])
        return out + keep_add

    def _slant_labels(self, o, comps, cent, cc, R, dist, bg, bgc, wx0, wy0):
        """type set along slanted lines (labels on diagonal arrows; two such lines inside one OCR box).
        The glyphs are grouped by the slanted line they lie on; every group becomes a label of its own
        with the line's angle and a reading of its own (its crop turned upright and enlarged).
        Returns ([label records], mask of their ink in the window R, set of component ids taken), or None."""
        def upright(src, ang, scale, bgc_):
            h, w = src.shape[:2]
            side = int(math.ceil(math.hypot(w, h))) + 4
            D = int(scale * side)
            M = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), ang, scale)
            M[0, 2] += D / 2.0 - w / 2.0            # the centre of the crop goes to the centre of the canvas
            M[1, 2] += D / 2.0 - h / 2.0            # (getRotationMatrix2D keeps the centre where it is, unscaled)
            return cv2.warpAffine(src, M, (D, D), flags=cv2.INTER_CUBIC,
                                  borderMode=cv2.BORDER_CONSTANT, borderValue=[float(c) for c in bgc_]), D

        off = np.array([wx0, wy0], np.float64)
        # glyphs, not the pieces of a thin diagonal line (an arrow) that runs along the label
        gi = [j for j, c in enumerate(comps) if c[3] >= 6 and c[2] >= 2 and
              float(max_thickness(cc[c[1] - wy0:c[1] - wy0 + c[3], c[0] - wx0:c[0] - wx0 + c[2]] == c[5])) >= 2.5]
        if len(gi) < 4:
            return None       # centroids are window coordinates, comps image coordinates
        pts = np.array([cent[comps[j][5]] + off for j in gi], np.float64)
        # the direction of the line of type: the steps from each glyph to its nearest right-hand neighbour. (The
        # axis of all centroids is useless when an OCR box holds two parallel lines; so is one median when the
        # two lines have different slopes, hence several candidate directions, tried in turn.)
        ng = len(gi)
        hs0 = sorted(comps[j][3] for j in gi)
        GH = float(np.median(hs0[len(hs0) // 2:]))      # the pitch of the type: the taller half of the glyphs
        steps = []
        for a_ in range(ng):
            dd = pts - pts[a_]
            ok = (dd[:, 0] > 0.3 * GH) & (dd[:, 0] <= 2.6 * GH) & (np.abs(dd[:, 1]) <= 1.6 * GH)
            if ok.any():
                q = dd[ok][np.argmin((dd[ok] ** 2).sum(axis=1))]
                steps.append(math.degrees(math.atan2(q[1], q[0])))
        dbg = bool(os.environ.get("SLANT_DEBUG"))
        if dbg:
            print("slant? %r nglyph=%d phi=%.1f" % (o["text"], len(gi), float(np.median(steps)) if len(steps) >= 3 else 0.0))
        dirs, run = [], []
        for a_ in sorted(steps):
            if run and a_ - run[-1] > 4.0:
                dirs.append(run)
                run = []
            run.append(a_)
        dirs.append(run)
        cand_phi = [float(np.median(r)) for r in dirs if len(r) >= 3]
        cand_phi.sort(key=lambda a_: -len([s for s in steps if abs(s - a_) <= 2.5]))
        if not cand_phi:
            cand_phi = [float(np.median(steps))] if len(steps) >= 3 else [0.0]
        # labels: glyphs are joined while neighbours are no further apart than a letter's pitch; what is
        # joined is one line of type (two parallel lines in one OCR box stay apart)
        parts = []
        for phi in cand_phi:
            if not (4.0 <= abs(phi) <= 80.0):          # horizontal type, or a vertical label (handled above)
                continue
            d0 = np.array([math.cos(math.radians(phi)), math.sin(math.radians(phi))])
            n0 = np.array([-d0[1], d0[0]])
            D2 = ((pts[:, None, :] - pts[None, :, :]) ** 2).sum(axis=2)
            adj = (D2 <= (1.6 * GH) ** 2) & (np.abs((pts[:, None, :] - pts[None, :, :]) @ n0) <= 0.9 * GH)
            lab = np.arange(ng)
            for _ in range(ng):
                for a_ in range(ng):
                    nb = np.nonzero(adj[a_])[0]
                    if len(nb):
                        lab[a_] = min(lab[a_], int(lab[nb].min()))
                if all(lab[k] == lab[adj[k]].min() for k in range(ng) if adj[k].any()):
                    break
            groups = {}
            for k in range(ng):
                groups.setdefault(int(lab[k]), []).append(k)
            parts = []
            for key in sorted(groups):
                g = groups[key]
                if len(g) < 3:
                    continue
                q = pts[g]
                lmean = q.mean(axis=0)
                pp = (q - lmean) @ n0                 # offset from the line of type
                order = sorted(range(len(g)), key=lambda k: pp[k])
                cand, run = [], [order[0]]
                for a_, b_ in zip(order, order[1:]):
                    if pp[b_] - pp[a_] > 0.7 * GH:
                        cand.append(run)
                        run = []
                    run.append(b_)
                cand.append(run)
                if len(cand) == 1 and len(cand[0]) >= 6:
                    # one cluster, but maybe two lines nearer than 0.7 GH: try the widest gap
                    seq = sorted(range(len(g)), key=lambda k: pp[k])
                    gaps = sorted(range(len(seq) - 1), key=lambda j: pp[seq[j + 1]] - pp[seq[j]], reverse=True)[:3]
                    extra = []
                    for j in gaps:
                        if pp[seq[j + 1]] - pp[seq[j]] < 0.25 * GH:
                            continue
                        for a_, b_ in ([seq[:j + 1], seq[j + 1:]], ):
                            if len(a_) >= 3 and len(b_) >= 3:
                                extra.append([g[k] for k in a_])
                                extra.append([g[k] for k in b_])
                    if extra:
                        cand = extra
                for run in cand:
                    if len(run) < 3:
                        continue
                    q2 = pts[run]
                    r2 = q2.mean(axis=0)
                    _, _, v2 = np.linalg.svd(q2 - r2, full_matrices=False)
                    e = v2[0].copy()
                    if e[0] < 0:
                        e = -e
                    ang2 = math.degrees(math.atan2(e[1], e[0]))
                    span2 = float(np.sqrt(((q2 - r2) ** 2).sum(axis=1).max()))
                    res2 = float(np.abs((q2 - r2) @ np.array([-e[1], e[0]])).max())
                    if dbg:
                        print("   phi=%.1f grp n=%d ang=%.1f span=%.1f rise=%.1f (need %.1f) resid=%.1f (max %.1f) GH=%.1f" % (
                            phi, len(run), ang2, span2, abs(math.sin(math.radians(ang2))) * 2.0 * span2, 0.7 * GH, res2, 0.5 * GH, GH))
                    if 5.0 <= abs(ang2) <= 80.0 and abs(math.sin(math.radians(ang2))) * 2.0 * span2 > 0.7 * GH and res2 <= 0.5 * GH:
                        parts.append(dict(g=[gi[k] for k in run], ang=ang2))
            if parts:
                break
        if not parts:
            return None
        if not parts:
            return None
        # a line of type cut by the edge of the OCR box (the top of the next line) is not a label of its own:
        # it is kept only when it is at least half the size of the largest group
        big = max(len(pt["g"]) for pt in parts)
        parts = [pt for pt in parts if len(pt["g"]) >= 0.5 * big]
        # short components (the dots of i and j) go with the nearest glyph
        for j, c in enumerate(comps):
            if j in gi:
                continue
            qq = cent[c[5]] + off
            best = min((((pts[gi.index(k)] - qq) ** 2).sum(), pi) for pi, pt in enumerate(parts) for k in pt["g"])
            if best[0] <= (1.5 * GH) ** 2:
                parts[best[1]].setdefault("more", []).append(j)
        out, mask_all, taken = [], np.zeros(cc.shape, bool), set()
        for pt in parts:
            idx = list(pt["g"]) + list(pt.get("more", []))
            cs = [comps[j] for j in idx]
            x0, y0 = min(c[0] for c in cs), min(c[1] for c in cs)
            x1, y1 = max(c[0] + c[2] for c in cs), max(c[1] + c[3] for c in cs)
            if (y1 - y0) < 6 or (x1 - x0) < 3:
                continue
            kp = np.zeros(cc.max() + 1, bool)
            for c in cs:
                kp[c[5]] = True
            m = kp[cc]
            # the reading: the label's crop turned upright about its centre and enlarged
            ix0, iy0 = max(0, x0 - 3), max(0, y0 - 3)
            ix1, iy1 = min(self.W, x1 + 3), min(self.H, y1 + 3)
            text, conf, turned = "", 0.0, []
            try:
                B, D = upright(self.img[iy0:iy1, ix0:ix1], pt["ang"], 3.0, bgc)
                fn = os.path.join(TMPDIR, "_slant_%d.png" % os.getpid())
                cv2.imwrite(fn, cv2.cvtColor(B, cv2.COLOR_RGB2BGR))
                rows = []
                for r in ocr(fn):
                    cy = 0.5 * (r["y0"] + r["y1"])
                    if abs(cy - D / 2.0) > 0.12 * D or r["conf"] < 0.3 or not r["text"].strip():
                        continue                    # another line of type that came along in the corners
                    rows.append(r)
                os.remove(fn)
                if rows and max(0.5 * (r["y0"] + r["y1"]) for r in rows) - min(0.5 * (r["y0"] + r["y1"]) for r in rows) > 1.5 * GH:
                    continue                            # two lines of type joined into one group: not a label
                if rows:
                    rows.sort(key=lambda r: r["x0"])     # the line, as the OCR cut it into pieces
                    text, conf = "", 0.5
                    for r in rows:
                        if text and not (text[-1].isspace() or r["text"][0].isspace()) and (
                                not any("一" <= ch <= "鿿" for ch in text[-1] + r["text"][0])):
                            text += " "
                        text += r["text"]
                    turned = [text]
            except Exception:
                text = ""
            al = lambda t: "".join(ch for ch in t if ch.isalnum())
            if not text and len(parts) > 1:
                continue
            # The first pass read the whole box with more context than the turned crop: with one line of type in
            # the box its reading is the better one, unless it says much less than there are glyphs.
            whole = al(o["text"])
            if len(parts) == 1 and len(whole) >= 3 and 0.75 * len(pt["g"]) <= len(whole) <= 1.35 * len(pt["g"]) and (
                    not text or len(whole) >= len(al(text))):
                text, conf = o["text"], o["conf"]
            elif not text:
                text, conf = o["text"], min(o["conf"], 0.3)
            far = dist[m] >= np.percentile(dist[m], 50)
            if not far.any():
                far = np.ones(int(m.sum()), bool)
            med = np.median(self.img[R][m][far], axis=0)
            col = self.cen[self.nearest_col(med)].copy()
            if np.sqrt(((col - bgc) ** 2).sum()) < 20.0 and np.sqrt(((med - bgc) ** 2).sum()) > 50.0:
                col = np.asarray(med, np.float64).copy()
            tight = (float(x0), float(y0), float(x1), float(y1))
            out.append(dict(text=text, conf=conf, bg=bg, bgc=bgc, col=col, ink=int(m.sum()), tight=tight, nglyph=len(pt["g"]),
                            obox=(tight[0], tight[1], tight[2], tight[3]), rot=float(pt["ang"]), rots=[float(pt["ang"])],
                            gmask=[tuple(int(v) for v in c[:4]) for c in cs], rr_slant=turned,
                            alt="", rr_rot=[], extra=False))
            mask_all |= m
            taken.update(c[5] for c in cs)
            self.warn.append("label %r set along a line at %.0f degrees" % (text, pt["ang"]))
        return (out, mask_all, taken) if out else None

    def slant_pass(self, keep=None, min_ang=4.0):
        """type set along a slanted line (labels on the diagonal arrows of a timing diagram, or a line of type the
        OCR cut into pieces): every glyph no kept label accounts for is joined with its neighbours along their
        common line.  The lines are found one after the other, the one with most glyphs first: for every direction
        in a sweep the glyphs are cut into bands across it and into runs along it.  Every line becomes a label of
        its own - its angle, and a reading of its crop turned upright and enlarged.
        keep: mask of the glyphs that are not to be looked at (none: all).  Returns ([label records], mask of
        their ink) or None."""
        img = self.img.astype(np.float32)
        dist = np.sqrt(((img - 255.0) ** 2).sum(axis=2))
        ink = (dist > 70)
        if keep is not None:
            ink &= ~keep
        n, cc, stats, cent = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
        comps = []
        for ci in range(1, n):
            x, y, w, h, a = (int(v) for v in stats[ci])
            if a >= 4 and 2 <= w <= 80 and 5 <= h <= 80:
                comps.append((x, y, w, h, a, ci))
        if len(comps) < 3:
            return None
        pts = np.array([cent[c[5]] for c in comps], np.float64)
        hs = sorted(c[3] for c in comps)
        GH = float(np.median(hs[len(hs) // 2:]))               # the pitch of the type: the taller half of the glyphs
        lines, free = [], set(range(len(comps)))
        sweep = [float(a_) for a_ in range(-80, 81) if abs(a_) >= min_ang and (abs(a_) <= 30 or a_ % 2 == 0)]   # a degree near upright, two further off

        def pieces_of(pc, v):                                # the glyphs of a band, cut where they leave the line
            out, stack = [], [pc]
            while stack:
                q = stack.pop()
                vv = v[q]
                if len(q) < 3 or vv.max() - vv.min() <= 0.9 * GH:
                    out.append(q)
                    continue
                sv = np.sort(vv)
                o = q[np.argsort(vv)]
                gaps = np.diff(sv)
                j = int(np.argmax(gaps))
                if gaps[j] > 0.3 * GH:                       # two lines (or a straggler) in one band
                    stack.append(o[:j + 1])
                    stack.append(o[j + 1:])
                else:                                        # a drift: the line is not quite the swept direction - trim the far end
                    med = float(np.median(sv))
                    stack.append(o[1:] if abs(sv[0] - med) >= abs(sv[-1] - med) else o[:-1])
            return out

        while len(free) >= 3:
            best = None
            idx = np.array(sorted(free))
            for ang in sweep:
                c_, s_ = math.cos(math.radians(ang)), math.sin(math.radians(ang))
                u = pts[idx, 0] * c_ + pts[idx, 1] * s_             # along the line
                v = -pts[idx, 0] * s_ + pts[idx, 1] * c_            # across it
                order = np.argsort(v)
                cuts = np.nonzero(np.diff(v[order]) > 0.8 * GH)[0] + 1
                for band in pieces_of(order, v) if len(cuts) == 0 else [pc for part in np.split(order, cuts) for pc in pieces_of(part, v)]:
                    su = np.argsort(u[band])
                    for run in np.split(band[su], np.nonzero(np.diff(u[band][su]) > 2.6 * GH)[0] + 1):
                        if len(run) < 3:
                            continue
                        key = (len(run), float(u[run].max() - u[run].min()))
                        if best is None or key > best[0]:
                            best = (key, idx[run], float(ang))
            if best is None:
                break
            run = list(best[1])
            ang, e = best[2], None
            for _ in range(4):                                     # the line's own angle, and its stragglers left out
                q = pts[run]
                mean = q.mean(axis=0)
                _, _, vt = np.linalg.svd(q - mean, full_matrices=False)
                e = vt[0] if vt[0][0] >= 0 else -vt[0]
                ang = math.degrees(math.atan2(e[1], e[0]))
                res = np.abs((q - mean) @ np.array([-e[1], e[0]]))
                if res.max() <= 0.5 * GH or len(run) <= 3:
                    break
                run.pop(int(np.argmax(res)))
            for _ in range(3):                                     # the glyphs of the line beyond the ends of the run
                q = pts[run]
                mean = q.mean(axis=0)
                d, nv = e, np.array([-e[1], e[0]])
                along = (q - mean) @ d
                more = [k for k in free if k not in run and abs((pts[k] - mean) @ nv) <= 0.6 * GH
                        and along.min() - 2.6 * GH <= (pts[k] - mean) @ d <= along.max() + 2.6 * GH]
                if not more:
                    break
                run += more
                q = pts[run]
                mean = q.mean(axis=0)
                _, _, vt = np.linalg.svd(q - mean, full_matrices=False)
                e = vt[0] if vt[0][0] >= 0 else -vt[0]
                ang = math.degrees(math.atan2(e[1], e[0]))
            taken = set(int(k) for k in best[1]) | set(int(k) for k in run)
            free -= taken
            if os.environ.get("SLANT_DEBUG"):
                q = pts[run]
                print("   line cand: sweep %.0f deg -> %.1f deg, %d glyphs, span %.0f" % (best[2], ang, len(run), float(np.hypot(*(q.max(axis=0) - q.min(axis=0))))))
            span = float(np.hypot(*(pts[run].max(axis=0) - pts[run].min(axis=0))))
            if len(run) < 3 or abs(ang) < min_ang or abs(ang) > 85.0 or abs(math.sin(math.radians(ang))) * span < 0.6 * GH:
                continue                                   # not a line of type: its glyphs are left to the labels and the shapes
            cs = [comps[k] for k in run]
            x0, y0 = min(c[0] for c in cs), min(c[1] for c in cs)
            x1, y1 = max(c[0] + c[2] for c in cs), max(c[1] + c[3] for c in cs)
            ix0, iy0 = max(0, x0 - 3), max(0, y0 - 3)
            ix1, iy1 = min(self.W, x1 + 3), min(self.H, y1 + 3)
            def read(pad, scale, interp):                      # the line's crop turned upright, enlarged, and read
                jx0, jy0, jx1, jy1 = max(0, x0 - pad), max(0, y0 - pad), min(self.W, x1 + pad), min(self.H, y1 + pad)
                src = self.img[jy0:jy1, jx0:jx1]
                h, w = src.shape[:2]
                side = int(math.ceil(math.hypot(w, h))) + 4
                D = int(scale * side)
                M = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), ang, scale)
                M[0, 2] += D / 2.0 - w / 2.0         # the centre of the crop goes to the centre of the canvas
                M[1, 2] += D / 2.0 - h / 2.0
                B = cv2.warpAffine(src, M, (D, D), flags=interp, borderMode=cv2.BORDER_CONSTANT, borderValue=[255, 255, 255])
                fn = os.path.join(TMPDIR, "_slant_%d.png" % os.getpid())
                cv2.imwrite(fn, cv2.cvtColor(B, cv2.COLOR_RGB2BGR))
                rows = [r for r in ocr(fn) if r["conf"] >= 0.3 and r["text"].strip()
                        and abs(0.5 * (r["y0"] + r["y1"]) - D / 2.0) <= 0.12 * D]
                os.remove(fn)
                if not rows or max(0.5 * (r["y0"] + r["y1"]) for r in rows) - min(0.5 * (r["y0"] + r["y1"]) for r in rows) > 1.5 * GH:
                    return ""
                rows.sort(key=lambda r: r["x0"])
                out = ""
                for r in rows:
                    if out and not (out[-1].isspace() or r["text"][0].isspace()) and (
                            not any("\\u4e00" <= ch <= "\\u9fff" for ch in out[-1] + r["text"][0])):
                        out += " "
                    out += r["text"]
                return out

            def stream(t):                                   # the letters and digits of a reading, folds full width forms
                return "".join(ch for ch in unicodedata.normalize("NFKC", t) if ch.isalnum())

            reads = []
            for pad, scale, interp in ((3, 3.0, cv2.INTER_CUBIC), (6, 4.0, cv2.INTER_CUBIC), (3, 2.0, cv2.INTER_LINEAR)):
                try:
                    reads.append(read(pad, scale, interp))
                except Exception:
                    reads.append("")
            votes = {}
            for t in reads:
                if stream(t):
                    votes.setdefault(stream(t), []).append(t)
            text, conf = "", 0.0
            if votes:                                        # the reading met with in at least two crops, the longest such first
                pick = max(votes.items(), key=lambda kv: (min(2, len(kv[1])), len(kv[0])))
                text = pick[1][0]
                conf = 0.5
            agree = len(votes.get(stream(text), [])) if text else 0
            if os.environ.get("SLANT_DEBUG"):
                print("   line cand: %d glyphs at %.1f deg, read %r (agreed in %d of 3 crops: %r)" % (len(run), ang, text, agree, reads))
            kp = np.zeros(cc.max() + 1, bool)
            for c in cs:
                kp[c[5]] = True
            m = kp[cc]
            med = np.median(img[m], axis=0)
            col = self.cen[self.nearest_col(med)].copy()
            if np.sqrt(((col - 255.0) ** 2).sum()) < 20.0 and np.sqrt(((med - 255.0) ** 2).sum()) > 50.0:
                col = np.asarray(med, np.float64).copy()
            tight = (float(x0), float(y0), float(x1), float(y1))
            lines.append((dict(text=text, conf=conf, bg=-1, bgc=np.full(3, 255.0, np.float32), col=col, ink=int(m.sum()), tight=tight,
                               nglyph=len(run), obox=(tight[0], tight[1], tight[2], tight[3]), rot=float(ang), rots=[float(ang)],
                               gmask=[tuple(int(v) for v in c[:4]) for c in cs], rr_slant=[text] if text else [],
                               alt="", rr_rot=[], extra=False, slanted=True, rr_slant_crops=reads, slant_agree=agree), m))
            self.warn.append("line of type %r set at %.0f degrees, found from its %d glyphs" % (text, ang, len(run)))
        return ([l for l, m in lines], np.logical_or.reduce([m for l, m in lines])) if lines else None

    def text_glyphs(self):
        H, W = self.H, self.W
        T = np.zeros((H, W), bool)
        infos = []
        boxes = []
        for o in self.ocr:
            tall = (o["y1"] - o["y0"]) >= 1.5 * (o["x1"] - o["x0"]) and (o["y1"] - o["y0"]) >= 24
            sub = self._vertical_boxes(o) if tall else []
            boxes.extend(sub if sub else [dict(o, rot=0)])
        boxes += self._ocr_extra(boxes)          # text the first pass missed (read again, enlarged)
        boxes = self._rot_pass(boxes)           # vertical type the first pass cut into single characters
        bi = 0
        while bi < len(boxes):
            o = boxes[bi]
            bi += 1
            bx0, by0, bx1, by1 = o["x0"], o["y0"], o["x1"], o["y1"]
            wx0, wy0 = int(max(0, np.floor(bx0) - 8)), int(max(0, np.floor(by0) - 8))
            wx1, wy1 = int(min(W - 1, np.ceil(bx1) + 8)), int(min(H - 1, np.ceil(by1) + 8))
            if wx1 - wx0 < 3 or wy1 - wy0 < 3:
                continue
            R = (slice(wy0, wy1 + 1), slice(wx0, wx1 + 1))
            sub = self.lab[R]
            vals, cnt = np.unique(sub, return_counts=True)
            bg = int(vals[cnt.argmax()])
            bgc = np.full(3, 255.0, np.float32) if bg < 0 else self.cen[bg]
            dist = np.sqrt(((self.img[R].astype(np.float32) - bgc) ** 2).sum(axis=2))
            I = (dist > 70).astype(np.uint8)
            n, cc, stats, cent = cv2.connectedComponentsWithStats(I, connectivity=8)
            comps = []
            for ci in range(1, n):
                x, y, w, h, a = (int(v) for v in stats[ci])
                ax, ay = x + wx0, y + wy0
                # mostly inside the OCR box: the OCR's box is often a little too small for the word (white type
                # on a dark fill especially), and a glyph of a font is never cut in two
                iw = max(0, min(ax + w, bx1 + 3) - max(ax, bx0 - 3))
                ih = max(0, min(ay + h, by1 + 3) - max(ay, by0 - 3))
                inside = iw * ih >= 0.6 * max(1, w * h)
                if inside and a >= 4 and w >= 2 and h >= 2:
                    comps.append((ax, ay, w, h, a, ci))
            if o.get("rot"):                 # a rule running along the turned line is not one of its characters
                comps = [c for c in comps if not ((c[3] > 0.6 * (by1 - by0) and c[2] <= 3) or (c[2] > 0.6 * (bx1 - bx0) and c[3] <= 3))]
            comps = [c for c in comps if T[c[1]:c[1] + c[3], c[0]:c[0] + c[2]].sum() < 0.5 * c[4]]   # not taken by an earlier box
            if o.get("extra"):
                if sum(c[4] for c in comps) < 40:
                    continue
                toks = o["text"].split()
                if len(toks) > 1:                 # keep the words whose share of the box holds the missed glyphs
                    xs0 = min(c[0] for c in comps)
                    xs1 = max(c[0] + c[2] for c in comps)
                    slot = (bx1 - bx0) / len(toks)
                    sel = [t for i, t in enumerate(toks) if min(bx0 + (i + 1) * slot, xs1) - max(bx0 + i * slot, xs0) > 0]
                    if sel:
                        o = dict(o, text=" ".join(sel))
            if not o.get("rot") and comps:
                masks = [cc[y:y + h, x:x + w] == ci for x, y, w, h, a, ci in
                         [(c[0] - wx0, c[1] - wy0) + c[2:] for c in comps]]
                kept, groups = _glyph_groups([c[:5] for c in comps], o["text"], masks)
                if groups is not None:                # widely spaced tokens: one label per token
                    ng = max(groups) + 1
                    gx = [(min(c[0] for c, g in zip(kept, groups) if g == k), max(c[0] + c[2] for c, g in zip(kept, groups) if g == k))
                          for k in range(ng)]
                    gy = (min(c[1] for c in kept), max(c[1] + c[3] for c in kept))
                    texts = self._token_texts(gx, gy, o["text"])
                    for k in range(ng):
                        boxes.append(dict(o, x0=float(gx[k][0] - 3), x1=float(gx[k][1] + 3), y0=float(gy[0] - 3), y1=float(gy[1] + 3),
                                          text=texts[k][0], alt=texts[k][1], conf=min(o["conf"], 0.5), split=True))
                    self.warn.append("label %r split into %d tokens" % (o["text"], ng))
                    continue
                if len(kept) != len(comps):
                    comps = [c for c in comps if c[:5] in kept]
            if not o.get("rot"):
                slant = self._slant_labels(o, comps, cent, cc, R, dist, bg, bgc, wx0, wy0)
                if slant:
                    infos.extend(slant[0])
                    T[R] |= slant[1]
                    gone = set(slant[2])
                    # the lines of type found take the box: what is left are pieces of them or the edge of a
                    # neighbouring line, not a label of its own
                    ngl = sum(1 for c in comps if c[3] >= 6 and c[2] >= 2)
                    if ngl and sum(1 for c in comps if c[5] in gone and c[3] >= 6 and c[2] >= 2) >= 0.6 * ngl:
                        continue
                    comps = [c for c in comps if c[5] not in gone]
                    if not comps:
                        continue
                    # what is left is the rest of a label read along the line (not a label of its own) when its
                    # reading covers it
                    left = "".join(ch for ch in o["text"] if ch.isalnum())
                    if left and len(comps) < 3 and any(
                            left in "".join(ch for ch in s_["text"] if ch.isalnum()) or
                            "".join(ch for ch in s_["text"] if ch.isalnum()) in left for s_ in slant[0]):
                        continue
            keep = np.zeros(n, bool)
            for c in comps:
                keep[c[5]] = True
            m = keep[cc]
            if not m.any():
                self.warn.append("OCR label with no glyphs: %r at (%d,%d)" % (o["text"], bx0, by0))
                continue
            ys, xs = np.nonzero(m)
            tight = (float(wx0 + xs.min()), float(wy0 + ys.min()), float(wx0 + xs.max() + 1), float(wy0 + ys.max() + 1))
            if (tight[3] - tight[1]) < 6 or (tight[2] - tight[0]) < 3:
                continue                     # not text: dashes / rule fragments the OCR took for a label
            # plain thick strokes (hatching, slashes, an arrow's shaft) that the OCR took for letters: no glyph
            # of a font is as thick as half of its height
            solid = [c for c in comps if c[4] >= 30 and c[3] >= 6]
            fat = 0
            for c in solid:
                if max_thickness(cc[c[1]:c[1] + c[3], c[0]:c[0] + c[2]] == c[5]) / c[3] > 0.5:
                    fat += 1
            if solid and fat == len(solid) and not any("\u4e00" <= ch <= "\u9fff" for ch in o["text"]):
                self.warn.append("OCR label of plain strokes, not text: %r at (%d,%d)" % (o["text"], bx0, by0))
                continue
            far = dist[m] >= np.percentile(dist[m], 50)
            if not far.any():
                far = np.ones(int(m.sum()), bool)
            med = np.median(self.img[R][m][far], axis=0)
            col = self.cen[self.nearest_col(med)].copy()
            if np.sqrt(((col - bgc) ** 2).sum()) < 20.0 and np.sqrt(((med - bgc) ** 2).sum()) > 50.0:
                col = np.asarray(med, np.float64).copy()    # a text colour the palette lacks: the real one, not the background's
            T[R] |= m
            nglyph = sum(1 for c in comps if c[3] >= 6 and c[2] >= 2)     # glyphs: the components of a letter's size
            infos.append(dict(text=o["text"], conf=o["conf"], bg=bg, bgc=bgc, col=col, ink=int(m.sum()), tight=tight, nglyph=nglyph,
                              obox=(bx0, by0, bx1, by1), rot=int(o.get("rot", 0)),
                              rots=[int(r) for r in o.get("rots", [o.get("rot", 0)])], alt=o.get("alt", ""),
                              rr_rot=list(o.get("rr_rot") or []),
                              extra=bool(o.get("extra"))))
        return T, infos

    def reread(self, L):
        """the label re-read by the OCR from its tight box (upscaled x3 and x5): further spellings."""
        out = []
        x0, y0, x1, y1 = (int(round(v)) for v in L["tight"])
        cx0, cy0 = max(0, x0 - 6), max(0, y0 - 6)
        cx1, cy1 = min(self.W, x1 + 6), min(self.H, y1 + 6)
        crop = self.img[cy0:cy1, cx0:cx1]
        if crop.shape[0] < 4 or crop.shape[1] < 4:
            return out
        if L.get("rot"):
            crop = np.rot90(crop, int(L["rot"]))
        for fx in (3.0, 5.0):
            big = cv2.resize(crop, None, fx=fx, fy=fx, interpolation=cv2.INTER_CUBIC)
            tmp = os.path.join(TMPDIR, "_ocr_reread_%d.png" % os.getpid())
            cv2.imwrite(tmp, cv2.cvtColor(big, cv2.COLOR_RGB2BGR))
            rows = [r for r in ocr(tmp) if r["text"].strip()]
            if rows:
                out.append(max(rows, key=lambda r: r["conf"])["text"].strip())
        return list(dict.fromkeys(out))

    def _token_texts(self, gx, gy, text):
        """[(text, alt)] of every token of a split label: the token's neighbourhood re-read by the OCR
        upscaled (text), and the whole label's OCR text sliced per token (alt) when they differ."""
        n = len(gx)
        reread = []
        for (x0, x1) in gx:
            cx0, cx1 = int(max(0, x0 - 6)), int(min(self.W, x1 + 7))
            cy0, cy1 = int(max(0, gy[0] - 6)), int(min(self.H, gy[1] + 7))
            crop = cv2.resize(self.img[cy0:cy1, cx0:cx1], None, fx=3.0, fy=3.0, interpolation=cv2.INTER_CUBIC)
            tmp = os.path.join(TMPDIR, "_ocr_tok_%d.png" % os.getpid())       # per process: parallel runs must not overwrite each other's crops
            cv2.imwrite(tmp, cv2.cvtColor(crop, cv2.COLOR_RGB2BGR))
            rows = [r for r in ocr(tmp) if r["text"].strip()]
            reread.append(max(rows, key=lambda r: r["conf"])["text"].strip() if rows else "")
        toks = text.split()
        if len(toks) == n:
            sliced = toks
        else:                                               # slice by width
            s = text.replace(" ", "")
            tot = max(1.0, sum(b - a for a, b in gx))
            pos, acc, sliced = 0, 0.0, []
            for (a, b) in gx:
                acc += b - a
                end = int(round(len(s) * acc / tot))
                sliced.append(s[pos:end])
                pos = end
        out = []
        for k in range(n):
            t = reread[k] or sliced[k]
            out.append((t, "" if sliced[k] == t else sliced[k]))
        return out

    # ---------------- graphics
    def decompose(self):
        """Per colour: straight H/V strokes first (with sub-pixel refinement), dashed lines
        merged from stroke chains, then the remaining components as shapes / polylines."""
        H, W = self.H, self.W
        prims = self.prims
        soft = self.name in SOFT or getattr(self, "soft", False)
        if soft:
            if getattr(self, "cen0", None) is None:
                self.cen_full = np.vstack([self.cen, rare_colours(self.img, self.cen)]).astype(np.float32)   # the palette as found, and the
                self.cen = self.cen_full                       # colours it had no place for (a small badge, a narrow band): traced in their own colour
                self.cen0 = self._soft_palette()               # one colour per family of the figure
            if len(self.cen) != len(self.cen0) or not np.array_equal(np.asarray(self.cen, np.float32), self.cen0):
                self.cen = np.array(self.cen0, np.float32)     # tones a former pass left are not colours of the source
                # a pixel belongs to the family of the palette colour it is nearest to: the darkest grey stands for
                # all the greys, and a mid-grey is nearer to a dark colour of another hue than to it
                self.lab = self._fam_lab(assign(self.img, self.cen_full))        # thin or light strokes (a hairline drawn at a slant covers a third of each pixel): their pixels are
        # nearer to white than to any palette colour, so the assignment left them out - and nothing drew them.
        # They are ink all the same (as dark as the comparison's own definition of ink) and go with the
        # palette colour nearest to them.
        inkU = (self.lab < 0) & ~self.T & (self.img.min(axis=2) < INK_MAX)
        nearU = None
        if inkU.any():
            # ... but not the fringe of ink that is assigned (the anti-aliased edge of a shape or of a glyph,
            # which the shape's outline covers already, and the halo a JPEG leaves around ink): a piece of
            # unassigned ink that mostly touches assigned ink is such a fringe; the light piece of a thin
            # stroke touches assigned ink only where it meets the stroke's darker part
            val = self.img.min(axis=2).astype(np.float32)
            # the darkest assigned pixel next to each pixel (255: none)
            nb = ndimage.minimum_filter(np.where(self.lab >= 0, val, 255.0), size=3)
            nu, ccu, stu, _ = cv2.connectedComponentsWithStats(inkU.astype(np.uint8), connectivity=8)
            if nu > 1:
                idx = list(range(1, nu))
                mv = np.asarray(ndimage.mean(val, ccu, idx))
                nbv = np.minimum(np.asarray(ndimage.mean(nb, ccu, idx)), 255.0)
                fr = np.asarray(ndimage.mean(nb < 255.0, ccu, idx))          # share of the piece touching assigned ink
                # ... and that assigned ink is solid (the edge of a filled shape or of a bold stroke), not the thin
                # stroke of a small glyph, whose lighter strokes are just as unassigned
                sol = ndimage.maximum_filter(cv2.erode((self.lab >= 0).astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool), size=3)
                fs = np.asarray(ndimage.mean(sol, ccu, idx))
                drop = np.zeros(nu, bool)
                drop[1:] = (fr > 0.5) & (nbv < 0.6 * mv) & (fs > 0.5)
                if self.name in SOFT or getattr(self, "soft", False):   # the pale rim of a soft stroke is part of the stroke
                    drop[:] = False
                inkU &= ~drop[ccu]
        if self.name in SOFT or getattr(self, "soft", False):
            mn_ = self.img.min(axis=2)
            pale = (self.lab < 0) & ~self.T & (mn_ >= INK_MAX) & (mn_ < 236)     # a tint of the drawing: too pale for ink,
            if pale.any():                                                     # and too far from the family's colour to be assigned
                k5 = np.ones((5, 5), np.uint8)                                # (solid, unlike the halo a JPEG leaves around ink)
                inkU |= cv2.dilate(cv2.erode(pale.astype(np.uint8), k5), k5).astype(bool)
        if inkU.any():
            flat = self.img.reshape(-1, 3).astype(np.float32)
            ref = self.cen_full if soft else self.cen
            dist = ((flat[:, None, :] - ref[None, :, :]) ** 2).sum(axis=2)
            nearU = dist.argmin(axis=1).reshape(self.H, self.W)
            if soft:
                nearU = self._fam_of[nearU]
        self._near = nearU
        soft = self.name in SOFT or getattr(self, "soft", False)
        ncol0 = len(self.cen)
        self._tone_fam = list(range(ncol0))            # the family each colour added by the bands belongs to
        for ci in range(ncol0):
            col = self.cen[ci]
            M = ((self.lab == ci) | (inkU & (nearU == ci))) & ~self.T
            if M.sum() < 6:
                continue
            if soft:                    # not heads, strokes and shapes: the mask itself, in bands of tone - every pixel
                self._soft(M, prims, ci)
                continue
            n, cc, stats, _ = cv2.connectedComponentsWithStats(M.astype(np.uint8), connectivity=8)
            small = stats[:, 4] < 3
            small[0] = False
            M = M & ~small[cc]
            ni, hci, sti, _ = cv2.connectedComponentsWithStats((~M).astype(np.uint8), connectivity=4)
            hole = (sti[:, 4] == 1)
            hole[0] = False
            for k in np.flatnonzero(hole):
                hy, hx = divmod(int(np.flatnonzero(hci.ravel() == k)[0]), W)
                if 0 < hx < W - 1 and 0 < hy < H - 1:
                    M[hy, hx] = True                      # isolated missing pixel inside a stroke
            cv_pre = cov(self.img, col)
            head_used = np.zeros((H, W), bool)
            for hd in find_heads(M, cv_pre):
                tri, stem = hd["tri"], hd["stem"]
                M = (M & ~tri) | (tri & stem)
                head_used |= tri
                hd["col"] = ci
                prims.append(hd)
            for tp in tapered_lines(M, cv_pre):
                M &= ~tp.pop("mask")
                tp["col"] = ci
                prims.append(tp)
            hg, vg = strokes(M, axis=0), strokes(M, axis=1)

            def tkH(g):
                return g["y1"] - g["y0"] + 1

            def tkV(g):
                return g["x1"] - g["x0"] + 1

            cons = np.zeros((H, W), bool)
            for g in hg:
                if 2 <= tkH(g) <= 7:
                    cons[g["y0"]:g["y1"] + 1, g["x0"]:g["x1"] + 1] = True
            for g in vg:
                if 2 <= tkV(g) <= 7:
                    cons[g["y0"]:g["y1"] + 1, g["x0"]:g["x1"] + 1] = True
            free = M & ~cons
            hs = [g for g in hg if 2 <= tkH(g) <= 7]
            vs = [g for g in vg if 2 <= tkV(g) <= 7]
            for g in hg:
                L = g["x1"] - g["x0"] + 1
                if tkH(g) == 1 and L >= 12:
                    nb = free[max(0, g["y0"] - 1):g["y0"] + 2, g["x0"]:g["x1"] + 1].sum() - free[g["y0"], g["x0"]:g["x1"] + 1].sum()
                    if nb <= 0.25 * L:
                        hs.append(g)
            for g in vg:
                L = g["y1"] - g["y0"] + 1
                if tkV(g) == 1 and L >= 12:
                    nb = free[g["y0"]:g["y1"] + 1, max(0, g["x0"] - 1):g["x0"] + 2].sum() - free[g["y0"]:g["y1"] + 1, g["x0"]].sum()
                    if nb <= 0.25 * L:
                        vs.append(g)
            used = head_used.copy()
            S = []
            for g in hs:
                r = stroke_refine(self.img, col, g)
                S.append(dict(t="stroke", col=ci, horiz=True, a=r["a"], b=r["b"], c=(r["top"] + r["bot"]) / 2, w=r["bot"] - r["top"]))
                used[g["y0"]:g["y1"] + 1, g["x0"]:g["x1"] + 1] = True
            for g in vs:
                box = used[g["y0"]:g["y1"] + 1, g["x0"]:g["x1"] + 1]
                if box.mean() > 0.5:
                    continue
                r = stroke_refine(self.img, col, g)
                S.append(dict(t="stroke", col=ci, horiz=False, a=r["top"], b=r["bot"], c=(r["a"] + r["b"]) / 2, w=r["b"] - r["a"]))
                used[g["y0"]:g["y1"] + 1, g["x0"]:g["x1"] + 1] = True
            S = self.merge_dashes(S)
            prims.extend(S)
            rem = M
            rem3 = rem & ~used
            usedD = cv2.dilate(used.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
            cv_ = cov(self.img, col)
            n, cc, st, cen_ = cv2.connectedComponentsWithStats(rem3.astype(np.uint8), connectivity=8)
            for k in range(1, n):
                x, y, w, h, a = st[k]
                if a < 3:
                    continue
                sub = cc[y:y + h, x:x + w] == k
                dbg = _DBG and _DBG[0] <= x <= _DBG[2] and _DBG[1] <= y <= _DBG[3]
                if dbg:
                    print("DBG comp col%d at (%d,%d) %dx%d area %d used %.2f" % (ci, x, y, w, h, a, used[y:y + h, x:x + w][sub].mean()))
                if used[y:y + h, x:x + w][sub].mean() >= 0.7:
                    continue                         # already covered by strokes drawn above
                x0, y0 = max(0, x - 2), max(0, y - 2)
                x1, y1 = min(W, x + w + 2), min(H, y + h + 2)
                comp = (cc[y0:y1, x0:x1] == k).astype(np.uint8)
                if cv_[y0:y1, x0:x1][comp > 0].mean() < 0.5 and usedD[y0:y1, x0:x1][comp > 0].any():
                    continue                         # antialias fringe of a stroke
                # (not a label traced as outlines: its glyphs are meant to be drawn, whatever their size)
                lab = next((L for L in self.labels if not L.get("outline") and L["tight"][0] - 3 <= x and x + w <= L["tight"][2] + 3 and L["tight"][1] - 3 <= y and y + h <= L["tight"][3] + 3), None)
                if lab is not None and w <= 30 and h <= 30:
                    self.warn.append("small leftover inside label %r at (%d,%d) %dx%d" % (lab["text"], x, y, w, h))
                    continue
                thin = max_thickness(comp) <= 8.0
                sh = classify_shape(comp, x0, y0, self.img, col)
                glyph = next((L for L in self.labels if L.get("outline") and L["tight"][0] - 3 <= x and x + w <= L["tight"][2] + 3
                              and L["tight"][1] - 3 <= y and y + h <= L["tight"][3] + 3), None)
                if dbg:
                    print("DBG    thin %s sh %s glyph %s" % (thin, (sh or {}).get("kind"), bool(glyph)))
                if glyph is not None or (w <= 24 and h <= 24):
                    # a small blob (a glyph traced as outlines, a piece of one): its exact outline - outer ring and
                    # holes - never a skeleton polyline pruned of its short strokes, which loses half of it
                    drawn = False
                    for oi_, ring_ in outline(comp, 0.5)[0]:
                        dp_ = cv2.approxPolyDP(np.array(ring_, np.float32).reshape(-1, 1, 2), 0.5, True).reshape(-1, 2).astype(np.float64)
                        if len(dp_) < 3:
                            continue
                        hh_ = []
                        for hole_ in outline(comp, 0.5)[1][oi_]:
                            dh_ = cv2.approxPolyDP(np.array(hole_, np.float32).reshape(-1, 1, 2), 0.5, True).reshape(-1, 2).astype(np.float64)
                            if len(dh_) >= 3:
                                hh_.append([(float(q_[0] + x0), float(q_[1] + y0)) for q_ in dh_])
                        prims.append(dict(kind="fill", col=ci, outer=[(float(q_[0] + x0), float(q_[1] + y0)) for q_ in dp_], holes=hh_))
                        drawn = True
                    if drawn:
                        continue
                simple = sh is not None and sh["kind"] == "poly" and len(sh.get("pts", [])) <= 6 and sh.get("convex")
                if thin and not simple:
                    pls = path_polylines(comp.astype(bool), prune_px=max(4.0, max_thickness(comp) * 0.8))
                    # one stroke the tracer walked in both directions (or twice): one line stands for it, and
                    # its width is the whole of the stroke's - not a share that leaves the line too faint
                    seen, uniq = set(), []
                    for p in pls:
                        (ax_, ay_), (bx_, by_) = p["pts"][0], p["pts"][-1]
                        key = (round(ax_), round(ay_), round(bx_), round(by_), bool(p["closed"]))
                        if key in seen or (round(bx_), round(by_), round(ax_), round(ay_), bool(p["closed"])) in seen:
                            continue
                        seen.add(key)
                        uniq.append(p)
                    pls = uniq
                    length = sum(p["n"] for p in pls)
                    if pls and length >= 3:
                        wid = max(0.8, float(cv_[y0:y1, x0:x1][comp > 0].sum()) / float(length))
                        for p in pls:
                            pts = [(px + x0 + 0.5, py + y0 + 0.5) for px, py in p["pts"]]
                            prims.append(dict(t="line", col=ci, pts=extend_ends(pts, max(0.0, wid / 2 - 0.5)) if not p["closed"] else pts, w=wid, closed=p["closed"]))
                        continue
                if sh is None:
                    self.warn.append("unclassified leftover col%d at (%d,%d) %dx%d area %d" % (ci, x, y, w, h, a))
                    continue
                sh["col"] = ci
                if w <= 7 and h <= 7 and a >= 3:
                    sh = dict(t="dot", col=ci, c=(x + w / 2.0, y + h / 2.0), r=math.sqrt(a / math.pi) * 0.95)
                prims.append(sh)
        if len(self.cen) != ncol0:
            # the bands of tone added colours to the palette: the source is labelled with them too (so that both
            # sides count the same ink) - but only with tones of its own family
            lt = assign(self.img, self.cen)
            if getattr(self, "_fam_of", None) is not None and len(self._tone_fam) == len(self.cen):
                fam_t = np.asarray(self._tone_fam)[np.clip(lt, 0, None)]
                fam_f = self._fam_lab(assign(self.img, self.cen_full))
                self.lab = np.where((lt >= 0) & (fam_t == np.clip(fam_f, 0, None)), lt, fam_f)
            else:
                self.lab = lt

    def _soft_palette(self):
        """the colours a figure is traced in when its strokes are soft: colours that differ only in lightness
        (the greys anti-aliasing and thin strokes leave) are one layer - the bands of darkness tell them apart -,
        and so are near colours; the darkest of a family stands for it (paler pixels lie nearer to it than to any
        other family, or are left unassigned and go with the nearest)"""
        cen = np.asarray(self.cen, np.float32)
        fams = []                                   # [[representative colour]]
        self._fam_of = np.zeros(len(cen), int)      # the family of every palette colour
        for k_, c in enumerate(cen):
            for fi, f in enumerate(fams):
                r = f[0]
                grey = float(c.max() - c.min()) < 45.0 and float(r.max() - r.min()) < 45.0
                if grey or float(np.abs(c - r).max()) < 55.0:
                    if c.mean() < r.mean():
                        f[0] = c
                    self._fam_of[k_] = fi
                    break
            else:
                fams.append([c])
                self._fam_of[k_] = len(fams) - 1
        return np.asarray([f[0] for f in fams], np.float32)

    def _fam_lab(self, lab):
        """palette labels -> family labels (a pixel left unassigned stays so)"""
        return np.where(lab >= 0, self._fam_of[np.clip(lab, 0, None)], -1)

    def _tone(self, rgb, fam=None):
        """the palette colour nearest to `rgb`; added to the palette (as a colour of family `fam`) when every
        colour is farther than 6"""
        d = np.sqrt(((self.cen - rgb[None, :].astype(np.float32)) ** 2).sum(axis=1))
        i = int(d.argmin())
        if d[i] <= 6.0:
            return i
        self.cen = np.vstack([self.cen, rgb[None, :].astype(np.float32)])
        if getattr(self, "_tone_fam", None) is not None:
            self._tone_fam.append(-1 if fam is None else fam)
        return len(self.cen) - 1

    def _bands(self, mask, ci, prims, eps=None):
        """every component of the mask, traced exactly (outer ring and holes, pushed half a pixel out) and filled"""
        n, cc, st, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
        if eps is None:                                     # large drawings get coarser contours: the file stays of a size
            # the tolerance is a third of a pixel: a larger one lets the outline of a line one or two pixels thick wander
            # by most of its thickness (table rules came out grey)
            eps = 0.3
        for k in range(1, n):
            x, y, w, h, a = st[k]
            # a margin of one pixel round the component: the outline is pushed half a pixel outwards, and at the
            # edge of a canvas that margin would be cut off (a row of pixels came out three quarters of one thick)
            comp = np.pad((cc[y:y + h, x:x + w] == k).astype(np.uint8), 1)
            # a thin piece (a hairline, the row of pixels of a rule) keeps a finer contour: the usual tolerance would let its
            # outline wander by most of its thickness
            outers, holes = outline(comp, 0.5, ss=4, eps=eps)
            for oi, ring in outers:
                pts = [(float(px + x - 1), float(py + y - 1)) for px, py in ring]
                if len(pts) >= 3:
                    prims.append(dict(kind="fill", col=ci, outer=pts,
                                      holes=[[(float(qx + x - 1), float(qy + y - 1)) for qx, qy in hole] for hole in holes[oi] if len(hole) >= 3]))

    def _soft(self, M, prims, ci):
        """line art traced band by band.  The ink of the layer (a family of colours that differ in lightness only,
        its darkest member standing for it) lies on the axis colour -> white: at the family's own colour, paler
        (anti-aliasing, thin strokes, a pale tint of the family), or darker (type set over a light tint).  It is
        cut into zones by its place on that axis, each zone traced exactly (outer rings and holes) and filled with
        the mean colour of its own pixels, the palest first and the darker ones over them; a solid fill inside a
        zone is filled in its own colour.  A stroke keeps its softness and its darkness; junctions, ends and
        symbols keep their shape."""
        C = self.cen[ci].astype(np.float32)
        w = 255.0 - C
        img = self.img.astype(np.float32)
        wn = max(1.0, float((w * w).sum()))
        t = ((img - C) * w).sum(axis=2) / wn                  # 0: the family's colour; 1: white; below 0: darker
        g = img.mean(axis=2)
        M = M & (img.min(axis=2) < 236)
        if not M.any():
            return
        own = M & (np.abs(t) <= SOFT_OWN)
        rest = M & ~own
        # a small piece (a glyph of traced type, a dot): its ink on either side of the colour in one zone of its
        # own mean colour - the nested zones would cost several polygons where the eye cannot tell
        n, cc, st, _ = cv2.connectedComponentsWithStats(M.astype(np.uint8), connectivity=8)
        tiny = np.zeros(n, bool)
        tiny[1:] = (st[1:, 2] <= 18) & (st[1:, 3] <= 18)
        if tiny.any():
            for side in (rest & (t < 0) & tiny[cc], rest & (t >= 0) & tiny[cc]):
                if side.sum() >= 4:
                    self._bands(side, self._tone(img[side].mean(axis=0), ci), prims)
            rest &= ~tiny[cc]
        cuts = [-1e9, -0.5, -SOFT_OWN, SOFT_OWN, 0.27, 0.42, 0.62, 0.87, 1.0]
        bands = []                                              # [(lightness of its colour, mask, colour index)]
        for j in range(len(cuts) - 1):
            zone = rest & (t < cuts[j + 1]) & (t >= cuts[j])
            if zone.sum() < 4:
                continue
            ci_ = self._tone(img[zone].mean(axis=0), ci)
            bands.append((float(g[zone].mean()), zone, ci_))
            core = cv2.erode(zone.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
            if core.sum() >= 24:                              # a solid fill inside the zone: in its own colour, not the zone's mean
                mc = float(np.median(g[core]))
                solid = zone & (np.abs(g - mc) <= 6.0)
                if solid.sum() >= 24 and abs(float(g[zone].mean()) - mc) > 6.0:
                    bands.append((float(g[solid].mean()), solid, self._tone(img[solid].mean(axis=0), ci)))
        if own.any():
            # in the mean colour of its own pixels: the family stands for colours that differ a little in
            # lightness, and its darkest member painted a solid fill a quarter darker than the source
            bands.append((float(g[own].mean()), own, self._tone(img[own].mean(axis=0), ci)))
        # the outlines of neighbouring zones overlap by half a pixel each way: the lighter zones go first, so that
        # the darker ones lie on top and a dark stroke keeps its full weight (traced darkest first, a line two
        # pixels thick came out one pixel thick)
        for _, mask_, ci_ in sorted(bands, key=lambda b_: -b_[0]):
            self._bands(mask_, ci_, prims)

    def merge_dashes(self, S):
        out, used = [], [False] * len(S)
        for horiz in (True, False):
            idx = [i for i, s in enumerate(S) if s["horiz"] == horiz]
            groups = []
            for i in idx:
                s = S[i]
                for g in groups:
                    if abs(g[0]["c"] - s["c"]) <= 1.5 and abs(g[0]["w"] - s["w"]) <= 0.8:
                        g.append(s); break
                else:
                    groups.append([s])
            for g in groups:
                g.sort(key=lambda s: s["a"])
                chains, cur = [], []
                for s in g:
                    if cur:
                        gap = s["a"] - cur[-1]["b"]
                        ref = np.median([cur[j + 1]["a"] - cur[j]["b"] for j in range(len(cur) - 1)]) if len(cur) > 1 else gap
                        ln = np.median([q["b"] - q["a"] for q in cur])
                        if abs(gap - ref) <= max(1.5, 0.2 * ref) and abs((s["b"] - s["a"]) - ln) <= 2.0 and gap > 1.0:
                            cur.append(s); continue
                    if len(cur) >= 4:
                        chains.append(cur)
                    cur = [s]
                if len(cur) >= 4:
                    chains.append(cur)
                for ch in chains:
                    for s in ch:
                        used[S.index(s)] = True
                    out.append(dict(t="dash", col=ch[0]["col"], horiz=horiz, a=ch[0]["a"], b=ch[-1]["b"], c=ch[0]["c"], w=ch[0]["w"],
                                    on=float(np.median([q["b"] - q["a"] for q in ch])), off=float(np.median([ch[j + 1]["a"] - ch[j]["b"] for j in range(len(ch) - 1)]))))
        out.extend(s for i, s in enumerate(S) if not used[i])
        return out


if __name__ == "__main__":
    f = Fig(sys.argv[1])
    f.decompose()
    print("size", f.W, f.H, "colours", ["#" + hexc(c) for c in f.cen], [round(100.0 * (f.lab == i).sum() / (f.W * f.H), 3) for i in range(len(f.cen))])
    for L in f.labels:
        print("label %-16r conf %.2f tight %s bg %d col #%s ink %d" % (L["text"], L["conf"], tuple(round(v, 1) for v in L["tight"]), L["bg"], hexc(L["col"]), L["ink"]))
    kinds = {}
    for p in f.prims:
        kinds[p.get("t", p.get("kind"))] = kinds.get(p.get("t", p.get("kind")), 0) + 1
    print("primitives:", kinds)
    for p in f.prims:
        k = p.get("t", p.get("kind"))
        if k == "stroke":
            print("  stroke col%d %s a=%.1f b=%.1f c=%.1f w=%.2f" % (p["col"], "H" if p["horiz"] else "V", p["a"], p["b"], p["c"], p["w"]))
        elif k == "dash":
            print("  dash   col%d %s a=%.1f b=%.1f c=%.1f w=%.2f on=%.2f off=%.2f" % (p["col"], "H" if p["horiz"] else "V", p["a"], p["b"], p["c"], p["w"], p["on"], p["off"]))
        elif k == "line":
            print("  line   col%d n=%d w=%.2f closed=%s pts=%s" % (p["col"], len(p["pts"]), p["w"], p["closed"], [(round(x, 1), round(y, 1)) for x, y in p["pts"][:8]]))
        elif k in ("rect", "rrect", "restring"):
            print("  %-7s col%d rect=%s %s" % (k, p["col"], tuple(round(v, 2) for v in p["rect"]), ("w=%.2f" % p["width"]) if k == "restring" else ("r=%.1f" % p["r"]) if k == "rrect" else ""))
        elif k == "poly":
            print("  poly   col%d n=%d pts=%s" % (p["col"], len(p["pts"]), [(round(x, 1), round(y, 1)) for x, y in p["pts"]]))
        elif k == "fill":
            print("  fill   col%d outer n=%d holes=%s" % (p["col"], len(p["outer"]), [len(h) for h in p["holes"]]))
        elif k == "dot":
            print("  dot    col%d c=(%.1f,%.1f) r=%.2f" % (p["col"], p["c"][0], p["c"][1], p["r"]))
        else:
            print("  ", k, p.get("col"), tuple(round(v, 1) for v in p.get("bbox", ())))
    for w in f.warn:
        print("WARN", w)
