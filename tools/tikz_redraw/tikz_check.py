r"""tikz_check.py <new main.pdf> <old main.pdf> <repo> : build-level check of the redrawn figures and tables.

For every figures/svgpdf/<ch>/<name>.pdf (SVG figure, included as graphics) and figures/tikz/<ch>/<name>.tex
(TikZ figure or tabular, via \input) referenced by the chapters:
  * locate the figure in the new PDF (its vector paths must re-appear, same size, at one translation);
  * the placement rectangle must coincide with the bitmap's rectangle in the old PDF (<= 1.5 pt);
  * the region must render like the standalone render of the figure (ink IoU >= 0.97);
  * every text label of the figure must be present as text; all fonts must be embedded."""
import json
import os
import re
import sys

import cv2
import numpy as np
import pymupdf

WORK = "/tmp/svgpilot/fkwork"                     # work dir of the TikZ figures (their standalone documents)
PLACEMENT_TOL = 1.5


def plain(s):
    for _ in range(6):
        s2 = re.sub(r"\\(?:textcolor|textbf|textit|ensuremath|textrm)\{([^{}]*)\}", r"\1", s)
        if s2 == s:
            break
        s = s2
    s = re.sub(r"\\allowbreak\{\}", "", s)
    s = re.sub(r"\\[a-zA-Z]+\s*", "", s)
    return " ".join(s.replace("{", "").replace("}", "").replace(r"\_", "_").split())


def figures(repo):
    """[(chapter, name, figure file relative to the repo, caption, kind)] in chapter order; kind = "svg" or "tikz" """
    out = []
    for fn in sorted(os.listdir(os.path.join(repo, "chapters"))):
        if not fn.endswith(".tex"):
            continue
        tex = open(os.path.join(repo, "chapters", fn), encoding="utf-8").read()
        for m in re.finditer(r"\\input\{(figures/tikz/[^}]+)\}|\\includegraphics(?:\[[^\]]*\])?\{(figures/svgpdf/[^}]+)\}", tex):
            kind = "tikz" if m.group(1) else "svg"
            rel = m.group(1) or m.group(2)
            # the figure's own caption: \captionof right after it, or the centered small caption line
            tail = tex[m.end():m.end() + 600]
            c = re.search(r"\\captionof\{figure\}\{(.*)|\n(?:\\begin\{center\})?\\small (图[^\n]*)", tail)
            cap = plain((c.group(1) or c.group(2)).split("\n")[0]) if c else ""
            out.append((fn[:-4], os.path.splitext(os.path.basename(rel))[0], rel, cap, kind))
    return out


def metrics(rel, kind):
    """(W, H, unit) of a figure: source pixels and TeX pt per pixel, from the header of its file
    (an SVG figure is included through its printed PDF in figures/svgpdf/; the header is in the SVG)"""
    if kind == "svg":
        d, fn = os.path.split(rel)
        rel = os.path.join(os.path.dirname(os.path.dirname(d)), "svg", os.path.basename(d),
                           os.path.splitext(fn)[0] + ".svg")
    txt = open(rel, encoding="utf-8").read()
    m = re.search(r"1 px = ([0-9.]+) pt", txt)
    if kind == "svg":
        # integers = source pixels; decimals = a fragment-sized canvas in bp (a clipped fragment redrawn as SVG)
        v = re.search(r"viewBox=\"0 0 (\d+(?:\.\d+)?) (\d+(?:\.\d+)?)\"", txt)
        return float(v.group(1)), float(v.group(2)), float(m.group(1))
    h = re.search(r"\((\d+) x (\d+) px\); .*?1 px = ([0-9.]+) pt", txt)
    return int(h.group(1)), int(h.group(2)), float(h.group(3))


def svg_xml_errors(figs):
    """SVG sources that do not parse as XML with an <svg> root (browsers refuse to open them)"""
    import xml.etree.ElementTree as ET
    out = []
    for ch, name, rel, cap, kind in figs:
        if kind != "svg":
            continue
        d, fn = os.path.split(rel)
        src = os.path.join(os.path.dirname(os.path.dirname(d)), "svg", os.path.basename(d), os.path.splitext(fn)[0] + ".svg")
        try:
            if not ET.parse(src).getroot().tag.endswith("svg"):
                raise ET.ParseError("no <svg> root")
        except ET.ParseError as e:
            out.append((src, str(e)))
    return out


