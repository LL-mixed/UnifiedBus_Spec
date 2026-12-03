#!/usr/bin/env python3
"""vecfrag.py -- rewrite "true vector" fragment PDFs as SVG.

A fragment ``figures/<ch>/pNNN_fM.pdf`` is a rectangular region of source
page NNN (text + line art) that convert_ub.py grafted with
``show_pdf_page(clip=rect)``; a few of them additionally clip out body
text lines that are typeset again in the chapter (a composite clip at the
head of the page stream).

The SVG keeps the fragment page as its canvas (unit = bp, 1 px = 72.27/72
TeX pt, see the header comment) and is built from the source page itself:

* graphics   -- ``Page.get_drawings()`` of the source page, shifted by the
                region origin (the XObject BBox of the fragment);
* text       -- ``Page.get_texttrace()`` of the source page (true glyph
                origins, colours and render modes; no OCR);
* holes      -- the composite clip read from the fragment page stream,
                reproduced as one ``<clipPath>``.

Verification compares the Inkscape-printed page with the old fragment at 4
px/bp.  Ink = pixels whose darkest RGB channel is below ``INK_MIN`` (the
cyan revision colour of the "-marked" source is text, not background).

    vecfrag.py <repo> <ch>/<name>...          # check only
    vecfrag.py --install <repo> <ch>/<name>   # replace the fragment
"""
import math
import os
import re
import shutil
import sys

import cv2
import numpy as np
import pymupdf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import svgbuild as S  # noqa: E402

REPO = "/Volumes/repos/docs/ub_spec2.1"
SRC = os.path.join(REPO, "UB-Base-Specification-2.1.0-zh-marked.pdf")   # kept in the repository root
OLD_DIR = "/tmp/svgpilot/fragv"       # copies of replaced fragments
HAIRLINE = 0.25                       # PDF zero-width stroke = 1 device px
ZOOM = 4.0
INK_MIN = 215                         # darkest RGB channel below this = ink
K = 72.27 / 72.0                      # bp -> TeX pt

FAMILIES = {
    "Arial": ["Arial", "Helvetica", "sans-serif"],
    "SimHei": ["Heiti SC", "PingFang HK", "PingFang SC", "sans-serif"],
    "MicrosoftYaHei": ["Microsoft YaHei", "Heiti SC", "PingFang HK",
                       "PingFang SC", "sans-serif"],
    "SimSun": ["Songti SC", "STSong", "serif"],
    "TimesNewRoman": ["Times New Roman", "Times", "serif"],
    "CourierNew": ["Courier New", "Courier", "monospace"],
}

_src = None


def src_doc():
    global _src
    if _src is None:
        _src = pymupdf.open(SRC)
    return _src


def pno_of(name):
    return int(name[1:4]) - 1


def family(font):
    base = font.split("+")[-1]
    for key, fam in FAMILIES.items():
        if base.startswith(key):
            return fam
    return ["sans-serif"]


def _n(v):
    s = "%.2f" % v
    return s.rstrip("0").rstrip(".") if "." in s else s


def _rgb(c):
    c = tuple(float(v) for v in c)
    if len(c) == 1:
        c = c * 3
    elif len(c) == 4:                          # cmyk
        k = c[3]
        c = tuple((1 - v) * (1 - k) for v in c[:3])
    return tuple(max(0.0, min(1.0, v)) for v in c[:3])


def _hex(c):
    return "#%02X%02X%02X" % tuple(int(round(v * 255)) for v in _rgb(c))


# ---------------------------------------------------------------- geometry
def fragment_geometry(pdf, pno):
    """(region on the source page, clip sub-rectangles or None, fonts)."""
    d = pymupdf.open(pdf)
    page = d[0]
    kind, xr = d.xref_get_key(page.xref, "Resources/XObject/fzFrm0")
    xr = int(xr.split()[0])
    bb = [float(v) for v in d.xref_get_key(xr, "BBox")[1].strip("[]").split()]
    ph = src_doc()[pno].rect.height
    region = pymupdf.Rect(bb[0], ph - bb[3], bb[2], ph - bb[1])
    if abs(region.width - page.rect.width) > 0.05 or \
            abs(region.height - page.rect.height) > 0.05:
        raise SystemExit("fragment page and XObject BBox disagree: %s" % pdf)
    W, H = page.rect.width, page.rect.height
    subs = None
    c = page.read_contents().decode("latin-1")
    m = re.match(r"\s*q\s+((?:\s*[-\d.]+\s+[-\d.]+\s+[-\d.]+\s+[-\d.]+\s+re)+)\s*W\*?\s+n", c)
    if m:
        subs = []
        for part in m.group(1).split("re"):
            v = part.split()
            if len(v) == 4:
                x, y, w, h = [float(t) for t in v]
                subs.append(pymupdf.Rect(x, H - y - h, x + w, H - y))
    fonts = sorted({f[3].split("+")[-1] for f in page.get_fonts(full=True)})
    d.close()
    return region, subs, fonts


