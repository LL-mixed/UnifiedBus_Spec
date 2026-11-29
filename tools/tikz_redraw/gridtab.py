"""gridtab.py - a bitmap that is a table (ruled cells with text) redrawn as a real LaTeX tabular.

    gridtab.py [-q] <png...>                    redraw, compile standalone, verify  (RESULT: OK / REVIEW / UNSUPPORTED)
    gridtab.py --install <repo> <ch>/<name>...  install the figures that pass as figures/tikz/<ch>/<name>.tex

The figure file is a tabular whose column widths and row heights are taken from the bitmap, so it takes the
place of the bitmap at the same natural size.  Cell fills are \\cellcolor, texts are real text; font family,
weight, size and spelling of every text come from the glyph probes of tikzbuild.calibrate_text.

Grid model: xs / ys are the centres of the rules.  Elementary cells are merged over every missing edge
(union-find); a merged cell must be rectangular and is emitted as one \\multicolumn.  Every cell carries the
rule of its right edge (and of the left edge when it is the first one), so the preamble needs no rules.
Verification against the bitmap: every rule found again at its place, no extra long rule, cell fills within
24 levels, every text re-read by the OCR from the rendered table and overlapping the original ink.
"""
import json
import os
import re
import shutil
import sys
import unicodedata

import cv2
import numpy as np
import pymupdf

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common as C          # noqa: E402
import figvec as F          # noqa: E402
import tikzbuild as T       # noqa: E402

INK_T = 222            # min(R, G, B) below this is ink: rules are mid-grey, fills are light
WORK = F.TMPDIR
BASE = T.BASE + "\\usepackage{array}\n\\usepackage[table]{xcolor}\n\\usepackage{multirow}\n\\usepackage{colortbl}\n"
PRESENT = 0.6          # an edge is ruled when this fraction of it is covered by ink
UNREAD = "\uFFFD"          # placeholder for ink that no OCR could read (single glyphs are resolved by glyph matching)


class Unsupported(Exception):
    pass


# ------------------------------------------------------------------ glyph templates
CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz=-+/:;.,|!?()<>*"
FONT_FILES = ["/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
              "/System/Library/Fonts/HelveticaNeue.ttc", "/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"]
_TPL = None


def templates():
    """ink masks of every character rendered with the fonts at hand (the two built-in Helvetica faces always,
    system sans fonts when they exist), each cropped to its own bounding box"""
    global _TPL
    if _TPL is not None:
        return _TPL
    tpl = {}
    faces = [("helv", None), ("hebo", None)] + [("F%d" % i, f) for i, f in enumerate(FONT_FILES) if os.path.exists(f)]
    for name, ff in faces:
        for ch in CHARS:
            try:
                doc = pymupdf.open()
                pg = doc.new_page(width=140, height=160)
                pg.insert_text((20, 120), ch, fontname=name, fontfile=ff, fontsize=100, color=(0, 0, 0))
                pix = pg.get_pixmap(matrix=pymupdf.Matrix(1, 1), colorspace=pymupdf.csGRAY, alpha=False)
                m = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width) < 128
                ys, xs = np.nonzero(m)
                if len(xs):
                    tpl.setdefault(ch, []).append(m[ys.min():ys.max() + 1, xs.min():xs.max() + 1])
            except Exception:       # noqa: BLE001 - a font that cannot be loaded is simply not a template
                pass
    _TPL = tpl
    return tpl


def classify_glyph(mask):
    """the characters that a glyph's ink mask looks like: [(char, iou)] sorted by iou.  A template is scaled to
    the height of the glyph but keeps its own width: a narrow 0 is no O, a D or an o (stretching a template to
    the glyph's box would make all four fit)"""
    H, W = mask.shape
    out = []
    if H >= 6 and W >= 2:
        gx = float(np.nonzero(mask)[1].mean()) if mask.any() else W / 2.0
        for ch, ts in templates().items():
            best = 0.0
            for g in ts:
                gh, gw = g.shape
                ew = gw * H / float(gh)                     # the template's width at the glyph's height
                if abs(np.log(ew / W)) > 0.15:
                    continue
                r = cv2.resize(g.astype(np.uint8), (max(1, int(round(ew))), H), interpolation=cv2.INTER_LINEAR) > 0
                CW, CH = W + max(W, r.shape[1]) + 6, H + 6
                a, b = np.zeros((CH, CW), bool), np.zeros((CH, CW), bool)
                a[3:3 + H, 3:3 + W] = mask
                ox = 3 + int(round(gx - (np.nonzero(r)[1].mean() if r.any() else r.shape[1] / 2.0)))
                x0 = min(max(0, ox), CW - r.shape[1])
                b[3:3 + H, x0:x0 + r.shape[1]] = r
                best = max(best, float((a & b).sum()) / float((a | b).sum()))
            out.append((ch, best))
    out.sort(key=lambda c: -c[1])
    return out

# ------------------------------------------------------------------ rules
_ALIKE = str.maketrans({"O": "0", "o": "0", "Q": "0", "D": "0", "l": "1", "I": "1", "|": "1", "Z": "2", "S": "5", "B": "8", "G": "6",
                        "g": "9", "q": "9", "U": "0"})


def look_alike(t):
    """a text with the letters that look like digits folded onto the digits: the OCR of the render may read
    the 0 of 'Byte0' as an O although the glyph consensus of the source has settled the digit"""
    return norm(t).translate(_ALIKE)