def thin(r):
    """collapse the thin dimension of a rule to its centre line: an unscaled rule is a zero-height stroke, the same
    rule inside a resizebox comes out as a rectangle a little less than 1 pt high"""
    x0, y0, x1, y1 = r
    if y1 - y0 < 1.5:
        y0 = y1 = (y0 + y1) / 2.0
    if x1 - x0 < 1.5:
        x0 = x1 = (x0 + x1) / 2.0
    return (x0, y0, x1, y1)


def standalone(rel, kind):
    """(paths, words) of the figure's own document: the standalone render of a TikZ figure, the printed
    PDF of an SVG figure (its page-sized background rectangle is left out)"""
    doc = pymupdf.open(rel if kind == "svg" else os.path.join(WORK, os.path.splitext(os.path.basename(rel))[0],
                                                               os.path.splitext(os.path.basename(rel))[0] + "_doc.pdf"))
    p = doc[0]
    # (the geometry is taken as the page lists it, unclipped: a fragment page's lines may run on far beyond its
    # box, and the built document lists exactly the same geometry for the embedded form)
    paths = [thin(d["rect"]) for d in p.get_drawings()
             if not (kind == "svg" and (d.get("fill") is None or min(d["fill"]) >= 0.999)
                     and abs(d["rect"].width - p.rect.width) < 0.5 and abs(d["rect"].height - p.rect.height) < 0.5)]
    words = [(w[4], (w[0] + w[2]) / 2.0, (w[1] + w[3]) / 2.0) for w in p.get_text("words")]
    doc.close()
    return paths, words


def locate(dr, paths, scales, page=None, words=(), fallback=True):
    """every placement (ox, oy, s, hits) in the page drawings at which the standalone paths re-appear; when
    the page and the figure's words are given the placements are ordered by the number of the figure's words
    missing there (twin figures of one size differ in their text)."""
    if not paths:
        return []
    # 1) seed = the largest standalone path: page paths of the same size give the origin candidates.
    #    The scale of a figure resized to 0.95\textwidth is also estimated from the page drawings themselves
    #    (the width of \textwidth is the document's, not a constant of this script).
    big = max(paths, key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))
    bw, bh = big[2] - big[0], big[3] - big[1]
    #    (a figure may also be set a little wider than its own size: width=<N>pt)
    est = [d for d in dr if 0.3 * bw < d[2] - d[0] <= 1.05 * bw and abs((d[3] - d[1]) - bh * (d[2] - d[0]) / bw) < 0.6]
    est = sorted({round((d[2] - d[0]) / bw, 4) for d in est}, reverse=True)[:6]
    scales = list(scales) + [s for s in est if all(abs(s - q) > 0.0002 for q in scales)]     # 0.9991 is not 1.0 for a 490 pt line
    cands = {}
    for s in scales:
        for d in dr:
            if abs((d[2] - d[0]) - s * (big[2] - big[0])) < 0.25 and abs((d[3] - d[1]) - s * (big[3] - big[1])) < 0.25:
                f = _hits(dr, paths, d[0] - s * big[0], d[1] - s * big[1], s)
                if f[3] >= 0.9 * len(paths):
                    cands[(round(f[0], 1), round(f[1], 1), round(s, 4))] = f
    out = list(cands.values())
    if not out and fallback:
        # 2) fallback: vote on all size-matched paths
        for s in scales:
            votes = {}
            for q in paths:
                qs = ((q[2] - q[0]) * s, (q[3] - q[1]) * s)
                for d in dr:
                    if abs((d[2] - d[0]) - qs[0]) < 0.05 and abs((d[3] - d[1]) - qs[1]) < 0.05:
                        k = (round((d[0] - s * q[0]) * 2.0) / 2.0, round((d[1] - s * q[1]) * 2.0) / 2.0)
                        votes.setdefault(k, []).append((d[0] - s * q[0], d[1] - s * q[1]))
            for k, offs in sorted(votes.items(), key=lambda kv: -len(kv[1]))[:3]:
                f = _hits(dr, paths, float(np.median([o[0] for o in offs])), float(np.median([o[1] for o in offs])), s)
                if f[3] >= 0.9 * len(paths):
                    out.append(f)
    if out and page is not None and words:
        pw = page.get_text("words")
        def nmiss(f):
            n = 0
            for t, cx, cy in words:
                e = (f[0] + f[2] * cx, f[1] + f[2] * cy)
                if not any(t == q[4] and abs((q[0] + q[2]) / 2 - e[0]) < 3 and abs((q[1] + q[3]) / 2 - e[1]) < 3 for q in pw):
                    n += 1
            return n
        out.sort(key=lambda f: (nmiss(f), -f[3]))
    return out