# ---------------------------------------------------------------- graphics
def _path_d(items, ox, oy):
    d = []
    for it in items:
        kind = it[0]
        if kind == "l":
            p1, p2 = it[1], it[2]
            if not d:
                d.append("M%s %s" % (_n(p1.x - ox), _n(p1.y - oy)))
            d.append("L%s %s" % (_n(p2.x - ox), _n(p2.y - oy)))
        elif kind == "c":
            p1, p2, p3, p4 = it[1], it[2], it[3], it[4]
            if not d:
                d.append("M%s %s" % (_n(p1.x - ox), _n(p1.y - oy)))
            d.append("C%s %s %s %s %s %s" % (_n(p2.x - ox), _n(p2.y - oy),
                                              _n(p3.x - ox), _n(p3.y - oy),
                                              _n(p4.x - ox), _n(p4.y - oy)))
        elif kind == "re":
            r = it[1]
            d.append("M%s %sL%s %sL%s %sL%s %sZ" % (
                _n(r.x0 - ox), _n(r.y0 - oy), _n(r.x1 - ox), _n(r.y0 - oy),
                _n(r.x1 - ox), _n(r.y1 - oy), _n(r.x0 - ox), _n(r.y1 - oy)))
        elif kind == "qu":
            q = it[1]
            pts = [q.ul, q.ur, q.lr, q.ll]
            d.append("M" + "L".join("%s %s" % (_n(p.x - ox), _n(p.y - oy))
                                    for p in pts) + "Z")
    return "".join(d)


def _cap(v):
    if isinstance(v, (tuple, list)):
        v = v[0]
    return int(v or 0)


def _dash(spec):
    # pymupdf gives e.g. "[3 2] 0" or "[] 0"
    m = re.match(r"\[([^\]]*)\]\s*([-\d.]+)", spec or "")
    if not m or not m.group(1).strip():
        return ""
    return ' stroke-dasharray="%s" stroke-dashoffset="%s"' % (
        " ".join(_n(float(v)) for v in m.group(1).split()), _n(float(m.group(2))))


def page_paths(page, region):
    """SVG path elements for the drawings of `page` meeting `region`."""
    ox, oy = region.x0, region.y0
    out = []
    for g in page.get_drawings():
        if g.get("type") == "clip":
            continue
        pad = (g.get("width") or 0) / 2 + 0.5
        r = pymupdf.Rect(g["rect"])
        r = pymupdf.Rect(r.x0 - pad, r.y0 - pad, r.x1 + pad, r.y1 + pad)
        if not r.intersects(region):
            continue
        fill, stroke = g.get("fill"), g.get("color")
        if fill is None and stroke is None:
            continue
        a = []
        if fill is not None:
            a.append(' fill="%s"' % _hex(fill))
            if g.get("even_odd"):
                a.append(' fill-rule="evenodd"')
            fo = g.get("fill_opacity")
            if fo is not None and fo < 0.999:
                a.append(' fill-opacity="%s"' % _n(fo))
        if stroke is not None:
            w = g.get("width") or 0
            a.append(' fill="none" stroke="%s" stroke-width="%s"' % (
                _hex(stroke), _n(w if w > 0.01 else HAIRLINE)))
            a.append(' stroke-linecap="%s" stroke-linejoin="%s"' % (
                ("butt", "round", "square")[_cap(g.get("lineCap"))],
                ("miter", "round", "bevel")[_cap(g.get("lineJoin"))]))
            a.append(_dash(g.get("dashes")))
            so = g.get("stroke_opacity")
            if so is not None and so < 0.999:
                a.append(' stroke-opacity="%s"' % _n(so))
        if not a:
            continue
        d = _path_d(g["items"], ox, oy)
        if not d:
            continue
        box = (g["rect"].x0 - ox, g["rect"].y0 - oy,
               g["rect"].x1 - ox, g["rect"].y1 - oy)
        out.append(("<path d=\"%s\"%s/>" % (d, "".join(a)), box))
    return out