def glyph_boxes(img, tight, col, bgc):
    """The glyphs of a text: the connected components of its text-coloured ink inside its tight box (area >= 6 px,
    height >= 5 px); parts that lie above each other (the dot of an i, the two dots of a colon) are one glyph; a
    speck (< 6 % of the text's ink) is dropped.  Returns the boxes (x0, x1, y0, y1) sorted by x and their union box."""
    H, W = img.shape[:2]
    x0, y0, x1, y1 = [int(round(v)) for v in tight]
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W, x1), min(H, y1)
    if x1 <= x0 or y1 <= y0:
        return [], None
    m = (F.cov(img[y0:y1, x0:x1], col, bgc) > 0.5).astype(np.uint8)            # text colour only
    n, _, st, _ = cv2.connectedComponentsWithStats(m)
    cs = sorted((x0 + int(st[i, 0]), y0 + int(st[i, 1]), x0 + int(st[i, 0] + st[i, 2]), y0 + int(st[i, 1] + st[i, 3]), int(st[i, 4]))
                for i in range(1, n) if st[i, 4] >= 6 and st[i, 3] >= 5)

    def one_glyph(a, b):
        return a[3] <= b[1] + 1 or b[3] <= a[1] + 1                           # one lies entirely above the other
    groups = []
    for c in cs:
        g = None
        for q in groups:
            if any(one_glyph(p, c) or one_glyph(c, p) for p in q):
                g = q
                break
        (g if g is not None else groups.append([]) or groups[-1]).append(c)
    total = sum(sum(p[4] for p in r) for r in groups)
    # a speck is small against the label's ink as a whole and against its ordinary glyphs (the median of the larger
    # half), so that neither many specks nor many glyphs fool the rule
    areas = sorted((sum(p[4] for p in r) for r in groups), reverse=True)
    ref = float(np.median(areas[:(len(areas) + 1) // 2])) if areas else 0.0
    boxes = [(min(p[0] for p in q), max(p[2] for p in q), min(p[1] for p in q), max(p[3] for p in q))
             for q in groups if sum(p[4] for p in q) >= 0.06 * max(1, total) or sum(p[4] for p in q) >= 0.10 * ref]
    boxes.sort()
    union = (min(b[0] for b in boxes), max(b[1] for b in boxes), min(b[2] for b in boxes), max(b[3] for b in boxes)) if boxes else None
    return boxes, union


def ink_bbox(mask):
    ys, xs = np.nonzero(mask)
    if len(ys) < 4:
        return None
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def ink_of(img):
    return img.min(axis=2) < INK_T


def merge_intervals(spans, gap=6):
    out = []
    for a, b in sorted(spans):
        if out and a - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def overlap(a, b):
    return max(0, min(a[1], b[1]) - max(a[0], b[0]) + 1)


def segments(ink, axis, min_len=16, max_th=10):
    """straight ink runs (after an opening with a 16 px bar) that are long and thin"""
    k = (min_len, 1) if axis == "h" else (1, min_len)
    m = cv2.morphologyEx(ink.astype(np.uint8), cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, k))
    n, _, st, _ = cv2.connectedComponentsWithStats(m)
    out = []
    for i in range(1, n):
        x, y, w, h, _ = (int(v) for v in st[i])
        if axis == "h" and w >= min_len and h <= max_th:
            out.append(dict(axis="h", c=y + (h - 1) / 2.0, lo=x, hi=x + w - 1, th=h))
        elif axis == "v" and h >= min_len and w <= max_th:
            out.append(dict(axis="v", c=x + (w - 1) / 2.0, lo=y, hi=y + h - 1, th=w))
    return out


def lines_of(segs):
    """segments lying on one line (centres within 4 px) -> dict(axis, c, th, spans, lo, hi, len)"""
    out = []
    for s in sorted(segs, key=lambda s: s["c"]):
        for L in out:
            if abs(L["c"] - s["c"]) <= 4 and abs(L["th"] - s["th"]) <= 1:      # same position, same thickness
                L["c"] = (L["c"] * L["n"] + s["c"]) / (L["n"] + 1)
                L["n"] += 1
                L["th"] = max(L["th"], s["th"])
                L["spans"].append((s["lo"], s["hi"]))
                break
        else:
            out.append(dict(axis=s["axis"], c=s["c"], th=s["th"], spans=[(s["lo"], s["hi"])], n=1))
    for L in out:
        L["spans"] = merge_intervals(L["spans"])
        L["lo"] = min(a for a, _ in L["spans"])
        L["hi"] = max(b for _, b in L["spans"])
        L["len"] = sum(b - a + 1 for a, b in L["spans"])
    return out


def find_rules(img, ink=None):
    """all rules of an image (source bitmap or render)"""
    ink = ink_of(img) if ink is None else ink
    return lines_of(segments(ink, "h")), lines_of(segments(ink, "v"))


def edge(ink, p, a, b, axis):
    """fraction of the edge from a to b (at position p) that is covered by ink"""
    a, b = int(round(a)), int(round(b))
    trim = min(3, max(0, (b - a) // 4))
    p = int(round(p))
    Hh, Ww = ink.shape
    lo, hi = max(0, p - 3), min(Ww if axis == "v" else Hh, p + 4)        # x range for a vertical edge, y range for a horizontal one
    a, b = max(0, a), min(Hh if axis == "v" else Ww, b)
    trim = min(3, max(0, (b - a) // 4))
    band = ink[a + trim:b - trim, lo:hi] if axis == "v" else ink[lo:hi, a + trim:b - trim]
    return float(band.any(axis=1 if axis == "v" else 0).mean()) if band.size else 0.0


def merge_pos(a, tol=2.5):
    out = []
    for v in sorted(a):
        if out and v - out[-1][-1] <= tol:
            out[-1].append(v)
        else:
            out.append([v])
    return [sum(g) / len(g) for g in out]


def mode_colour(img, x0, y0, x1, y1):
    H, W = img.shape[:2]
    patch = img[int(max(0, y0)):int(min(H, y1)), int(max(0, x0)):int(min(W, x1))].reshape(-1, 3)
    if not len(patch):
        return np.array([255, 255, 255], np.float32)
    vals, cnt = np.unique(patch, axis=0, return_counts=True)
    return vals[cnt.argmax()].astype(np.float32)


def norm(t):
    return "".join(ch for ch in unicodedata.normalize("NFKC", t) if not ch.isspace())


# ------------------------------------------------------------------ the table
class Tab:
    def __init__(self, path, unit):
        self.fig = F.Fig(path, unit_pt=unit)
        self.path = path
        self.name = self.fig.name
        self.img = self.fig.img
        self.H, self.W = self.fig.H, self.fig.W
        self.u = unit
        self.ink = ink_of(self.img)
        self.problems = []                 # why the figure is not (or not cleanly) a table
        self.bad = []                      # failed checks of the render
        self.nodes = []

    # -- geometry -----------------------------------------------------------------
    def analyse(self):
        ink, W, H = self.ink, self.W, self.H
        hl, vl = lines_of(segments(ink, "h")), lines_of(segments(ink, "v"))
        if getattr(self, "general", False):
            xs, ys, th = self.arrangement(hl, vl)
            x0, x1, y0, y1 = xs[0], xs[-1], ys[0], ys[-1]
            n, m = len(xs) - 1, len(ys) - 1
            if n * m > 2500:
                raise Unsupported("grid too fine (%d x %d)" % (n, m))
            self.xs, self.ys, self.th, self.box, self.n, self.m = xs, ys, th, (x0, y0, x1, y1), n, m
            self.edges()
            return
        hmax = max((L["len"] for L in hl), default=0.0)
        vmax = max((L["len"] for L in vl), default=0.0)
        if hmax < 0.3 * W or vmax < 0.15 * H:
            raise Unsupported("no ruled grid (longest rules %.0f / %.0f px)" % (hmax, vmax))
        hl.sort(key=lambda L: -L["len"])
        vl.sort(key=lambda L: -L["len"])
        H0, V0 = hl[0], vl[0]
        x0, x1, y0, y1 = H0["lo"], H0["hi"], V0["lo"], V0["hi"]       # x range of the longest rule, y range of the tallest
        Hs, Vs = [], []
        for _ in range(3):                 # the table box, from the rules that cross the others
            Hs = [L for L in hl if L["len"] >= 0.4 * H0["len"] and y0 - 6 <= L["c"] <= y1 + 6
                  and overlap((L["lo"], L["hi"]), (x0, x1)) >= 0.5 * L["len"]]
            Vs = [L for L in vl if L["len"] >= 0.4 * V0["len"] and x0 - 6 <= L["c"] <= x1 + 6
                  and overlap((L["lo"], L["hi"]), (y0, y1)) >= 0.5 * L["len"]]
            if not Hs or not Vs:
                raise Unsupported("no ruled grid")
            x0, x1 = min(L["c"] for L in Vs), max(L["c"] for L in Vs)
            y0, y1 = min(L["c"] for L in Hs), max(L["c"] for L in Hs)
        th = float(np.median([L["th"] for L in Hs + Vs]))
        xs, ys = sorted(L["c"] for L in Vs), sorted(L["c"] for L in Hs)
        # short rules crossing a whole row / column band (bit separators of a ruler row, rules inside merged areas)
        for L in hl:
            if L not in Hs and L["th"] <= 1.6 * th + 0.5 and y0 < L["c"] < y1 and any(
                    any(overlap(sp, (a, b)) >= 0.75 * (b - a) for sp in L["spans"]) for a, b in zip(xs, xs[1:])):
                ys.append(L["c"])
        for L in vl:
            if L not in Vs and L["th"] <= 1.6 * th + 0.5 and x0 < L["c"] < x1 and any(
                    any(overlap(sp, (a, b)) >= 0.75 * (b - a) for sp in L["spans"]) for a, b in zip(ys, ys[1:])):
                xs.append(L["c"])
        xs, ys = merge_pos(xs), merge_pos(ys)
        if len(xs) < 2 or len(ys) < 2:
            raise Unsupported("no cells")
        n, m = len(xs) - 1, len(ys) - 1
        if n * m > 2500:
            raise Unsupported("grid too fine (%d x %d)" % (n, m))
        self.xs, self.ys, self.th, self.box, self.n, self.m = xs, ys, th, (x0, y0, x1, y1), n, m
        self.edges()

    def arrangement(self, hl, vl):
        """the grid lines of a table whose rules do not all run across the whole table (the rule between the
        sub-rows of one register, bit separators of a header row): every rule longer than a letter stroke that
        does not lie inside a text is a grid line; the edges between neighbouring grid lines are measured cell
        by cell"""
        W, H = self.W, self.H
        boxes = [(o["x0"], o["y0"], o["x1"], o["y1"]) for o in self.fig.ocr]

        def in_text(x0, y0, x1, y1):
            return any(bx0 - 2 <= x0 and x1 <= bx1 + 2 and by0 - 3 <= y0 and y1 <= by1 + 3
                       for bx0, by0, bx1, by1 in boxes)

        hmin, vmin = max(60.0, 0.05 * W), max(20.0, 0.03 * H)
        hy = sorted(L["c"] for L in hl if L["th"] <= 8 and any(b - a + 1 >= hmin for a, b in L["spans"]))
        hpos, vpos, ths = [], [], []
        for L in hl:
            if L["th"] <= 8 and any(b - a + 1 >= hmin and not in_text(a, L["c"] - L["th"], b, L["c"] + L["th"])
                                    for a, b in L["spans"]):
                hpos.append(L["c"])
                ths.append(L["th"])
        for L in vl:
            if L["th"] > 8:
                continue
            for a, b in L["spans"]:
                long = b - a + 1 >= max(40.0, 0.06 * H)
                touching = b - a + 1 >= vmin and (any(abs(a - y) <= 6 for y in hy) or any(abs(b - y) <= 6 for y in hy))
                if (long or touching) and not in_text(L["c"] - L["th"], a, L["c"] + L["th"], b):
                    vpos.append(L["c"])
                    ths.append(L["th"])
                    break
        xs, ys = merge_pos(vpos), merge_pos(hpos)
        if len(xs) < 2 or len(ys) < 2:
            raise Unsupported("no ruled grid (%d vertical / %d horizontal grid lines)" % (len(xs), len(ys)))
        return xs, ys, float(np.median(ths))

    def coverage_ink(self):
        """the ink that may count for a rule, in a table whose texts run up to the cell borders: without the
        glyphs the OCR read (the 'S' of a 'RSVD' next to a border would otherwise close the border)"""
        if getattr(self, "_cov", None) is not None:
            return self._cov
        n, cc, st, _ = cv2.connectedComponentsWithStats(self.ink.astype(np.uint8))
        boxes = [(o["x0"], o["y0"], o["x1"], o["y1"]) for o in self.fig.ocr if o["text"].strip()]
        drop = np.zeros(n, bool)
        for i in range(1, n):
            x, y, w, h, a = (int(v) for v in st[i])
            straight = min(w, h) <= 3 and a >= 0.8 * max(w, h)        # a thin straight stroke
            if straight and self.ys is not None:
                lo, hi = (y, y + h) if h >= w else (x, x + w)         # ... that runs from one grid line to the next: a rule
                grid = self.ys if h >= w else self.xs
                if min(abs(lo - g) for g in grid) <= 4.5 and min(abs(hi - g) for g in grid) <= 4.5:
                    continue                                     # (the stem of a letter stops short of them)
            for bx0, by0, bx1, by1 in boxes:             # a component the size of a glyph, inside a text box
                if x >= bx0 - 3 and y >= by0 - 3 and x + w <= bx1 + 3 and y + h <= by1 + 3 and max(w, h) <= 2.0 * (by1 - by0):
                    drop[i] = True
                    break
        ink = self.ink.copy()
        ink[drop[cc]] = False
        self._cov = ink
        return ink

    def firm(self, ink, p, a, b, axis, cov):
        """in a table whose texts run up to the cell borders an edge counts as a rule only when the ink reaches
        both ends of the edge, or runs along most of it without a break (the stem of a letter does neither)"""
        if cov < PRESENT - 0.15:
            return cov
        a, b = int(round(a)), int(round(b))
        p = int(round(p))
        band = ink[a:b + 1, max(0, p - 2):p + 3] if axis == "v" else ink[max(0, p - 2):p + 3, a:b + 1]
        if not band.size:
            return 0.0
        on = band.any(axis=1 if axis == "v" else 0)
        run = best = 0
        for v in on:
            run = run + 1 if v else 0
            best = max(best, run)
        return cov if (on[:5].any() and on[-5:].any()) or best >= 0.85 * len(on) else 0.0

    def edges(self):
        """which edges of the lattice carry a rule; the cells (rectangles of live lattice cells joined across the
        edges without a rule; a lattice cell with neither ink nor rule is nothing)"""
        ink = self.coverage_ink() if getattr(self, "general", False) else self.ink
        half = self.th / 2.0
        xs, ys, n, m = self.xs, self.ys, self.n, self.m
        covv = np.zeros((n + 1, m))
        covh = np.zeros((n, m + 1))
        for k in range(n + 1):
            for j in range(m):
                covv[k, j] = edge(ink, xs[k], ys[j] + half, ys[j + 1] - half, "v")
        for i in range(n):
            for k in range(m + 1):
                covh[i, k] = edge(ink, ys[k], xs[i] + half, xs[i + 1] - half, "h")
        if getattr(self, "general", False):
            for k in range(n + 1):
                for j in range(m):
                    covv[k, j] = self.firm(ink, xs[k], ys[j] + half, ys[j + 1] - half, "v", covv[k, j])
            for k in range(m + 1):
                for i in range(n):
                    covh[i, k] = self.firm(ink, ys[k], xs[i] + half, xs[i + 1] - half, "h", covh[i, k])
        self.covv, self.covh = covv, covh
        par = list(range(n * m))

        def find(a):
            while par[a] != a:
                par[a] = par[par[a]]
                a = par[a]
            return a
        live = np.zeros((n, m), bool)                  # ink inside, or at least one edge with a rule
        for i in range(n):
            for j in range(m):
                x0, x1, y0, y1 = xs[i] + half, xs[i + 1] - half, ys[j] + half, ys[j + 1] - half
                inside = self.ink[int(y0) + 3:int(y1) - 3, int(x0) + 3:int(x1) - 3].any() if x1 - x0 > 12 and y1 - y0 > 12 else False
                live[i, j] = inside or max(covv[i, j], covv[i + 1, j], covh[i, j], covh[i, j + 1]) >= PRESENT
        for i in range(n):
            for j in range(m):
                if i + 1 < n and covv[i + 1, j] < PRESENT:
                    par[find(i * m + j)] = find((i + 1) * m + j)
                if j + 1 < m and covh[i, j + 1] < PRESENT:
                    par[find(i * m + j)] = find(i * m + j + 1)
        groups = {}
        for i in range(n):
            for j in range(m):
                if live[i, j]:
                    groups.setdefault(find(i * m + j), set()).add((i, j))
        grown = True                                       # a gap inside the frame of a cell is part of the cell
        while grown:
            grown = False
            for cells in groups.values():
                ii = [c[0] for c in cells]
                jj = [c[1] for c in cells]
                for i in range(min(ii), max(ii) + 1):
                    for j in range(min(jj), max(jj) + 1):
                        if (i, j) in cells or live[i, j]:
                            continue
                        nb = [(a, b) for a, b in ((i - 1, j), (i + 1, j), (i, j - 1), (i, j + 1))
                              if 0 <= a < n and 0 <= b < m and live[a, b]]
                        if nb and all(q in cells for q in nb):
                            cells.add((i, j))
                            grown = True
        comps = []
        for cells in groups.values():
            ii = [c[0] for c in cells]
            jj = [c[1] for c in cells]
            comp = dict(i0=min(ii), i1=max(ii), j0=min(jj), j1=max(jj), cells=len(cells))
            comp["rect"] = len(cells) == (comp["i1"] - comp["i0"] + 1) * (comp["j1"] - comp["j0"] + 1)
            comps.append(comp)
        comps.sort(key=lambda c: (c["j0"], c["i0"]))
        self.comps = comps
        self.nonrect = [c for c in comps if not c["rect"]]
        self.rows = [[c for c in comps if c["j0"] == j] for j in range(m)]
        self.inner = [(xs[i] + half, xs[i + 1] - half) for i in range(n)], [(ys[j] + half, ys[j + 1] - half) for j in range(m)]
        self.read_cells()

    # -- texts --------------------------------------------------------------------
    def ocr_crop(self, x0, y0, x1, y1, scale=3):
        x0, y0, x1, y1 = int(max(0, x0)), int(max(0, y0)), int(min(self.W, x1)), int(min(self.H, y1))
        if x1 - x0 < 6 or y1 - y0 < 6:
            return []
        up = cv2.resize(self.img[y0:y1, x0:x1], None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        fn = os.path.join(WORK, "_gt_%s_%d.png" % (self.name, os.getpid()))
        cv2.imwrite(fn, cv2.cvtColor(up, cv2.COLOR_RGB2BGR))
        out = C.ocr(fn)
        os.remove(fn)
        return [dict(text=o["text"].strip(), conf=o["conf"],
                     box=(x0 + o["x0"] / scale, y0 + o["y0"] / scale, x0 + o["x1"] / scale, y0 + o["y1"] / scale))     # x0, y0, x1, y1
                for o in out if o["text"].strip()]

    def item(self, box, bgc, comp=None, side=None, row=None):
        """one text: the OCR box tightened to the ink components that lie in it"""
        bx0, by0, bx1, by1 = box
        xs0, xs1 = int(max(0, bx0 - 8)), int(min(self.W, bx1 + 9))
        ys0, ys1 = int(max(0, by0 - 8)), int(min(self.H, by1 + 9))
        sx = 3.0 + 0.35 * (by1 - by0)             # the OCR now and then stops short of the last glyph of a word
        # the components are taken from a window round the OCR box, not from the whole table: faint JPEG pixels
        # often join a letter to the rule above it, and the text would then be part of the rule's component
        win = self.ink[ys0:ys1, xs0:xs1].astype(np.uint8)
        # the rules that cross the window are cut out (a bracket may sit right on the rule below it); only strokes
        # that run across the whole window are rules, a glyph never does
        lines = np.zeros_like(win)
        for kern in (cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, xs1 - xs0 - 1), 1)),
                     cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(3, ys1 - ys0 - 1)))):
            lines |= cv2.dilate(cv2.morphologyEx(win, cv2.MORPH_OPEN, kern), kern)
        solid = ((self.img[ys0:ys1, xs0:xs1].min(axis=2) < 200) & (lines == 0)).astype(np.uint8)   # without the faint
        n, lab, st, _ = cv2.connectedComponentsWithStats(solid)                   # pixels that join letter and rule
        if n <= 1:                                                                # light-coloured text
            n, lab, st, _ = cv2.connectedComponentsWithStats(win & (lines == 0))
        # a part belongs to the text when it lies in the OCR box (3 px of slack); a rule that runs past the box
        # runs to the edge of the window, so it does not
        sel, bb = [], []
        for i in range(1, n):
            if st[i, 4] < 6 or st[i, 3] < 5:
                continue
            x0, y0, x1, y1 = st[i, 0] + xs0, st[i, 1] + ys0, st[i, 0] + st[i, 2] + xs0, st[i, 1] + st[i, 3] + ys0
            if x0 >= bx0 - sx and x1 <= bx1 + sx and y0 >= by0 - 3 and y1 <= by1 + 4:
                sel.append(i)
                bb.append((x0, y0, x1, y1))
        if not sel:
            return None
        tx0 = min(b[0] for b in bb)
        ty0 = min(b[1] for b in bb)
        tx1 = max(b[2] for b in bb)
        ty1 = max(b[3] for b in bb)
        sub = self.img[ty0:ty1, tx0:tx1].reshape(-1, 3)
        dk = sub[sub.min(axis=1) < 110]
        col = np.median(dk, axis=0).astype(np.float32) if len(dk) else np.array([20, 20, 20], np.float32)
        nglyph = sum(1 for i in sel if st[i, 3] >= 0.45 * (ty1 - ty0))
        return dict(text="", tight=(float(tx0), float(ty0), float(tx1), float(ty1)), col=col, bgc=bgc, nglyph=nglyph,
                    rot=0, rots=[0], comp=comp, side=side, row=row, box=box)

    def sparse(self, it, text):
        """an OCR box whose ink is far wider than its text can be: one box drawn round several labels"""
        t = norm(text or "")
        if not t or it is None:
            return False
        x0, y0, x1, y1 = it["tight"]
        h = max(1.0, float(y1 - y0))
        return (x1 - x0) > 2.2 * 0.62 * h * len(t) + 2.5 * h

    def unread_blocks(self, its, x0, y0, x1, y1, bgc, ci, j):
        """ink inside a cell that no OCR box covers: clustered into blocks, each read again from a padded crop"""
        n, lab, st, _ = cv2.connectedComponentsWithStats(self.ink.astype(np.uint8))
        rest = []
        for i in range(1, n):
            sx, sy, w, h, a = (int(v) for v in st[i])
            if a >= 8 and h >= 5 and sx >= x0 - 1 and sy >= y0 - 1 and sx + w - 1 <= x1 + 1 and sy + h - 1 <= y1 + 1 \
                    and not any(it["tight"][0] - 4 <= sx + w / 2.0 <= it["tight"][2] + 4
                                and it["tight"][1] - 4 <= sy + h / 2.0 <= it["tight"][3] + 4 for it in its):   # its centre
                rest.append((sx, sy, w, h))
        rest.sort()
        blocks, cur = [], []
        for (sx, sy, w, h) in rest:
            if cur:
                px0, py0, px1, py1 = cur
                if sx - px1 > 0.8 * max(h, py1 - py0) or min(py1, sy + h) - max(py0, sy) < 0.3 * min(py1 - py0, h):
                    blocks.append((px0, py0, px1, py1))
                    cur = []
            cur = [min(cur[0], sx), min(cur[1], sy), max(cur[2], sx + w), max(cur[3], sy + h)] if cur else [sx, sy, sx + w, sy + h]
        if cur:
            blocks.append(tuple(cur))
        out = []
        for (bx0, by0, bx1, by1) in blocks:
            pad = max(10.0, 0.6 * (by1 - by0))
            got = None
            for sc in (3, 2, 4, 6):
                res = self.ocr_crop(max(x0, bx0 - pad), max(y0, by0 - pad), min(x1, bx1 + pad), min(y1, by1 + pad), scale=sc)
                res = [o for o in res if o["box"][0] - 4 <= bx0 and o["box"][2] + 4 >= bx1]
                if res:
                    got = res[0]
                    break
            it = self.item((bx0 - 3, by0 - 3, bx1 + 3, by1 + 3), bgc, comp=ci, row=j)
            if it is None:
                continue
            it["text"] = got["text"] if got else UNREAD
            out.append(it)
        return out

    def read_cells(self):
        (ixs, iys), th = self.inner, self.th
        items = []
        k = max(3, int(th))
        for ci, c in enumerate(self.comps):
            x0, x1 = ixs[c["i0"]][0], ixs[c["i1"]][1]
            y0, y1 = iys[c["j0"]][0], iys[c["j0"]][1]
            c["inner"] = (x0, y0, x1, y1)
            c["bg"] = mode_colour(self.img, x0 + k, y0 + k, x1 - k, y1 - k)
            c["white"] = bool(c["bg"].min() >= 245)
            its = []
            cx0, cy0, cx1, cy1 = x0 + k - 2, y0 + k - 2, x1 - k + 2, y1 - k + 2           # strictly inside the rules
            if self.ink[int(y0) + k:int(y1) - k, int(x0) + k:int(x1) - k].any():
                out = []
                for sc in (3, 2, 4, 6):                                                  # a lone digit may need another scale
                    out = self.ocr_crop(cx0, cy0, cx1, cy1, scale=sc)
                    if out:
                        break
                for o in out:
                    it = self.item(o["box"], c["bg"], comp=ci, row=c["j0"])
                    if it is not None and self.sparse(it, o["text"]):
                        it = None                               # one box over several labels: the blocks are read again below
                    if it is not None:
                        it["text"] = o["text"]
                        its.append(it)
                its += self.unread_blocks(its, x0 + k, y0 + k, x1 - k, y1 - k, c["bg"], ci, c["j0"])
            c["items"] = its
            items += its
        # texts outside the grid: left / right of it, aligned with a row
        bx0, by0, bx1, by1 = self.box
        ys = self.ys
        self.left = self.right = False
        outside = [o for o in self.fig.ocr if o["text"].strip() and (
            o["x1"] <= bx0 - 3 or o["x0"] >= bx1 + 3 or o["y1"] <= by0 - 3 or o["y0"] >= by1 + 3)]
        for o in outside:
            cy = 0.5 * (o["y0"] + o["y1"])
            if o["y1"] <= by0 - 3 or o["y0"] >= by1 + 3 or not (ys[0] <= cy <= ys[-1]):
                raise Unsupported("text above / below the grid: %r" % o["text"])
            j = max(0, min(self.m - 1, int(np.searchsorted(ys, cy) - 1)))
            if o["y1"] - o["y0"] > 1.3 * (ys[j + 1] - ys[j]):
                raise Unsupported("text outside the grid spanning rows: %r" % o["text"])
            side = "left" if o["x1"] <= bx0 - 3 else "right"
            it = self.item((o["x0"], o["y0"], o["x1"], o["y1"]), np.array([255, 255, 255], np.float32), side=side, row=j)
            if it is None:
                continue
            it["text"] = o["text"]
            setattr(self, side, True)
            items.append(it)
        self.items = items
        self.resolve_unread()
        self.glyph_consensus()
        self.check_uncovered()
        if self.nonrect:
            raise Unsupported("%d non-rectangular merged cell(s), e.g. columns %d-%d rows %d-%d" % (
                len(self.nonrect), self.nonrect[0]["i0"], self.nonrect[0]["i1"], self.nonrect[0]["j0"], self.nonrect[0]["j1"]))
        self.fig.labels = items

    def resolve_unread(self):
        """a single glyph that no OCR read: matched by shape against the single glyphs that were read"""
        def mask(it):
            x0, y0, x1, y1 = (int(round(v)) for v in it["tight"])
            return self.ink[y0:y1, x0:x1]
        tpl = {}
        for it in self.items:
            t = it["text"]
            if len(t) == 1 and t.isalnum() and it["nglyph"] == 1 and it["tight"][2] - it["tight"][0] >= 5:
                tpl.setdefault(t, []).append(mask(it))
        for it in self.items:
            if it["text"] != UNREAD:
                continue
            m = mask(it)
            best = (0.0, None)
            if it["nglyph"] == 1 and m.shape[1] >= 5:
                for ch, ms in tpl.items():
                    for mt in ms:
                        if abs(mt.shape[1] / m.shape[1] - 1) > 0.25:
                            continue
                        r = cv2.resize(mt.astype(np.uint8), (m.shape[1], m.shape[0]), interpolation=cv2.INTER_NEAREST) > 0
                        iou = float((r & m).sum()) / max(1, int((r | m).sum()))
                        best = max(best, (iou, ch))
            if best[0] >= 0.75:
                it["text"] = best[1]
                it["by_shape"] = round(best[0], 3)

    def glyph_consensus(self):
        """Every text is split into glyphs (connected ink; parts that lie above each other - i of j, the dots of
        : - are one glyph).  The glyphs of the whole figure are clustered by shape.  Every glyph proposes the
        character of its OCR reading and the character it looks like (templates of real fonts); a reading that
        suits its glyph is confident.  A cluster settles what no reading is confident about - O against 0, o
        against 0, x against X - by the confident readings of its other glyphs, else by what most readings say
        (letters) or by the templates (digits); a lone glyph in a row of lone digits is a digit (a bit ruler).
        So a digit that no OCR read, or a letter misread once, follows the rest of the figure: a ruler repeats
        every digit, labels repeat their letters.  Then the tokens of the figure are lined up: when the other
        tokens with the same letter prefix end in digits (Byte1, Byte2 ...), a look-alike letter in the tail
        (ByteO, Byteo) is a digit; spaces around a plus between letters and digits (Byte +0) go.  Clusters with a
        large minority are reported."""
        glyphs = []                                   # glyph = (x0, x1, y0, y1) in image pixels
        pos = {}                                      # item index -> indices of its glyphs in `glyphs`

        def one_glyph(a, b):
            return a[3] <= b[1] + 1 or b[3] <= a[1] + 1                # one lies entirely above the other
        for ii, it in enumerate(self.items):
            boxes, uni = glyph_boxes(self.img, it["tight"], it["col"], it["bgc"])
            if boxes:                                   # faint JPEG speckle above a glyph is not part of the tight box
                u0, u1, v0, v1 = uni
                x0, y0, x1, y1 = (int(round(v)) for v in it["tight"])
                if x0 <= u0 and u1 <= x1 and y0 <= v0 and v1 <= y1 and max(u0 - x0, x1 - u1, v0 - y0, y1 - v1) <= 8:
                    it["tight"] = (float(u0), float(v0), float(u1), float(v1))
            it["glyphs"] = len(boxes)
            it["_g"] = boxes
            pos[ii] = list(range(len(glyphs), len(glyphs) + len(boxes)))
            glyphs += boxes
        feats = [cv2.resize(self.ink[g[2]:g[3], g[0]:g[1]].astype(np.float32), (12, 16), interpolation=cv2.INTER_AREA)
                 for g in glyphs]
        ar = [(g[1] - g[0]) / float(g[3] - g[2]) for g in glyphs]
        parent = list(range(len(glyphs)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i
        for i in range(len(glyphs)):
            for j in range(i + 1, len(glyphs)):
                if abs(np.log(ar[i] / ar[j])) > 0.18:
                    continue
                union = float(np.maximum(feats[i], feats[j]).sum())
                if union and float(np.minimum(feats[i], feats[j]).sum()) / union >= 0.80:
                    parent[find(i)] = find(j)
        roots = [find(i) for i in range(len(glyphs))]
        members = {}
        for gi, r in enumerate(roots):
            members.setdefault(r, []).append(gi)
        size = {r: len(g) for r, g in members.items()}
        self.shape = {}                               # glyph index -> [(char, iou)] of the templates it looks like
        for gi, g in enumerate(glyphs):
            c = classify_glyph(self.ink[g[2]:g[3], g[0]:g[1]])
            if c and c[0][1] >= 0.55:
                self.shape[gi] = c
        # cap height and x height of the figure's print: a glyph no taller than the x height is a lower-case letter
        hs = [g[3] - g[2] for g in glyphs]
        cap = float(np.median(hs)) if hs else 0.0
        low = [h for h in hs if h < 0.85 * cap]
        xh = float(np.median(low)) if cap and len(low) >= 3 and len(low) >= 0.08 * len(hs) else 0.0

        def fam(ch):                                  # a digit, and the letters that are misread for it, are one family
            if ch.isdigit():
                return "d" + ch
            q = ch.translate(_ALIKE)
            return ("d" + q) if q != ch else "l" + ch.lower()

        def row_of(it):
            c = it.get("comp")
            return self.comps[c]["j0"] if c is not None else it.get("row")

        def refill(orig, chars):                      # the letter and digit characters of a reading, in the original text
            out, k = [], 0
            for ch in orig:
                if ch.isspace() or (ch != UNREAD and not ch.isalnum()):   # spaces and punctuation are not glyphs: they stay
                    out.append(ch)
                elif k < len(chars):
                    out.append(chars[k])
                    k += 1
            return "".join(out)

        def set_text(it, new):
            if norm(new) != norm(it["text"]):
                it["ocr_text"], it["consensus"] = it["text"], True
                it["text"] = new
                self.changed.append((it["ocr_text"], new))

        self.changed = []
        votes, prop = {}, {}                          # cluster -> confident characters / all characters proposed
        lone_rows = {}                                # grid row -> number of lone single-digit labels in it
        for it in self.items:
            if len(it.get("_g", ())) == 1 and re.fullmatch(r"\d", norm(it["text"])):
                lone_rows[row_of(it)] = lone_rows.get(row_of(it), 0) + 1
        for ii, it in enumerate(self.items):
            t = norm(it["text"])
            gs = pos[ii]
            ta = "".join(ch for ch in t if ch.isalnum())
            if t and len(t) != len(gs) and len(ta) == len(gs):
                t = ta                                   # full stops and the like are no glyph of their own
            if not t or len(t) != len(gs) or not all(ch.isalnum() or ch in ".,:;()[]-/%" for ch in t):
                continue
            picks = []
            fb = []
            tops = []
            for k, gi in enumerate(gs):
                c = self.shape.get(gi)
                p = prop.setdefault(roots[gi], {})
                p[t[k]] = p.get(t[k], 0) + 1
                ch = t[k]
                if c is None:
                    picks.append((ch, True))
                    fb.append(ch)
                    tops.append(None)
                else:
                    top, io = c[0][0], dict(c).get(ch, 0.0)
                    p[top] = p.get(top, 0) + 1
                    # the OCR's character keeps its ground unless the glyph is plainly another one: a small digit
                    # the OCR misread (the templates read small digits better than the OCR), or a character the
                    # OCR could not read at all.  A letter the glyph does not match well is no evidence against
                    # the OCR: at 7 px the templates tell 'e' from '0' or 'q' from 'g' by a few hundredths
                    supported = io >= c[0][1] - 0.15
                    if ch.isdigit() and top.isdigit() and io < c[0][1] - 0.15 and c[0][1] >= 0.70:
                        picks.append((top, True))
                    else:
                        picks.append((ch, supported))
                    fb.append(ch if ch.isalnum() and io >= c[0][1] - 0.06 else top)   # if the cluster cannot be trusted
                    tops.append(top)
                g = glyphs[gi]
                if xh and abs((g[3] - g[2]) - xh) <= 0.12 * xh and ch.isalpha() and ch.isupper():
                    picks[-1] = (ch.lower(), True)                       # an x-height glyph is a lower-case letter: 'Px'
                    fb[-1] = ch.lower()
                if picks[-1][1]:
                    v = votes.setdefault(roots[gi], {})
                    v[picks[-1][0]] = v.get(picks[-1][0], 0) + 1
            it["picks"] = "".join(q for q, _ in picks)
            it["_strong"] = [ok for _, ok in picks]
            it["_fb"] = fb
            it["_top"] = tops

        def score(r, ch):                             # how much the glyphs of a cluster look like a character
            return sum(dict(self.shape[gi]).get(ch, 0.0) for gi in members[r] if gi in self.shape)

        char, trust, self.ambiguous = {}, {}, []
        for r in prop:
            vs = votes.get(r, {})
            if vs:
                c = max(vs.items(), key=lambda kv: (kv[1], kv[0]))[0]
            else:
                fs = {}
                for q, n in prop[r].items():
                    fs[fam(q)] = fs.get(fam(q), 0) + n
                f = max(fs.items(), key=lambda kv: kv[1])[0]
                cands = [q for q in prop[r] if fam(q) == f]
                its = [ii for ii in range(len(self.items)) if any(roots[gi] == r for gi in pos[ii])]
                among_digits = sum(lone_rows.get(row_of(self.items[ii]), 0) for ii in its) >= 3
                if its and all(len(pos[ii]) == 1 for ii in its) and among_digits:
                    dg = {}                           # a lone glyph in a row of lone digits: the digit it looks most like
                    for gi in members[r]:
                        c = self.shape.get(gi) or []
                        for q, qiou in c:
                            if q[0].isdigit() and qiou >= c[0][1] - 0.08:
                                dg[q[0]] = dg.get(q[0], 0.0) + qiou
                    c = max(dg.items(), key=lambda kv: kv[1])[0] if dg else max(cands, key=lambda q: score(r, q))
                elif f[0] == "d":
                    c = max(cands, key=lambda q: (score(r, q), q))
                else:
                    c = max(cands, key=lambda q: (prop[r][q], score(r, q)))   # the case of a letter: most readings
            char[r] = c
            tot = sum(vs.values())
            rest = tot - vs.get(c, 0)
            # a large cluster without a clear majority is a chain of different glyphs of a small print: it settles nothing
            trust[r] = (not vs and size[r] <= 12) or (bool(vs) and (rest < 2 or rest < 0.4 * tot))
            if rest >= 2 and rest >= 0.3 * tot:
                self.ambiguous.append("%s vs %s in %d glyphs" % (c, {q: v for q, v in vs.items() if q != c}, size[r]))
        self.clusters = len(size)
        for ii, it in enumerate(self.items):
            gs = pos[ii]
            if gs and len(it.get("picks", "")) == len(gs) and all(roots[gi] in char for gi in gs):
                # the cluster character settles a look-alike the OCR read (O against 0) when the other glyphs of
                # that shape are sure of it; every other character stays as the OCR read it (clusters are
                # single-linkage: 6 and 8, e and a may hang together)
                t = norm(it["text"])
                out = []
                for k, gi in enumerate(gs):
                    if it["_strong"][k]:
                        out.append(it["picks"][k])
                        continue
                    cc = char.get(roots[gi])
                    tp = it["_top"][k]
                    if trust.get(roots[gi]) and cc is not None and tp is not None \
                            and (fam(cc) == fam(t[k]) or fam(cc) == fam(tp)) and len(gs) > 1:
                        out.append(cc)
                    else:
                        out.append(it["picks"][k])
                set_text(it, refill(it["text"], "".join(out)))
        # texts that no OCR could read are read from the clusters (a cluster must have several glyphs, or the glyph
        # itself must match a template closely)
        for ii, it in enumerate(self.items):
            gs = pos[ii]
            if not gs or len(it.get("picks", "")) == len(gs) or not (UNREAD in norm(it["text"]) or not norm(it["text"])):
                continue
            out = []
            for gi in gs:
                r, c = roots[gi], self.shape.get(gi)
                if r in char:
                    out.append(char[r])
                elif len(gs) == 1 and c:
                    d = [q for q in c if q[0].isdigit() and q[1] >= c[0][1] - 0.06]
                    if not d:
                        out = []
                        break
                    out.append(max(d, key=lambda q: q[1])[0])
                else:
                    out = []
                    break
            if out:
                set_text(it, refill(it["text"], "".join(out)))
        # a bit ruler: a row of lone glyphs, eight (sixteen, thirty-two) per byte, reads 7 .. 0 (or 0 .. 7)
        rows = {}
        for ii, it in enumerate(self.items):
            t = norm(it["text"])
            if len(pos[ii]) == 1 and len(t) == 1 and t.isalnum():
                rows.setdefault(row_of(it), []).append(ii)
        for r, its in rows.items():
            its.sort(key=lambda ii: self.items[ii]["_g"][0][0])
            if r is None or len(its) < 8 or len(its) % 8:
                continue
            digs = [int(norm(self.items[ii]["text"])) for ii in its if norm(self.items[ii]["text"]).isdigit()]
            if len(digs) < len(its) // 2:
                continue
            down = (sum(1 for a, b in zip(digs, digs[1:]) if b == a - 1)
                    >= sum(1 for a, b in zip(digs, digs[1:]) if b == a + 1))
            for n, ii in enumerate(its):
                it, want = self.items[ii], str((7 - n % 8) if down else n % 8)
                c = self.shape.get(pos[ii][0]) or []
                if norm(it["text"]) == want or not c or dict(c).get(want, 0.0) >= c[0][1] - 0.25:
                    set_text(it, refill(it["text"], want))
        # tokens with the same letter prefix: when the others end in digits, look-alike letters in the tail are digits
        tails = {}
        for it in self.items:
            m = re.match(r"^([A-Za-z]*[a-z]|[A-Z])([A-Za-z0-9]+)$", norm(it["text"]))
            if m:
                tails.setdefault(m.group(1), []).append(it)
        for p, its in tails.items():
            if sum(1 for it in its if re.fullmatch(r"\d+", norm(it["text"])[len(p):])) < 2:
                continue
            for it in its:
                new = norm(it["text"])[:len(p)] + "".join(T._LOOK.get(ch, ch) for ch in norm(it["text"])[len(p):])
                set_text(it, refill(it["text"], new))
        for it in self.items:                         # 'Byte +0' is 'Byte+0': no spaces around a plus between letters and digits
            new = re.sub(r"(?<=[A-Za-z0-9])\s*\+\s*(?=[A-Za-z0-9])", "+", it["text"])
            if new != it["text"]:
                self.changed.append((it["text"], new))
                it["text"] = new
        self.fix_words()

    def fix_words(self):
        """A word of the table that the document never uses gets the nearest word of the document's own text
        when that word is the only one within reach: one character more, less or other; or (words of five
        characters or more, or four with the same first letter and a common word) the same length with two
        other characters.  A space inside a word of the document goes.  The changes are reported."""
        V, idx, _W = T._vocab()
        words = sorted({q for q, n in V.items() if 4 <= len(q) <= 14 and n >= 2 and q.isascii() and "_" not in q and q.isalnum()})
        two = {}
        for q in words:
            for i in range(len(q)):
                for j in range(i + 1, len(q)):
                    two.setdefault(q[:i] + q[i + 1:j] + q[j + 1:], []).append(q)

        def hamming(a, b):
            return sum(1 for x, y in zip(a, b) if x != y)

        def nearest(tok):
            near = set(idx.get(tok, ()))
            for j in range(len(tok)):
                near |= set(idx.get(tok[:j] + tok[j + 1:], ()))
            near = {q for q in near if T._edist(tok, q) <= 1 and q[:1].upper() == tok[:1].upper() and q[:1].isupper() == tok[:1].isupper()}
            if near:
                return near, 1
            far = set()
            if 4 <= len(tok) <= 14:
                for i in range(len(tok)):
                    for j in range(i + 1, len(tok)):
                        far |= set(two.get(tok[:i] + tok[i + 1:j] + tok[j + 1:], ()))
            far = {q for q in far if len(q) == len(tok) and hamming(tok, q) == 2
                   and q[:1].isupper() == tok[:1].isupper()
                   and (len(tok) >= 5 or (q[0] == tok[0] and V[q] >= 3))}
            return far, 2

        for it in self.items:
            text = it["text"]
            for tok in sorted(set(T._unknown_tokens(text)), key=len, reverse=True):
                if len(tok) < 4 or not tok.isascii():
                    continue
                cands, d = nearest(tok)
                if len(cands) > 1 and d == 2:            # of two-character candidates: one far more common than the rest
                    best = max(cands, key=lambda q: V[q])
                    cands = {best} if all(V[best] >= 10 * V[q] for q in cands if q != best) else set()
                if len(cands) != 1:
                    continue
                q = cands.pop()
                it["text"] = text = text.replace(tok, q)
                self.changed.append((tok, q))
            for a, b in re.findall(r"([A-Za-z0-9]+) ([A-Za-z0-9]+)(?![A-Za-z0-9])", text):     # 'R eserved'
                if a + b in V and (a not in V or b not in V):
                    it["text"] = text = text.replace(a + " " + b, a + b)
                    self.changed.append((a + " " + b, a + b))

    def check_uncovered(self):
        """ink that is neither on a rule nor in a text box would be lost"""
        rest = self.ink.copy()
        bx0, by0, bx1, by1 = [int(round(v)) for v in self.box]
        pad = int(self.th) + 2
        for x in self.xs:
            rest[by0:by1 + 1, max(0, int(x) - pad):int(x) + pad + 1] = False
        for y in self.ys:
            rest[max(0, int(y) - pad):int(y) + pad + 1, bx0:bx1 + 1] = False
        for it in self.items:
            x0, y0, x1, y1 = [int(round(v)) for v in it["tight"]]
            rest[max(0, y0 - 3):y1 + 3, max(0, x0 - 3):x1 + 3] = False
        n, lab, st, _ = cv2.connectedComponentsWithStats(rest.astype(np.uint8))
        lost = [(int(st[i, 0]), int(st[i, 1]), int(st[i, 2]), int(st[i, 3]), int(st[i, 4])) for i in range(1, n)
                if (st[i, 3] >= 10 and st[i, 2] >= 3) or st[i, 4] >= 60]
        self.lost = lost
        if lost:
            raise Unsupported("%d ink spots that are neither rule nor text, e.g. %s" % (len(lost), lost[:3]))

    # -- emission -----------------------------------------------------------------
    def prepare(self):
        (ixs, iys), half = self.inner, self.th / 2.0
        sel = []
        for y in self.ys[:2] + self.ys[-1:]:
            sel.append(self.img[int(round(y)), int(ixs[0][0]):int(ixs[-1][1])])
        for x in self.xs[:1] + self.xs[-1:]:
            sel.append(self.img[int(iys[0][0]):int(iys[-1][1]), int(round(x))])
        px = np.concatenate([s.reshape(-1, 3) for s in sel if s.size])
        on = px.min(axis=1) < INK_T
        self.rule_colour = np.median(px[on], axis=0) if on.any() else np.array([0, 0, 0], np.float32)
        # the two margin columns (image edge .. border rule, border rule .. image edge) hold the labels outside the
        # grid and make the table exactly as wide as the bitmap
        self.lw = max(0.0, (self.xs[0] - self.th / 2.0) * self.u)
        self.rw = max(0.0, (self.W - self.xs[-1] - self.th / 2.0) * self.u)

    def base_row(self, nd):
        """the grid row whose band holds the baseline of a label: a label of a cell that spans several rows
        belongs to the row of its own baseline"""
        j = int(np.searchsorted(self.ys, self.baseline_px(self.items[nd["i"]], nd), side="right")) - 1
        return max(0, min(self.m - 1, j))

    def baseline_px(self, it, nd):
        """baseline of a text in source pixels.  No glyph ends above the baseline, so the baseline is the highest
        bottom edge that some glyphs share (rounded letters overshoot it by about a pixel: that still counts);
        when no bottom edge is shared the highest one is taken.  Texts without glyphs: an estimated descender"""
        gs = it.get("_g")
        if len(gs) >= 2:
            bot = sorted(float(g[3]) for g in gs)
            groups = [[b for q in bot if abs(q - b) <= 1.0] for b in bot]
            shared = [g[0] for g in groups if len(g) >= max(1, (len(bot) + 2) // 3)]
            if shared:
                return min(shared)
        x0, y0, x1, y1 = it["tight"]
        if any(ch in nd["text"] for ch in "gjpqy,;()[]{}Q@"):
            return y1 - 0.21 * nd["size"] / self.u
        return y1

    def texts_tex(self, nds):
        out = []
        for nd in nds:
            t = T.tex_escape(nd["text"])
            s = nd["size"]
            if abs(s - self.base) >= 0.5 and getattr(self, "sname", None):
                t = "%s{%s}" % (self.sname[round(s * 4) / 4.0], t)
            if nd.get("bold"):
                t = "\\textbf{%s}" % t
            out.append(t)
        return out

    def cell_text(self, nds, cx0, cx1, row_base, para=True):
        r"""contents of one cell whose source x range is cx0..cx1 (px); row_base = baseline of the row (px).
        A label in the middle of the cell is plain text; otherwise \cellat{dx}{..} shifts it to its source
        position.  Several labels on one text line are centred boxes at their source positions with explicit
        gaps; labels stacked above each other are separated by \newline (paragraph columns only)."""
        if not nds:
            return ""
        u, tol = self.u, min(3.0, max(2.0, 0.03 * (cx1 - cx0)))        # how far from the cell centre is still 'centred'
        cc = (cx0 + cx1) / 2.0
        lines = []
        order = sorted(range(len(nds)), key=lambda k: (self.baseline_px(self.items[nds[k]["i"]], nds[k]), nds[k]["x"]))
        for k in order:
            nd = nds[k]
            it = self.items[nd["i"]]
            x0, _, x1, _ = it["tight"]
            base = self.baseline_px(it, nd)
            tex = self.texts_tex([nd])[0]
            dy = (base - row_base) * u                    # > 0: the label's baseline is lower on the page (y grows downwards)
            if abs(dy) > 0.4:
                # \leavevmode: a p-column cell starts in internal vertical mode, where \lower / \raise are not allowed
                tex = "\\leavevmode" + ("\\lower%.2fpt" % dy if dy > 0 else "\\raise%.2fpt" % -dy) + "\\hbox{%s}" % tex
            for L in lines:
                if abs(L[0] - base) <= 0.6 * nd["size"] / u:
                    L[1].append(((x0 + x1) / 2.0, tex))
                    break
            else:
                lines.append([base, [((x0 + x1) / 2.0, tex)]])
        if len(lines) > 1 and not para:
            self.problems.append("stacked labels %s outside the grid" % [nd["text"] for nd in nds])
        out = []
        for _, lab in lines:
            if len(lab) == 1:
                dx = (lab[0][0] - cc) * u
                out.append(lab[0][1] if abs(lab[0][0] - cc) <= tol else "\\cellat{%.2f}{%s}" % (dx, lab[0][1]))
                continue
            mid = (lab[0][0] + lab[-1][0]) / 2.0          # makebox centres the content box as a whole
            inner = "".join(("" if k == 0 else "\\hspace*{%.2fpt}" % ((lab[k][0] - lab[k - 1][0]) * u))
                            + "\\makebox[0pt][c]{%s}" % t for k, (_, t) in enumerate(lab))
            out.append("\\cellat{%.2f}{%s}" % ((mid - cc) * u, inner))
        return "\\newline ".join(out)

    def emit(self, nodes, out_tex):
        u, half = self.u, self.th / 2.0
        rule = self.th * u
        xs, ys = self.xs, self.ys
        self.base = round(float(np.median([nd["size"] for nd in nodes] or [8.0])) * 4) / 4.0
        # the print of a table has a few sizes (to a quarter of a point); each one other than the base size is a
        # macro defined once below
        for nd in nodes:
            nd["size"] = round(nd["size"] * 4) / 4.0
        self.sname = {}
        for s_ in sorted(set(nd["size"] for nd in nodes)):
            if abs(s_ - self.base) >= 0.5:
                self.sname[s_] = "\\gtsize" + "abcdefghijklmnopqrstuvwxyz"[len(self.sname)]
        fams = [nd.get("famname") or "" for nd in nodes]
        fam = max(set(fams), key=fams.count) if fams else ""
        cols = {}

        def cname(rgb):
            key = tuple(int(round(v)) for v in rgb)
            if key not in cols:
                cols[key] = "gt%d" % len(cols)
            return cols[key]

        self.rc = cname(self.rule_colour)          # name of the rule colour (horizontal rules use it explicitly)
        by_comp, by_side = {}, {}
        for nd in nodes:                                                    # nodes carry the index of their label
            it = self.items[nd["i"]]
            if it.get("comp") is not None:
                by_comp.setdefault(it["comp"], []).append(nd)
            else:
                by_side.setdefault((it["side"], it["row"]), []).append(nd)

        # column types: a centred paragraph column of the column's width, written out in full (\\newcolumntype
        # would define the name globally: two tables of different widths could not share the document)
        ct = [">{\\centering\\arraybackslash}p{%.2fpt}" % ((xs[i + 1] - xs[i]) * u - rule) for i in range(self.n)]
        # a vertical rule goes into the preamble where at least half of the rows have it; the other rows say so cell by cell
        maj = []
        for b in range(self.n + 1):
            js = [j for j in range(self.m) if any(c["i0"] == b or c["i1"] + 1 == b for c in self.comps if c["j0"] <= j <= c["j1"])]
            on = sum(1 for j in js if self.covv[b, j] >= PRESENT)
            maj.append(bool(js) and 2 * on >= len(js))

        def lab_range(nds):
            xs_ = [self.items[nd["i"]]["tight"][0] for nd in nds] + [self.items[nd["i"]]["tight"][2] for nd in nds]
            return min(xs_), max(xs_)

        left = [by_side.get(("left", j), []) for j in range(self.m)]
        right = [by_side.get(("right", j), []) for j in range(self.m)]
        has_l, has_r = any(left), any(right)
        # one weight per row, decided by the majority of the row's glyphs (a single label of nine pixels high is no
        # evidence of its own)
        for j in range(self.m):
            nds = left[j] + right[j] + [nd for ci, c in enumerate(self.comps) if c["j0"] <= j <= c["j1"]
                                       for nd in by_comp.get(ci, []) if self.base_row(nd) == j]
            w = sum(len(self.items[nd["i"]].get("_g") or [1]) * (1 if nd.get("bold") else -1) for nd in nds)
            for nd in nds:
                nd["bold"] = w > 0
        # gap between the labels and the grid
        gl = min((xs[0] - half - lab_range(nds)[1]) * u for nds in left if nds) if has_l else 0.0
        gr = min((lab_range(nds)[0] - xs[self.n] - half) * u for nds in right if nds) if has_r else 0.0
        gl, gr = float(np.clip(gl, 0.5, 12.0)), float(np.clip(gr, 0.5, 12.0))

        cover = [[None] * self.n for _ in range(self.m)]      # the cell that stands on every lattice square
        for ci, c in enumerate(self.comps):
            for j in range(c["j0"], c["j1"] + 1):
                for i in range(c["i0"], c["i1"] + 1):
                    cover[j][i] = ci
        body, texts = [], []
        ruled = [any(self.covh[i, k] >= PRESENT for i in range(self.n)) for k in range(self.m + 1)]
        for j in range(self.m):
            # the rules are boxes of their own between the rows (rule wide, centred on the grid line y);
            # a row box runs from the lower edge of the rule above to the upper edge of the rule below
            top = ys[j] + (half if ruled[j] else 0.0)
            bottom = ys[j + 1] - (half if ruled[j + 1] else 0.0)
            pitch = (bottom - top) * u
            # the labels of the row: those of the cells that span rows belong to the row of their own baseline
            here = {ci: [nd for nd in by_comp.get(ci, []) if self.base_row(nd) == j]
                    for ci, c in enumerate(self.comps) if c["j0"] <= j <= c["j1"]}
            groups = [g for g in ([left[j]] if has_l else []) + list(here.values())
                      + ([right[j]] if has_r else []) if g]
            bases = sorted(self.baseline_px(self.items[nd["i"]], nd) for g in groups for nd in g)
            row_base = max(bases, key=lambda b: sum(1 for q in bases if abs(q - b) <= 1.0)) if bases else (top + bottom) / 2.0
            a = float(np.clip((row_base - top) * u, 0.6, max(0.6, pitch - 0.6)))
            lines = ["\\gridrow{%.2f}{%.2f}" % (a, max(0.2, pitch - a))]
            cells, cur = [], 0
            if has_l:
                nds = left[j]
                lo, hi = lab_range(nds) if nds else (0.0, 1.0)
                cells.append(self.cell_text(nds, lo, hi, row_base, para=False) if nds else "")
                texts += [nd["text"] for nd in nds]
            while cur < self.n:
                ci = cover[j][cur]
                if ci is None:                                # a lattice square without a cell
                    cells.append("")
                    cur += 1
                    continue
                c = self.comps[ci]
                nds = here.get(ci, [])                       # empty in the rows a spanning cell has no label for
                k = c["i1"] - c["i0"] + 1
                content = self.cell_text(nds, xs[c["i0"]] + half, xs[c["i1"] + 1] - half, row_base)
                texts += [nd["text"] for nd in nds]
                if not c["white"]:
                    content = "\\cellcolor{%s}%s" % (cname(c["bg"]), content)
                wl = self.covv[c["i0"], j] >= PRESENT
                wr = self.covv[c["i1"] + 1, j] >= PRESENT
                if k > 1:                                  # a spanned cell: one column as wide as the span
                    span = (xs[c["i1"] + 1] - xs[c["i0"]]) * u - rule * ((1 if wl else 0) + (1 if wr else 0))
                    spec = ("|" if wl else "") + ">{\\centering\\arraybackslash}p{%.2fpt}" % span + ("|" if wr else "")
                    cells.append("\\multicolumn{%d}{%s}{%s}" % (k, spec, content))
                elif wl != maj[c["i0"]] or wr != maj[c["i1"] + 1]:       # single cell whose rules differ from the column's
                    spec = ("|" if wl else "") + ct[c["i0"]] + ("|" if wr else "")
                    cells.append("\\multicolumn{1}{%s}{%s}" % (spec, content))
                else:
                    cells.append(content)
                cur = c["i1"] + 1
            if has_r:
                nds = right[j]
                lo, hi = lab_range(nds) if nds else (0.0, 1.0)
                cells.append(self.cell_text(nds, lo, hi, row_base, para=False) if nds else "")
                texts += [nd["text"] for nd in nds]
            lines.append(" & ".join(cells) + " \\\\")
            body.append("\n".join(lines))
            body += self.hrules(j + 1)
        body_tex = "\n".join(body)

        head = ["%% LaTeX table redrawn from %s (%d x %d px); column widths and row heights are in pt, 1 px = %.5f pt" % (
                    os.path.basename(self.path), self.W, self.H, u),
                "%% text is real text; the font families below are system fonts (sans family fallback)",
                "%% grid: %d columns x %d rows.  Column types are centred columns of a fixed width; \\gridrow{h}{d} before a row puts" % (self.n, self.m),
                "%% the text baseline h pt below the row top and gives the row the height h + d; \\cellat{dx}{..} shifts a label;",
                "%% \\gridcline{x}{l} is a rule l pt wide starting x pt right of the left edge of the grid",
                "%% texts: " + " | ".join(t.replace("%", "%%") for t in texts)]
        head += [s.rstrip("\n") for s in T.font_pre(nodes)]
        head += ["\\begingroup%",
                 "\\setlength{\\tabcolsep}{0pt}\\renewcommand{\\arraystretch}{0}%",
                 "\\setlength{\\arrayrulewidth}{%.3fpt}" % rule,
                 "\\sffamily%s\\fontsize{%.2fpt}{%.2fpt}\\selectfont" % (fam[len("\\sffamily"):] if fam.startswith("\\sffamily") else fam, self.base, 1.2 * self.base)]
        head += ["\\def%s#1{{\\fontsize{%.2fpt}{%.2fpt}\\selectfont #1}}" % (nm, s_, 1.2 * s_)
                 for s_, nm in sorted(self.sname.items())]
        head += ["\\definecolor{%s}{HTML}{%s}" % (nm, T.hexs(key)) for key, nm in cols.items()]
        head += ["\\arrayrulecolor{%s}" % self.rc]
        head.append("\\def\\gridrow#1#2{\\noalign{\\global\\setbox\\csname @arstrutbox\\endcsname\\hbox{\\vrule height#1pt depth#2pt width0pt}}}")
        if "\\cellat{" in body_tex:
            head.append("\\def\\cellat#1#2{\\makebox[\\linewidth][c]{\\hspace*{#1pt}#2\\hspace*{-#1pt}}}")
        # the left edge of the grid inside the table: the label column is as wide as its widest label (measured
        # here) plus the gap of the source; a wider substitute font therefore grows into the margin, not into the
        # gap, and the kern in the wrapper below keeps the grid where the source has it
        labw = 0.0
        if has_l:
            wide = max((nd for nds in left for nd in nds),
                       key=lambda nd: self.items[nd["i"]]["tight"][2] - self.items[nd["i"]]["tight"][0])
            # the gap and the left edge of the grid are numbers (no new registers, no dependence on box 2 later on)
            head.append("\\setbox2\\hbox{%s}\\edef\\gridgap{%.3fpt}\\edef\\gridleft{\\the\\dimexpr\\wd2+\\gridgap\\relax}" % (self.texts_tex([wide])[0], gl))
            labw = self.lw
        else:
            head.append("\\def\\gridgap{0pt}\\def\\gridleft{%.3fpt}" % self.lw)
        if "\\gridcline{" in body_tex:
            head.append("\\def\\gridcline#1#2{\\noalign{\\hbox to\\dimexpr\\gridleft+#1pt+#2pt\\relax{\\hskip\\gridleft\\hskip#1pt"
                        "{\\color{%s}\\leaders\\hrule height%.3fpt\\hskip#2pt}}}}" % (self.rc, rule))
        # the table is wrapped into one box of exactly the size of the source bitmap (depth 0, like \\includegraphics);
        # \\par + \\noindent: the box must not be preceded by a paragraph indent or inherit one
        # the tabular starts at the upper edge of the top rule (or at the first grid line when there is none)
        htot, topm = self.H * u, (ys[0] - (half if ruled[0] else 0.0)) * u
        # primitives only (\box/\raise take arbitrary material; \smash/\raisebox/\makebox do not take \par).
        # The tabular is measured first; the \typeout line lets the tools read its size back from the log.
        # Every line of the header ends with %: inside a \resizebox (restricted horizontal mode) an end of line
        # after a "}" would be a space and make the measured box wider than the table.
        head = [h if h.endswith("%") else h + "%" for h in head]
        head += ["\\par\\setbox0\\hbox{%%"]
        # The lines after the tabular too: an end of line after a "}" is a space whenever the file is read in
        # restricted horizontal mode (a \resizebox), and a space before \endgroup would widen the measured box.
        tail = [t if t.endswith("%") else t + "%" for t in [
                "\\end{tabular}%%",
                "}%",
                "\\typeout{GRIDTAB ht=\\the\\ht0 dp=\\the\\dp0 wd=\\the\\wd0}%",
                # the tabular's top edge goes `topm` below the top of the bitmap (TeX computes the raise from the measured box);
                # the label column is as wide as its widest label and the gap is the rest, so the grid starts lw pt from the left edge
                # (unless the gap was clamped to its minimum: then the table is shifted by what the clamp added)
                # (the kern comes first: \raise must be followed directly by the box it moves)
                "\\noindent\\hbox to%.3fpt{%s\\vrule width0pt height%.3fpt depth0pt"
                "\\raise\\dimexpr%.3fpt-\\ht0\\relax\\box0\\hss}" % (
                    self.W * u, "\\hskip\\dimexpr%.3fpt-\\gridleft\\relax" % self.lw if has_l else "", htot, htot - topm),
                # \arrayrulecolor is a global definition: give back the rule colour of the document
                "\\expandafter\\global\\expandafter\\let\\csname CT@arc@\\endcsname\\relax%",
                "\\endgroup"]]
        col = []
        for i in range(self.n):
            # the rule left of a column belongs to that column (two adjacent bars would make array.sty insert
            # \hskip\doublerulesep between them); the last column carries the right border of the grid
            s = ("|" if maj[i] else "") + ct[i]
            if col and col[-1][0] == s:
                col[-1][1] += 1
            else:
                col.append([s, 1])
        pre = "@{}"
        if has_l:
            pre += "r@{\\hskip\\gridgap}"
        elif self.lw > 0.0:
            pre += "@{\\hskip%.3fpt}" % self.lw
        pre += "".join(s if k == 1 else "*{%d}{%s}" % (k, s) for s, k in col) + ("|" if maj[self.n] else "")
        if has_r:
            pre += "@{\\hskip%.3fpt}l@{}" % gr
        elif self.rw > 0.0:
            pre += "@{\\hskip%.3fpt}" % self.rw
        else:
            pre += "@{}"
        pre = "\\begin{tabular}{%s}" % pre
        open(out_tex, "w").write("\n".join(head + [pre] + self.hrules(0) + body + tail) + "\n")
        self.texts = texts

    def hrules(self, k):
        """the rules on grid line k: \\gridcline boxes over the ruled stretches of columns (offsets are measured
        from the left edge of the grid; \\gridleft in the file header is that edge inside the table)"""
        out, a = [], None
        for i in range(self.n + 1):
            on = i < self.n and self.covh[i, k] >= PRESENT
            if on and a is None:
                a = i
            if not on and a is not None:
                out.append("\\gridcline{%.2f}{%.2f}" % ((self.xs[a] - self.xs[0]) * self.u,
                                                        (self.xs[i] - self.xs[a] + self.th) * self.u))
                a = None
        return out

    # -- run ----------------------------------------------------------------------
    def run(self):
        work = os.path.join(WORK, self.name)
        os.makedirs(work, exist_ok=True)
        self.analyse()
        self.prepare()
        saved = T.SPELL_FIX                    # the texts were settled by the glyph consensus; only family/size/position are chosen
        T.SPELL_FIX = False
        try:
            nodes = T.calibrate_text(self.fig, work)
        finally:
            T.SPELL_FIX = saved
        self.nodes = nodes
        json.dump(nodes, open(os.path.join(work, self.name + "_nodes.json"), "w"), ensure_ascii=False, indent=0)
        json.dump(self.items, open(os.path.join(work, self.name + "_items.json"), "w"), ensure_ascii=False, default=str)
        fig_tex = os.path.join(work, self.name + ".tex")
        self.emit(nodes, fig_tex)
        ubp = self.u * 72.0 / 72.27
        doc = os.path.join(work, self.name + "_doc.tex")
        # the page is a little taller than the figure: the table must not be pushed to a second page
        doc_tex = (BASE + "\\usepackage[paperwidth=%.3fbp,paperheight=%.3fbp,margin=0pt]{geometry}\n"
                   "\\pagestyle{empty}\n\\setlength{\\topskip}{0pt}\n\\setlength{\\parskip}{0pt}\n"
                   "\\begin{document}\n\\input{%s}\n\\end{document}\n")
        open(doc, "w").write(doc_tex % (self.W * ubp, self.H * ubp + 10.0, os.path.abspath(fig_tex)))
        T.run_xelatex(doc, passes=1)
        ren = T.render_clip(os.path.join(work, self.name + "_doc.pdf"), self.W * ubp, self.H * ubp, 1.0 / ubp)
        if ren.shape[:2] != (self.H, self.W):
            ren = cv2.resize(ren, (self.W, self.H), interpolation=cv2.INTER_AREA)
        self.ren = ren
        pymupdf.Pixmap(pymupdf.csRGB, ren.shape[1], ren.shape[0], ren.tobytes(), False).save(os.path.join(work, self.name + "_render.png"))
        self.verify()
        return self

    # -- verification -------------------------------------------------------------
    def ink_without_text(self, img, wide=False):
        """the ink of an image with the text boxes (and a margin) blanked: the strokes of the letters are no rules.
        Faint JPEG speckle (lighter than the rules) is no rule either.  `wide`: a larger margin to the left and
        right, for a render whose substitute font is wider than the source's"""
        thr = min(INK_T, float(np.max(self.rule_colour)) + 45.0)
        m = (img.min(axis=2) < thr) if img.dtype == np.uint8 else (img.min(axis=2) * 255.0 < thr)
        for it in self.items:
            x0, y0, x1, y1 = (int(round(v)) for v in it["tight"])
            w = int(0.10 * (x1 - x0)) if wide else 0
            m[max(0, y0 - 4):y1 + 4, max(0, x0 - 4 - w):x1 + 4 + w] = False
        return m

    def src_rules(self):
        x0, y0, x1, y1 = self.box
        hl, vl = find_rules(self.img, self.ink_without_text(self.img))
        hl = [L for L in hl if y0 - 4 <= L["c"] <= y1 + 4 and overlap((L["lo"], L["hi"]), (x0, x1)) > 0]
        vl = [L for L in vl if x0 - 4 <= L["c"] <= x1 + 4 and overlap((L["lo"], L["hi"]), (y0, y1)) > 0]
        return hl, vl

    def verify(self):
        bad = self.bad
        src_h, src_v = self.src_rules()
        ren_h, ren_v = find_rules(self.ren, self.ink_without_text(self.ren, wide=True))
        self.rep = dict(rules=0, rules_n=len(src_h) + len(src_v), fills=0, texts=0, text_ocr=0, ink_iou=0.0)

        def near(M, lines):
            return any(abs(L["c"] - M["c"]) <= 3.5 and overlap((M["lo"], M["hi"]), (L["lo"], L["hi"])) >= 0.5 * M["len"] for L in lines)
        for L in src_h + src_v:
            near_ = [M for M in (ren_h if L["axis"] == "h" else ren_v) if abs(M["c"] - L["c"]) <= 3.5]
            # every piece of the source rule must be covered (a rule that is interrupted where cells have no border)
            hit = sum(max((overlap(sp, (M["lo"], M["hi"])) for M in near_), default=0.0) for sp in L["spans"])
            if hit >= 0.85 * L["len"]:
                self.rep["rules"] += 1
            else:
                bad.append("rule %s %.1f (%d..%d) not found in the render" % (L["axis"], L["c"], L["lo"], L["hi"]))
        for M in ren_h + ren_v:
            if M["len"] >= 60 and not near(M, src_h if M["axis"] == "h" else src_v):
                bad.append("extra rule %s %.1f (%d..%d)" % (M["axis"], M["c"], M["lo"], M["hi"]))
        k = max(3, int(self.th) + 2)
        for c in self.comps:
            x0, y0, x1, y1 = c["inner"]
            a = mode_colour(self.img, x0 + k, y0 + k, x1 - k, y1 - k)
            b = mode_colour(self.ren, x0 + k, y0 + k, x1 - k, y1 - k)
            d = float(np.abs(a - b).max())
            self.rep["fills"] += d <= 24
            if d > 24:
                bad.append("fill of cell (col %d, row %d) off by %d levels" % (c["i0"], c["j0"], d))
        for nd in self.nodes:
            it = self.items[nd["i"]]
            tx0, ty0, tx1, ty1 = [int(round(v)) for v in it["tight"]]
            # the window is wide enough for a substituted font that is a bit wider; other labels are blanked out in it
            m = 6 + 0.10 * (tx1 - tx0)
            wx0, wy0 = max(0, int(tx0 - m)), max(0, ty0 - 6)
            wx1, wy1 = min(self.W, int(tx1 + m) + 1), min(self.H, ty1 + 7)
            o = F.cov(self.img[wy0:wy1, wx0:wx1], it["col"], it["bgc"]) > 0.5
            r = F.cov(self.ren[wy0:wy1, wx0:wx1], it["col"], it["bgc"]) > 0.5
            # the rules are no text: the render's rule may cover one pixel row more or less than the source's
            for yy in self.ys:
                for rr in range(int(yy - self.th / 2.0 - 1.0), int(yy + self.th / 2.0 + 2.0)):
                    if wy0 <= rr < wy1:
                        o[rr - wy0, :] = r[rr - wy0, :] = False
            for xx in self.xs:
                if tx0 - 3 <= xx <= tx1 + 3:                # the label spans this column boundary: there is no rule there
                    continue
                for cc in range(int(xx - self.th / 2.0 - 1.0), int(xx + self.th / 2.0 + 2.0)):
                    if wx0 <= cc < wx1:
                        o[:, cc - wx0] = r[:, cc - wx0] = False
            for oth in self.items:
                ox0, oy0, ox1, oy1 = [int(round(v)) for v in oth["tight"]] if oth.get("tight") else (0, 0, 0, 0)
                if oth is it or ox1 <= wx0 or ox0 >= wx1 or oy1 <= wy0 or oy0 >= wy1:
                    continue
                o[max(0, oy0 - 2 - wy0):max(0, oy1 + 3 - wy0), max(0, ox0 - 2 - wx0):max(0, ox1 + 3 - wx0)] = False
                r[max(0, oy0 - 2 - wy0):max(0, oy1 + 3 - wy0), max(0, ox0 - 2 - wx0):max(0, ox1 + 3 - wx0)] = False
            bo, br = ink_bbox(o), ink_bbox(r)
            iou = T.tol_iou(o, r)
            place, dx, dy = False, -1.0, -1.0
            if bo and br:
                if it.get("side") == "left":            # a label outside the grid is aligned by its edge next to the grid
                    dx = abs(bo[2] - br[2])
                elif it.get("side") == "right":
                    dx = abs(bo[0] - br[0])
                else:
                    dx = abs((bo[0] + bo[2]) / 2.0 - (br[0] + br[2]) / 2.0)
                dy = abs((bo[1] + bo[3]) / 2.0 - (br[1] + br[3]) / 2.0)
                place = dx <= max(3.0, 0.06 * (bo[2] - bo[0])) and dy <= max(3.0, 0.10 * (bo[3] - bo[1]))
                hr, wr = (br[3] - br[1]) / float(bo[3] - bo[1]), (br[2] - br[0]) / float(bo[2] - bo[0])
                # a glyph three or four pixels wide: one pixel more is no different size
                size = ((0.85 <= hr <= 1.18) or abs((br[3] - br[1]) - (bo[3] - bo[1])) <= 1.5) and \
                       ((0.80 <= wr <= 1.25) or abs((br[2] - br[0]) - (bo[2] - bo[0])) <= 1.5)
                nd["hr_tab"], nd["wr_tab"] = hr, wr
            else:
                nd["hr_tab"], nd["wr_tab"] = 0.0, 0.0
            nd["dxy_tab"] = (dx, dy)
            want = look_alike(norm(nd["text"]))
            same, r_ocr = False, ""
            for sc in (3, 4, 6):
                if max(wx1 - wx0, wy1 - wy0) * sc > 4000:
                    continue
                r_ocr = norm(" ".join(x["text"] for x in self.ocr_render(wx0 - 6, wy0 - 6, wx1 + 6, wy1 + 6, sc)))
                same = look_alike(r_ocr) == want or (not r_ocr and iou >= 0.45)
                if same:
                    break
            nd["iou_tab"], nd["ocr_tab"] = iou, r_ocr
            self.rep["texts"] += place and size and iou >= 0.30
            self.rep["text_ocr"] += same
            if not (place and size):
                bad.append("text %r (#%d) sits at %.2f x %.2f of the original size, off by (%.1f, %.1f) px" % (
                    nd["text"], nd["i"], nd["hr_tab"], nd["wr_tab"], nd["dxy_tab"][0], nd["dxy_tab"][1]))
            elif iou < 0.30:
                bad.append("text %r (#%d) overlaps the original ink by %.2f" % (nd["text"], nd["i"], iou))
            if not same:
                bad.append("text %r is re-read as %r" % (nd["text"], r_ocr))
            if [q for q in T._unknown_tokens(nd["text"])
                   if len(q) > 3 and not re.fullmatch(r"[A-Za-z]+\d{1,2}", q)]:
                self.problems.append("unknown word %r" % nd["text"])
        self.rep["ink_iou"] = T.tol_iou(self.ink, ink_of(self.ren))
        if self.rep["ink_iou"] < 0.80:
            bad.append("overall ink overlap %.2f" % self.rep["ink_iou"])

    def ocr_render(self, x0, y0, x1, y1, scale=3):
        x0, y0, x1, y1 = int(max(0, x0)), int(max(0, y0)), int(min(self.W, x1)), int(min(self.H, y1))
        if x1 - x0 < 6 or y1 - y0 < 6:
            return []
        up = cv2.resize(self.ren[y0:y1, x0:x1], None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        fn = os.path.join(WORK, "_gr_%s_%d.png" % (self.name, os.getpid()))
        cv2.imwrite(fn, cv2.cvtColor(up, cv2.COLOR_RGB2BGR))
        out = C.ocr(fn)
        os.remove(fn)
        return out

    @property
    def ok(self):
        return not self.bad

    def report(self):
        r = self.rep
        extra = len([b for b in self.bad if b.startswith("extra")])
        print("%s: grid %d x %d, %d cells, %d texts, font %.2fpt; rules %d/%d found, %d extra; fills %d/%d; "
              "text position %d/%d; text re-read %d/%d; overall ink overlap %.3f%s" % (
                  self.name, self.n, self.m, len(self.comps), len(self.nodes), self.base, r["rules"], r["rules_n"], extra,
                  r["fills"], len(self.comps), r["texts"], len(self.nodes), r["text_ocr"], len(self.nodes), r["ink_iou"],
                  "" if self.ok else "   <-- CHECK"))
        for b in self.bad[:14]:
            print("    " + b)
        for w in [w for w in self.fig.warn if "chosen by glyph match" in w or "mismatch" in w or "height ratio" in w][:10]:
            print("    " + w)
        if self.problems:
            print("    " + "; ".join(sorted(set(self.problems))[:6]))
        print("    texts: " + " | ".join(nd["text"] for nd in self.nodes))


def process(path, repo=F.REPO, verbose=True):
    unit = T.unit_for(path, repo)
    t = Tab(path, unit)
    try:
        try:
            t.run()
        except Unsupported as e:
            if not re.search(r"no ruled grid|no cells|ink spots|non-rectangular", str(e)):
                raise
            first = Tab(path, unit)
            first.general = True                    # rules that do not all cross: every long rule is a grid line
            t = first
            t.run()
        return t, "OK" if t.ok and not t.problems else "REVIEW"
    except Unsupported as e:
        t.problems.append(str(e))
        if verbose:
            print("%s: UNSUPPORTED - %s" % (t.name, e))
        return t, "UNSUPPORTED"


def metrics_line(t):
    """the check numbers of a verified table, in the header format label_audit.py / make_compare.py read"""
    r = t.rep
    fams = sorted(set(re.findall(r"IfFontExistsTF\{([^}]*)\}", "\n".join(T.font_pre(t.nodes)))))
    return ("%% 与源位图逐像素核对: 表格线 %d/%d, 底色 %d/%d, 文字 %d 处 (位置 %d/%d, 重读 %d/%d), 整体墨迹 IoU %.3f; 字体 %s。"
            % (r["rules"], r["rules_n"], r["fills"], len(t.comps), len(t.nodes), r["texts"], len(t.nodes),
               r["text_ocr"], len(t.nodes), r["ink_iou"], "/".join(fams) or "?"))


def main(argv):
    if argv and argv[0] == "--install":
        repo, names = argv[1], argv[2:]
        n_ok = 0
        for nm in names:
            ch, name = nm.split("/")
            t, st = process(os.path.join(repo, "figures", ch, name + ".png"), repo)
            if st == "OK":
                out = os.path.join(repo, "figures", "tikz", ch, name + ".tex")
                os.makedirs(os.path.dirname(out), exist_ok=True)
                with open(os.path.join(WORK, name, name + ".tex"), encoding="utf-8") as f:
                    lines = f.read().split("\n")
                with open(out, "w", encoding="utf-8") as f:
                    f.write("\n".join(lines[:1] + [metrics_line(t)] + lines[1:]))
                n_ok += 1
                print("INSTALLED %s" % nm)
            else:
                print("NOT_INSTALLED %s (%s)" % (nm, st))
        print("INSTALLED %d / %d" % (n_ok, len(names)))
        return 0
    verbose = "-q" not in argv
    for path in [a for a in argv if not a.startswith("-")]:
        try:
            t, st = process(path, verbose=verbose)
        except Exception as e:          # noqa: BLE001 - a batch must go on
            print("%s: FAILED %s: %s" % (os.path.basename(path), type(e).__name__, e))
            continue
        if verbose:
            if getattr(t, "rep", None):
                t.report()
            print("RESULT %s %s%s" % (t.name, st, (" - " + "; ".join(t.problems)[:200]) if t.problems else ""))
            continue
        r = getattr(t, "rep", None)
        print("%-14s %-11s %s" % (t.name, st, (
            "grid %sx%s texts %d rules %d/%d fills %d/%d ink %.3f ocr %d/%d %s" % (
                t.n, t.m, len(t.nodes), r["rules"], r["rules_n"], r["fills"], len(t.comps), r["ink_iou"], r["text_ocr"], len(t.nodes),
                ("; ".join(t.bad[:1]))) if r else "; ".join(t.problems)[:140])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