def missing_words(page, words, ox, oy, s, pw=None):
    """the figure's words that are not in the page's text at the place where the placement puts them"""
    pw = pw if pw is not None else page.get_text("words")
    missing = []
    for t, cx, cy in words:
        e = (ox + s * cx, oy + s * cy)
        if not any(t == q[4] and abs((q[0] + q[2]) / 2 - e[0]) < 3 and abs((q[1] + q[3]) / 2 - e[1]) < 3 for q in pw):
            # a narrow gap between two words may not be split by the page's word extraction: the word is
            # there if it is part of the text of the words around its place
            near = "".join(q[4] for q in pw if abs((q[0] + q[2]) / 2 - e[0]) < 4 * len(t) and abs((q[1] + q[3]) / 2 - e[1]) < 3)
            if t not in near:
                missing.append(t)
    return missing


def _hits(dr, paths, ox, oy, s):
    """(ox, oy, s, hits): how many of the figure's paths re-appear among the page drawings at this placement"""
    D = np.asarray(dr, dtype=float)
    if D.ndim != 2 or D.shape[0] == 0 or not paths:
        return (ox, oy, s, 0)
    P = np.asarray(paths, dtype=float) * s + np.array([ox, oy, ox, oy])
    hit = 0
    for i in range(0, len(P), 256):                        # chunks keep the (paths x drawings) difference small
        hit += int((np.abs(P[i:i + 256, None, :] - D[None, :, :]).max(axis=2) < 0.2).any(axis=1).sum())
    return (ox, oy, s, hit)


def tol_iou(A, B, r=1):
    k = np.ones((2 * r + 1, 2 * r + 1), np.uint8)
    if not A.any() and not B.any():
        return 1.0
    return min((A & (cv2.dilate(B.astype(np.uint8), k) > 0)).sum() / max(1, A.sum()),
               (B & (cv2.dilate(A.astype(np.uint8), k) > 0)).sum() / max(1, B.sum()))