# ---------------------------------------------------------------- text
def page_texts(page, region, subs=None):
    """SVG text elements for the text of `page` whose glyph origins lie inside
    `region` (and inside the visible sub-rectangles when the fragment clips out
    body text lines); one element per visual line (a trace span may continue on
    the next line), coordinates relative to the region origin."""
    ox, oy = region.x0, region.y0
    out = []

    def _visible(x, y):
        if not region.contains(pymupdf.Point(x, y)):
            return False
        if subs:
            return any(pymupdf.Rect(r.x0 + ox, r.y0 + oy, r.x1 + ox, r.y1 + oy).contains(pymupdf.Point(x, y))
                       for r in subs)
        return True

    for t in page.get_texttrace():
        if t.get("type") == 3:
            continue
        chars = [c for c in t["chars"] if _visible(*c[2])]
        if not chars:
            continue
        dx, dy = t["dir"]
        nx, ny = -dy, dx                      # normal of the baseline
        lines, cur, ref = [], [], None
        for c in chars:
            x, y = c[2]
            if ref is None:
                ref = (x, y)
            perp = (x - ref[0]) * nx + (y - ref[1]) * ny
            if cur and abs(perp) > 0.5:       # the span continues on another line
                lines.append(cur)
                cur, ref = [], (x, y)
            cur.append(c)
        if cur:
            lines.append(cur)
        ang = math.degrees(math.atan2(dy, dx))
        if abs(ang) < 0.05:
            ang = 0.0
        fam = family(t["font"])
        bold = "bold" in t["font"].lower() or bool(t.get("flags", 0) & 16)
        ital = "italic" in t["font"].lower() or bool(t.get("flags", 0) & 2)
        for lc in lines:
            while lc and chr(lc[0][0]) == " ":
                lc = lc[1:]
            while lc and chr(lc[-1][0]) == " ":
                lc = lc[:-1]
            if not lc:
                continue
            text = "".join(chr(c[0]) for c in lc)
            if not text.strip():
                continue
            x0, y0 = lc[0][2]
            along = ["%s" % _n((c[2][0] - x0) * dx + (c[2][1] - y0) * dy) for c in lc]
            a = ['<text x="%s" y="0" font-family="%s" font-size="%s"' % (
                " ".join(along), ", ".join("'%s'" % f for f in fam), _n(t["size"]))]
            if t.get("type") == 1:
                a.append(' fill="none" stroke="%s" stroke-width="%s"' % (
                    _hex(t["color"]), _n(t.get("linewidth") or HAIRLINE)))
            else:
                a.append(' fill="%s"' % _hex(t["color"]))
            if bold:
                a.append(' font-weight="bold"')
            if ital:
                a.append(' font-style="italic"')
            op = t.get("opacity")
            if op is not None and op < 0.999:
                a.append(' fill-opacity="%s"' % _n(op if op <= 1.0 else op / 255))
            tr = "translate(%s %s)" % (_n(x0 - ox), _n(y0 - oy))
            if ang:
                tr += " rotate(%s)" % _n(ang)
            a.append(' transform="%s">' % tr)
            el = "".join(a) + S._esc(text) + "</text>"
            xs = [c[3][0] for c in lc] + [c[3][2] for c in lc]
            ys = [c[3][1] for c in lc] + [c[3][3] for c in lc]
            box = (min(xs) - ox, min(ys) - oy, max(xs) - ox, max(ys) - oy)
            out.append((el, box, text))
    return out