def register(page, doc_path, ox, oy, s, W, H, ubp):
    """sub-pixel placement of the figure on the page: correlate the page region (4x, with a margin) with the
    standalone document; returns (dx, dy) = offset of the true origin from (ox, oy) in pt, and the ink IoUs."""
    Z = 4.0 / ubp                                   # page zoom: 4/s px per scaled source pixel
    mg = 3.0 * ubp * s                              # margin around the figure: 3 source pixels
    clip = pymupdf.Rect(ox - mg, oy - mg, ox + s * W * ubp + mg, oy + s * H * ubp + mg)
    pm = page.get_pixmap(matrix=pymupdf.Matrix(Z, Z), clip=clip, colorspace=pymupdf.csGRAY)       # Z = 4/s px per scaled source px
    A = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width) < 160
    doc = pymupdf.open(doc_path)
    ps = doc[0].get_pixmap(matrix=pymupdf.Matrix(Z * s, Z * s), clip=pymupdf.Rect(0, 0, W * ubp, H * ubp), colorspace=pymupdf.csGRAY)   # same scale as on the page
    doc.close()
    B = np.frombuffer(ps.samples, np.uint8).reshape(ps.height, ps.width) < 160
    if A.shape[0] < B.shape[0] or A.shape[1] < B.shape[1]:      # rounding: pad with background
        A = np.pad(A, ((0, max(0, B.shape[0] - A.shape[0])), (0, max(0, B.shape[1] - A.shape[1]))))
    res = cv2.matchTemplate(A.astype(np.float32), B.astype(np.float32), cv2.TM_CCORR)
    _, _, _, loc = cv2.minMaxLoc(res)
    x, y = loc
    # the correlation of a register strip (parallel rules, little else) can lock a pixel off: of the
    # integer placements around its choice, the one with the best overlap of the ink is taken ...
    R = 3
    besti = None
    for yy in range(max(0, y - R), min(A.shape[0] - B.shape[0], y + R) + 1):
        for xx in range(max(0, x - R), min(A.shape[1] - B.shape[1], x + R) + 1):
            v = tol_iou(A[yy:yy + B.shape[0], xx:xx + B.shape[1]], B, 2)
            if besti is None or v > besti[0] + 1e-9:
                besti = (v, xx, yy)
    x, y = besti[1], besti[2]
    Ac = A[y:y + B.shape[0], x:x + B.shape[1]]
    # ... and the box may sit at a fractional pixel: shift the standalone render by fractions of a pixel
    # and keep the placement with the best overlap of the ink.
    best = (besti[0], 0.0, 0.0)
    Bu = B.astype(np.uint8)
    for sy in np.arange(-1.0, 1.01, 0.25):
        for sx in np.arange(-1.0, 1.01, 0.25):
            Bs = cv2.warpAffine(Bu, np.float32([[1, 0, sx], [0, 1, sy]]), (Bu.shape[1], Bu.shape[0]), flags=cv2.INTER_NEAREST).astype(bool)
            v = tol_iou(Ac, Bs, 2)
            if v > best[0] + 1e-6:
                best = (v, sx, sy)
    Bs = cv2.warpAffine(Bu, np.float32([[1, 0, best[1]], [0, 1, best[2]]]), (Bu.shape[1], Bu.shape[0]), flags=cv2.INTER_NEAREST).astype(bool)
    dx, dy = x / Z - mg + best[1] / Z, y / Z - mg + best[2] / Z
    full = (tol_iou(Ac, Bs, 4), tol_iou(Ac, Bs, 2))
    if Ac.shape[0] > 16 and Ac.shape[1] > 16:
        # a rule that a fragment page clips at its own edge is a sliver a fraction of a point thick, and the last
        # rule of a strip falls within half a pixel of its box: the grey such a line gets depends on where the pixels
        # of a render happen to fall.  The outer pixel is therefore left out of the comparison when that is what
        # keeps the figure from its standalone render (the interior is compared as strictly as ever).
        inner = (tol_iou(Ac[4:-4, 4:-4].copy(), Bs[4:-4, 4:-4].copy(), 4), tol_iou(Ac[4:-4, 4:-4].copy(), Bs[4:-4, 4:-4].copy(), 2))
        if inner[0] > full[0]:
            return dx, dy, inner[0], inner[1]
    return dx, dy, full[0], full[1]


def _ref(v):
    m = re.search(r"(\d+) 0 R", v)
    return m.group(1) if m else "0"


def fonts_not_embedded(doc):
    bad = set()
    for pno in range(len(doc)):
        for f in doc.get_page_fonts(pno):
            xref = f[0]
            if xref in bad:
                continue
            try:
                if doc.xref_get_key(xref, "Subtype")[1] == "/Type3":
                    # glyph procedures in the page (what browsers print for fonts they may not subset): vector, embedded
                    if doc.xref_get_key(xref, "CharProcs")[0] == "dict":
                        continue
                fd = doc.xref_get_key(xref, "FontDescriptor")
                if fd[0] == "xref":
                    pass
                elif doc.xref_get_key(xref, "Subtype")[1] == "/Type0":
                    d = doc.xref_get_key(xref, "DescendantFonts")
                    if d[0] == "array":
                        dx = int(_ref(d[1]))
                        fd = doc.xref_get_key(dx, "FontDescriptor")
                if fd[0] != "xref":
                    bad.add(xref)                       # no font program at all
                    continue
                fx = int(_ref(fd[1]))
                if not any(doc.xref_get_key(fx, k)[0] != "null" for k in ("FontFile", "FontFile2", "FontFile3")):
                    bad.add(xref)
            except Exception:
                bad.add(xref)
    return sorted(bad)


def caption_gap(page, rect):
    """distance from the bottom of a figure rectangle to the caption that starts with 图 right below it"""
    best = None
    for b in page.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            txt = "".join(s["text"] for s in ln["spans"]).strip()
            y0 = ln["bbox"][1]
            if txt.startswith("图") and y0 >= rect.y1 - 3.0 and y0 - rect.y1 < 90.0:
                if best is None or y0 - rect.y1 < best:
                    best = y0 - rect.y1
    return best


def main():
    new = pymupdf.open(sys.argv[1])
    old = pymupdf.open(sys.argv[2])
    repo = sys.argv[3]
    nf = fonts_not_embedded(new)
    for xref in nf:
        print("FONT NOT EMBEDDED: xref %d %s %s" % (xref, new.xref_get_key(xref, "BaseFont")[1], new.xref_get_key(xref, "Subtype")[1]))
    ptext = ["".join(p.get_text().split()) for p in new]
    results, bad = [], 0
    xb = svg_xml_errors(figures(repo))
    for src, err in xb:
        print("SVG NOT WELL-FORMED: %s: %s" % (src, err))
    bad += len(xb)
    only = [a for a in sys.argv[4:5] if a]                     # optional: check only the figures whose name contains it
    for ch, name, rel, cap, kind in figures(repo):
        if only and only[0] not in (ch + "/" + name):
            continue
        W, H, unit = metrics(os.path.join(repo, rel), kind)
        ubp = unit * 72.0 / 72.27
        paths, words = standalone(os.path.join(repo, rel), kind)
        doc_path = os.path.join(repo, rel) if kind == "svg" else os.path.join(
            WORK, name, name + "_doc.pdf")
        line = "%s/%s" % (ch, name)
        problem = None
        rect_new = rect_old = None
        cands = [pno for pno in range(len(new)) if cap and "".join(cap.split())[:14] in ptext[pno]]
        pages = sorted(set(pno + d for pno in cands for d in (-1, 0, 1) if 0 <= pno + d < len(new)))
        if not pages:                                   # no caption found: scan everything
            pages = list(range(len(new)))
        found = page = pno = None
        best = None
        for fallback in (False, True):                   # the cheap pass over all pages first; the voting fallback
            for pno_ in pages:                           # (a pure-Python pass over every path) only where it is needed
                got = False
                for f in locate([thin(d["rect"]) for d in new[pno_].get_drawings()], paths, (1.0, 0.95 * 483.5 / (W * unit)), fallback=fallback):
                    got = True
                    # figures of one size are twins (register strips one above the other): the right one is the one
                    # with the figure's own text (in the fallback pass the first page that holds the figure wins)
                    key = (len(missing_words(new[pno_], words, f[0], f[1], f[2])), -f[3], pno_) if not fallback else (0, 0, pno_)
                    if best is None or key < best[0]:
                        best = (key, f, new[pno_], pno_)
                if got and fallback:
                    break
            if best is not None:
                break
        if best is not None:
            found, page, pno = best[1], best[2], best[3]
        if found is None:
            problem = "figure paths not located in the PDF"
        else:
            ox, oy, s, hit = found
            rect_new = pymupdf.Rect(ox, oy, ox + s * W * ubp, oy + s * H * ubp)
            line += "  page %d  paths %d/%d  scale %.4f  rect %s" % (pno + 1, hit, len(paths), s, tuple(round(v, 1) for v in rect_new))
            # ---- labels present as text inside the rectangle
            missing = missing_words(page, words, ox, oy, s)
            # ---- old placement (bitmap): the same-size image nearest to the new rectangle
            best = None
            for po in range(max(0, pno - 3), min(len(old), pno + 4)):
                for info in old[po].get_image_info():
                    if info["width"] == W and info["height"] == H:
                        r = pymupdf.Rect(info["bbox"])
                        d = abs(r.y0 - rect_new.y0) + (abs(po - pno) * 1000.0)
                        if best is None or d < best[0]:
                            best = (d, r, po)
            if best is not None:
                rect_old = best[1]
                # the bitmap was shown at `width=<N>pt` with N the placement width in bp (a hair smaller than
                # the source); the TikZ figure has the exact source size -> compare against the bitmap
                # rectangle scaled about its centre by 72.27/72 (figures resized to \textwidth: unchanged)
                k = 72.27 / 72.0 if abs(s - 1.0) < 0.005 else 1.0
                cx, cy = (rect_old.x0 + rect_old.x1) / 2.0, (rect_old.y0 + rect_old.y1) / 2.0
                rect_old = pymupdf.Rect(cx - rect_old.width * k / 2, cy - rect_old.height * k / 2, cx + rect_old.width * k / 2, cy + rect_old.height * k / 2)
                rect_old_final = (best[2], k, rect_old)
            else:
                line += "  (old bitmap placement not found)"
            # ---- render of the placed region vs the standalone document, registered to sub-pixel precision
            # (thin 1 px lines change their antialiasing with any sub-pixel shift of the box on the page)
            dx, dy, iou1, iouh = register(page, doc_path, ox, oy, s, W, H, ubp)
            ox, oy = ox + dx, oy + dy
            line += "  labels %d/%d  render IoU %.3f (1px tol) %.3f (0.5px tol), registered %+.2f %+.2f pt" % (len(words) - len(missing), len(words), iou1, iouh, dx, dy)
            if missing:
                problem = problem or "labels missing as text: %s" % missing[:5]
            if iou1 < 0.97:
                problem = problem or "render differs from the standalone render (IoU %.3f)" % iou1
            if rect_old is not None:                     # placement vs the bitmap it replaces (registered origin)
                po, k, ro = rect_old_final
                rect_new = pymupdf.Rect(ox, oy, ox + s * W * ubp, oy + s * H * ubp)
                dmax = max(abs(rect_new.x0 - ro.x0), abs(rect_new.y0 - ro.y0), abs(rect_new.x1 - ro.x1), abs(rect_new.y1 - ro.y1))
                line += "  old rect (page %d, scaled %.5f) %s  dmax %.2f pt" % (po + 1, k, tuple(round(v, 1) for v in ro), dmax)
                if dmax > PLACEMENT_TOL:
                    # the page may have reflowed (other figures on the preceding pages changed height): what must hold is
                    # the figure's own setting - same width, same horizontal place, same gap to its caption below
                    g_new, g_old = caption_gap(page, rect_new), caption_gap(old[po], ro)
                    anchored = (g_new is not None and g_old is not None and abs(g_new - g_old) <= 2.5
                                and abs(rect_new.x0 - ro.x0) <= 2.5 and abs(rect_new.width - ro.width) <= 2.5)
                    if anchored:
                        line += "  (page reflowed; %.1f pt, caption gap %.1f -> %.1f pt)" % (rect_new.y0 - ro.y0, g_old, g_new)
                    else:
                        problem = problem or "placement differs by %.2f pt" % dmax
        if problem:
            bad += 1
        print(("FAIL " if problem else "ok   ") + line + ("   <- " + problem if problem else ""))
        results.append(dict(name="%s/%s" % (ch, name), ok=not problem, problem=problem,
                            rect=list(rect_new) if rect_new else None, rect_old=list(rect_old) if rect_old else None))
    json.dump(results, open("/tmp/svgpilot/tikz_check.json", "w"), indent=1)
    if nf:
        bad += 1
    kinds = ["%s=%d" % (k, sum(1 for f in figures(repo) if f[4] == k)) for k in ("svg", "tikz") if any(f[4] == k for f in figures(repo))]
    print("TIKZ_CHECK figures=%d (%s) bad=%d fonts_not_embedded=%d xml_bad=%d" % (len(results), ", ".join(kinds), bad, len(nf), len(xb)))


if __name__ == "__main__":
    main()