def build_svg(pdf, ch, name):
    pno = pno_of(name)
    region, subs, fonts = fragment_geometry(pdf, pno)
    page = src_doc()[pno]
    W, H = region.width, region.height
    paths = page_paths(page, region)
    texts = page_texts(page, region, subs)
    head = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<!-- 图 %s/%s：矢量片段 figures/%s/%s.pdf 的页面原样改写为 SVG。画布 = 片段页 "
        "(%s x %s bp), 坐标单位 bp, viewBox 0 0 %s %s, 1 px = %s pt (TeX pt)。文字与图形取自源页面"
        "该区域本身（未做 OCR）：每个 <text> 的 x 列表给出各字形的基线原点；片段里的字体 %s "
        "在打印版里由系统同名字体或黑体/宋体替代。-->" % (
            ch, name, ch, name, _n(W), _n(H), _n(W), _n(H), "%.5f" % K,
            "、".join(fonts) or "无"),
    ]
    body = ['<svg xmlns="http://www.w3.org/2000/svg" xml:space="preserve" width="%spt" '
            'height="%spt" viewBox="0 0 %s %s">' % (_n(W), _n(H), _n(W), _n(H))]
    if subs:
        body.append('<defs><clipPath id="page">%s</clipPath></defs>' % "".join(
            '<rect x="%s" y="%s" width="%s" height="%s"/>' % (
                _n(r.x0), _n(r.y0), _n(r.width), _n(r.height)) for r in subs))
        body.append('<g clip-path="url(#page)">')
    body.extend(el for el, _ in paths)
    body.extend(el for el, _, _ in texts)
    if subs:
        body.append("</g>")
    body.append("</svg>")
    return (head, body, len(paths), [b for _, _, b in texts],
            [(t, b) for _, b, t in texts], len(subs or []), fonts)


# ---------------------------------------------------------------- compare
def _ink(page, zoom, size=None):
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csRGB,
                          alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    ink = arr.min(axis=2) < INK_MIN
    if size is not None:
        w, h = size
        if ink.shape[0] < h or ink.shape[1] < w:
            ink = np.pad(ink, ((0, max(0, h - ink.shape[0])), (0, max(0, w - ink.shape[1]))))
        ink = ink[:h, :w]
    return ink


def _dark(page, zoom, size, thr=100):
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csRGB,
                          alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    ink = arr.min(axis=2) < thr
    w, h = size
    if ink.shape[0] < h or ink.shape[1] < w:
        ink = np.pad(ink, ((0, max(0, h - ink.shape[0])), (0, max(0, w - ink.shape[1]))))
    return ink[:h, :w]


def _size(*pdfs):
    w = h = 0
    for pdf in pdfs:
        d = pymupdf.open(pdf)
        w = max(w, int(math.ceil(d[0].rect.width * ZOOM)))
        h = max(h, int(math.ceil(d[0].rect.height * ZOOM)))
        d.close()
    return (w, h)


def _centroid(m):
    ys, xs = np.nonzero(m)
    if len(xs) < 5:
        return None
    return (xs.mean(), ys.mean())


def verify(pdf_old, pdf_new, tboxes, zoom=ZOOM):
    size = _size(pdf_old, pdf_new)
    do, dn = pymupdf.open(pdf_old), pymupdf.open(pdf_new)
    A, B = _ink(do[0], zoom, size), _ink(dn[0], zoom, size)
    k = np.ones((3, 3), np.uint8)
    iou = (A & B).sum() / max(1, (A | B).sum())
    # ignore the outermost half bp: strokes grazing the region border show up
    # as sub-pixel slivers whose rendering differs between engines
    inner = np.zeros(A.shape, np.uint8)
    inner[2:-2, 2:-2] = 1
    Ai, Bi = A & inner, B & inner
    lost = Ai & ~cv2.dilate(Bi, k)         # old ink the SVG does not paint
    gained = Bi & ~cv2.dilate(Ai, k)        # SVG ink the fragment never showed
    union = max(1, int((Ai | Bi).sum()))
    iou_tol = 1.0 - (lost | gained).sum() / union
    extra_frac = int(gained.sum()) / max(1, int(Bi.sum()))
    A2, B2 = _dark(do[0], zoom, size), _dark(dn[0], zoom, size)
    worst, worst_span, missing, newonly = 0.0, "", 0, 0
    for text, (x0, y0, x1, y1) in tboxes:
        r0, r1 = int(max(0, y0 * zoom - 2)), int(min(size[1], y1 * zoom + 2))
        c0, c1 = int(max(0, x0 * zoom - 2)), int(min(size[0], x1 * zoom + 2))
        if r1 <= r0 or c1 <= c0:
            continue
        ca, cb = _centroid(A2[r0:r1, c0:c1]), _centroid(B2[r0:r1, c0:c1])
        if ca is None:
            if cb is not None:
                newonly += 1
            continue                      # invisible in the fragment: fine
        if cb is None:
            missing += 1
            worst, worst_span = 99.0, text
            continue
        shift = math.hypot(ca[0] - cb[0], ca[1] - cb[1]) / zoom
        if shift > worst:
            worst, worst_span = shift, text
    do.close()
    dn.close()
    return {"iou": iou, "iou_tol": iou_tol, "extra_frac": extra_frac,
            "worst_shift": worst, "worst_span": worst_span, "missing": missing,
            "newonly": newonly, "lost_px": int(lost.sum()), "gained_px": int(gained.sum())}


# ---------------------------------------------------------------- driver
def run(repo, items, install=False, zoom=ZOOM):
    allok = True
    for ch, name in items:
        pdf = os.path.join(repo, "figures", ch, name + ".pdf")
        if not os.path.exists(pdf):
            print("%-16s no fragment left" % ("%s/%s" % (ch, name)))
            continue
        work = os.path.join(S.WORK, name + "_vf")
        os.makedirs(work, exist_ok=True)
        svg, out_pdf = os.path.join(work, name + ".svg"), os.path.join(work, name + ".pdf")
        head, body, npaths, _texts, tboxes, nsubs, fonts = build_svg(pdf, ch, name)
        text = head + body
        with open(svg, "w", encoding="utf-8") as f:
            f.write("\n".join(text) + "\n")
        S.make_pdf(svg, out_pdf)
        r = verify(pdf, out_pdf, tboxes, zoom)
        # CJK glyphs come from a substitute font (Heiti SC for SimHei ...): strokes differ
        cjk = any(f in ("SimHei", "MicrosoftYaHei", "SimSun") for f in fonts)
        good = r["iou_tol"] >= (0.95 if cjk else 0.97) \
            and r["worst_shift"] <= (1.5 if cjk else 1.0) \
            and r["missing"] == 0 and r["newonly"] == 0
        line = ("<!-- 与被替换的片段按 %d 倍渲染核对: 墨迹重合率 %.3f (容差 1 像素: %.3f); 文字 %d 段, "
                "各段墨迹中心最大偏移 %.2f bp; 图形路径 %d 条; 裁剪掉的正文行区域 %d 块。-->" % (
                    int(zoom), r["iou"], r["iou_tol"], len(tboxes), r["worst_shift"], npaths, nsubs))
        text = head[:2] + [line] + body
        with open(svg, "w", encoding="utf-8") as f:
            f.write("\n".join(text) + "\n")
        S.svg_wellformed("\n".join(text), name)
        S.make_pdf(svg, out_pdf)
        S.check_pdf_page(out_pdf, "\n".join(text))
        print("%-16s ink IoU %.3f (tol %.3f)  spans %d (lost %d, new-only %d)  paths %d  "
              "clip %d  lost %d px gained %d px  worst shift %.2f bp  %s  <- %r" % (
                  "%s/%s" % (ch, name), r["iou"], r["iou_tol"], len(tboxes), r["missing"],
                  r["newonly"], npaths, nsubs, r["lost_px"], r["gained_px"],
                  r["worst_shift"], "OK" if good else "REVIEW", r["worst_span"]))
        allok &= good
        if install and good:
            os.makedirs(os.path.join(repo, "figures", "svg", ch), exist_ok=True)
            os.makedirs(os.path.join(repo, "figures", "svgpdf", ch), exist_ok=True)
            os.makedirs(OLD_DIR, exist_ok=True)
            shutil.copy2(pdf, os.path.join(OLD_DIR, name + "_old.pdf"))
            shutil.copy2(svg, os.path.join(repo, "figures", "svg", ch, name + ".svg"))
            shutil.copy2(out_pdf, os.path.join(repo, "figures", "svgpdf", ch, name + ".pdf"))
            os.remove(pdf)
            print("%-16s installed" % ("%s/%s" % (ch, name)))
    return allok


def all_items(repo):
    out = []
    for ch in sorted(os.listdir(os.path.join(repo, "figures"))):
        d = os.path.join(repo, "figures", ch)
        if not os.path.isdir(d) or ch in ("svg", "svgpdf", "tikz"):
            continue
        for fn in sorted(os.listdir(d)):
            if fn.endswith(".pdf"):
                out.append((ch, fn[:-4]))
    return out


def main(argv):
    install = "--install" in argv
    argv = [a for a in argv if a != "--install"]
    repo = argv[0] if argv else REPO
    items = [tuple(a.split("/", 1)) for a in argv[1:]] or all_items(repo)
    ok = run(repo, items, install)
    print("VECFRAG %d fragments, %s" % (len(items), "all OK" if ok else "REVIEW"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
